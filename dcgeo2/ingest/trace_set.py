"""The trace set: every traceroute a run reads, gathered before pass 0.

Each source contributes one context part; together they form one path graph.
The set's label is the parts' labels joined by "+", in source order; the
cached graph and reverse-DNS files are named after it.

Into the run folder go
    <run>.preload.csv   one row per source: window, counts, part file
    <run>.vantages.csv  prb_id, source, lat, lon of the non-Atlas vantages
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

from ..text import log
from . import context_files
from . import sources as trace_sources

DEFAULT_SOURCES = ("atlas", "mlab")
COUNT_KEYS = ("raw_lines", "traces", "hop_slots", "no_reply", "rows",
              "multi_ip_slots", "reached_traces")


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
    def days(self) -> list[str]:
        return [p.day for p in self.parts]

    @property
    def vantages(self) -> dict:
        out: dict = {}
        for p in self.parts:
            out.update(p.vantages)
        return out

    @property
    def occurrence_files(self) -> list[Path]:
        return [p.occurrences for p in self.parts if p.occurrences]

    @property
    def meta(self) -> dict:
        totals: dict = {k: sum(int(p.meta.get(k) or 0) for p in self.parts)
                        for k in COUNT_KEYS}
        totals["sources"] = [p.source for p in self.parts]
        return totals

    def derive_graph(self, fresh: bool = False) -> tuple[Path, Path, Path]:
        return context_files.derive_graph(self.contexts, self.label, self.limit,
                                          fresh=fresh)

    def hop_ips(self, nodes_tsv: Path) -> set[str]:
        ips = context_files.public_node_ips(nodes_tsv)
        log(f"    trace set: {self.meta['traces']:,} traces -> "
            f"{len(ips):,} unique public hop IPs")
        return ips

    def roles(self) -> dict[str, tuple[int, int]]:
        """ip -> (times answered as destination, times answered as hop)."""
        return context_files.read_roles(context_files.derive_roles(
            self.contexts, self.label, self.limit))

    def summary(self) -> list[dict]:
        """One dict per part. traces = measurements; context_traces = trace
        ids in the part (M-Lab: one per link)."""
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
        """<base>.preload.csv and, with vantages, <base>.vantages.csv."""
        out = Path(f"{base}.preload.csv")
        rows = self.summary()
        with open(out, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(list(rows[0]))
            for r in rows:
                writer.writerow(list(r.values()))
        if self.vantages:
            with open(f"{base}.vantages.csv", "w", newline="",
                      encoding="utf-8") as fh:
                writer = csv.writer(fh)
                writer.writerow(["prb_id", "source", "lat", "lon"])
                for p in self.parts:
                    for probe, (lat, lon) in sorted(p.vantages.items()):
                        writer.writerow([probe, p.source, lat, lon])
        return out


def build_trace_set(source_names=DEFAULT_SOURCES, limit: int = 0,
                    offline: bool = False, atlas_dump=None, fresh: bool = False,
                    pins: dict | None = None) -> TraceSet:
    """Prepare every named source, in source order. `atlas_dump` pins the
    Atlas part to one file; `pins` maps any source to its input."""
    pins = dict(pins or {})
    if atlas_dump:
        pins["atlas"] = atlas_dump
    names = list(dict.fromkeys(source_names))
    unknown = [n for n in names if n not in trace_sources.SOURCES]
    if unknown or not names:
        raise SystemExit(f"unknown or no sources {unknown or names} "
                         f"(known: {', '.join(trace_sources.SOURCES)})")
    stray = [n for n in pins if n not in names]
    if stray:
        raise SystemExit(f"pinned {', '.join(stray)}, but not among the "
                         f"sources ({', '.join(names)})")
    names.sort(key=list(trace_sources.SOURCES).index)
    parts = []
    for name in names:
        part = trace_sources.prepare(name, limit=limit, offline=offline,
                                     pin=pins.get(name), fresh=fresh)
        log(f"    {name:<6} {part.window} · {part.obtained} · {part.inputs:,} raw "
            f"file(s) · {int(part.meta.get('traces') or 0):,} traces"
            + (f" · {len(part.vantages):,} vantages" if part.vantages else ""))
        parts.append(part)
    return TraceSet(parts, limit)


def single_atlas_dump(dump, limit: int = 0) -> TraceSet:
    """One Atlas dump as a trace set."""
    return TraceSet([trace_sources.prepare("atlas", limit=limit, pin=dump)], limit)


def parse_pins(items) -> dict:
    """["mlab=<path>", "scamper=<dir>"] -> {source: Path}."""
    pins = {}
    for item in items or []:
        name, sep, path = item.partition("=")
        if not sep:
            raise SystemExit(f"--pin wants SOURCE=PATH, got {item!r}")
        pins[name.strip()] = Path(path)
    return pins
