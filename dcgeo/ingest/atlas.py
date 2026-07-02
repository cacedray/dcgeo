"""Reading RIPE Atlas traceroute dumps.

A dump is a .bz2 file with one JSON object per line — one traceroute
measurement each, with its hops nested inside. We only ever extract the hop
IPs (the routers the packets passed), filtered to public addresses.

This logic is intentionally identical to the legacy pipeline's
(../atlas_tokenize.py) so results from the two systems stay comparable — it
lives here as well so the dcgeo package (and its Docker image) is complete on
its own.
"""
from __future__ import annotations

import bz2
import ipaddress
import json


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


def is_public(ip: str) -> bool:
    """Only globally-routable addresses matter; RFC1918 hops say nothing."""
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
