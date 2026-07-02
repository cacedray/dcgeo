"""Build the reference tables from a PeeringDB dump.

PeeringDB is the industry's self-registered directory of datacenters,
exchanges and networks. One dump file fills four tables:

    facility    every datacenter: name, city, building coordinates
    netfac      which ASN is present in which facility
    network     ASN -> operator name (lets `explain` say who AS5511 is)
    ixp_prefix  every exchange's peering-LAN prefix + its metro — the
                strongest geolocation signal we have

Rebuilding is idempotent: tables are cleared and refilled from the dump.
"""
from __future__ import annotations

import bz2
import json
from pathlib import Path

from .. import config
from ..store import db as dbm


def _load(path: Path) -> dict:
    """The dump is one big JSON object: {table: {"data": [rows]}, ...}."""
    open_fn = bz2.open if path.suffix == ".bz2" else open
    with open_fn(path, "rt", encoding="utf-8") as fh:
        dump = json.load(fh)
    return {t: blk["data"] for t, blk in dump.items()}


def build(conn, path: Path | None = None) -> dict:
    data = _load(Path(path or config.PEERINGDB))

    conn.execute("DELETE FROM facility")
    conn.executemany(
        "INSERT OR REPLACE INTO facility(fac_id,name,city,country,lat,lon) "
        "VALUES (?,?,?,?,?,?)",
        [(f["id"], f.get("name"), f.get("city"), f.get("country"),
          f.get("latitude"), f.get("longitude")) for f in data.get("fac", [])])

    # networks (ASN -> name) + which facility each ASN is present in
    conn.execute("DELETE FROM network")
    nets = {n["id"]: n for n in data.get("net", [])}
    conn.executemany(
        "INSERT OR REPLACE INTO network(asn,name) VALUES (?,?)",
        [(n["asn"], n.get("name")) for n in nets.values() if n.get("asn")])

    conn.execute("DELETE FROM netfac")
    nf = [(nets[r["net_id"]]["asn"], r["fac_id"]) for r in data.get("netfac", [])
          if r.get("status", "ok") == "ok" and r["net_id"] in nets]
    conn.executemany("INSERT INTO netfac(asn,fac_id) VALUES (?,?)", nf)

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
            "netfac": len(nf), "ixp_prefix": len(ixp)}
