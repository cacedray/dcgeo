"""Find dated dump files on disk.

The folders in settings.DUMP_DIRS (default: ~/Downloads and dcgeo2/input/
dumps) and their direct subfolders are searched. The file name decides the
kind and the date; "newest" means the newest date in the name, with the
modification time only breaking ties.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path

from .. import settings

KINDS = {
    "traceroute": ("traceroute*.bz2",),                     # RIPE Atlas
    "peeringdb": ("peeringdb*.json.bz2", "peeringdb*.json"),
    "ipinfo": ("ipinfo*.json.gz", "ipinfo*.mmdb"),
    "bgp": ("bgp_prefix_origin*.csv.gz",),                  # extracted from RIS
    "probes": ("probes*.json.bz2", "probes*.json"),         # Atlas probe archive
}

DATE_IN_NAME = re.compile(r"(\d{4})[-_]?(\d{2})[-_]?(\d{2})")


def name_date(path: Path) -> str:
    """"2026-07-23" from a name containing 2026-07-23, 2026_07_23 or 20260723."""
    m = DATE_IN_NAME.search(path.name)
    return "-".join(m.groups()) if m else ""


@dataclass
class DumpFile:
    kind: str
    path: Path
    size: int
    mtime: float

    @property
    def date(self) -> str:
        return name_date(self.path)


def discover(kind: str | None = None) -> list[DumpFile]:
    """Every dump file of a kind (or of all kinds), newest first."""
    kinds = {kind: KINDS[kind]} if kind else KINDS
    seen: set[Path] = set()
    found: list[DumpFile] = []
    for folder in settings.DUMP_DIRS:
        if not folder.is_dir():
            continue
        for name, patterns in kinds.items():
            for pattern in patterns:
                for p in (*folder.glob(pattern), *folder.glob(f"*/{pattern}")):
                    if p in seen or not p.is_file():
                        continue
                    seen.add(p)
                    stat = p.stat()
                    found.append(DumpFile(name, p, stat.st_size, stat.st_mtime))
    found.sort(key=lambda d: (d.date, d.mtime), reverse=True)
    return found


def newest(kind: str) -> Path | None:
    found = discover(kind)
    return found[0].path if found else None


def choose_input(kind: str, explicit=None, pinned=None) -> Path | None:
    """The input file to use: an explicit path, else the environment pin,
    else the newest local dump of the kind."""
    for candidate in (explicit, pinned):
        if candidate:
            path = Path(candidate)
            if not path.exists():
                raise SystemExit(f"{kind} input not found: {path}")
            return path
    return newest(kind)


def _size_text(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:,.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024
    return f"{n:,.1f} TB"


def print_dumps(kind: str | None = None) -> None:
    """The `dumps` command."""
    found = discover(kind)
    if not found:
        folders = ", ".join(str(d) for d in settings.DUMP_DIRS)
        print(f"no dumps found. Searched: {folders}\n"
              f"(add folders via DCGEO_DUMP_DIRS)")
        return
    print(f"{'kind':<12}{'size':>12}  {'modified':<17} path")
    for d in found:
        modified = time.strftime("%Y-%m-%d %H:%M", time.localtime(d.mtime))
        print(f"{d.kind:<12}{_size_text(d.size):>12}  {modified:<17} {d.path}")
