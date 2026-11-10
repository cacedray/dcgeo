"""Fill a database's reference tables: PeeringDB, gazetteer, BGP origins and
the token block list."""
from __future__ import annotations

from pathlib import Path

from ..hostname.blocklist import store_blocklist
from ..hostname.gazetteer import build_gazetteer
from ..text import log
from .bgp import load_prefix_origins
from .peeringdb import load_peeringdb


def build_references(conn, peeringdb: Path | None, bgp_table: Path | None) -> dict:
    """Load the chosen dumps. Without a BGP table the fac_bgp evidence and
    the BGP columns stay empty."""
    if peeringdb is None:
        raise SystemExit("no PeeringDB dump found — run `python -m dcgeo2 "
                         "fetch peeringdb`, pass --peeringdb, or set "
                         "DCGEO_PEERINGDB")
    out = {"peeringdb": load_peeringdb(conn, peeringdb),
           "gazetteer": build_gazetteer(conn)}
    if bgp_table:
        out["bgp"] = load_prefix_origins(conn, bgp_table)
    out["poison_frozen"] = store_blocklist(conn)
    conn.commit()
    for key, value in out.items():
        log(f"    {key}: {value}")
    return out
