"""Bulk reverse-DNS: IP list in, {ip: (hostname, status)} out.

The heavy lifting is done by zdns (the ZMap project's mass DNS tool), which
resolves tens of thousands of PTR queries per minute. We stream the IPs to
its stdin and read JSON-lines from its stdout — the same CLI contract whether
it runs in the local Docker image (`zdns-bp`, built from ../zdns/Dockerfile)
or natively on a Linux HPC (export ZDNS_CMD="zdns").

v1.0 repairs (M6, audit finding 8 — the same dump resolved 124,987 PTRs in
one run and 225,223 an hour later because transient failures were counted
as "no PTR"):

  * the per-record zdns STATUS is read and kept. "" no longer means two
    things: every IP gets an explicit rcode (NOERROR / NXDOMAIN / TIMEOUT /
    SERVFAIL / ...), so real "no PTR exists" is distinguishable from "the
    resolver had a bad second".
  * one RETRY PASS re-asks every transient failure (timeout/servfail/error)
    before results are accepted.
  * output is deterministic: resolve_ptr() returns plain dicts keyed by the
    caller's IPs; cache files are written in sorted-IP order with a status
    column.

Environment knobs:
    ZDNS_CMD          how to start zdns   (default: docker run --rm -i zdns-bp)
    ZDNS_NAMESERVERS  recursive resolvers (default: 8 across four providers —
                      Cloudflare, Google, Quad9, OpenDNS. Public resolvers
                      rate-limit per (source IP, resolver), so spreading the
                      rotation across providers multiplies the aggregate cap;
                      empty string = zdns --iterative, no shared resolver).
    ZDNS_THREADS      parallel lookups    (default 2000)
    ZDNS_RETRIES      per-query retries inside zdns (default 3)
    ZDNS_RETRY_PASSES extra passes over transient failures (default 1)

If zdns cannot start at all we fall back to Python's gethostbyaddr in a
thread pool — far slower, but a run on a machine without Docker still works
(status is then "NOERROR"/"ERROR" only).
"""
from __future__ import annotations

import json
import os
import shlex
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

ZDNS_CMD = os.environ.get("ZDNS_CMD", "docker run --rm -i zdns-bp")
ZDNS_THREADS = int(os.environ.get("ZDNS_THREADS", "2000"))
ZDNS_NAMESERVERS = os.environ.get(
    "ZDNS_NAMESERVERS",
    "1.1.1.1,1.0.0.1,"                    # Cloudflare
    "8.8.8.8,8.8.4.4,"                    # Google (~1500 qps per source IP)
    "9.9.9.9,149.112.112.112,"            # Quad9
    "208.67.222.222,208.67.220.220")      # OpenDNS
ZDNS_RETRIES = int(os.environ.get("ZDNS_RETRIES", "3"))
RETRY_PASSES = int(os.environ.get("ZDNS_RETRY_PASSES", "1"))
_FALLBACK_WORKERS = 500

# zdns statuses that mean "asking again can change the answer"
TRANSIENT = {"TIMEOUT", "ITERATIVE_TIMEOUT", "SERVFAIL", "ERROR",
             "TEMPORARY", "BLACKLIST", "NO_ANSWER", "TRUNCATED",
             "NETWORK_ERROR"}


def _ptr_answer(record) -> str | None:
    """The hostname inside one zdns PTR JSON record, or None."""
    answers = (record.get("results", {}).get("PTR", {})
               .get("data", {}).get("answers", []))
    for ans in answers:
        if ans.get("type") == "PTR" and ans.get("answer"):
            return ans["answer"].rstrip(".")
    return None


def _ptr_status(record) -> str:
    return (record.get("results", {}).get("PTR", {})
            .get("status") or "ERROR").upper()


def _reverse_dns_one(ip: str):
    try:
        return ip, socket.gethostbyaddr(ip)[0], "NOERROR"
    except (socket.herror, socket.gaierror, OSError):
        return ip, None, "ERROR"


def _resolve_socket(ips) -> dict:
    """Fallback: plain gethostbyaddr in a thread pool (slow but
    dependency-free)."""
    with ThreadPoolExecutor(max_workers=_FALLBACK_WORKERS) as pool:
        triples = pool.map(_reverse_dns_one, ips)
    return {ip: (host, status) for ip, host, status in triples}


def _zdns_pass(ips) -> dict | None:
    """One zdns run over `ips`. {ip: (hostname|None, status)} or None when
    zdns cannot start."""
    mode = (["--name-servers", ZDNS_NAMESERVERS] if ZDNS_NAMESERVERS
            else ["--iterative"])
    cmd = (shlex.split(ZDNS_CMD) + ["PTR", *mode,
           "--threads", str(ZDNS_THREADS), "--retries", str(ZDNS_RETRIES)])
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL,
                                text=True, encoding="utf-8")
    except (FileNotFoundError, OSError) as exc:
        print(f"  zdns command unavailable ({ZDNS_CMD!r}: {exc}); "
              f"falling back to gethostbyaddr", file=sys.stderr)
        return None

    def feed():
        try:
            for ip in ips:
                proc.stdin.write(ip + "\n")
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass

    writer = threading.Thread(target=feed, daemon=True)
    writer.start()

    out: dict = {}
    for line in proc.stdout:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        ip = record.get("name")
        if not ip:
            continue
        out[ip] = (_ptr_answer(record), _ptr_status(record))
    proc.wait()
    writer.join()
    return out


def resolve_ptr(ips) -> tuple[dict, dict]:
    """Resolve many IPs at once, with a retry pass over transient failures.

    Returns (host_by_ip, status_by_ip):
        host_by_ip    {ip: hostname}  — only IPs that resolved
        status_by_ip  {ip: status}    — EVERY asked IP has an entry
    """
    ips = list(ips)
    got = _zdns_pass(ips)
    if got is None:
        got = _resolve_socket(ips)
    status = {ip: got.get(ip, (None, "TIMEOUT"))[1] for ip in ips}
    hosts = {ip: h for ip, (h, _) in got.items() if h}

    for n in range(RETRY_PASSES):
        again = sorted(ip for ip in ips
                       if status.get(ip, "TIMEOUT") in TRANSIENT
                       and ip not in hosts)
        if not again:
            break
        print(f"    retry pass {n + 1}: {len(again):,} transient failures",
              file=sys.stderr)
        redo = _zdns_pass(again)
        if redo is None:
            break
        for ip, (h, st) in redo.items():
            # a retry only ever upgrades: never overwrite an answer with a
            # later timeout
            if h:
                hosts[ip] = h
                status[ip] = st
            elif status.get(ip) in TRANSIENT:
                status[ip] = st
    resolved_at = time.strftime("%Y-%m-%dT%H:%M:%S")
    stats = {"asked": len(ips), "resolved": len(hosts),
             "resolved_at": resolved_at}
    for st in sorted(set(status.values())):
        stats[st.lower()] = sum(1 for s in status.values() if s == st)
    print(f"    zdns: {len(hosts):,}/{len(ips):,} PTRs; status: "
          + " ".join(f"{k}={v:,}" for k, v in stats.items()
                     if k not in ("asked", "resolved", "resolved_at")),
          file=sys.stderr)
    return hosts, {"status": status, "stats": stats}


def resolve_ptr_zdns(ips) -> dict:
    """Back-compat shim (pre-v1.0 callers): hostnames only."""
    hosts, _ = resolve_ptr(ips)
    return hosts
