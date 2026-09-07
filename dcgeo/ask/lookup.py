"""Single-target lookup: what do we know about ONE IP or hostname?

`locate()` gathers Candidates from the raw signals (ixp / dns / disk) and
fuses them into one scored verdict. This is the question a person asks --
`find`, `explain` and the HTTP API all come through here.

It is NOT the engine's own path: a run goes through run/lock.py (gather +
lock_decide), which adds the dialects and the lock gates on top of the same
signals. Keep the two apart -- this one answers, that one decides.

IPinfo is not among the signals. It is the comparator, opened after
prediction (run/stages.py, compare stage), never fused.
"""
from __future__ import annotations

import ipaddress

from ..run import scoring, signals
from ..run.geometry import node_disk


def _resolve_target(conn, target: str):
    """Accept an IP or a hostname; fill in the other half from the corpus if
    we have seen it before. Returns (ip, hostname) — either may be None."""
    try:
        ipaddress.ip_address(target)
    except ValueError:                       # not an IP -> treat as hostname
        row = conn.execute("SELECT ip FROM observation WHERE hostname=? LIMIT 1",
                           (target,)).fetchone()
        return (row["ip"] if row else None), target
    row = conn.execute("SELECT hostname FROM observation WHERE ip=?",
                       (target,)).fetchone()
    return target, (row["hostname"] if row else None)


def _candidates(conn, ip, host, use):
    cands = []
    if ip and "ixp" in use:
        cands += signals.from_ixp(conn, ip)
    if "dns" in use:
        cands += signals.from_dns(conn, host)
    if ip and "disk" in use:
        cands += signals.from_disk(conn, ip)
    return cands


def locate(conn, target: str, use=("ixp", "dns", "disk")) -> dict:
    """The scored verdict for an IP or hostname, fusing the selected signals.

    `use` exists so evaluations can hold a signal out. IPinfo is not a
    valid entry — it cannot score (see module docstring)."""
    ip, host = _resolve_target(conn, target)
    verdict = scoring.fuse(_candidates(conn, ip, host, use),
                           disk=node_disk(conn, ip))
    verdict.update(query=target, ip=ip, hostname=host)
    return verdict
