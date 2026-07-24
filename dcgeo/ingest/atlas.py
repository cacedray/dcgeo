"""Reading RIPE Atlas traceroute dumps.

A dump is a .bz2 file with one JSON object per line — one traceroute
measurement each, with its hops nested inside. We only ever extract the hop
IPs (the routers the packets passed), filtered to public addresses.

This logic is intentionally identical to the legacy pipeline's
(../atlas_tokenize.py) so results from the two systems stay comparable — it
lives here as well so the dcgeo package (and its Docker image) is complete on
its own.

`unique_hop_ips()` is the fast path for "just give me every hop IP of a
dump": it shells out to the compiled helper (../dcgeo-parse, ~10-20x
faster) when available and falls back to the pure-Python loop. The helper
emits RAW `from` values; the public filter always runs HERE, so filtering
semantics cannot drift.
"""
from __future__ import annotations

import bz2
import functools
import ipaddress
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path


def iter_traceroutes(path, limit: int = 0):
    """Yield each traceroute record; stop after `limit` (0 = whole dump)."""
    with bz2.open(path, "rt", encoding="utf-8") as fh:
        for count, line in enumerate(fh):
            if limit and count >= limit:
                return
            line = line.strip()
            if line:
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue


@functools.lru_cache(maxsize=1 << 20)
def is_public(ip: str) -> bool:
    """Only globally-routable addresses matter; RFC1918 hops say nothing.
    Memoized: dumps repeat the same routers hundreds of times, so this used
    to burn minutes constructing identical ipaddress objects."""
    try:
        return ipaddress.ip_address(ip).is_global
    except ValueError:
        return False


def hop_ips(record) -> set[str]:
    """All unique public hop IPs of one traceroute record."""
    ips = set()
    for hop in record.get("result", []):
        for probe in hop.get("result", []):
            ip = probe.get("from")
            if ip and is_public(ip):
                ips.add(ip)
    return ips


# ----------------------------------------------------------------------
# whole-dump fast path (compiled helper with pure-Python fallback)
# ----------------------------------------------------------------------
def _helper_ips(path: Path, limit: int):
    """Run ../dcgeo-parse; (public_ips, n_traceroutes) or None if unusable.
    DCGEO_PARSE_CMD overrides the command (placeholders {dir} {name} {path}
    {limit}); default is the Docker image built from dcgeo-parse/."""
    tmpl = os.environ.get("DCGEO_PARSE_CMD")
    if tmpl:
        cmd = shlex.split(
            tmpl.format(dir=path.parent, name=path.name, path=path,
                        limit=limit),
            posix=(os.name != "nt"))
    else:
        cmd = ["docker", "run", "--rm", "-v", f"{path.parent}:/data:ro",
               "dcgeo-parse", f"/data/{path.name}", "--limit", str(limit)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
    except OSError:
        return None
    if r.returncode != 0 or not r.stdout:
        return None
    n = 0
    ips = set()
    for line in r.stdout.splitlines():
        if line.startswith("#"):
            parts = line.split()
            if "traceroutes" in parts:
                n = int(parts[parts.index("traceroutes") + 1])
            continue
        if line and is_public(line):
            ips.add(line)
    return ips, n


def unique_hop_ips(path, limit: int = 0) -> tuple[set[str], int]:
    """(all unique public hop IPs, traceroutes parsed) for a whole dump.
    Tries the compiled helper first; the Python loop is the fallback and
    the semantic reference (verified identical — dcgeo-parse/README.md)."""
    path = Path(path)
    got = _helper_ips(path, limit)
    if got is not None:
        print(f"    parse: dcgeo-parse helper ({len(got[0]):,} public IPs)",
              file=sys.stderr)
        return got
    print("    parse: pure Python (helper unavailable — build it with: "
          "docker build -t dcgeo-parse dcgeo-parse/)", file=sys.stderr)
    ips: set[str] = set()
    n = 0
    for rec in iter_traceroutes(path, limit):
        ips |= hop_ips(rec)
        n += 1
    return ips, n
