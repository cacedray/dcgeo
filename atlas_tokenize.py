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

IN = Path(r"C:\data\traceroute-2026-06-07T2300.bz2")
LIMIT = 2000
OUT = Path("out")
WORKERS = 500 # for parallel since 1by1 took to long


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


def process(ip):
    host = reverse_dns(ip)
    if not host:
        return None
    return [ip, host, " ".join(tokenize(host))]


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


    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        rows = [row for row in pool.map(process, sorted(ips)) if row]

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
