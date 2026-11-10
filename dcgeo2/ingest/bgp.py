"""BGP: RIS bview snapshot -> prefix/origin table -> prefix_origin.

extract_bview() reads an MRT TABLE_DUMP_V2 file (RFC 6396, ADDPATH per
RFC 8050) and lets the collector's peers vote on each prefix's origin AS
(the last AS of the AS_PATH; a path ending in an AS_SET does not vote).
load_prefix_origins() loads an extracted table into the database;
`agreement` is the winning share of the votes.
"""
from __future__ import annotations

import csv
import gzip
import ipaddress
import json
import struct
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from ..storage.database import memo, prefix_bounds, set_meta
from ..text import log

BATCH = 50000
MRT_TABLE_DUMP_V2 = 13
PEER_INDEX_TABLE = 1
RIB_SUBTYPES = {2: (4, False), 4: (6, False),    # subtype -> (ip version, addpath)
                8: (4, True), 10: (6, True)}

# well-known prefixes and the origin they must have
SANITY_CHECKS = {
    "8.8.8.0/24": 15169,         # Google DNS
    "1.1.1.0/24": 13335,         # Cloudflare DNS
    "9.9.9.0/24": 19281,         # Quad9
    "193.0.14.0/23": 25152,      # K-root (RIPE NCC)
}


def _origin_of_as_path(buf, offset, length):
    """Origin ASN of an AS_PATH, or None if empty or ending in an AS_SET."""
    end = offset + length
    origin = None
    while offset + 2 <= end:
        segment_type = buf[offset]
        count = buf[offset + 1]
        offset += 2
        segment_end = offset + count * 4
        if segment_end > end:
            return None
        if segment_type == 2 and count:          # AS_SEQUENCE
            origin = struct.unpack_from(">I", buf, segment_end - 4)[0]
        else:
            origin = None
        offset = segment_end
    return origin


def _origin_of_entry(buf, offset, length):
    """Origin ASN from the AS_PATH attribute (type 2) of one RIB entry."""
    end = offset + length
    while offset + 3 <= end:
        flags = buf[offset]
        code = buf[offset + 1]
        offset += 2
        if flags & 0x10:                          # extended length
            attr_length = struct.unpack_from(">H", buf, offset)[0]
            offset += 2
        else:
            attr_length = buf[offset]
            offset += 1
        if code == 2:
            return _origin_of_as_path(buf, offset, attr_length)
        offset += attr_length
    return None


def _prefix_text(prefix_bytes, plen, version):
    if version == 4:
        b = (prefix_bytes + b"\x00\x00\x00\x00")[:4]
        return f"{b[0]}.{b[1]}.{b[2]}.{b[3]}/{plen}"
    b = (prefix_bytes + b"\x00" * 16)[:16]
    return f"{ipaddress.IPv6Address(b)}/{plen}"


def _rib_entries(bview: Path, max_votes: int, meta: dict):
    """(version, prefix, votes, entry count) per prefix of the bview."""
    n = 0
    started = time.monotonic()
    with gzip.open(bview, "rb") as fh:
        while True:
            header = fh.read(12)
            if len(header) < 12:
                break
            timestamp, record_type, subtype, length = struct.unpack(">IHHI", header)
            body = fh.read(length)
            n += 1
            if meta["timestamp"] is None:
                meta["timestamp"] = datetime.fromtimestamp(
                    timestamp, timezone.utc).isoformat()
            if record_type != MRT_TABLE_DUMP_V2:
                continue
            if subtype == PEER_INDEX_TABLE:
                # collector id (4), view name length (2), view name, peer count
                view_length = struct.unpack_from(">H", body, 4)[0]
                meta["peers"] = struct.unpack_from(">H", body, 6 + view_length)[0]
                continue
            if subtype not in RIB_SUBTYPES:
                continue
            version, addpath = RIB_SUBTYPES[subtype]
            offset = 4                                 # sequence number
            plen = body[offset]
            offset += 1
            n_bytes = (plen + 7) // 8
            prefix = body[offset:offset + n_bytes]
            offset += n_bytes
            count = struct.unpack_from(">H", body, offset)[0]
            offset += 2
            votes = Counter()
            for _ in range(count):
                # peer index (2) [+ path id (4)] + originated time (4)
                offset += 10 if addpath else 6
                attr_length = struct.unpack_from(">H", body, offset)[0]
                offset += 2
                origin = _origin_of_entry(body, offset, attr_length)
                if origin is not None:
                    votes[origin] += 1
                offset += attr_length
                if max_votes and sum(votes.values()) >= max_votes:
                    break
            if plen == 0:                              # default route
                continue
            yield version, _prefix_text(prefix, plen, version), votes, count
            if n % 200000 == 0:
                log(f"    ...{n:,} MRT records ({time.monotonic() - started:,.0f}s)")
    meta["records"] = n


def extract_bview(bview: Path, out: Path, max_votes: int = 16) -> dict:
    """Write prefix,origin,votes,total,entries as csv.gz plus a .meta.json.
    `max_votes` caps the routes counted per prefix (0 = all; the meta file
    calls it max_entries). meta["sanity_ok"] is False when a well-known
    prefix got the wrong origin."""
    meta = {"dump": bview.name, "records": 0, "peers": None, "timestamp": None}
    started = time.monotonic()
    log(f"    extracting {bview.name} (vote over up to "
        f"{max_votes or 'ALL'} peer routes per prefix) ...")
    counts = {"v4": 0, "v6": 0, "moas": 0, "no_vote": 0}
    seen_sanity = {}
    out.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(out, "wt", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["prefix", "origin", "votes", "total", "entries"])
        for version, prefix, votes, count in _rib_entries(bview, max_votes, meta):
            if not votes:
                counts["no_vote"] += 1
                continue
            (origin, top), total = votes.most_common(1)[0], sum(votes.values())
            counts["v4" if version == 4 else "v6"] += 1
            if len(votes) > 1:
                counts["moas"] += 1
            if prefix in SANITY_CHECKS:
                seen_sanity[prefix] = origin
            writer.writerow([prefix, origin, top, total, count])
    ok = all(seen_sanity.get(p) == want for p, want in SANITY_CHECKS.items())
    meta.update(counts, max_entries=max_votes, sanity_ok=ok,
                seconds=round(time.monotonic() - started))
    out.with_suffix("").with_suffix(".meta.json").write_text(
        json.dumps(meta, indent=2), encoding="utf-8")
    log(f"    {meta['records']:,} MRT records -> {counts['v4']:,} IPv4 + "
        f"{counts['v6']:,} IPv6 prefixes ({counts['moas']:,} MOAS) in "
        f"{meta['seconds']:,}s; peers: {meta['peers']}")
    for prefix, want in SANITY_CHECKS.items():
        got = seen_sanity.get(prefix)
        log(f"    sanity {prefix} -> AS{got} (expected AS{want}) "
            f"{'OK' if got == want else 'MISMATCH'}")
    if not ok:
        log("    sanity MISMATCH — do not trust this table until checked")
    return meta


def _read_table(path: Path):
    """{prefix: (origin, agreement)} from one extracted table."""
    out = {}
    skipped = 0
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            try:
                origin = int(r["origin"])
                agreement = int(r["votes"]) / max(1, int(r["total"]))
            except (ValueError, KeyError):
                skipped += 1
                continue
            out[r["prefix"]] = (origin, agreement)
    return out, skipped


def load_prefix_origins(conn, path: Path) -> dict:
    """Load an extracted table into prefix_origin, replacing its rows."""
    path = Path(path)
    if not path.exists():
        raise SystemExit(f"prefix->origin table not found: {path} "
                         f"(run `python -m dcgeo2 fetch bgp`)")
    origins, skipped = _read_table(path)

    conn.execute("DELETE FROM prefix_origin")
    insert = ("INSERT INTO prefix_origin(start,end,version,prefixlen,origin,"
              "agreement) VALUES (?,?,?,?,?,?)")
    n, bad = 0, 0
    batch = []
    for prefix, (origin, agreement) in origins.items():
        try:
            start, end, version, plen = prefix_bounds(prefix)
        except ValueError:
            bad += 1
            continue
        batch.append((start, end, version, plen, origin, round(agreement, 3)))
        if len(batch) >= BATCH:
            conn.executemany(insert, batch)
            n += len(batch)
            batch = []
    if batch:
        conn.executemany(insert, batch)
        n += len(batch)
    set_meta(conn, "bgp_origins_source", str(path))
    conn.commit()
    memo(conn, "prefix_lengths").clear()
    return {"prefix_origin": n, "skipped": skipped + bad, "collectors": 1}
