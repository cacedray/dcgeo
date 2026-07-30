"""fetch.py — THE ONE FILE THAT TALKS TO THE OUTSIDE WORLD FOR DATA.

Every dump dcgeo eats has its fetch_* function here; nothing else in the
package makes outgoing data-collection calls. The source URLs live in this
file on purpose — this IS the outgoing surface.

    fetch_traceroute()  RIPE Atlas daily dumps -> newest traceroute-*.bz2
    fetch_peeringdb()   CAIDA's daily PeeringDB mirror
    fetch_bgp()         RIS latest-bview.gz, then extract the
                        prefix->origin table (ingest/bgp.extract_bview)
    fetch_ipinfo()      only when IPINFO_TOKEN or DCGEO_IPINFO_URL is set;
                        until then it's a manual download into Downloads
    fetch(kind, dry)    dispatcher — "all" runs the lot, one failure does
                        not stop the others

Downloads land in dcgeo/data/dumps (already in the dump picker's search
path, gitignored) and are skipped when the newest remote file is already
local. Files stream to *.part and are renamed only when complete, so a
broken download never masquerades as a dump. `dry=True` shows what would
be downloaded without touching the network for more than listings.
"""
from __future__ import annotations

import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

from .. import config
from . import bgp as bgpmod

ATLAS_INDEX = "https://data-store.ripe.net/datasets/atlas-daily-dumps/"
CAIDA_PDB = "https://publicdata.caida.org/datasets/peeringdb/{y}/{m:02d}/"
RIS_RRC = os.environ.get("DCGEO_RIS_RRC", "rrc00")
RIS_BVIEW = f"https://data.ris.ripe.net/{RIS_RRC}/latest-bview.gz"
# IPinfo is auth-gated. DCGEO_IPINFO_URL (a full download link) wins;
# otherwise IPINFO_TOKEN fills their standard DB-download endpoint.
IPINFO_URL = os.environ.get("DCGEO_IPINFO_URL") or (
    "https://ipinfo.io/data/ipinfo_location.json.gz?token="
    + os.environ["IPINFO_TOKEN"] if os.environ.get("IPINFO_TOKEN") else "")

DEST = config.DATA / "dumps"          # scanned by ingest/dumps.py already
UA = {"User-Agent": "dcgeo-fetch (research)"}


def _log(msg):
    print(msg, file=sys.stderr, flush=True)


def _get_text(url: str) -> str:
    with urllib.request.urlopen(
            urllib.request.Request(url, headers=UA), timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def _head(url: str):
    """Response headers, or None on any HTTP error (404 = not there yet)."""
    try:
        req = urllib.request.Request(url, headers=UA, method="HEAD")
        with urllib.request.urlopen(req, timeout=30) as r:
            return dict(r.headers)
    except (urllib.error.URLError, OSError):
        return None


def _local(name: str) -> Path | None:
    """An existing copy of this file in ANY dump dir (Downloads included)."""
    for d in [DEST, *config.DUMP_DIRS]:
        if (d / name).exists():
            return d / name
    return None


def _download(url: str, dest: Path, dry: bool) -> Path | None:
    have = _local(dest.name)
    if have:
        _log(f"    already local: {have}")
        return have
    if dry:
        _log(f"    WOULD download {url}\n      -> {dest}")
        return None
    DEST.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    t0 = time.monotonic()
    with urllib.request.urlopen(
            urllib.request.Request(url, headers=UA), timeout=60) as r, \
            open(tmp, "wb") as fh:
        total = int(r.headers.get("Content-Length") or 0)
        done = last = 0
        while chunk := r.read(1 << 20):
            fh.write(chunk)
            done += len(chunk)
            if done - last >= (100 << 20):
                pct = f" ({done / total:.0%})" if total else ""
                _log(f"      {done >> 20:,} MB{pct}")
                last = done
    tmp.replace(dest)
    _log(f"    downloaded {dest.name} ({done >> 20:,} MB, "
         f"{time.monotonic() - t0:,.0f}s)")
    return dest


# ----------------------------------------------------------------------
# the sources
# ----------------------------------------------------------------------
def fetch_traceroute(dry=False) -> Path | None:
    """Newest Atlas traceroute dump: scrape the date index, take the last
    hourly file of the newest day that has one (today's may be mid-upload)."""
    _log("[atlas] " + ATLAS_INDEX)
    days = sorted(set(re.findall(r'href="(\d{4}-\d{2}-\d{2})/?"',
                                 _get_text(ATLAS_INDEX))), reverse=True)
    for day in days[:5]:
        names = re.findall(r'href="(traceroute-[0-9T\-]+\.bz2)"',
                           _get_text(f"{ATLAS_INDEX}{day}/"))
        if names:
            name = max(names)
            return _download(f"{ATLAS_INDEX}{day}/{name}", DEST / name, dry)
    raise SystemExit(f"[atlas] no traceroute file in the newest "
                     f"{min(5, len(days))} date dirs of {ATLAS_INDEX}")


def fetch_peeringdb(dry=False) -> Path | None:
    """Newest PeeringDB dump from CAIDA's mirror: scrape this month's
    listing (previous month right after the 1st). Recent dumps are plain
    .json — the loader and the dump picker both handle that."""
    d = date.today()
    for _ in range(2):
        url = CAIDA_PDB.format(y=d.year, m=d.month)
        try:
            names = re.findall(
                r'href="(peeringdb_2_dump_[\d_]+\.json(?:\.bz2)?)"',
                _get_text(url))
        except (urllib.error.URLError, OSError):
            names = []
        if names:
            name = max(names)
            _log(f"[peeringdb] {url}{name}")
            return _download(url + name, DEST / name, dry)
        d = d.replace(day=1) - timedelta(days=1)          # previous month
    raise SystemExit("[peeringdb] no dumps found at "
                     "publicdata.caida.org/datasets/peeringdb/")


def fetch_bgp(dry=False, max_entries=0) -> Path | None:
    """latest-bview.gz from RIS, extracted to a dated prefix->origin table
    that `learn bgp` / indrun discover as the newest 'bgp' dump.

    M5: the vote is UNTRUNCATED by default (max_entries=0) — "unanimous"
    must mean all ~110+ peers, not the first 16. Tables from collectors
    other than rrc00 carry the collector in their name so two collectors
    never overwrite each other (`learn bgp` can merge them)."""
    hdr = _head(RIS_BVIEW)
    if hdr is None:
        raise SystemExit(f"[bgp] cannot reach {RIS_BVIEW}")
    stamp = datetime.strptime(
        hdr["Last-Modified"], "%a, %d %b %Y %H:%M:%S %Z").date().isoformat()
    tag = "" if RIS_RRC == "rrc00" else f".{RIS_RRC}"
    table = DEST / f"bgp_prefix_origin{tag}.{stamp}.csv.gz"
    have = _local(table.name)
    if have:
        _log(f"[bgp] already local: {have}")
        return have
    _log(f"[bgp] {RIS_BVIEW} (snapshot {stamp})")
    bview = _download(RIS_BVIEW, DEST / f"bview.{RIS_RRC}.{stamp}.gz", dry)
    if bview is None:                                  # dry
        _log(f"    WOULD extract -> {table.name}")
        return None
    meta = bgpmod.extract_bview(bview, table, max_entries)
    if not meta["sanity_ok"]:
        _log("[bgp] KEEPING the table but sanity failed — check before use")
    return table


def fetch_ipinfo(dry=False) -> Path | None:
    """Auth-gated: does nothing until IPINFO_TOKEN / DCGEO_IPINFO_URL is
    set — for now the dump is downloaded by hand into Downloads."""
    if not IPINFO_URL:
        _log("[ipinfo] no IPINFO_TOKEN / DCGEO_IPINFO_URL set — manual "
             "download (newest local ipinfo_location.*.json.gz is used)")
        return None
    name = f"ipinfo_location.{date.today().isoformat()}.json.gz"
    _log("[ipinfo] configured URL")
    return _download(IPINFO_URL, DEST / name, dry)


# RIPE Atlas probe metadata archive (Phase R: probe-disk physics). One
# static file per day with every probe's coordinates; we take the newest
# day that exists. Same ecosystem as the dumps — measured, not computed.
PROBES_ARCHIVE = "https://ftp.ripe.net/ripe/atlas/probes/archive/{y}/{m:02d}/{y}{m:02d}{d:02d}.json.bz2"


def fetch_probes(dry=False) -> Path | None:
    d = date.today()
    for back in range(7):
        day = d - timedelta(days=back)
        url = PROBES_ARCHIVE.format(y=day.year, m=day.month, d=day.day)
        if _head(url) is None:
            continue
        name = f"probes.{day.isoformat()}.json.bz2"
        _log(f"[probes] {url}")
        return _download(url, DEST / name, dry)
    raise SystemExit("[probes] no probe archive found in the last 7 days at "
                     "ftp.ripe.net/ripe/atlas/probes/archive/")


# The two optional gazetteer vocabularies (M4). GeoNames is a stable zip;
# UN/LOCODE's official UNECE link moves between releases, so the URL is
# env-overridable and the loader accepts any CSV laid out like the official
# CodeList export.
GEONAMES_URL = os.environ.get(
    "DCGEO_GEONAMES_URL",
    "https://download.geonames.org/export/dump/cities15000.zip")
LOCODE_URL = os.environ.get(
    "DCGEO_LOCODE_URL",
    "https://datahub.io/core/un-locode/_r/-/data/code-list.csv")


def fetch_gazetteer(dry=False) -> Path | None:
    """GeoNames cities + UN/LOCODE into the paths config already points at
    (they were never downloaded on this machine — dns_locode had 0 rows)."""
    import io
    import zipfile
    got = None
    if config.GEONAMES.exists():
        _log(f"[geonames] already local: {config.GEONAMES}")
    elif dry:
        _log(f"[geonames] WOULD download {GEONAMES_URL} -> {config.GEONAMES}")
    else:
        _log(f"[geonames] {GEONAMES_URL}")
        with urllib.request.urlopen(
                urllib.request.Request(GEONAMES_URL, headers=UA),
                timeout=120) as r:
            blob = r.read()
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            name = next(n for n in z.namelist() if n.endswith(".txt"))
            config.GEONAMES.parent.mkdir(parents=True, exist_ok=True)
            config.GEONAMES.write_bytes(z.read(name))
        _log(f"    unpacked -> {config.GEONAMES} "
             f"({config.GEONAMES.stat().st_size >> 20} MB)")
        got = config.GEONAMES
    if config.LOCODE.exists():
        _log(f"[locode] already local: {config.LOCODE}")
    elif dry:
        _log(f"[locode] WOULD download {LOCODE_URL} -> {config.LOCODE}")
    else:
        _log(f"[locode] {LOCODE_URL}")
        try:
            got = _download(LOCODE_URL, config.LOCODE, dry)
        except (urllib.error.URLError, OSError) as e:
            _log(f"[locode] failed ({e}) — set DCGEO_LOCODE_URL to a "
                 f"reachable UN/LOCODE CSV export and re-run")
    return got


# ----------------------------------------------------------------------
# dispatcher
# ----------------------------------------------------------------------
SOURCES = {"traceroute": fetch_traceroute, "peeringdb": fetch_peeringdb,
           "bgp": fetch_bgp, "ipinfo": fetch_ipinfo, "probes": fetch_probes,
           "gazetteer": fetch_gazetteer}
ALIASES = {"atlas": "traceroute", "geonames": "gazetteer",
           "locode": "gazetteer"}


def fetch(kind: str = "all", dry: bool = False) -> dict:
    """Run one fetcher, or all of them ("all" keeps going on failure)."""
    kind = ALIASES.get(kind, kind)
    if kind != "all":
        return {kind: SOURCES[kind](dry=dry)}
    got = {}
    for k, fn in SOURCES.items():
        try:
            got[k] = fn(dry=dry)
        except SystemExit as e:                # keep going, report at the end
            _log(str(e))
            got[k] = None
        except (urllib.error.URLError, OSError) as e:
            _log(f"[{k}] failed: {e}")
            got[k] = None
    return got
