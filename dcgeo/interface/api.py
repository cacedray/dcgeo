"""Optional HTTP API — the same answers over the network.

Needs `pip install fastapi uvicorn`; the CLI never does. One fresh SQLite
connection per request keeps it safe under WAL (readers don't block writers).

    GET /health           liveness + table counts
    GET /find/{target}    the same JSON as `find`: instruments, verdict,
                          lock decision, dialects, and the stored decision
                          row when a run wrote one (IPinfo only there,
                          under cmp_* — never fused)
    GET /explain/{host}   the label-by-label reading (same as `explain --json`)
"""
from __future__ import annotations

from ..store import db as dbm


def build_app():
    from fastapi import FastAPI

    from .. import __version__
    from ..hostname import explain as ex
    from ..locate import live

    app = FastAPI(title="dcgeo", version=__version__)

    @app.get("/health")
    def health():
        return {"ok": True, "counts": dbm.counts(dbm.connect())}

    @app.get("/find/{target}")
    def find(target: str):
        return live.find_one(dbm.connect(), target)

    @app.get("/explain/{hostname}")
    def explain(hostname: str, ip: str | None = None):
        return ex.explain(dbm.connect(), hostname, ip=ip)

    return app


def run(host="0.0.0.0", port=8080):
    import uvicorn
    uvicorn.run(build_app(), host=host, port=port)
