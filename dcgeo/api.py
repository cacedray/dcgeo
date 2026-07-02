"""Optional HTTP API — the same answers over the network.

Needs `pip install fastapi uvicorn`; the CLI never does. One fresh SQLite
connection per request keeps it safe under WAL (readers don't block writers).

    GET /health           liveness + table counts
    GET /find/{target}    the scored verdict (same JSON as `find`)
    GET /explain/{host}   the label-by-label reading (same as `explain --json`)
"""
from __future__ import annotations

from .locate import locate
from .store import db as dbm


def build_app():
    from fastapi import FastAPI

    from . import __version__
    from .hostname import explain as ex

    app = FastAPI(title="dcgeo", version=__version__)

    @app.get("/health")
    def health():
        return {"ok": True, "counts": dbm.counts(dbm.connect())}

    @app.get("/find/{target}")
    def find(target: str):
        return locate(dbm.connect(), target)

    @app.get("/explain/{hostname}")
    def explain(hostname: str, ip: str | None = None):
        return ex.explain(dbm.connect(), hostname, ip=ip)

    return app


def run(host="0.0.0.0", port=8080):
    import uvicorn
    uvicorn.run(build_app(), host=host, port=port)
