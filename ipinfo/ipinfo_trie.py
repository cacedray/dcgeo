"""Load the IPinfo location dump into a longest-prefix-match (LPM) trie.

Reads ipinfo_location.<date>.json.gz -- one JSON object per line, each keyed by
a CIDR `network` with city/country/lat-lon fields -- and builds a structure that
maps any IP to its location record via longest-prefix match (the same lookup a
router does).

Backend: uses pytricia (fast C trie, as on the HPC) when it is importable, and
otherwise falls back to a pure-Python interval lookup so the script still runs
without a C compiler. Import build_trie() from other scripts to geolocate IPs.
"""

import argparse
import gzip
import ipaddress
import json
import time
from bisect import bisect_right
from pathlib import Path

IN = Path(r"C:\data\ipinfo_location.2026-05-20.json.gz")
LIMIT = 0  # 0 = whole file; set small for a quick test

# Location fields kept from each record (drops region_code/continent* noise).
FIELDS = ("city", "region", "country", "country_code",
          "latitude", "longitude", "timezone", "postal_code")

try:
    import pytricia
    HAVE_PYTRICIA = True
except ImportError:
    HAVE_PYTRICIA = False


class IPLocationTrie:
    """Maps a CIDR network -> location record; query by IP via longest match.

    With pytricia this is a real radix trie (handles overlapping/nested
    prefixes). The pure-Python fallback uses sorted intervals + bisect, which
    is correct for a non-overlapping prefix set like the IPinfo dump.
    """

    def __init__(self):
        if HAVE_PYTRICIA:
            self._v4 = pytricia.PyTricia(32)
            self._v6 = pytricia.PyTricia(128)
        else:
            # per family: parallel lists of start ints, end ints, records
            self._fb = {4: ([], [], []), 6: ([], [], [])}
        self.count = 0

    def insert(self, network, record):
        ver = 6 if ":" in network else 4
        if HAVE_PYTRICIA:
            (self._v6 if ver == 6 else self._v4)[network] = record
        else:
            net = ipaddress.ip_network(network)
            starts, ends, recs = self._fb[ver]
            starts.append(int(net.network_address))
            ends.append(int(net.broadcast_address))
            recs.append(record)
        self.count += 1

    def finalize(self):
        """Fallback only: sort intervals by start so lookup can bisect."""
        if HAVE_PYTRICIA:
            return
        for ver in (4, 6):
            starts, ends, recs = self._fb[ver]
            order = sorted(range(len(starts)), key=starts.__getitem__)
            self._fb[ver] = ([starts[i] for i in order],
                             [ends[i] for i in order],
                             [recs[i] for i in order])

    def lookup(self, ip):
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return None
        if HAVE_PYTRICIA:
            trie = self._v6 if addr.version == 6 else self._v4
            return trie.get(ip)
        starts, ends, recs = self._fb[addr.version]
        i = bisect_right(starts, int(addr)) - 1
        if i >= 0 and int(addr) <= ends[i]:
            return recs[i]
        return None


def iter_records(path, limit=0):
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for n, line in enumerate(fh):
            if limit and n >= limit:
                return
            line = line.strip()
            if line:
                yield json.loads(line)


def build_trie(path=IN, limit=LIMIT):
    """Build and return an IPLocationTrie from the IPinfo dump."""
    trie = IPLocationTrie()
    cache = {}  # dedup identical locations (many prefixes share one city)
    for rec in iter_records(path, limit):
        network = rec.get("network")
        if not network:
            continue
        key = tuple(rec.get(f) for f in FIELDS)
        loc = cache.get(key)
        if loc is None:
            loc = {f: rec.get(f) for f in FIELDS}
            cache[key] = loc
        trie.insert(network, loc)
    trie.finalize()
    return trie


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("file", type=Path, nargs="?", default=IN)
    ap.add_argument("-n", "--limit", type=int, default=LIMIT,
                    help="only read the first N records (0 = all)")
    ap.add_argument("-l", "--lookup", action="append", default=[],
                    help="IP to geolocate after loading (repeatable)")
    args = ap.parse_args()

    print(f"backend: {'pytricia' if HAVE_PYTRICIA else 'pure-Python fallback'}")
    t0 = time.time()
    trie = build_trie(args.file, args.limit)
    print(f"loaded {trie.count} prefixes in {time.time() - t0:.1f}s")

    for ip in args.lookup or ["8.8.8.8", "1.1.1.1"]:
        rec = trie.lookup(ip)
        if rec:
            print(f"  {ip:>15} -> {rec['city']}, {rec['country_code']} "
                  f"({rec['latitude']}, {rec['longitude']})")
        else:
            print(f"  {ip:>15} -> (no match)")


if __name__ == "__main__":
    main()
