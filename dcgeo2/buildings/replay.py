"""Replay the PeeringDB datacenter step over a stored run.

The run's decision table (<run>.decisions.csv) has the city claim of every
hop IP. This module rebuilds the tables the datacenter step reads (facility,
network, netfac, ixfac, ixp_prefix, gazetteer) from the run's own PeeringDB
dump into an in-memory database, loads the run's BGP prefix->origin table
straight into the in-memory prefix index, and asks the unchanged
pipeline.datacenters.Datacenters for its answer. cascade() returns the full
building sets (the decision table keeps only 30 ids) so later steps can
narrow or extend them.

The run folder is only read: the decisions CSV and its manifest (for the
names of the dump files); never the run's .db.
"""
from __future__ import annotations

import csv
import gzip
import json
from pathlib import Path

from .. import settings
from ..hostname.gazetteer import build_gazetteer
from ..ingest import dump_files
from ..ingest.peeringdb import _read_dump, load_peeringdb
from ..pipeline.datacenters import Datacenters
from ..storage.database import PrefixIndex, connect, prefix_bounds
from ..text import log


def decisions_file(base: Path) -> Path:
    """The run folder's <run>.decisions.csv."""
    base = Path(base)
    if base.is_file():
        return base
    found = sorted(base.glob("*.decisions.csv"))
    if not found:
        raise SystemExit(f"no *.decisions.csv in {base}")
    return found[0]


def run_inputs(decisions: Path) -> dict:
    """{kind: file name} of the run's inputs, from the decisions manifest."""
    manifest = decisions.with_name(decisions.name.replace(".decisions.csv",
                                                          ".decisions.manifest.json"))
    if not manifest.exists():
        return {}
    data = json.loads(manifest.read_text(encoding="utf-8"))
    out = {}

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k in ("peeringdb", "bgp") and isinstance(v, str):
                    out.setdefault(k, v)
                else:
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(data)
    return out


def find_dump(kind: str, explicit, name: str | None) -> Path:
    """An explicit path, else the dump file of that name in DUMP_DIRS."""
    if explicit:
        path = Path(explicit)
        if not path.exists():
            raise SystemExit(f"{kind} input not found: {path}")
        return path
    if name:
        for d in dump_files.discover(kind):
            if d.path.name == name:
                return d.path
        raise SystemExit(f"the run's {kind} dump {name} is not in DUMP_DIRS "
                         f"({', '.join(map(str, settings.DUMP_DIRS))}); set DCGEO_DUMPS")
    path = dump_files.newest(kind)
    if path is None:
        raise SystemExit(f"no {kind} dump found")
    return path


def read_origins(path: Path) -> PrefixIndex:
    """The prefix->origin index the datacenter step would build from the
    prefix_origin table, read straight from the extracted CSV (same parse and
    the same one-origin-per-prefix rule as ingest.bgp.load_prefix_origins)."""
    origins = {}
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            try:
                origin = int(r["origin"])
                int(r["votes"]), int(r["total"])
            except (ValueError, KeyError):
                continue
            origins[r["prefix"]] = origin
    rows = []
    for prefix, origin in origins.items():
        try:
            start, _, version, plen = prefix_bounds(prefix)
        except ValueError:
            continue
        rows.append((version, plen, start, origin))
    return PrefixIndex(rows)


class Cascade:
    """The PeeringDB datacenter step of the run, with full building sets."""

    def __init__(self, pdb_path: Path, bgp_path: Path):
        log(f"    replay: PeeringDB {pdb_path.name} · BGP {bgp_path.name}")
        self.conn = connect(Path(":memory:"))
        load_peeringdb(self.conn, pdb_path)
        build_gazetteer(self.conn)
        self.dc = Datacenters(self.conn)
        self.dc.origins = read_origins(bgp_path)
        self.as_name = {r["asn"]: r["name"] or "" for r in
                        self.conn.execute("SELECT asn, name FROM network")}
        self.as_org = {r["asn"]: r["org_id"] for r in
                       self.conn.execute("SELECT asn, org_id FROM network")}
        self.org_name = {o["id"]: o.get("name") or ""
                         for o in _read_dump(pdb_path).get("org", [])}

    def cascade(self, ip: str, city: str, cc: str, lat, lon) -> dict:
        """The datacenter step's decision with every set spelled out.
        Mirrors Datacenters.place() line by line."""
        dc = self.dc
        near = dc.near(city, cc, lat, lon)
        asn = dc.origins.lookup(ip)
        out = {"near": near, "asn": asn, "exchange": None, "listed": frozenset(),
               "owned": frozenset(), "buildings": frozenset(), "via": "", "links": ""}
        if not near:
            out["bucket"] = "none"
            return out
        exchange = dc.exchanges.lookup(ip)
        out["exchange"] = exchange
        if exchange is not None:
            housing = dc.exchange_buildings.get(exchange, set()) & near
            if housing:
                out.update(bucket="one" if len(housing) == 1 else "multiple",
                           buildings=frozenset(housing), via="ixp")
                return out
        if asn is None:
            out["bucket"] = "no-asn"
            return out
        listed = dc.listed.get(asn, frozenset()) & near
        owned = dc.owned.get(asn, frozenset()) & near
        buildings = listed | owned
        out.update(listed=listed, owned=owned)
        if not buildings:
            out["bucket"] = "not-in-peeringdb"
            return out
        out.update(bucket="one" if len(buildings) == 1 else "multiple",
                   buildings=buildings, via="asn",
                   links=("presence+owned" if listed and owned - listed else
                          "presence" if listed else "owned"))
        return out

    def as_part(self, asn, near) -> frozenset:
        """Step 3 of the cascade for a given AS: near buildings it is listed
        in or its org owns."""
        if asn is None or not near:
            return frozenset()
        return (self.dc.listed.get(asn, frozenset())
                | self.dc.owned.get(asn, frozenset())) & near

    def fac_ids_text(self, buildings) -> str:
        """dc_fac_ids as the decision table writes it (busiest 30)."""
        ids = sorted(buildings, key=lambda f: (-self.dc.tenants[f], f))
        return json.dumps(ids[:30]) if ids else ""

    def org_of_asn(self, asn) -> str:
        """The PeeringDB org name of an AS, '' if unknown."""
        return self.org_name.get(self.as_org.get(asn), "") if asn is not None else ""
