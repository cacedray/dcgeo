"""Find dump files on disk — so you pick from a list instead of pasting paths.

`discover()` scans the configured directories (config.DUMP_DIRS — by default
your Downloads folder and dcgeo/input/dumps; override with DCGEO_DUMP_DIRS)
for the file kinds dcgeo eats, newest first:

    traceroute   traceroute*.bz2            (RIPE Atlas daily dumps)
    peeringdb    peeringdb*.json[.bz2]      (PeeringDB full dump)
    ipinfo       ipinfo*.json.gz            (IPinfo location dump)
    bgp          bgp_prefix_origin*.csv.gz  (extracted RIS prefix->origin)
    probes       probes*.json[.bz2]         (Atlas probe archive)

Each directory is scanned ONE level deep, because `fetch` files each source
into its own subfolder (dumps/atlas, dumps/peeringdb, ...) while a hand-
downloaded dump in Downloads sits flat. Where a dump lives never decides its
kind — the NAME does, here — so moving a file between folders can't change
a run.

`pick()` is what `learn traceroutes` and `run` call when you don't pass a
path: in a terminal it shows a numbered menu (Enter = newest); in a script/
pipe it takes the newest automatically and says so. The `dumps` CLI command
prints everything discover() sees.
"""
from __future__ import annotations

import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from ..core import config

KINDS = {
    "traceroute": ("traceroute*.bz2",),
    "peeringdb": ("peeringdb*.json.bz2", "peeringdb*.json"),
    "ipinfo": ("ipinfo*.json.gz", "ipinfo*.mmdb"),
    "bgp": ("bgp_prefix_origin*.csv.gz",),
    "probes": ("probes*.json.bz2", "probes*.json"),
}

# Dates embedded in dump names: 2026-07-23, 2026_07_23 or 20260723. "Newest"
# means newest DATA, so the name decides and mtime only breaks ties — a
# re-downloaded January dump must never beat July (measured hazard: indrun
# used to pick by mtime alone).
_NAME_DATE = re.compile(r"(\d{4})[-_]?(\d{2})[-_]?(\d{2})")


def name_date(p: Path) -> str:
    m = _NAME_DATE.search(p.name)
    return "-".join(m.groups()) if m else ""


@dataclass
class Dump:
    kind: str
    path: Path
    size: int
    mtime: float

    @property
    def date(self) -> str:
        return name_date(self.path)


def discover(kind: str | None = None) -> list[Dump]:
    """All matching dump files in the configured dirs and their immediate
    subfolders — newest first by the date IN THE NAME (mtime as tiebreak and
    for undated names)."""
    kinds = {kind: KINDS[kind]} if kind else KINDS
    seen: set[Path] = set()
    out: list[Dump] = []
    for d in config.DUMP_DIRS:
        if not d.is_dir():
            continue
        for k, patterns in kinds.items():
            for pat in patterns:
                # the dir itself plus its immediate subfolders — deep
                # enough for dumps/<source>/, shallow enough that pointing
                # DCGEO_DUMP_DIRS at a big tree (Downloads) stays instant
                for p in (*d.glob(pat), *d.glob(f"*/{pat}")):
                    if p in seen or not p.is_file():
                        continue
                    seen.add(p)
                    st = p.stat()
                    out.append(Dump(k, p, st.st_size, st.st_mtime))
    out.sort(key=lambda x: (x.date, x.mtime), reverse=True)
    return out


def newest(kind: str) -> Path | None:
    """The newest dump of a kind, or None. The one place code that only wants
    "whatever the latest local <kind> is" should ask — never a dated literal
    in config (see the SNAPSHOTS note in core/config.py)."""
    found = discover(kind)
    return found[0].path if found else None


def _fmt_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:,.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024
    return f"{n:,.1f} TB"


def _fmt_when(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


def list_dumps(kind: str | None = None) -> None:
    """The `dumps` command: print every discovered dump, grouped by kind."""
    found = discover(kind)
    if not found:
        dirs = ", ".join(str(d) for d in config.DUMP_DIRS)
        print(f"no dumps found. Searched: {dirs}\n"
              f"(add directories via DCGEO_DUMP_DIRS)")
        return
    print(f"{'kind':<12}{'size':>12}  {'modified':<17} path")
    for d in found:
        print(f"{d.kind:<12}{_fmt_size(d.size):>12}  {_fmt_when(d.mtime):<17} {d.path}")


def pick(kind: str, prompt: str | None = None) -> Path:
    """Choose a dump of the given kind without typing a path.

    Interactive terminal: numbered menu, Enter picks the newest.
    Non-interactive (script, pipe, CI): newest automatically, with a note.
    No dumps at all: exit with a message saying where it looked.
    """
    found = discover(kind)
    if not found:
        dirs = ", ".join(str(d) for d in config.DUMP_DIRS)
        raise SystemExit(
            f"no {kind} dump found. Searched: {dirs}\n"
            f"Pass a path explicitly, or add directories via DCGEO_DUMP_DIRS.")
    if len(found) == 1 or not sys.stdin.isatty():
        choice = found[0]
        print(f"using {kind} dump: {choice.path.name} "
              f"({_fmt_size(choice.size)}, {_fmt_when(choice.mtime)})",
              file=sys.stderr)
        return choice.path

    print(prompt or f"which {kind} dump?", file=sys.stderr)
    for i, d in enumerate(found, 1):
        star = "  (newest)" if i == 1 else ""
        print(f"  [{i}] {d.path.name:<44} {_fmt_size(d.size):>12}  "
              f"{_fmt_when(d.mtime)}{star}", file=sys.stderr)
    while True:
        raw = input(f"pick 1-{len(found)} [1]: ").strip()
        if not raw:
            return found[0].path
        if raw.isdigit() and 1 <= int(raw) <= len(found):
            return found[int(raw) - 1].path
        print("  not a valid choice", file=sys.stderr)
