"""Build the reference tables from a PeeringDB dump.

PeeringDB is the industry's self-registered directory of datacenters,
exchanges and networks. One dump file fills four tables:

    facility    every datacenter: name, OWNING ORG (the brand: Equinix,
                Digital Realty, ...), city, building coordinates
    netfac      which ASN is present in which facility
    network     ASN -> operator name + website + owning org (lets `explain`
                say who AS5511 is, a hostname's domain map to its ASN, and
                the fac_org signal walk ASN -> org -> owned facilities)
    ixfac       which exchange is housed in which facility
    ixp_prefix  every exchange's peering-LAN prefix + its metro — the
                strongest geolocation signal we have

Rebuilding is idempotent: tables are cleared and refilled from the dump.
"""
from __future__ import annotations

import bz2
import json
from pathlib import Path

from ..core import config
from ..store import db as dbm


def _load(path: Path) -> dict:
    """The dump is one big JSON object: {table: {"data": [rows]}, ...}."""
    open_fn = bz2.open if path.suffix == ".bz2" else open
    with open_fn(path, "rt", encoding="utf-8") as fh:
        dump = json.load(fh)
    return {t: blk["data"] for t, blk in dump.items()}


def build(conn, path: Path | None = None) -> dict:
    """`path`, else DCGEO_PEERINGDB, else the newest local dump. There is no
    dated fallback: a hardcoded one would pin every table below to whatever
    epoch was current when it was written."""
    from ..collect import dumps as dumpmod
    src = Path(path) if path else (config.PEERINGDB or dumpmod.newest("peeringdb"))
    if src is None:
        raise SystemExit(
            "no PeeringDB dump found — run `python -m dcgeo fetch peeringdb`, "
            "pass one explicitly, or set DCGEO_PEERINGDB.")
    data = _load(src)

    orgs = {o["id"]: o.get("name") for o in data.get("org", [])}
    conn.execute("DELETE FROM facility")
    conn.executemany(
        "INSERT OR REPLACE INTO facility(fac_id,name,city,country,lat,lon,"
        "org_id,org_name) VALUES (?,?,?,?,?,?,?,?)",
        [(f["id"], f.get("name"), f.get("city"), f.get("country"),
          f.get("latitude"), f.get("longitude"), f.get("org_id"),
          orgs.get(f.get("org_id"))) for f in data.get("fac", [])])

    # networks (ASN -> name/website) + which facility each ASN is present in
    conn.execute("DELETE FROM network")
    nets = {n["id"]: n for n in data.get("net", [])}
    conn.executemany(
        "INSERT OR REPLACE INTO network(asn,name,website,org_id) "
        "VALUES (?,?,?,?)",
        [(n["asn"], n.get("name"), n.get("website"), n.get("org_id"))
         for n in nets.values() if n.get("asn")])

    conn.execute("DELETE FROM netfac")
    nf = [(nets[r["net_id"]]["asn"], r["fac_id"]) for r in data.get("netfac", [])
          if r.get("status", "ok") == "ok" and r["net_id"] in nets]
    conn.executemany("INSERT INTO netfac(asn,fac_id) VALUES (?,?)", nf)

    # which exchange is housed in which facility
    conn.execute("DELETE FROM ixfac")
    xf = [(r["ix_id"], r["fac_id"]) for r in data.get("ixfac", [])
          if r.get("status", "ok") == "ok"]
    conn.executemany("INSERT INTO ixfac(ix_id,fac_id) VALUES (?,?)", xf)

    # exchange peering-LAN prefixes: ixpfx -> (via ixlan) -> ix gives each
    # prefix its exchange's name, city and country
    conn.execute("DELETE FROM ixp_prefix")
    ixlan_to_ix = {l["id"]: l["ix_id"] for l in data.get("ixlan", [])}
    ix_by_id = {x["id"]: x for x in data.get("ix", [])}
    ixp = []
    for pfx in data.get("ixpfx", []):
        if pfx.get("status", "ok") != "ok":
            continue
        ix = ix_by_id.get(ixlan_to_ix.get(pfx["ixlan_id"]))
        if not ix:
            continue
        try:
            start, end, ver, plen = dbm.net_bounds(pfx["prefix"])
        except ValueError:
            continue
        ixp.append((start, end, ver, plen, ix["id"], ix.get("name"),
                    ix.get("city"), ix.get("country")))
    conn.executemany(
        "INSERT INTO ixp_prefix(start,end,version,prefixlen,ix_id,ix_name,city,"
        "country) VALUES (?,?,?,?,?,?,?,?)", ixp)

    conn.commit()
    return {"facility": len(data.get("fac", [])), "network": len(nets),
            "netfac": len(nf), "ixfac": len(xf), "ixp_prefix": len(ixp)}
