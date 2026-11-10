"""Load a PeeringDB dump into the database.

Fills facility (buildings and owning org), network (ASN, website, org),
netfac (ASN present in building), ixfac (exchange housed in building) and
ixp_prefix (exchange peering-LAN prefixes with the exchange's city).
Existing rows are replaced.
"""
from __future__ import annotations

import bz2
import json
from pathlib import Path

from ..storage.database import prefix_bounds


def _read_dump(path: Path) -> dict:
    """{table: [rows]} from a PeeringDB dump (.json or .json.bz2)."""
    opener = bz2.open if path.suffix == ".bz2" else open
    with opener(path, "rt", encoding="utf-8") as fh:
        dump = json.load(fh)
    return {table: block["data"] for table, block in dump.items()}


def load_peeringdb(conn, path: Path) -> dict:
    data = _read_dump(Path(path))
    org_names = {o["id"]: o.get("name") for o in data.get("org", [])}

    conn.execute("DELETE FROM facility")
    conn.executemany(
        "INSERT OR REPLACE INTO facility(fac_id,name,city,country,lat,lon,"
        "org_id,org_name) VALUES (?,?,?,?,?,?,?,?)",
        [(f["id"], f.get("name"), f.get("city"), f.get("country"),
          f.get("latitude"), f.get("longitude"), f.get("org_id"),
          org_names.get(f.get("org_id"))) for f in data.get("fac", [])])

    conn.execute("DELETE FROM network")
    networks = {n["id"]: n for n in data.get("net", [])}
    conn.executemany(
        "INSERT OR REPLACE INTO network(asn,name,website,org_id) VALUES (?,?,?,?)",
        [(n["asn"], n.get("name"), n.get("website"), n.get("org_id"))
         for n in networks.values() if n.get("asn")])

    conn.execute("DELETE FROM netfac")
    presence = [(networks[r["net_id"]]["asn"], r["fac_id"])
                for r in data.get("netfac", [])
                if r.get("status", "ok") == "ok" and r["net_id"] in networks]
    conn.executemany("INSERT INTO netfac(asn,fac_id) VALUES (?,?)", presence)

    conn.execute("DELETE FROM ixfac")
    housing = [(r["ix_id"], r["fac_id"]) for r in data.get("ixfac", [])
               if r.get("status", "ok") == "ok"]
    conn.executemany("INSERT INTO ixfac(ix_id,fac_id) VALUES (?,?)", housing)

    # peering-LAN prefix -> (ixlan) -> exchange name, city, country
    conn.execute("DELETE FROM ixp_prefix")
    lan_to_exchange = {lan["id"]: lan["ix_id"] for lan in data.get("ixlan", [])}
    exchanges = {x["id"]: x for x in data.get("ix", [])}
    prefixes = []
    for p in data.get("ixpfx", []):
        if p.get("status", "ok") != "ok":
            continue
        exchange = exchanges.get(lan_to_exchange.get(p["ixlan_id"]))
        if not exchange:
            continue
        try:
            start, end, version, plen = prefix_bounds(p["prefix"])
        except ValueError:
            continue
        prefixes.append((start, end, version, plen, exchange["id"],
                         exchange.get("name"), exchange.get("city"),
                         exchange.get("country")))
    conn.executemany(
        "INSERT INTO ixp_prefix(start,end,version,prefixlen,ix_id,ix_name,city,"
        "country) VALUES (?,?,?,?,?,?,?,?)", prefixes)
    conn.commit()
    return {"facility": len(data.get("fac", [])), "network": len(networks),
            "netfac": len(presence), "ixfac": len(housing),
            "ixp_prefix": len(prefixes)}
