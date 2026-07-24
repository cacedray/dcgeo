"""Bulk reverse-DNS: IP list in, {ip: hostname} out.

The heavy lifting is done by zdns (the ZMap project's mass DNS tool), which
resolves tens of thousands of PTR queries per minute. We stream the IPs to
its stdin and read JSON-lines from its stdout — the same CLI contract whether
it runs in the local Docker image (`zdns-bp`, built from ../zdns/Dockerfile)
or natively on a Linux HPC (export ZDNS_CMD="zdns").

Identical resolver settings to the legacy pipeline (../atlas_tokenize.py), so
resolutions from the old and new systems are directly comparable.

Environment knobs:
    ZDNS_CMD          how to start zdns   (default: docker run --rm -i zdns-bp)
    ZDNS_NAMESERVERS  recursive resolvers (default: 8 across four providers —
                      Cloudflare, Google, Quad9, OpenDNS. Public resolvers
                      rate-limit per (source IP, resolver), so spreading the
                      rotation across providers multiplies the aggregate cap;
                      empty string = zdns --iterative, no shared resolver).
                      On an HPC point this at a local resolver (unbound) to
                      keep recall without hammering public resolvers.
    ZDNS_THREADS      parallel lookups    (default 2000; the wall-clock is
                      dominated by dead PTR zones timing out, and threads are
                      what hides that tail. Each thread is one in-flight UDP
                      flow in your router's NAT table — go higher only if the
                      router keeps up)
    ZDNS_RETRIES      per-query retries   (default 3)

If zdns cannot start at all we fall back to Python's gethostbyaddr in a
thread pool — far slower, but a run on a machine without Docker still works.
"""
from __future__ import annotations

import json
import os
import shlex
import socket
import subprocess
import threading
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
_FALLBACK_WORKERS = 500


def _ptr_answer(record) -> str | None:
    """The hostname inside one zdns PTR JSON record, or None."""
    answers = (record.get("results", {}).get("PTR", {})
               .get("data", {}).get("answers", []))
    for ans in answers:
        if ans.get("type") == "PTR" and ans.get("answer"):
            return ans["answer"].rstrip(".")
    return None


def _reverse_dns_one(ip: str) -> str | None:
    try:
        return socket.gethostbyaddr(ip)[0]
    except (socket.herror, socket.gaierror, OSError):
        return None


def _resolve_ptr_socket(ips) -> dict:
    """Fallback: plain gethostbyaddr in a thread pool (slow but dependency-free)."""
    with ThreadPoolExecutor(max_workers=_FALLBACK_WORKERS) as pool:
        pairs = pool.map(lambda ip: (ip, _reverse_dns_one(ip)), ips)
    return {ip: host for ip, host in pairs if host}


def resolve_ptr_zdns(ips) -> dict:
    """Resolve many IPs at once. Returns {ip: hostname} for IPs with a PTR."""
    mode = (["--name-servers", ZDNS_NAMESERVERS] if ZDNS_NAMESERVERS
            else ["--iterative"])
    cmd = (shlex.split(ZDNS_CMD) + ["PTR", *mode,
           "--threads", str(ZDNS_THREADS), "--retries", str(ZDNS_RETRIES)])
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
    except (FileNotFoundError, OSError) as exc:
        print(f"  zdns command unavailable ({ZDNS_CMD!r}: {exc}); "
              f"falling back to gethostbyaddr")
        return _resolve_ptr_socket(ips)

    # feed stdin from a thread so reading stdout can't deadlock on full pipes
    def feed():
        try:
            for ip in ips:
                proc.stdin.write(ip + "\n")
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass

    writer = threading.Thread(target=feed, daemon=True)
    writer.start()

    host_by_ip = {}
    for line in proc.stdout:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        host = _ptr_answer(record)
        if host:
            host_by_ip[record.get("name")] = host
    proc.wait()
    writer.join()
    return host_by_ip
