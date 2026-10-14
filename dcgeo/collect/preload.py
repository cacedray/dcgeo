"""Preload — every traceroute a run reads, gathered BEFORE pass 0.

Traceroutes come from several projects (collect/sources/). Each becomes a
context part; the parts together are the run's TRACE SET. Nothing downstream
opens a raw dump: pass 0 derives ONE adjacency store from all parts (the
edges helper takes several context files, and its per-file bitmask becomes
"which sources saw this node/edge"), and the unique hop IPs, the path disks
and the rDNS cache are all keyed by the set's label.

Written into the RUN folder by the pipeline (the parts themselves stay
cached in output/context/, shared by every run that reads them):

    <run>.preload.csv    one row per source: window, how it was obtained,
                         raw inputs, funnel counts, vantages, part file
    <run>.vantages.csv   prb_id, source, lat, lon of non-Atlas vantages

The label is the parts' labels joined by '+', in SOURCES order. An
Atlas-only set carries the old single-dump stem, so its caches are the
files earlier runs wrote.
"""
from __future__ import annotations

import csv
import sys
from dataclasses import dataclass
from pathlib import Path

from ..core import config
from . import atlas
from . import sources as srcmod

DEFAULT_SOURCES = ("atlas", "mlab")
_COUNTS = ("raw_lines", "traces", "hop_slots", "no_reply", "rows",
           "multi_ip_slots", "reached_traces")


def _log(msg):
    print(msg, file=sys.stderr, flush=True)


@dataclass
class TraceSet:
    parts: list
    limit: int = 0

    @property
    def label(self) -> str:
        return "+".join(p.label for p in self.parts)

    @property
    def contexts(self) -> list[Path]:
        return [p.context for p in self.parts]

    @property
    def tags(self) -> list[str]:
        return [p.tag for p in self.parts]

    @property
    def vantages(self) -> dict:
        out: dict = {}
        for p in self.parts:
            out.update(p.vantages)
        return out

    @property
    def meta(self) -> dict:
        m: dict = {k: sum(int(p.meta.get(k) or 0) for p in self.parts)
                   for k in _COUNTS}
        m["sources"] = [p.source for p in self.parts]
        return m

    def ensure_graph(self, fresh: bool = False) -> tuple[Path, Path, Path]:
        return atlas.ensure_graph_set(self.contexts, self.label, self.limit,
                                      fresh=fresh)

    def hop_ips(self) -> set[str]:
        _e, nodes, _d = self.ensure_graph()
        ips = atlas.public_node_ips(nodes)
        _log(f"    trace set: {self.meta['traces']:,} traces -> "
             f"{len(ips):,} unique public hop IPs")
        return ips

    def roles(self) -> dict[str, tuple[int, int]]:
        """ip -> (n_as_destination, n_as_hop) over every part's context."""
        return atlas.read_roles(atlas.ensure_roles(self.contexts, self.label,
                                                   self.limit))

    @property
    def occ_files(self) -> list[Path]:
        """Per-source node-count corrections graph.load applies, so every
        node's appearances counts MEASUREMENTS (collect/sources/mlab.py)."""
        return [p.occ for p in self.parts if p.occ]

    def summary(self) -> list[dict]:
        # traces = what the project measured (Atlas traceroutes, M-Lab
        # tracelb tests); context_traces = trace_ids in the part (M-Lab: one
        # per link)
        return [{"source": p.source, "label": p.label, "window": p.window,
                 "obtained": p.obtained, "inputs": p.inputs,
                 "traces": int(p.meta.get("traces") or 0),
                 "context_traces": int(p.meta.get("link_traces")
                                       or p.meta.get("traces") or 0),
                 "hop_slots": int(p.meta.get("hop_slots") or 0),
                 "no_reply": int(p.meta.get("no_reply") or 0),
                 "rows": int(p.meta.get("rows") or 0),
                 "vantages": len(p.vantages), "context": p.context.name}
                for p in self.parts]

    def write_files(self, base: Path) -> Path:
        """<base>.preload.csv (+ <base>.vantages.csv) — base is the run
        folder plus the run name."""
        out = Path(f"{base}.preload.csv")
        rows = self.summary()
        with open(out, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(list(rows[0]))
            for r in rows:
                w.writerow(list(r.values()))
        if self.vantages:
            with open(f"{base}.vantages.csv", "w", newline="",
                      encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["prb_id", "source", "lat", "lon"])
                for p in self.parts:
                    for prb, (lat, lon) in sorted(p.vantages.items()):
                        w.writerow([prb, p.source, lat, lon])
        return out


def build(sources=DEFAULT_SOURCES, limit: int = 0, offline: bool = False,
          dump=None, fresh: bool = False, pins: dict | None = None) -> TraceSet:
    """Prepare every named source (in SOURCES order). `dump` pins the Atlas
    part to one file, `pins` any source to its input ({source: path}). The
    run writes the set's CSVs (write_files)."""
    pins = dict(pins or {})
    if dump:
        pins["atlas"] = dump
    names = list(dict.fromkeys(sources))
    unknown = [n for n in names if n not in srcmod.SOURCES]
    if unknown or not names:
        raise SystemExit(f"preload: unknown or no sources {unknown or names} "
                         f"(known: {', '.join(srcmod.SOURCES)})")
    stray = [n for n in pins if n not in names]
    if stray:
        raise SystemExit(f"preload: pinned {', '.join(stray)}, but not among "
                         f"the sources ({', '.join(names)})")
    names.sort(key=list(srcmod.SOURCES).index)
    parts = []
    for name in names:
        p = srcmod.prepare(name, limit=limit, offline=offline,
                           pin=pins.get(name), fresh=fresh)
        _log(f"    {name:<6} {p.window} · {p.obtained} · {p.inputs:,} raw "
             f"file(s) · {int(p.meta.get('traces') or 0):,} traces"
             + (f" · {len(p.vantages):,} vantages" if p.vantages else ""))
        parts.append(p)
    return TraceSet(parts, limit)


def parse_pins(items) -> dict:
    """["mlab=<path>", "scamper=<dir>"] (the CLI's --pin) -> {source: Path}."""
    pins = {}
    for item in items or []:
        name, sep, path = item.partition("=")
        if not sep:
            raise SystemExit(f"--pin wants SOURCE=PATH, got {item!r}")
        pins[name.strip()] = Path(path)
    return pins


def from_dump(dump, limit: int = 0) -> TraceSet:
    """One pinned Atlas dump as a trace set — the `run` protocol's input."""
    return TraceSet([srcmod.prepare("atlas", limit=limit, pin=dump)], limit)
