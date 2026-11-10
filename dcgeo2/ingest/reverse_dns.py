"""Bulk reverse DNS with zdns, and the per-trace-set resolution cache.

zdns (the zmap project's DNS tool) reads IPs on stdin and writes one JSON
line per answer. It runs in the zdns-bp Docker image (docker/zdns/) unless
ZDNS_CMD names another command (e.g. a native zdns on Linux). Every IP gets
a resolver status, so "no PTR" (NXDOMAIN) and "the resolver failed"
(TIMEOUT, SERVFAIL, ...) stay apart; transient failures are asked again.
If the zdns command cannot be started at all, a gethostbyaddr thread pool
is used instead. If it starts but fails (e.g. Docker is not running), every
IP ends up without a name and the run stops.

Environment:
    ZDNS_CMD          default: docker run --rm -i zdns-bp
    ZDNS_NAMESERVERS  resolvers, comma-separated ("" = iterative resolution)
    ZDNS_THREADS      parallel lookups (2000)
    ZDNS_RETRIES      retries inside zdns (3)
    ZDNS_RETRY_PASSES extra passes over transient failures (1)
"""
from __future__ import annotations

import csv
import ipaddress
import json
import os
import shlex
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from .. import settings
from ..text import log

ZDNS_CMD = os.environ.get("ZDNS_CMD", "docker run --rm -i zdns-bp")
ZDNS_THREADS = int(os.environ.get("ZDNS_THREADS", "2000"))
ZDNS_NAMESERVERS = os.environ.get(
    "ZDNS_NAMESERVERS",
    "1.1.1.1,1.0.0.1,"                    # Cloudflare
    "8.8.8.8,8.8.4.4,"                    # Google
    "9.9.9.9,149.112.112.112,"            # Quad9
    "208.67.222.222,208.67.220.220")      # OpenDNS
ZDNS_RETRIES = int(os.environ.get("ZDNS_RETRIES", "3"))
RETRY_PASSES = int(os.environ.get("ZDNS_RETRY_PASSES", "1"))
FALLBACK_WORKERS = 500

# statuses where asking again can give an answer
TRANSIENT = {"TIMEOUT", "ITERATIVE_TIMEOUT", "SERVFAIL", "ERROR",
             "TEMPORARY", "BLACKLIST", "NO_ANSWER", "TRUNCATED",
             "NETWORK_ERROR"}


def _ptr_name(record) -> str | None:
    # zdns may write "data": null, so every level is guarded with `or`
    answers = (((record.get("results") or {}).get("PTR") or {})
               .get("data") or {}).get("answers") or []
    for answer in answers:
        if answer.get("type") == "PTR" and answer.get("answer"):
            return answer["answer"].rstrip(".")
    return None


def _ptr_status(record) -> str:
    return (((record.get("results") or {}).get("PTR") or {})
            .get("status") or "ERROR").upper()


def _lookup_with_socket(ip: str):
    try:
        return ip, socket.gethostbyaddr(ip)[0], "NOERROR"
    except (socket.herror, socket.gaierror, OSError):
        return ip, None, "ERROR"


def _resolve_with_socket(ips) -> dict:
    with ThreadPoolExecutor(max_workers=FALLBACK_WORKERS) as pool:
        results = pool.map(_lookup_with_socket, ips)
    return {ip: (host, status) for ip, host, status in results}


def _zdns_pass(ips) -> dict | None:
    """One zdns run: ip -> (hostname or None, status); None if zdns cannot
    be started."""
    mode = (["--name-servers", ZDNS_NAMESERVERS] if ZDNS_NAMESERVERS
            else ["--iterative"])
    cmd = shlex.split(ZDNS_CMD) + ["PTR", *mode, "--threads", str(ZDNS_THREADS),
                                   "--retries", str(ZDNS_RETRIES)]
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True,
                                encoding="utf-8")
    except (FileNotFoundError, OSError) as exc:
        log(f"  zdns command unavailable ({ZDNS_CMD!r}: {exc}); "
            f"falling back to gethostbyaddr")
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
    answers: dict = {}
    for line in proc.stdout:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        ip = record.get("name")
        if ip:
            answers[ip] = (_ptr_name(record), _ptr_status(record))
    proc.wait()
    writer.join()
    if proc.returncode != 0 and not answers:
        log(f"  zdns exited with code {proc.returncode} and answered nothing "
            f"({ZDNS_CMD!r}). Is Docker running and the zdns-bp image built "
            f"(docker build -t zdns-bp dcgeo2/docker/zdns/)?")
    return answers


def resolve(ips) -> tuple[dict, dict, dict]:
    """Reverse DNS for many IPs. Returns (ip -> hostname for resolved IPs,
    ip -> status for every IP, counts)."""
    ips = list(ips)
    answers = _zdns_pass(ips)
    if answers is None:
        answers = _resolve_with_socket(ips)
    status = {ip: answers.get(ip, (None, "TIMEOUT"))[1] for ip in ips}
    hosts = {ip: host for ip, (host, _status) in answers.items() if host}

    for n in range(RETRY_PASSES):
        again = sorted(ip for ip in ips
                       if status.get(ip, "TIMEOUT") in TRANSIENT and ip not in hosts)
        if not again:
            break
        log(f"    retry pass {n + 1}: {len(again):,} transient failures")
        retried = _zdns_pass(again)
        if retried is None:
            break
        for ip, (host, new_status) in retried.items():
            # a retry never replaces an answer with a failure
            if host:
                hosts[ip] = host
                status[ip] = new_status
            elif status.get(ip) in TRANSIENT:
                status[ip] = new_status
    counts = {"asked": len(ips), "resolved": len(hosts),
              "resolved_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    for value in sorted(set(status.values())):
        counts[value.lower()] = sum(1 for s in status.values() if s == value)
    log(f"    zdns: {len(hosts):,}/{len(ips):,} PTRs; status: "
        + " ".join(f"{k}={v:,}" for k, v in counts.items()
                   if k not in ("asked", "resolved", "resolved_at")))
    return hosts, status, counts


def resolve_with_cache(conn, ips, label: str, limit: int, fresh: bool):
    """Reverse DNS for a trace set's hop IPs, cached in
    output/cache/resolved_<label>.<limit>.csv, and stored in the database's
    observation table. Returns (host_by_ip, status_by_ip, stats, note).

    In the database an NXDOMAIN answer clears a stored hostname; a
    transient failure keeps it."""
    settings.CACHE.mkdir(parents=True, exist_ok=True)
    cache = settings.CACHE / f"resolved_{label}.{limit}.csv"
    host_by_ip: dict = {}
    status_by_ip: dict = {}
    if not fresh and cache.exists():
        with open(cache, newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                if r.get("hostname"):
                    host_by_ip[r["ip"]] = r["hostname"]
                status_by_ip[r["ip"]] = r.get("status") or ""
        age_hours = (time.time() - cache.stat().st_mtime) / 3600
        note = f"cache {cache.name} ({age_hours:.1f} h old)"
        stats = {"from_cache": True, "cache_age_hours": round(age_hours, 1)}
        log(f"    using cached resolution ({cache.name}); --fresh to redo")
    else:
        host_by_ip, status_by_ip, stats = resolve(ips)
        note = "fresh resolution"
        if host_by_ip:                  # never cache an empty resolution
            with open(cache, "w", newline="", encoding="utf-8") as fh:
                writer = csv.writer(fh)
                writer.writerow(["ip", "hostname", "status"])
                writer.writerows([ip, host_by_ip.get(ip, ""), status_by_ip.get(ip, "")]
                                 for ip in ips)

    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    rows = [(ip, ipaddress.ip_address(ip).version, host_by_ip.get(ip) or None,
             status_by_ip.get(ip, "") or None, now, now, now) for ip in ips]
    conn.executemany(
        "INSERT INTO observation(ip,version,hostname,rcode,resolved_at,"
        "seen_count,sources,first_seen,last_seen) "
        "VALUES (?,?,?,?,?,1,'run',?,?) ON CONFLICT(ip) DO UPDATE SET "
        "hostname=CASE WHEN excluded.hostname IS NOT NULL "
        "  THEN excluded.hostname "
        "  WHEN excluded.rcode='NXDOMAIN' THEN NULL "
        "  ELSE observation.hostname END, "
        "rcode=COALESCE(excluded.rcode, observation.rcode), "
        "resolved_at=COALESCE(excluded.resolved_at, observation.resolved_at), "
        "seen_count=observation.seen_count+1, "
        "last_seen=excluded.last_seen", rows)
    conn.commit()
    return host_by_ip, status_by_ip, stats, note
