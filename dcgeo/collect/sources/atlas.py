"""RIPE Atlas as a traceroute source: one hourly dump -> its context part.

The dump is the newest hourly file RIPE publishes (fetched when it is not
local yet), the newest local one when offline, or exactly the pinned path.
Atlas probes are located by the RIPE probe archive
(prerun/build_probe_disks.py), so this part brings no vantages of its own.
Atlas is slot 0: its trace_ids stay the dump's line numbers, and an
Atlas-only trace set is labeled like the old single dump — same context,
graph and rDNS cache files as before sources existed.
"""
from __future__ import annotations

import re
from pathlib import Path

from .. import atlas, dumps, fetch
from . import Part


def prepare(limit: int = 0, offline: bool = False, pin=None,
            fresh: bool = False) -> Part:
    if pin:
        path, obtained = Path(pin), "pinned"
    elif offline:
        path, obtained = dumps.newest("traceroute"), "local"
        if path is None:
            raise SystemExit("[atlas] offline, and no local traceroute dump")
    else:
        had = {d.path.name for d in dumps.discover("traceroute")}
        path = fetch.fetch_traceroute()
        obtained = "local" if path.name in had else "fetched"
    ctx, meta = atlas.ensure_context(path, limit, fresh=fresh)
    tag = dumps.name_date(path)
    hh = re.search(r"T(\d{2})(\d{2})", path.name)
    window = f"{tag} {hh.group(1)}:{hh.group(2)} UTC +1 h" if hh else tag
    return Part("atlas", path.stem.replace(".bz2", ""), tag, window,
                obtained, 1, ctx, meta)
