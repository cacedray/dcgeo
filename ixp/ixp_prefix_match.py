"""ixp_prefix_match.py -- metro-level IP anchoring via PeeringDB IXP peering LANs.

This is a *high-precision, partial-coverage* geolocation step. It matches an IP
address against the peering-LAN prefixes that Internet Exchange Points (IXPs)
publish in PeeringDB. When a hop's address falls inside an IXP peering LAN we
know, with high confidence, that the hop sits on that exchange's switching
fabric -- and therefore in that exchange's *metro area*.

Coverage is deliberately partial: only addresses that happen to live in a
published peering LAN match (a few thousand prefixes worldwide), so most IPs
return no match. That is fine -- this runs as a cheap, reliable preprocessing
step *before* the fuzzier reverse-DNS hostname tokenization. A hit here is a
trustworthy metro anchor the later tokenizer does not need to second-guess.

Metro-level, not building-level
-------------------------------
An IXP commonly spans several colocation facilities in one metro. PeeringDB ties
a prefix to an *exchange*, not to a single building. So a match resolves to:

    matched prefix -> IX (id, name) -> metro (city, country)
                                    -> a *candidate set* of facilities (id, name)

The facility list is the set of buildings the exchange is present in -- a
shortlist of where the hop *might* physically be, NOT a single resolved
location. Treat ``MatchResult.facilities`` as candidates, never as ground truth.

Joins (all via the local PeeringDB JSON dump, never the API):
    ixpfx.ixlan_id -> ixlan.ix_id -> ix     (prefix to exchange + metro)
    ix.id          -> ixfac.fac_id -> fac   (exchange to candidate facilities)

``match_ip(ip)`` builds the lookup once and caches it, so other modules can just
``from ixp_prefix_match import match_ip`` and call it per IP.
"""

from __future__ import annotations

import argparse
import bz2
import dataclasses
import ipaddress
import json
import logging
import sys
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("ixp_prefix_match")

# Canonical local PeeringDB dump (single JSON file; .bz2 is read transparently).
DEFAULT_DUMP = Path(r"C:\data\peeringdb_2_dump_2026_06_08.json.bz2")

try:
    import pytricia
    HAVE_PYTRICIA = True
except ImportError:
    HAVE_PYTRICIA = False


@dataclass(frozen=True)
class Facility:
    """One PeeringDB facility (colocation building) an IX is present in."""

    id: int
    name: str


@dataclass(frozen=True)
class MatchResult:
    """Result of anchoring one IP to an IXP peering LAN.

    ``facilities`` is a *candidate set* -- the buildings the matched exchange
    spans in this metro -- not a single resolved location. See the module
    docstring; this result is a metro anchor, not a building-level fix.
    """

    ip: str
    prefix: str
    ix_id: int
    ix_name: str
    city: str
    country: str
    facilities: list[Facility]

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


class IXPrefixIndex:
    """Longest-prefix-match index over all IXP peering-LAN prefixes.

    IPv4 and IPv6 live in separate tables. Backed by pytricia (a real radix
    trie) when it is importable, otherwise a pure-Python length-indexed lookup
    that is also a correct longest-prefix match: it probes prefix lengths from
    most to least specific, so overlapping/nested prefixes resolve to the most
    specific one either way.
    """

    def __init__(self) -> None:
        if HAVE_PYTRICIA:
            self._v4 = pytricia.PyTricia(32)
            self._v6 = pytricia.PyTricia(128)
        else:
            # family -> {prefix_length -> {network_int -> MatchResult template}}
            self._tables: dict[int, dict[int, dict[int, MatchResult]]] = {
                4: defaultdict(dict),
                6: defaultdict(dict),
            }
        self.count = 0

    def insert(self, prefix: str, entry: MatchResult) -> None:
        net = ipaddress.ip_network(prefix, strict=False)
        if HAVE_PYTRICIA:
            (self._v6 if net.version == 6 else self._v4)[prefix] = entry
        else:
            self._tables[net.version][net.prefixlen][int(net.network_address)] = entry
        self.count += 1

    def _lookup(self, addr: ipaddress._BaseAddress) -> MatchResult | None:
        if HAVE_PYTRICIA:
            trie = self._v6 if addr.version == 6 else self._v4
            return trie.get(str(addr))
        tables = self._tables[addr.version]
        ip_int = int(addr)
        bits = addr.max_prefixlen
        for plen in sorted(tables, reverse=True):  # most specific prefix first
            mask = ((1 << bits) - 1) ^ ((1 << (bits - plen)) - 1)
            entry = tables[plen].get(ip_int & mask)
            if entry is not None:
                return entry
        return None

    def match(self, ip: str) -> MatchResult | None:
        """Return the longest-prefix MatchResult for ``ip``, or None.

        Malformed addresses are logged and skipped (returns None) rather than
        raising, so a bad line in a batch never aborts the run.
        """
        try:
            addr = ipaddress.ip_address(ip.strip())
        except (ValueError, AttributeError):
            logger.warning("skipping malformed IP: %r", ip)
            return None
        entry = self._lookup(addr)
        if entry is None:
            return None
        # Stamp the queried address onto the cached per-prefix template.
        return dataclasses.replace(entry, ip=str(addr))


def load_dump(path: Path) -> dict[str, list]:
    """Load a PeeringDB JSON dump into {table_name: [objects]}.

    Mirrors the loader the existing tokenizers use; reads .bz2 transparently.
    """
    open_fn = bz2.open if path.suffix == ".bz2" else open
    with open_fn(path, "rt", encoding="utf-8") as fh:
        dump = json.load(fh)
    return {table: block["data"] for table, block in dump.items()}


def _is_ok(obj: dict) -> bool:
    """PeeringDB rows carry a status; only 'ok' rows should anchor anything."""
    return obj.get("status", "ok") == "ok"


def build_index(dump_path: Path | str = DEFAULT_DUMP) -> IXPrefixIndex:
    """Build the longest-prefix-match index from a local PeeringDB dump.

    Joins ixpfx -> ixlan -> ix for the metro, and ix -> ixfac -> fac for the
    candidate facility set. Build this once and reuse it across queries.
    """
    db = load_dump(Path(dump_path))

    ixlan_to_ix = {lan["id"]: lan["ix_id"] for lan in db["ixlan"]}
    ix_by_id = {x["id"]: x for x in db["ix"]}
    fac_by_id = {f["id"]: f for f in db["fac"]}

    # ix_id -> de-duplicated, id-sorted candidate facilities.
    facs_by_ix: dict[int, list[Facility]] = defaultdict(list)
    seen: dict[int, set] = defaultdict(set)
    for xf in db["ixfac"]:
        if not _is_ok(xf):
            continue
        ix_id, fac_id = xf["ix_id"], xf["fac_id"]
        if fac_id in seen[ix_id]:
            continue
        seen[ix_id].add(fac_id)
        fac = fac_by_id.get(fac_id)
        name = (fac["name"] if fac else xf.get("name")) or ""
        facs_by_ix[ix_id].append(Facility(id=fac_id, name=name))
    for facs in facs_by_ix.values():
        facs.sort(key=lambda f: f.id)

    index = IXPrefixIndex()
    skipped = 0
    for pfx in db["ixpfx"]:
        if not _is_ok(pfx):
            continue
        ix_id = ixlan_to_ix.get(pfx["ixlan_id"])
        ix = ix_by_id.get(ix_id)
        if ix is None:
            skipped += 1  # prefix with no resolvable exchange -> no metro anchor
            continue
        entry = MatchResult(
            ip="",  # filled in per query by IXPrefixIndex.match
            prefix=pfx["prefix"],
            ix_id=ix["id"],
            ix_name=ix.get("name") or "",
            city=ix.get("city") or "",
            country=ix.get("country") or "",
            facilities=facs_by_ix.get(ix["id"], []),
        )
        try:
            index.insert(entry.prefix, entry)
        except ValueError:
            logger.warning("skipping malformed prefix: %r", entry.prefix)
            skipped += 1

    logger.info("built IX prefix index: %d prefixes (%d skipped), backend=%s",
                index.count, skipped,
                "pytricia" if HAVE_PYTRICIA else "pure-Python")
    return index


_INDEX: IXPrefixIndex | None = None


def get_index(dump_path: Path | str = DEFAULT_DUMP) -> IXPrefixIndex:
    """Return a process-wide IXPrefixIndex, building it once on first use."""
    global _INDEX
    if _INDEX is None:
        _INDEX = build_index(dump_path)
    return _INDEX


def match_ip(ip: str) -> MatchResult | None:
    """Longest-prefix-match a single IP against IXP peering LANs.

    Returns a metro-level MatchResult on a hit (the facility list is a candidate
    set, not one building -- see the module docstring) or None on no match or a
    malformed address. The underlying index is built once and reused.
    """
    return get_index().match(ip)


def _iter_targets(target: str | None) -> Iterator[str]:
    """Yield IP strings from a single literal IP, a file of IPs, or stdin."""
    if target is not None and not Path(target).is_file():
        yield target  # a single literal IP on the command line
        return
    fh = open(target, "r", encoding="utf-8") if target else sys.stdin
    try:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#"):
                yield line
    finally:
        if fh is not sys.stdin:
            fh.close()


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("target", nargs="?",
                    help="an IP address, or a path to a file of IPs (one per "
                         "line, '#' comments allowed). Reads stdin if omitted.")
    ap.add_argument("--dump", type=Path, default=DEFAULT_DUMP,
                    help="PeeringDB JSON dump (.json or .json.bz2)")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="log index build and skipped-IP details to stderr")
    args = ap.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(message)s",
    )

    index = get_index(args.dump)

    total = hits = 0
    for ip in _iter_targets(args.target):
        total += 1
        result = index.match(ip)
        if result is not None:
            hits += 1
            record = {"matched": True, **result.to_dict()}
        else:
            record = {"matched": False, "ip": ip.strip()}
        print(json.dumps(record, ensure_ascii=False))

    logger.info("matched %d/%d input IPs", hits, total)


if __name__ == "__main__":
    main()
