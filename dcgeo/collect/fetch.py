"""fetch.py — THE ONE FILE THAT TALKS TO THE OUTSIDE WORLD FOR DATA.

Every dump dcgeo eats has its fetch_* function here; nothing else in the
package makes outgoing data-collection calls. The source URLs live in this
file on purpose — this IS the outgoing surface.

    fetch_traceroute()  RIPE Atlas daily dumps -> newest traceroute-*.bz2
    fetch_mlab()        M-Lab scamper1 traceroutes, the last MLAB_HOURS by
                        file-name timestamp, from the public GCS bucket
    fetch_peeringdb()   CAIDA's daily PeeringDB mirror
    fetch_bgp()         RIS latest-bview.gz, then extract the
                        prefix->origin table (collect/bgp.extract_bview)
    fetch_ipinfo()      newest daily snapshot from the snapshot mirror
                        mirror (or an explicit DCGEO_IPINFO_URL if set)
    fetch(kind, dry)    dispatcher — "all" runs the lot, one failure does
                        not stop the others

    mirror_list/get()    read the IPinfo snapshot mirror through the
                        the mirror's download endpoint (see the mirror section below)

Downloads land in dcgeo/input/dumps/<source>/ — one subfolder per source
(atlas, mlab, peeringdb, bgp, probes, ipinfo), already in the dump picker's search
path and gitignored. A source whose newest snapshot is ALREADY LOCAL costs
no network at all: `_have_today` answers from disk before the index is even
listed, so re-running `fetch` on the same day is free. Files stream to
*.part and are renamed only when complete, so a broken download never
masquerades as a dump. `dry=True` shows what would be downloaded without
touching the network for more than listings.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from ..core import config
from ..prerun import load_bgp_origins

ATLAS_INDEX = "https://data-store.ripe.net/datasets/atlas-daily-dumps/"
CAIDA_PDB = "https://publicdata.caida.org/datasets/peeringdb/{y}/{m:02d}/"
RIS_RRC = os.environ.get("DCGEO_RIS_RRC", "rrc00")
RIS_BVIEW = f"https://data.ris.ripe.net/{RIS_RRC}/latest-bview.gz"
# IPinfo is auth-gated. DCGEO_IPINFO_URL (a full download link) wins;
# otherwise IPINFO_TOKEN fills their standard DB-download endpoint.
IPINFO_URL = os.environ.get("DCGEO_IPINFO_URL") or (
    "https://ipinfo.io/data/ipinfo_location.json.gz?token="
    + os.environ["IPINFO_TOKEN"] if os.environ.get("IPINFO_TOKEN") else "")

UA = {"User-Agent": "dcgeo-fetch (research)"}


def dest(source: str) -> Path:
    """dumps/<source>/ — created on demand. Kinds here are the SOURCE names
    (atlas, bgp, ...), which are not always the dump-picker kind: the Atlas
    daily dumps are the "traceroute" kind but live in dumps/atlas."""
    return config.DUMPS / source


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
    """An existing copy of this file in ANY dump dir or its subfolders
    (Downloads included) — so a dump filed under the old flat layout, or
    downloaded by hand, is still recognised as already here."""
    for d in [config.DUMPS, *config.DUMP_DIRS]:
        if (d / name).exists():
            return d / name
        if d.is_dir():
            for sub in d.glob(f"*/{name}"):
                return sub
    return None


def _have_today(kind: str, day: date | None = None) -> Path | None:
    """A local dump of this KIND already carrying today's date, or None.

    The listings we scrape are cheap but not free, and a second `fetch` on
    the same day can only ever re-find the file we already have. Asking disk
    first makes the repeat run a no-op. Sources that publish more than once
    a day (Atlas is hourly) are deliberately NOT gated on this."""
    from . import dumps as dumpmod
    want = (day or date.today()).isoformat()
    for d in dumpmod.discover(kind):
        if d.date == want:
            return d.path
    return None


def _download(url: str, dest: Path, dry: bool) -> Path | None:
    have = _local(dest.name)
    if have:
        _log(f"    already local: {have}")
        return have
    if dry:
        _log(f"    WOULD download {url}\n      -> {dest}")
        return None
    return _stream(url, dest)


def _stream(url: str, dest: Path, quiet: bool = False) -> Path:
    """GET url into dest via *.part, renamed only when complete. `quiet`
    drops the per-file lines — M-Lab is ~10k small files, not one big one."""
    dest.parent.mkdir(parents=True, exist_ok=True)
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
            if not quiet and done - last >= (100 << 20):
                pct = f" ({done / total:.0%})" if total else ""
                _log(f"      {done >> 20:,} MB{pct}")
                last = done
    tmp.replace(dest)
    if not quiet:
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
            return _download(f"{ATLAS_INDEX}{day}/{name}",
                             dest("atlas") / name, dry)
    raise SystemExit(f"[atlas] no traceroute file in the newest "
                     f"{min(5, len(days))} date dirs of {ATLAS_INDEX}")


# ----------------------------------------------------------------------
# M-Lab — the public Google Cloud Storage archive
# ----------------------------------------------------------------------
# archive-measurement-lab is world-readable: the JSON listing API and plain
# object GETs both work without credentials, so there is no token to
# configure. ndt/scamper1/ holds the traceroutes each M-Lab server runs back
# toward its NDT clients (tracelb, MDA): one small .tgz per machine per
# ~hour. Measured 2026-09-14: 9,997 files, 5.6 GB, 392 machines.
#
# The day FOLDER is not the trace date — the 09-14 folder carried 27
# distinct filename hours — so a window is picked by the timestamp IN THE
# NAME, across every folder it could touch (one day either side).
GCS_API = "https://storage.googleapis.com/storage/v1/b/{bucket}/o"
GCS_OBJECT = "https://storage.googleapis.com/{bucket}/{name}"
MLAB_BUCKET = "archive-measurement-lab"
MLAB_PREFIX = "ndt/scamper1/"
MLAB_SITES = ("https://siteinfo.mlab-oti.measurementlab.net/v1/sites/"
              "locations.json")
_MLAB_STAMP = re.compile(r"/(\d{8}T\d{6})(?:\.\d+)?Z-scamper1-[^/]*\.tgz$")


def gcs_list(bucket: str, prefix: str = "") -> list[tuple[str, str, int]]:
    """(name, updated, size) for every object under prefix — anonymous."""
    out, token = [], ""
    while True:
        q = {"prefix": prefix, "maxResults": "1000",
             "fields": "items(name,updated,size),nextPageToken"}
        if token:
            q["pageToken"] = token
        body = json.loads(_get_text(GCS_API.format(bucket=bucket) + "?"
                                    + urllib.parse.urlencode(q)))
        out += [(i["name"], i.get("updated", ""), int(i.get("size", 0)))
                for i in body.get("items", [])]
        token = body.get("nextPageToken")
        if not token:
            return out


def gcs_get(bucket: str, name: str, dest: Path, tries: int = 3) -> Path:
    """One object into dest (a no-op when dest exists). Transient failures
    are retried with backoff; the last one propagates."""
    if dest.exists():
        return dest
    url = GCS_OBJECT.format(bucket=bucket, name=urllib.parse.quote(name))
    for attempt in range(tries):
        try:
            return _stream(url, dest, quiet=True)
        except (urllib.error.URLError, OSError):
            if attempt == tries - 1:
                raise
            time.sleep(2 ** attempt)


def fetch_mlab_sites(dry=False) -> Path | None:
    """M-Lab's public site list with coordinates (siteinfo v1, ~40 KB):
    where each scamper1 vantage stands. One copy per day, reused."""
    target = dest("mlab") / f"sites.{date.today().isoformat()}.json"
    if target.exists():
        return target
    if dry:
        _log(f"    WOULD download {MLAB_SITES}\n      -> {target}")
        return None
    return _stream(MLAB_SITES, target, quiet=True)


def mlab_stamp(name: str) -> datetime | None:
    """The UTC timestamp in a scamper1 archive name, or None."""
    m = _MLAB_STAMP.search(name)
    return (datetime.strptime(m.group(1), "%Y%m%dT%H%M%S")
            .replace(tzinfo=timezone.utc) if m else None)


def fetch_mlab(dry=False, end: datetime | None = None,
               hours: int | None = None) -> Path | None:
    """Every scamper1 archive stamped inside [end - hours, end) into
    dumps/mlab/<folder date>/, plus the window's manifest CSV (object, stamp,
    size, path relative to dumps/mlab, ok/failed) — the file a run reads.

    `end` defaults to the top of the hour of the NEWEST archive that exists,
    not the clock: uploads trail real time (measured 2026-09-15 13:36 UTC:
    newest stamp 02:30, that hour still filling), so a window ending "now"
    held ~13 h of data, not 24. The newest, partial hour is left out. A
    naive datetime is taken as UTC. Local archives are never re-fetched, so
    repeating a window, or sliding it, only downloads what is new."""
    hours = hours or config.MLAB_HOURS
    listed: dict[date, list] = {}

    def folder(day: date) -> list[tuple[str, str, int]]:
        if day not in listed:
            listed[day] = gcs_list(MLAB_BUCKET,
                                   f"{MLAB_PREFIX}{day:%Y/%m/%d}/")
        return listed[day]

    if end is None:
        today = datetime.now(timezone.utc).date()
        stamps = [ts for back in range(-1, 3)
                  for name, _u, _s in folder(today - timedelta(days=back))
                  if (ts := mlab_stamp(name))]
        if not stamps:
            raise SystemExit("[mlab] no scamper1 archive in the last 3 day "
                             "folders")
        end = max(stamps)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    end = end.replace(minute=0, second=0, microsecond=0)
    start = end - timedelta(hours=hours)
    _log(f"[mlab] gs://{MLAB_BUCKET}/{MLAB_PREFIX}  {start:%Y-%m-%d %H:%M}"
         f" -> {end:%Y-%m-%d %H:%M} UTC ({hours} h)")

    wanted: dict[str, int] = {}
    day = start.date() - timedelta(days=1)
    while day <= end.date() + timedelta(days=1):
        for name, _updated, size in folder(day):
            ts = mlab_stamp(name)
            if ts and start <= ts < end:
                wanted[name] = size
        day += timedelta(days=1)
    if not wanted:
        raise SystemExit("[mlab] no scamper1 archive stamped inside the "
                         "window")

    root = dest("mlab")

    def local_path(name: str) -> Path:    # .../2026/09/14/x.tgz -> 2026-09-14/x.tgz
        y, m, d, base = name[len(MLAB_PREFIX):].split("/")
        return root / f"{y}-{m}-{d}" / base

    todo = [n for n in sorted(wanted) if not local_path(n).exists()]
    _log(f"    {len(wanted):,} archives ({sum(wanted.values()) / 1e9:,.2f} GB)"
         f", {len(wanted) - len(todo):,} already local, {len(todo):,} to "
         f"fetch ({sum(wanted[n] for n in todo) / 1e9:,.2f} GB)")
    manifest = root / f"window_{start:%Y%m%dT%H}_{end:%Y%m%dT%H}.csv"
    if dry:
        _log(f"    WOULD download into {root}\n    WOULD write {manifest.name}")
        return None

    failed: dict[str, str] = {}
    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=config.MLAB_WORKERS) as pool:
        futs = {pool.submit(gcs_get, MLAB_BUCKET, n, local_path(n)): n
                for n in todo}
        for i, fut in enumerate(as_completed(futs), 1):
            try:
                fut.result()
            except (urllib.error.URLError, OSError) as e:
                failed[futs[fut]] = str(e)
            if i % 500 == 0 or i == len(todo):
                _log(f"      {i:,}/{len(todo):,} "
                     f"({time.monotonic() - t0:,.0f}s)")
    root.mkdir(parents=True, exist_ok=True)
    with open(manifest, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["object", "stamp_utc", "size", "path", "status"])
        for n in sorted(wanted):
            w.writerow([n, f"{mlab_stamp(n):%Y-%m-%dT%H:%M:%S}", wanted[n],
                        local_path(n).relative_to(root).as_posix(),
                        "failed" if n in failed else "ok"])
    if failed:
        _log(f"[mlab] {len(failed):,} archives FAILED after retries — "
             f"marked 'failed' in the manifest; re-run to fill them in")
    _log(f"    manifest -> {manifest}")
    fetch_mlab_sites()
    return manifest


def fetch_peeringdb(dry=False) -> Path | None:
    """Newest PeeringDB dump from CAIDA's mirror: scrape this month's
    listing (previous month right after the 1st). Recent dumps are plain
    .json — the loader and the dump picker both handle that.

    CAIDA publishes ONE dump per day, so if a local one already carries
    today's date it IS the newest and we never touch the network."""
    have = _have_today("peeringdb")
    if have:
        _log(f"[peeringdb] today's dump already local: {have}")
        return have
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
            return _download(url + name, dest("peeringdb") / name, dry)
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
    table = dest("bgp") / f"bgp_prefix_origin{tag}.{stamp}.csv.gz"
    have = _local(table.name)
    if have:
        _log(f"[bgp] already local: {have}")
        return have
    _log(f"[bgp] {RIS_BVIEW} (snapshot {stamp})")
    bview = _download(RIS_BVIEW,
                      dest("bgp") / f"bview.{RIS_RRC}.{stamp}.gz", dry)
    if bview is None:                                  # dry
        _log(f"    WOULD extract -> {table.name}")
        return None
    meta = load_bgp_origins.extract_bview(bview, table, max_entries)
    if not meta["sanity_ok"]:
        _log("[bgp] KEEPING the table but sanity failed — check before use")
    return table


# ----------------------------------------------------------------------
# the IPinfo snapshot mirror
# ----------------------------------------------------------------------
MIRROR_INTERNAL = "http://127.0.0.1:9000"          
MIRROR_REGION = os.environ.get("DCGEO_MIRROR_REGION", "us-east-1")


def _mirror_creds():
    """(access key, secret, console base) from a local JSON file."""
    if not config.MIRROR_CREDS.exists():
        return None
    c = json.loads(config.MIRROR_CREDS.read_text())
    if not (c.get("accessKey") and c.get("secretKey")):
        return None
    return c["accessKey"], c["secretKey"], c["url"].split("/api/")[0]


def _mirror_share_url(path: str, params: dict | None = None,
                     expires: int = 3600) -> str:
    """A presigned GET, wrapped in the mirror's download endpoint."""
    ak, sk, console = _mirror_creds()
    now = datetime.now(timezone.utc)
    amzdate = now.strftime("%Y%m%dT%H%M%SZ")
    scope = f"{now.strftime('%Y%m%d')}/{MIRROR_REGION}/s3/aws4_request"

    def enc(s, safe=""):
        return urllib.parse.quote(str(s), safe=safe + "-_.~")

    q = dict(params or {})
    q.update({"X-Amz-Algorithm": "AWS4-HMAC-SHA256",
              "X-Amz-Credential": f"{ak}/{scope}", "X-Amz-Date": amzdate,
              "X-Amz-Expires": str(expires), "X-Amz-SignedHeaders": "host"})
    canon_q = "&".join(f"{enc(k)}={enc(v)}" for k, v in sorted(q.items()))
    canon_uri = enc(path, safe="/")
    host = urllib.parse.urlparse(MIRROR_INTERNAL).netloc
    creq = "\n".join(["GET", canon_uri, canon_q, f"host:{host}\n", "host",
                      "UNSIGNED-PAYLOAD"])
    sts = "\n".join(["AWS4-HMAC-SHA256", amzdate, scope,
                     hashlib.sha256(creq.encode()).hexdigest()])
    key = ("AWS4" + sk).encode()
    for msg in (now.strftime("%Y%m%d"), MIRROR_REGION, "s3", "aws4_request"):
        key = hmac.new(key, msg.encode(), hashlib.sha256).digest()
    sig = hmac.new(key, sts.encode(), hashlib.sha256).hexdigest()
    signed = f"{MIRROR_INTERNAL}{canon_uri}?{canon_q}&X-Amz-Signature={sig}"
    b64 = base64.urlsafe_b64encode(signed.encode()).decode().rstrip("=")
    return f"{console}/api/v1/download-shared-object/{b64}"


def mirror_list(bucket: str, prefix: str = "") -> list[tuple[str, str, int]]:
    """(key, last-modified, size) for every object under prefix."""
    out, token = [], ""
    while True:
        p = {"list-type": "2", "max-keys": "1000"}
        if prefix:
            p["prefix"] = prefix
        if token:
            p["continuation-token"] = token
        url = _mirror_share_url(f"/{bucket}", p)
        with urllib.request.urlopen(
                urllib.request.Request(url, headers=UA), timeout=60) as r:
            body = r.read().decode("utf-8", "replace")
        out += [(k, d, int(s)) for k, d, s in zip(
            re.findall(r"<Key>([^<]*)</Key>", body),
            re.findall(r"<LastModified>([^<]*)</LastModified>", body),
            re.findall(r"<Size>([^<]*)</Size>", body))]
        nxt = re.findall(r"<NextContinuationToken>([^<]*)<", body)
        if not nxt:
            return out
        token = nxt[0]


def mirror_get(bucket: str, key: str, dest: Path, dry=False) -> Path | None:
    have = _local(dest.name)
    if have:
        _log(f"    already local: {have}")
        return have
    if dry:                       # don't mint a signature just to print it
        _log(f"    WOULD download mirror://{bucket}/{key}\n      -> {dest}")
        return None
    return _download(_mirror_share_url(f"/{bucket}/{key}"), dest, dry)


def fetch_ipinfo(dry=False) -> Path | None:
    """Newest IPinfo location snapshot.

    An explicit DCGEO_IPINFO_URL / IPINFO_TOKEN link wins; otherwise the
    snapshot mirror, which carries one snapshot per day (uploaded
    ~14:00 UTC) as both .json.gz and .parquet — we take the .json.gz the
    loader already reads."""
    if IPINFO_URL:
        name = f"ipinfo_location.{date.today().isoformat()}.json.gz"
        _log("[ipinfo] configured URL")
        return _download(IPINFO_URL, dest("ipinfo") / name, dry)
    if _mirror_creds() is None:
        _log(f"[ipinfo] no DCGEO_IPINFO_URL and no mirror credentials at "
             f"{config.MIRROR_CREDS} — manual download (newest local "
             f"ipinfo_location.*.json.gz is used)")
        return None
    bucket = config.MIRROR_IPINFO_BUCKET
    keys = [k for k, _, _ in mirror_list(bucket) if k.endswith(".json.gz")]
    if not keys:
        raise SystemExit(f"[ipinfo] no *.json.gz in mirror://{bucket}")
    key = max(keys)                        # names are ISO-dated -> lexicographic
    _log(f"[ipinfo] mirror://{bucket}/{key}")
    return mirror_get(bucket, key, dest("ipinfo") / Path(key).name, dry)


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
        return _download(url, dest("probes") / name, dry)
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
SOURCES = {"traceroute": fetch_traceroute, "mlab": fetch_mlab,
           "peeringdb": fetch_peeringdb, "bgp": fetch_bgp,
           "ipinfo": fetch_ipinfo, "probes": fetch_probes,
           "gazetteer": fetch_gazetteer}
ALIASES = {"atlas": "traceroute", "m-lab": "mlab", "geonames": "gazetteer",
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
