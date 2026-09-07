"""Live traceroute plumbing: run the system tracer, parse hops, resolve.

Used by ask/live.py (`traceroute`): `_resolve_target` (IP or domain ->
dst ip), `_run_tracer` (Windows `tracert -d`, else `traceroute -n`),
`_parse_hop` (hop number / responding IP / min RTT), `_reverse_dns`
(corpus first, then live PTR lookups), `_is_public`.
"""
from __future__ import annotations

import ipaddress
import json
import re
import shutil
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from ..core import text as t

_IP_RE = re.compile(
    r"\b(\d{1,3}(?:\.\d{1,3}){3})\b|\[?([0-9a-fA-F:]*:[0-9a-fA-F:]+)\]?")
_MS_RE = re.compile(r"(<?\s*\d+(?:[.,]\d+)?)\s*ms")


def _is_public(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_global
    except ValueError:
        return False


def _resolve_target(target: str):
    """target -> (dst_ip, dst_name). Accepts an IP or a domain."""
    try:
        ipaddress.ip_address(target)
        return target, None
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(target, None)
    except socket.gaierror as exc:
        raise SystemExit(f"cannot resolve {target}: {exc}")
    # prefer IPv4: home routes usually traceroute cleaner over v4
    infos.sort(key=lambda i: i[0] != socket.AF_INET)
    return infos[0][4][0], target


def _run_tracer(dst_ip: str, max_hops: int, timeout_ms: int):
    """Start the system traceroute; yield raw output lines."""
    if shutil.which("tracert"):
        cmd = ["tracert", "-d", "-h", str(max_hops), "-w", str(timeout_ms),
               dst_ip]
    elif shutil.which("traceroute"):
        cmd = ["traceroute", "-n", "-q", "3", "-m", str(max_hops),
               "-w", str(max(1, timeout_ms // 1000)), dst_ip]
    else:
        raise SystemExit("no system traceroute found (tracert/traceroute)")
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace")
    for line in proc.stdout:
        yield line.rstrip("\n")
    proc.wait()


def _parse_hop(line: str):
    """A traceroute output line -> (hop_no, ip|None, min_rtt|None) or None.

    Works for both tracert and traceroute formats: the line starts with the
    hop number, RTTs appear as '12 ms' / '<1 ms' / '11.4 ms', the responding
    IP is the last IP-shaped token ('*' rows give ip None).
    """
    m = re.match(r"\s*(\d+)\s+(.+)", line)
    if not m:
        return None
    hop_no, rest = int(m.group(1)), m.group(2)
    rtts = []
    for raw in _MS_RE.findall(rest):
        raw = raw.replace(",", ".").replace(" ", "")
        rtts.append(0.5 if raw.startswith("<") else float(raw.lstrip("<")))
    ip = None
    for g4, g6 in _IP_RE.findall(rest):
        cand = g4 or g6
        try:
            ipaddress.ip_address(cand)
            ip = cand
        except ValueError:
            continue
    if ip is None and not rtts:
        return hop_no, None, None                 # '* * *' row
    return hop_no, ip, (min(rtts) if rtts else None)


def _reverse_dns(conn, ips: list[str]) -> dict:
    """{ip: hostname} — corpus first, live gethostbyaddr for the rest."""
    out = {}
    todo = []
    for ip in ips:
        row = conn.execute("SELECT hostname FROM observation WHERE ip=?",
                           (ip,)).fetchone()
        if row and row["hostname"]:
            out[ip] = row["hostname"]
        else:
            todo.append(ip)
    if todo:
        def one(ip):
            try:
                return ip, socket.gethostbyaddr(ip)[0]
            except (socket.herror, socket.gaierror, OSError):
                return ip, None
        with ThreadPoolExecutor(max_workers=min(32, len(todo))) as pool:
            for ip, host in pool.map(one, todo):
                if host:
                    out[ip] = host
    return out
