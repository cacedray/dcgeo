"""Download the input dumps. Every outgoing data request of dcgeo2 is here.

    fetch_traceroute()  newest RIPE Atlas hourly traceroute dump
    fetch_mlab()        M-Lab scamper1 archives of the last MLAB_HOURS (public GCS)
    fetch_peeringdb()   PeeringDB via CAIDA's daily mirror
    fetch_bgp()         RIS latest-bview.gz, extracted to a prefix/origin table
    fetch_probes()      RIPE Atlas probe archive (probe coordinates)
    fetch_ipinfo()      IPinfo snapshot (DCGEO_IPINFO_URL / IPINFO_TOKEN, or
                        the IPinfo snapshot mirror with credentials)
    fetch_gazetteer()   GeoNames cities15000 + UN/LOCODE into data/

Files go to dcgeo2/input/dumps/<source>/. A file that already exists in
any dump folder is not downloaded again, and downloads are written to
*.part first and renamed when complete.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .. import settings
from ..text import log
from . import bgp, dump_files, mirror

ATLAS_INDEX = "https://data-store.ripe.net/datasets/atlas-daily-dumps/"
CAIDA_PEERINGDB = "https://publicdata.caida.org/datasets/peeringdb/{y}/{m:02d}/"
RIS_COLLECTOR = os.environ.get("DCGEO_RIS_RRC", "rrc00")
RIS_BVIEW = f"https://data.ris.ripe.net/{RIS_COLLECTOR}/latest-bview.gz"
PROBES_ARCHIVE = ("https://ftp.ripe.net/ripe/atlas/probes/archive/"
                  "{y}/{m:02d}/{y}{m:02d}{d:02d}.json.bz2")
GEONAMES_URL = os.environ.get(
    "DCGEO_GEONAMES_URL", "https://download.geonames.org/export/dump/cities15000.zip")
LOCODE_URL = os.environ.get(
    "DCGEO_LOCODE_URL", "https://datahub.io/core/un-locode/_r/-/data/code-list.csv")
IPINFO_URL = os.environ.get("DCGEO_IPINFO_URL") or (
    ("https://ipinfo.io/data/ipinfo_location.json.gz?token=" + os.environ["IPINFO_TOKEN"])
    if os.environ.get("IPINFO_TOKEN") else "")

GCS_LIST = "https://storage.googleapis.com/storage/v1/b/{bucket}/o"
GCS_OBJECT = "https://storage.googleapis.com/{bucket}/{name}"
MLAB_BUCKET = "archive-measurement-lab"
MLAB_PREFIX = "ndt/scamper1/"
MLAB_SITES = "https://siteinfo.mlab-oti.measurementlab.net/v1/sites/locations.json"
MLAB_STAMP = re.compile(r"/(\d{8}T\d{6})(?:\.\d+)?Z-scamper1-[^/]*\.tgz$")

HEADERS = {"User-Agent": "dcgeo-fetch (research)"}


def dump_folder(source: str) -> Path:
    """dumps/<source>/ (atlas, mlab, peeringdb, bgp, probes, ipinfo)."""
    return settings.DUMPS / source


# ----------------------------------------------------------------------
# HTTP helpers
# ----------------------------------------------------------------------
def _get_text(url: str) -> str:
    with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS),
                                timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def _head(url: str):
    """Response headers, or None on any error (404 = not published yet)."""
    try:
        request = urllib.request.Request(url, headers=HEADERS, method="HEAD")
        with urllib.request.urlopen(request, timeout=30) as r:
            return dict(r.headers)
    except (urllib.error.URLError, OSError):
        return None


def _already_local(name: str) -> Path | None:
    """An existing copy of this file name in any dump folder."""
    for folder in [settings.DUMPS, *settings.DUMP_DIRS]:
        if (folder / name).exists():
            return folder / name
        if folder.is_dir():
            for match in folder.glob(f"*/{name}"):
                return match
    return None


def _have_dump_from_today(kind: str) -> Path | None:
    today = date.today().isoformat()
    for d in dump_files.discover(kind):
        if d.date == today:
            return d.path
    return None


def _download(url: str, target: Path, dry: bool) -> Path | None:
    local = _already_local(target.name)
    if local:
        log(f"    already local: {local}")
        return local
    if dry:
        log(f"    WOULD download {url}\n      -> {target}")
        return None
    return _stream(url, target)


def _stream(url: str, target: Path, quiet: bool = False) -> Path:
    """GET url into target via target.part."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".part")
    started = time.monotonic()
    with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS),
                                timeout=60) as r, open(tmp, "wb") as fh:
        total = int(r.headers.get("Content-Length") or 0)
        done = last_report = 0
        while chunk := r.read(1 << 20):
            fh.write(chunk)
            done += len(chunk)
            if not quiet and done - last_report >= (100 << 20):
                share = f" ({done / total:.0%})" if total else ""
                log(f"      {done >> 20:,} MB{share}")
                last_report = done
    tmp.replace(target)
    if not quiet:
        log(f"    downloaded {target.name} ({done >> 20:,} MB, "
            f"{time.monotonic() - started:,.0f}s)")
    return target


# ----------------------------------------------------------------------
# RIPE Atlas, PeeringDB, RIS, probes
# ----------------------------------------------------------------------
def fetch_traceroute(dry=False) -> Path | None:
    """The last hourly file of the newest day that has one."""
    log("[atlas] " + ATLAS_INDEX)
    days = sorted(set(re.findall(r'href="(\d{4}-\d{2}-\d{2})/?"',
                                 _get_text(ATLAS_INDEX))), reverse=True)
    for day in days[:5]:
        names = re.findall(r'href="(traceroute-[0-9T\-]+\.bz2)"',
                           _get_text(f"{ATLAS_INDEX}{day}/"))
        if names:
            name = max(names)
            return _download(f"{ATLAS_INDEX}{day}/{name}",
                             dump_folder("atlas") / name, dry)
    raise SystemExit(f"[atlas] no traceroute file in the newest "
                     f"{min(5, len(days))} date folders of {ATLAS_INDEX}")


def fetch_peeringdb(dry=False) -> Path | None:
    """Newest dump of this month (or the previous one). CAIDA publishes one
    dump per day, so a local dump from today is never fetched again."""
    have = _have_dump_from_today("peeringdb")
    if have:
        log(f"[peeringdb] today's dump already local: {have}")
        return have
    day = date.today()
    for _ in range(2):
        url = CAIDA_PEERINGDB.format(y=day.year, m=day.month)
        try:
            names = re.findall(r'href="(peeringdb_2_dump_[\d_]+\.json(?:\.bz2)?)"',
                               _get_text(url))
        except (urllib.error.URLError, OSError):
            names = []
        if names:
            name = max(names)
            log(f"[peeringdb] {url}{name}")
            return _download(url + name, dump_folder("peeringdb") / name, dry)
        day = day.replace(day=1) - timedelta(days=1)
    raise SystemExit("[peeringdb] no dumps found at "
                     "publicdata.caida.org/datasets/peeringdb/")


def fetch_bgp(dry=False, max_votes=0) -> Path | None:
    """latest-bview.gz from RIS, extracted to bgp_prefix_origin.<date>.csv.gz.
    All peers vote by default (max_votes=0). Collectors other than rrc00
    carry their name in the file name."""
    headers = _head(RIS_BVIEW)
    if headers is None:
        raise SystemExit(f"[bgp] cannot reach {RIS_BVIEW}")
    stamp = datetime.strptime(headers["Last-Modified"],
                              "%a, %d %b %Y %H:%M:%S %Z").date().isoformat()
    tag = "" if RIS_COLLECTOR == "rrc00" else f".{RIS_COLLECTOR}"
    table = dump_folder("bgp") / f"bgp_prefix_origin{tag}.{stamp}.csv.gz"
    local = _already_local(table.name)
    if local:
        log(f"[bgp] already local: {local}")
        return local
    log(f"[bgp] {RIS_BVIEW} (snapshot {stamp})")
    bview = _download(RIS_BVIEW, dump_folder("bgp") / f"bview.{RIS_COLLECTOR}.{stamp}.gz",
                      dry)
    if bview is None:
        log(f"    WOULD extract -> {table.name}")
        return None
    meta = bgp.extract_bview(bview, table, max_votes)
    if not meta["sanity_ok"]:
        log("[bgp] KEEPING the table but sanity failed — check before use")
    return table


def fetch_probes(dry=False) -> Path | None:
    """The newest daily probe archive of the last week."""
    today = date.today()
    for back in range(7):
        day = today - timedelta(days=back)
        url = PROBES_ARCHIVE.format(y=day.year, m=day.month, d=day.day)
        if _head(url) is None:
            continue
        log(f"[probes] {url}")
        return _download(url, dump_folder("probes") / f"probes.{day.isoformat()}.json.bz2",
                         dry)
    raise SystemExit("[probes] no probe archive found in the last 7 days at "
                     "ftp.ripe.net/ripe/atlas/probes/archive/")


def fetch_gazetteer(dry=False) -> Path | None:
    """GeoNames cities15000 and UN/LOCODE into the paths settings points at."""
    got = None
    if settings.GEONAMES.exists():
        log(f"[geonames] already local: {settings.GEONAMES}")
    elif dry:
        log(f"[geonames] WOULD download {GEONAMES_URL} -> {settings.GEONAMES}")
    else:
        log(f"[geonames] {GEONAMES_URL}")
        with urllib.request.urlopen(urllib.request.Request(GEONAMES_URL, headers=HEADERS),
                                    timeout=120) as r:
            blob = r.read()
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            name = next(n for n in z.namelist() if n.endswith(".txt"))
            settings.GEONAMES.parent.mkdir(parents=True, exist_ok=True)
            settings.GEONAMES.write_bytes(z.read(name))
        log(f"    unpacked -> {settings.GEONAMES} "
            f"({settings.GEONAMES.stat().st_size >> 20} MB)")
        got = settings.GEONAMES
    if settings.LOCODE.exists():
        log(f"[locode] already local: {settings.LOCODE}")
    elif dry:
        log(f"[locode] WOULD download {LOCODE_URL} -> {settings.LOCODE}")
    else:
        log(f"[locode] {LOCODE_URL}")
        try:
            got = _download(LOCODE_URL, settings.LOCODE, dry)
        except (urllib.error.URLError, OSError) as e:
            log(f"[locode] failed ({e}) — set DCGEO_LOCODE_URL to a reachable "
                f"UN/LOCODE CSV export and run again")
    return got


# ----------------------------------------------------------------------
# M-Lab (public Google Cloud Storage, no credentials)
# ----------------------------------------------------------------------
def gcs_list(bucket: str, prefix: str = "") -> list[tuple[str, str, int]]:
    """(name, updated, size) of every object under prefix."""
    out, token = [], ""
    while True:
        query = {"prefix": prefix, "maxResults": "1000",
                 "fields": "items(name,updated,size),nextPageToken"}
        if token:
            query["pageToken"] = token
        body = json.loads(_get_text(GCS_LIST.format(bucket=bucket) + "?"
                                    + urllib.parse.urlencode(query)))
        out += [(i["name"], i.get("updated", ""), int(i.get("size", 0)))
                for i in body.get("items", [])]
        token = body.get("nextPageToken")
        if not token:
            return out


def gcs_get(bucket: str, name: str, target: Path, tries: int = 3) -> Path:
    """One object into target (nothing to do when it exists), with retries."""
    if target.exists():
        return target
    url = GCS_OBJECT.format(bucket=bucket, name=urllib.parse.quote(name))
    for attempt in range(tries):
        try:
            return _stream(url, target, quiet=True)
        except (urllib.error.URLError, OSError):
            if attempt == tries - 1:
                raise
            time.sleep(2 ** attempt)


def fetch_mlab_sites(dry=False) -> Path | None:
    """M-Lab's site list with coordinates, one copy per day."""
    target = dump_folder("mlab") / f"sites.{date.today().isoformat()}.json"
    if target.exists():
        return target
    if dry:
        log(f"    WOULD download {MLAB_SITES}\n      -> {target}")
        return None
    return _stream(MLAB_SITES, target, quiet=True)


def mlab_stamp(name: str) -> datetime | None:
    """The UTC timestamp in a scamper1 archive name."""
    m = MLAB_STAMP.search(name)
    return (datetime.strptime(m.group(1), "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
            if m else None)


def fetch_mlab(dry=False, end: datetime | None = None,
               hours: int | None = None) -> Path | None:
    """Every scamper1 archive stamped inside [end - hours, end), into
    dumps/mlab/<day>/, plus the window manifest CSV a run reads.

    `end` defaults to the top of the hour of the newest archive that exists
    (uploads trail real time by hours); that partial hour is left out.
    Archives already on disk are not fetched again.
    """
    hours = hours or settings.MLAB_HOURS
    listings: dict[date, list] = {}

    def listing(day: date) -> list[tuple[str, str, int]]:
        if day not in listings:
            listings[day] = gcs_list(MLAB_BUCKET, f"{MLAB_PREFIX}{day:%Y/%m/%d}/")
        return listings[day]

    if end is None:
        today = datetime.now(timezone.utc).date()
        stamps = [ts for back in range(-1, 3)
                  for name, _u, _s in listing(today - timedelta(days=back))
                  if (ts := mlab_stamp(name))]
        if not stamps:
            raise SystemExit("[mlab] no scamper1 archive in the last 3 day folders")
        end = max(stamps)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    end = end.replace(minute=0, second=0, microsecond=0)
    start = end - timedelta(hours=hours)
    log(f"[mlab] gs://{MLAB_BUCKET}/{MLAB_PREFIX}  {start:%Y-%m-%d %H:%M}"
        f" -> {end:%Y-%m-%d %H:%M} UTC ({hours} h)")

    # a day folder holds archives of neighbouring days too
    wanted: dict[str, int] = {}
    day = start.date() - timedelta(days=1)
    while day <= end.date() + timedelta(days=1):
        for name, _updated, size in listing(day):
            ts = mlab_stamp(name)
            if ts and start <= ts < end:
                wanted[name] = size
        day += timedelta(days=1)
    if not wanted:
        raise SystemExit("[mlab] no scamper1 archive stamped inside the window")

    root = dump_folder("mlab")

    def local_path(name: str) -> Path:   # .../2026/09/14/x.tgz -> 2026-09-14/x.tgz
        y, m, d, base = name[len(MLAB_PREFIX):].split("/")
        return root / f"{y}-{m}-{d}" / base

    todo = [n for n in sorted(wanted) if not local_path(n).exists()]
    log(f"    {len(wanted):,} archives ({sum(wanted.values()) / 1e9:,.2f} GB), "
        f"{len(wanted) - len(todo):,} already local, {len(todo):,} to fetch "
        f"({sum(wanted[n] for n in todo) / 1e9:,.2f} GB)")
    manifest = root / f"window_{start:%Y%m%dT%H}_{end:%Y%m%dT%H}.csv"
    if dry:
        log(f"    WOULD download into {root}\n    WOULD write {manifest.name}")
        return None

    failed: dict[str, str] = {}
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=settings.MLAB_WORKERS) as pool:
        futures = {pool.submit(gcs_get, MLAB_BUCKET, n, local_path(n)): n for n in todo}
        for i, future in enumerate(as_completed(futures), 1):
            try:
                future.result()
            except (urllib.error.URLError, OSError) as e:
                failed[futures[future]] = str(e)
            if i % 500 == 0 or i == len(todo):
                log(f"      {i:,}/{len(todo):,} ({time.monotonic() - started:,.0f}s)")
    root.mkdir(parents=True, exist_ok=True)
    with open(manifest, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["object", "stamp_utc", "size", "path", "status"])
        for n in sorted(wanted):
            writer.writerow([n, f"{mlab_stamp(n):%Y-%m-%dT%H:%M:%S}", wanted[n],
                             local_path(n).relative_to(root).as_posix(),
                             "failed" if n in failed else "ok"])
    if failed:
        log(f"[mlab] {len(failed):,} archives FAILED after retries — marked "
            f"'failed' in the manifest; run again to fill them in")
    log(f"    manifest -> {manifest}")
    fetch_mlab_sites()
    return manifest


# ----------------------------------------------------------------------
# IPinfo, directly or through the IPinfo snapshot mirror (ingest/mirror.py)
# ----------------------------------------------------------------------
def fetch_ipinfo(dry=False) -> Path | None:
    """Newest IPinfo location snapshot: from DCGEO_IPINFO_URL / IPINFO_TOKEN
    if set, else the newest *.json.gz in the mirror bucket."""
    if IPINFO_URL:
        log("[ipinfo] configured URL")
        name = f"ipinfo_location.{date.today().isoformat()}.json.gz"
        return _download(IPINFO_URL, dump_folder("ipinfo") / name, dry)
    if mirror.credentials() is None:
        log(f"[ipinfo] no DCGEO_IPINFO_URL and no mirror credentials at "
            f"{settings.MIRROR_CREDS} — download it by hand (the newest local "
            f"ipinfo_location.*.json.gz is used)")
        return None
    bucket = settings.MIRROR_IPINFO_BUCKET
    keys = [k for k, _d, _s in mirror.list_objects(bucket) if k.endswith(".json.gz")]
    if not keys:
        raise SystemExit(f"[ipinfo] no *.json.gz in mirror://{bucket}")
    key = max(keys)                       # names are ISO-dated
    log(f"[ipinfo] mirror://{bucket}/{key}")
    target = dump_folder("ipinfo") / Path(key).name
    local = _already_local(target.name)
    if local:
        log(f"    already local: {local}")
        return local
    if dry:
        log(f"    WOULD download mirror://{bucket}/{key}\n      -> {target}")
        return None
    return _download(mirror.download_url(f"/{bucket}/{key}"), target, dry)


# ----------------------------------------------------------------------
FETCHERS = {"traceroute": fetch_traceroute, "mlab": fetch_mlab,
            "peeringdb": fetch_peeringdb, "bgp": fetch_bgp,
            "ipinfo": fetch_ipinfo, "probes": fetch_probes,
            "gazetteer": fetch_gazetteer}
ALIASES = {"atlas": "traceroute", "m-lab": "mlab", "geonames": "gazetteer",
           "locode": "gazetteer"}


def fetch(kind: str = "all", dry: bool = False) -> dict:
    """Run one fetcher, or all of them ("all" continues after a failure)."""
    kind = ALIASES.get(kind, kind)
    if kind != "all":
        return {kind: FETCHERS[kind](dry=dry)}
    results = {}
    for name, fetcher in FETCHERS.items():
        try:
            results[name] = fetcher(dry=dry)
        except SystemExit as e:
            log(str(e))
            results[name] = None
        except (urllib.error.URLError, OSError) as e:
            log(f"[{name}] failed: {e}")
            results[name] = None
    return results
