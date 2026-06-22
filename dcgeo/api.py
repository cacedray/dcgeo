"""Optional HTTP API so dcgeo can be spoken to over the network.

Requires `pip install fastapi uvicorn`. The CLI works without these; the API is
purely additive. A fresh connection per request keeps it safe under SQLite WAL.
"""
from __future__ import annotations

from . import db as dbm
from .cli import locate


def build_app():
    from fastapi import FastAPI

    app = FastAPI(title="dcgeo", version="0.1.0")

    @app.get("/health")
    def health():
        return {"ok": True, "counts": dbm.counts(dbm.connect())}

    @app.get("/find/{target}")
    def find(target: str):
        return locate(dbm.connect(), target)

    return app


def run(host="0.0.0.0", port=8080):
    import uvicorn
    uvicorn.run(build_app(), host=host, port=port)
