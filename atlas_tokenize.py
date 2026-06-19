import argparse
import bz2
import csv
import ipaddress
import json
import re
import socket
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# === BP scaling change (bulk reverse DNS via zdns): extra stdlib imports used
# only by the zdns resolve step below ===
import os
import shlex
import subprocess
import threading

IN = Path(r"C:\data\traceroute-2026-06-07T2300.bz2")
LIMIT = 2000
OUT = Path("out")
WORKERS = 500 # for parallel since 1by1 took to long

# === BP scaling change: zdns (zmap) does the bulk reverse-DNS resolution. Only
# the resolve step in main() changed; parsing/tokenizing/CSV output are the same.
# ZDNS_CMD is configurable so the identical pipeline runs on the Linux HPC by
# exporting ZDNS_CMD="zdns" (or an Apptainer/Singularity wrapper). Locally it
# shells out to the zdns-bp Docker image built from ./zdns/Dockerfile. ===
ZDNS_CMD = os.environ.get("ZDNS_CMD", "docker run --rm -i zdns-bp")
ZDNS_THREADS = int(os.environ.get("ZDNS_THREADS", "1000"))
# Recursive resolution (caching resolver) gives far better PTR recall and speed
# than zdns --iterative. Locally we use public resolvers; on the HPC point this
# at a local recursive resolver, e.g. ZDNS_NAMESERVERS="127.0.0.1" (unbound), to
# keep the recall without hammering public resolvers at scale. Set it empty to
# fall back to zdns --iterative.
ZDNS_NAMESERVERS = os.environ.get("ZDNS_NAMESERVERS", "1.1.1.1,8.8.8.8,9.9.9.9")
ZDNS_RETRIES = int(os.environ.get("ZDNS_RETRIES", "3"))


# FILTER OUT
INTERFACE_PREFIXES = {
    "ae", "xe", "et", "ge", "te", "gi", "fa", "be", "po", "lag", "bundle",
    "vlan", "hu", "so", "pos", "irb", "lo", "tun", "eth", "gig",
}
NOISE = {"net", "com", "org", "io", "co", "ip", "ip4", "ip6", "as", "www"}


def iter_traceroutes(path, limit):
    with bz2.open(path, "rt", encoding="utf-8") as fh:
        for count, line in enumerate(fh):
            if limit and count >= limit:
                return
            line = line.strip()
            if line:
                yield json.loads(line)


def is_public(ip):
    try:
        # no private hops
        return ipaddress.ip_address(ip).is_global
    except ValueError:
        return False


def hop_ips(record):
    ips = set()
    for hop in record.get("result", []):
        for probe in hop.get("result", []):
            ip = probe.get("from")
            if ip and is_public(ip):
                ips.add(ip)
    return ips


def collect_unique_ips(path):
    seen = set()
    traceroutes = 0
    for record in iter_traceroutes(path, LIMIT):
        seen |= hop_ips(record)
        traceroutes += 1
    return seen, traceroutes


def reverse_dns(ip):
    try:
        return socket.gethostbyaddr(ip)[0]
    except (socket.herror, socket.gaierror, OSError):
        return None


# === BP scaling change: bulk reverse DNS via zdns (replaces per-IP
# socket.gethostbyaddr). reverse_dns() above is kept as an automatic fallback. ===
def _ptr_answer(record):
    """Pull the hostname out of one zdns PTR JSON record (or None)."""
    answers = (record.get("results", {}).get("PTR", {})
               .get("data", {}).get("answers", []))
    for ans in answers:
        if ans.get("type") == "PTR" and ans.get("answer"):
            return ans["answer"].rstrip(".")
    return None


def _resolve_ptr_socket(ips):
    """Fallback: original gethostbyaddr thread pool, used if zdns can't run."""
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        pairs = pool.map(lambda ip: (ip, reverse_dns(ip)), ips)
    return {ip: host for ip, host in pairs if host}


def resolve_ptr_zdns(ips):
    """Bulk reverse-DNS via zdns; returns {ip: hostname} for IPs that have a PTR.

    Streams IPs to zdns over stdin and reads its JSONL from stdout (the same CLI
    contract zdns uses on the HPC). Falls back to gethostbyaddr if zdns can't run.
    """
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
# === end zdns resolve step ===


def tokenize(hostname):
    tokens = []
    for label in hostname.lower().split("."):
        for part in label.split("-"):
            for piece in re.findall(r"[a-z]+|[0-9]+", part):
                if (piece.isalpha() and len(piece) > 1
                        and piece not in INTERFACE_PREFIXES
                        and piece not in NOISE):
                    tokens.append(piece)
    return tokens


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, nargs="?", default=IN)
    file = parser.parse_args().file
    OUT.mkdir(exist_ok=True)

    ips, traceroutes = collect_unique_ips(file)
    print(f"  {traceroutes} traceroutes, {len(ips)} unique hop IPs")


    # === BP scaling change: resolve via zdns instead of the gethostbyaddr pool ===
    host_by_ip = resolve_ptr_zdns(sorted(ips))
    rows = [[ip, host, " ".join(tokenize(host))]
            for ip, host in host_by_ip.items()]
    # === end resolve change ===

    token_counts = Counter()
    for _, _, toks in rows:
        token_counts.update(toks.split())

    with open(OUT / "hop_tokens.csv", "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["ip", "hostname", "tokens"])
        writer.writerows(rows)

    print(f"  {len(rows)}/{len(ips)} have a hostname")
    print(f"  {len(token_counts)} distinct tokens")
    print("  most common:", ", ".join(t for t, _ in token_counts.most_common(15)))
    print(f"\nwrote {OUT / 'hop_tokens.csv'}")


if __name__ == "__main__":
    main()
