"""locate/ — FROM EVIDENCE TO A VERDICT.

    signals.py   each kind of evidence -> located Candidates
    scoring.py   many Candidates -> one scored verdict (noisy-OR fusion)

`locate()` below is the front door: give it an IP or a hostname, it gathers
candidates from every signal and fuses them. The CLI `find`, the HTTP API and
`explain` all call this one function.
"""
from __future__ import annotations

import ipaddress

from . import scoring, signals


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


def locate(conn, target: str, use=("ixp", "ipinfo", "dns")) -> dict:
    """The scored verdict for an IP or hostname, fusing the selected signals.

    `use` exists so evaluations can hold a signal out — the benchmark passes
    only "dns" and keeps IPinfo as untouched ground truth.
    """
    ip, host = _resolve_target(conn, target)
    cands = []
    if ip and "ixp" in use:
        cands += signals.from_ixp(conn, ip)
    if ip and "ipinfo" in use:
        cands += signals.from_ipinfo(conn, ip)
    if "dns" in use:
        cands += signals.from_dns(conn, host)
    verdict = scoring.fuse(cands)
    verdict.update(query=target, ip=ip, hostname=host)
    return verdict
