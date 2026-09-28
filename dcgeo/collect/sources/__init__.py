"""collect/sources/ — one module per traceroute source, one shape out.

A source turns whatever its project publishes into a CONTEXT PART: the same
per-hop-occurrence TSV the Atlas parser has always written (collect/atlas.py
CTX_HEADER), so nothing downstream learns where a trace came from. Each
module exposes

    prepare(limit=0, offline=False, pin=None, fresh=False) -> Part

and does, in order: find the raw input on disk -> fetch it when missing
(never when offline, never when pinned to a file) -> build the context part,
cached beside the Atlas ones in output/context/ -> the source's own vantage
coordinates, when its vantages are not Atlas probes.

Two id spaces keep parts apart once one graph is derived from all of them:

    trace_id   source slot x TRACE_SPAN + the source's own trace number
               (Atlas: the dump line number, unchanged — slot 0)
    prb_id     Atlas probe ids as RIPE publishes them (< VANTAGE_BASE);
               every other source numbers its vantages above VANTAGE_BASE

Adding a source = one module here + one line in SOURCES.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from pathlib import Path

SOURCES = {"atlas": 0, "mlab": 1, "scamper": 2}   # name -> slot, label order
TRACE_SPAN = 10 ** 12
VANTAGE_BASE = 10_000_000


def trace_base(name: str) -> int:
    return SOURCES[name] * TRACE_SPAN


@dataclass
class Part:
    source: str
    label: str          # stem of the part's files in output/context/
    tag: str            # YYYY-MM-DD — the graph's first/last_seen for it
    window: str         # the time the traces cover, for humans
    obtained: str       # pinned | local | fetched
    inputs: int         # raw files behind the part
    context: Path
    meta: dict          # the builder's funnel counts (traces, hop_slots, ...)
    vantages: dict = field(default_factory=dict)    # prb_id -> (lat, lon)
    # ip -> (measurements - context rows), for a source whose rows are not
    # one per occurrence (M-Lab: one trace per link); graph.load applies it
    occ: Path | None = None


def prepare(name: str, **kw) -> Part:
    if name not in SOURCES:
        raise SystemExit(f"unknown traceroute source {name!r} "
                         f"(known: {', '.join(SOURCES)})")
    return importlib.import_module(f".{name}", __name__).prepare(**kw)
