"""RIS bview (BGP table snapshot) -> prefix -> origin ASN -> DB.

extract_bview() votes each prefix's origin across the collector's peers:
the origin is the LAST ASN of the AS_PATH, a path ending in an AS_SET casts
no vote. build() loads the result into prefix_origin. Contested prefixes
are kept with agreement < 1.0; whether to trust them is the fac_bgp
signal's call. Re-importing replaces all rows.
"""
from __future__ import annotations

import csv
import gzip
import json
import struct
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from ..core import config
from ..store import db as dbm

CHUNK = 50000


def _log(msg):
    print(msg, file=sys.stderr, flush=True)


# ----------------------------------------------------------------------
# MRT parsing (RFC 6396, ADDPATH RFC 8050)
# ----------------------------------------------------------------------
MRT_TD2 = 13                       # TABLE_DUMP_V2
SUB_PEER_INDEX = 1
SUB_RIB = {2: (4, False), 4: (6, False),   # subtype -> (ip version, addpath?)
           8: (4, True), 10: (6, True)}    # RFC 8050 ADDPATH variants

SANITY = {                       # well-known prefixes -> expected origin
    "8.8.8.0/24": 15169,         # Google DNS
    "1.1.1.0/24": 13335,         # Cloudflare DNS
    "9.9.9.0/24": 19281,         # Quad9
    "193.0.14.0/23": 25152,      # K-root (RIPE NCC)
}


def _origin_from_as_path(buf, off, alen):
    """Origin ASN of an AS_PATH, or None if empty or ending in an AS_SET."""
    end = off + alen
    origin = None
    while off + 2 <= end:
        seg_type = buf[off]
        cnt = buf[off + 1]
        off += 2
        seg_end = off + cnt * 4
        if seg_end > end:
            return None                       # malformed — no vote
        if seg_type == 2 and cnt:             # AS_SEQUENCE
            origin = struct.unpack_from(">I", buf, seg_end - 4)[0]
        else:                                 # AS_SET / confed segment last
            origin = None
        off = seg_end
    return origin


def _entry_origin(buf, off, alen):
    """Origin ASN of one RIB entry (its AS_PATH attribute, type 2)."""
    end = off + alen
    while off + 3 <= end:
        flags = buf[off]
        code = buf[off + 1]
        off += 2
        if flags & 0x10:                      # extended length
            ln = struct.unpack_from(">H", buf, off)[0]
            off += 2
        else:
            ln = buf[off]
            off += 1
        if code == 2:
            return _origin_from_as_path(buf, off, ln)
        off += ln
    return None


def _prefix_str(pfx_bytes, plen, version):
    if version == 4:
        b = (pfx_bytes + b"\x00\x00\x00\x00")[:4]
        return f"{b[0]}.{b[1]}.{b[2]}.{b[3]}/{plen}"
    import ipaddress
    b = (pfx_bytes + b"\x00" * 16)[:16]
    return f"{ipaddress.IPv6Address(b)}/{plen}"


def _parse_bview(bview: Path, max_entries: int, meta: dict):
    """Yield (version, prefix, votes Counter, total entry count) per prefix."""
    n = 0
    t0 = time.monotonic()
    with gzip.open(bview, "rb") as fh:
        while True:
            hdr = fh.read(12)
            if len(hdr) < 12:
                break
            ts, typ, sub, ln = struct.unpack(">IHHI", hdr)
            body = fh.read(ln)
            n += 1
            if meta["timestamp"] is None:
                meta["timestamp"] = datetime.fromtimestamp(
                    ts, timezone.utc).isoformat()
            if typ != MRT_TD2:
                continue
            if sub == SUB_PEER_INDEX:
                # collector_id(4) view_len(2) view name, then peer count
                vlen = struct.unpack_from(">H", body, 4)[0]
                meta["peers"] = struct.unpack_from(">H", body, 6 + vlen)[0]
                continue
            if sub not in SUB_RIB:
                continue
            version, addpath = SUB_RIB[sub]
            off = 4                                   # sequence number
            plen = body[off]
            off += 1
            nb = (plen + 7) // 8
            pfx = body[off:off + nb]
            off += nb
            count = struct.unpack_from(">H", body, off)[0]
            off += 2
            votes = Counter()
            for _ in range(count):
                # peer index(2) [+ path id(4)] + originated time(4)
                off += 10 if addpath else 6
                alen = struct.unpack_from(">H", body, off)[0]
                off += 2
                origin = _entry_origin(body, off, alen)
                if origin is not None:
                    votes[origin] += 1
                off += alen
                if max_entries and sum(votes.values()) >= max_entries:
                    break
            if plen == 0:                             # default route
                continue
            yield version, _prefix_str(pfx, plen, version), votes, count
            if n % 200000 == 0:
                _log(f"    ...{n:,} MRT records "
                     f"({time.monotonic() - t0:,.0f}s)")
    meta["records"] = n


def extract_bview(bview: Path, out: Path, max_entries: int = 16) -> dict:
    """Write the prefix,origin table (csv.gz + .meta.json), return the meta.
    meta["sanity_ok"] is False when a well-known prefix got the wrong
    origin."""
    meta = {"dump": bview.name, "records": 0, "peers": None, "timestamp": None}
    t0 = time.monotonic()
    _log(f"    extracting {bview.name} (vote over up to "
         f"{max_entries or 'ALL'} peer routes per prefix) ...")

    n = {"v4": 0, "v6": 0, "moas": 0, "no_vote": 0}
    sanity_seen = {}
    out.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(out, "wt", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["prefix", "origin", "votes", "total", "entries"])
        for version, prefix, votes, count in _parse_bview(
                bview, max_entries, meta):
            if not votes:
                n["no_vote"] += 1
                continue
            (origin, top), total = votes.most_common(1)[0], sum(votes.values())
            n["v4" if version == 4 else "v6"] += 1
            if len(votes) > 1:
                n["moas"] += 1
            if prefix in SANITY:
                sanity_seen[prefix] = origin
            w.writerow([prefix, origin, top, total, count])

    ok = all(sanity_seen.get(p) == want for p, want in SANITY.items())
    meta.update(n, max_entries=max_entries, sanity_ok=ok,
                seconds=round(time.monotonic() - t0))
    out.with_suffix("").with_suffix(".meta.json").write_text(
        json.dumps(meta, indent=2), encoding="utf-8")

    _log(f"    {meta['records']:,} MRT records -> {n['v4']:,} IPv4 + "
         f"{n['v6']:,} IPv6 prefixes ({n['moas']:,} MOAS) in "
         f"{meta['seconds']:,}s; peers: {meta['peers']}")
    for pfx, want in SANITY.items():
        got = sanity_seen.get(pfx)
        _log(f"    sanity {pfx} -> AS{got} (expected AS{want}) "
             f"{'OK' if got == want else 'MISMATCH'}")
    if not ok:
        _log("    sanity MISMATCH — do not trust this table until checked")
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
                agree = int(r["votes"]) / max(1, int(r["total"]))
            except (ValueError, KeyError):
                skipped += 1
                continue
            out[r["prefix"]] = (origin, agree)
    return out, skipped


def build(conn, path=None) -> dict:
    """Load extracted table(s) into prefix_origin. `path`: one file, a
    ';'-joined list or a list. Collectors that disagree on a prefix's
    origin store it at agreement 0.5."""
    if path is None:
        paths = [config.BGP_ORIGINS]
    elif isinstance(path, (list, tuple)):
        paths = [Path(p) for p in path]
    else:
        paths = [Path(p) for p in str(path).split(";") if p]
    for p in paths:
        if not p.exists():
            raise SystemExit(f"prefix->origin table not found: {p} "
                             f"(run `dcgeo fetch bgp` or set "
                             f"DCGEO_BGP_ORIGINS)")

    merged, skipped = _read_table(paths[0])
    for p in paths[1:]:
        other, sk = _read_table(p)
        skipped += sk
        for pfx, (o2, a2) in other.items():
            cur = merged.get(pfx)
            if cur is None:
                merged[pfx] = (o2, a2)
            elif cur[0] == o2:
                merged[pfx] = (o2, min(cur[1], a2))
            else:
                merged[pfx] = (cur[0], 0.5)

    conn.execute("DELETE FROM prefix_origin")
    n, bad = 0, 0
    batch = []
    for pfx, (origin, agree) in merged.items():
        try:
            start, end, version, plen = dbm.net_bounds(pfx)
        except ValueError:
            bad += 1
            continue
        batch.append((start, end, version, plen, origin, round(agree, 3)))
        if len(batch) >= CHUNK:
            conn.executemany(
                "INSERT INTO prefix_origin(start,end,version,prefixlen,"
                "origin,agreement) VALUES (?,?,?,?,?,?)", batch)
            n += len(batch)
            batch = []
    if batch:
        conn.executemany(
            "INSERT INTO prefix_origin(start,end,version,prefixlen,"
            "origin,agreement) VALUES (?,?,?,?,?,?)", batch)
        n += len(batch)
    dbm.set_meta(conn, "bgp_origins_source",
                 ";".join(str(p) for p in paths))
    conn.commit()
    dbm.cache(conn, "plens").clear()  # lpm caches the stored prefix lengths
    return {"prefix_origin": n, "skipped": skipped + bad,
            "collectors": len(paths)}
