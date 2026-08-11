"""Optional HTTP API — the same answers over the network.

Needs `pip install fastapi uvicorn`; the CLI never does. One fresh SQLite
connection per request keeps it safe under WAL (readers don't block writers).

    GET /health           liveness + table counts
    GET /find/{target}    the scored verdict (same JSON as `find`) — with
                          an `ipinfo_says` DISPLAY-ONLY comparison field
                          when the truth DB knows the IP (never fused)
    GET /explain/{host}   the label-by-label reading (same as `explain --json`)
"""
from __future__ import annotations

from ..locate import locate
from ..store import db as dbm


def ipinfo_comparison(ip: str | None, db_path=None) -> dict | None:
    """DISPLAY-ONLY: what the newest truth epoch says about this IP.
    Returned NEXT TO the verdict, never inside its evidence (M2 rule 2).
    db_path: the state DB in use — its SIBLING truth DB is consulted, so
    `--db some_run.db find ...` compares against that run's own truth."""
    if not ip:
        return None
    from ..store import truth as truthmod
    tpath = truthmod.path_for(db_path)
    if not tpath.exists():
        return None
    tconn = truthmod.connect(tpath)
    eps = truthmod.epochs(tconn)
    if not eps:
        return None
    r = tconn.execute(
        "SELECT city, region, country FROM truth_ip WHERE epoch=? AND ip=?",
        (eps[-1], ip)).fetchone()
    if not r:
        return None
    return {"epoch": eps[-1], "city": r["city"], "region": r["region"],
            "country": r["country"],
            "note": "comparison only — never part of the verdict"}


def build_app():
    from fastapi import FastAPI

    from .. import __version__
    from ..hostname import explain as ex

    app = FastAPI(title="dcgeo", version=__version__)

    @app.get("/health")
    def health():
        return {"ok": True, "counts": dbm.counts(dbm.connect())}

    @app.get("/find/{target}")
    def find(target: str):
        v = locate(dbm.connect(), target)
        cmp_ = ipinfo_comparison(v.get("ip"))
        if cmp_:
            v["ipinfo_says"] = cmp_
        return v

    @app.get("/explain/{hostname}")
    def explain(hostname: str, ip: str | None = None):
        return ex.explain(dbm.connect(), hostname, ip=ip)

    return app


def run(host="0.0.0.0", port=8080):
    import uvicorn
    uvicorn.run(build_app(), host=host, port=port)
