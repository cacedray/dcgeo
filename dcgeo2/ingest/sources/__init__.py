"""Traceroute sources. Each one turns its project's raw files into a
context part (ingest/context_files.py) with

    prepare(limit=0, offline=False, pin=None, fresh=False) -> Part

Find the input on disk, download it when missing (never when offline or
pinned), build the context file (cached in output/context/), and return the
source's own vantage points when they are not RIPE Atlas probes.

Parts are kept apart in the shared graph by their id ranges:
    trace_id  source slot x TRACE_SPAN + the source's own trace number
    prb_id    Atlas probe ids as published; other sources use ids above
              VANTAGE_BASE
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from pathlib import Path

SOURCES = {"atlas": 0, "mlab": 1, "scamper": 2}   # name -> slot (and label order)
TRACE_SPAN = 10 ** 12
VANTAGE_BASE = 10_000_000


def trace_base(name: str) -> int:
    return SOURCES[name] * TRACE_SPAN


@dataclass
class Part:
    source: str
    label: str          # stem of the part's files in output/context/
    day: str            # YYYY-MM-DD, the graph's first/last seen date
    window: str         # the time the traces cover, for people
    obtained: str       # pinned | local | fetched
    inputs: int         # number of raw files behind the part
    context: Path
    meta: dict          # the builder's counts (traces, hop_slots, ...)
    vantages: dict = field(default_factory=dict)    # prb_id -> (lat, lon)
    # ip -> (measurements - context rows), for sources that write several
    # rows per measurement (M-Lab: one trace per link)
    occurrences: Path | None = None


def prepare(name: str, **kwargs) -> Part:
    if name not in SOURCES:
        raise SystemExit(f"unknown traceroute source {name!r} "
                         f"(known: {', '.join(SOURCES)})")
    return importlib.import_module(f".{name}", __name__).prepare(**kwargs)
