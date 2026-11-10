"""M-Lab: a window of scamper1 archives -> one context part.

Each M-Lab server runs an MDA traceroute (tracelb) back towards every NDT
client: a graph of nodes and links rather than one path. Every link
(parent, child) of a test becomes one 2-hop trace, so every branch reaches
the path graph. The parent's RTT is its fastest inbound reply, the child's
the link's fastest reply.

A router in the middle of a test sits in several link traces, so the part
also writes an occurrence file (ip, tests - rows) that the graph loader
applies: an M-Lab node's appearances then count tests.

Each server is a vantage point at its site's coordinates, with an id above
VANTAGE_BASE derived from the site and machine name.
"""
from __future__ import annotations

import csv
import gzip
import json
import re
import tarfile
import time
import urllib.error
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from ... import settings
from ...text import log
from ..context_files import CONTEXT_HEADER, limit_tag, read_meta, rtt_text
from . import VANTAGE_BASE, Part, trace_base

ARCHIVE_NAME = re.compile(r"-scamper1-(mlab\d+)-([a-z]{3}[0-9a-z]*)-")
TRACES_PER_ARCHIVE = 10 ** 6     # trace-id room per archive
ARCHIVES_PER_TASK = 64
CONTEXT_VERSION = 2
OCCURRENCE_HEADER = "#dcgeo-occ v1\tip\tdelta"


def vantage_id(machine: str, site: str) -> int:
    """mlab2 + prg03 -> a stable id above VANTAGE_BASE: the site's three
    letters as a base-26 number, its two-character suffix in base 36, and
    the last digit of the machine number."""
    letters = ((ord(site[0]) - 97) * 26 + ord(site[1]) - 97) * 26 + ord(site[2]) - 97
    rest = int(site[3:5] or "0", 36)
    return VANTAGE_BASE + (letters * 1296 + rest) * 10 + int(machine[4:] or 0) % 10


def _link_traces(record: dict, probe: int, first_trace_id: int,
                 out: list) -> tuple[int, bool, dict[str, int]]:
    """One tracelb record -> two context rows per link.
    Returns (links written, destination reached, rows written per IP)."""
    dst = record.get("dst") or ""
    fastest_inbound: dict[str, float] = {}
    links = []          # (parent, parent q_ttl, child, child ttl, child rtt)
    addresses = set()
    for node in record.get("nodes") or []:
        parent = node.get("addr")
        if not parent or parent == "*":            # "*" = never answered
            continue
        addresses.add(parent)
        query_ttl = node.get("q_ttl")
        for linkset in node.get("links") or []:
            for link in linkset or []:
                child = link.get("addr")
                if not child or child == "*":
                    continue
                addresses.add(child)
                rtts, child_ttl = [], None
                for probe_entry in link.get("probes") or []:
                    ttl = probe_entry.get("ttl")
                    if isinstance(ttl, int):
                        child_ttl = ttl if child_ttl is None else min(child_ttl, ttl)
                    for reply in probe_entry.get("replies") or []:
                        rtt = reply.get("rtt")
                        if isinstance(rtt, (int, float)):
                            rtts.append(float(rtt))
                child_rtt = min(rtts) if rtts else None
                if child_rtt is not None and child_rtt < fastest_inbound.get(child, float("inf")):
                    fastest_inbound[child] = child_rtt
                links.append((parent, query_ttl, child, child_ttl, child_rtt))
    reached = dst in addresses
    reached_flag = int(reached)
    rows_per_ip: dict[str, int] = {}
    n = 0
    for parent, query_ttl, child, child_ttl, child_rtt in links:
        if parent == child:
            continue
        hop = child_ttl if isinstance(child_ttl, int) and child_ttl > 1 else (
            query_ttl + 1 if isinstance(query_ttl, int) else 2)
        trace_id = first_trace_id + n
        out.append(f"{trace_id}\t0\t{probe}\t{dst}\t{reached_flag}\t{hop - 1}\t"
                   f"{parent}\t{rtt_text(fastest_inbound.get(parent))}\t1\t0\n")
        out.append(f"{trace_id}\t0\t{probe}\t{dst}\t{reached_flag}\t{hop}\t"
                   f"{child}\t{rtt_text(child_rtt)}\t1\t0\n")
        rows_per_ip[parent] = rows_per_ip.get(parent, 0) + 1
        rows_per_ip[child] = rows_per_ip.get(child, 0) + 1
        n += 1
    return n, reached, rows_per_ip


def _convert_archives(task) -> tuple[bytes, bytes, dict]:
    """A chunk of archives -> a gzip member of context rows, a gzip member
    of occurrence corrections, and counts. Trace ids come from the archive
    index, so the output does not depend on how the work is split."""
    items, base, limit = task
    counts: Counter = Counter()
    rows: list[str] = []
    correction: dict[str, int] = {}
    for index, path, probe in items:
        if limit and counts["tracelb"] >= limit:
            break
        first_trace_id = base + index * TRACES_PER_ARCHIVE
        written = 0
        counts["archives"] += 1
        try:
            with tarfile.open(path, "r:gz") as archive:
                for member in archive:
                    if not member.isfile() or not member.name.endswith(".jsonl"):
                        continue
                    lines = archive.extractfile(member).read().splitlines()
                    counts["tests"] += 1
                    try:
                        meta = json.loads(lines[0]) if lines else {}
                    except json.JSONDecodeError:
                        meta = {}
                    if meta.get("CachedResult"):
                        counts["cached"] += 1
                        continue
                    record = None
                    for line in lines[1:]:
                        if b'"type":"tracelb"' in line[:60]:
                            try:
                                record = json.loads(line)
                            except json.JSONDecodeError:
                                pass
                            break
                    if record is None:
                        counts["no_tracelb"] += 1
                        continue
                    n, reached, rows_per_ip = _link_traces(
                        record, probe, first_trace_id + written, rows)
                    written += n
                    counts["tracelb"] += 1
                    counts["links"] += n
                    counts["node_occ"] += len(rows_per_ip)
                    counts["reached"] += int(reached)
                    for ip, n_rows in rows_per_ip.items():
                        if n_rows != 1:
                            correction[ip] = correction.get(ip, 0) + 1 - n_rows
                    if written >= TRACES_PER_ARCHIVE:
                        raise OverflowError(f"{path}: over {TRACES_PER_ARCHIVE} links")
                    if limit and counts["tracelb"] >= limit:
                        break
        except (OSError, EOFError, tarfile.TarError) as e:
            counts["bad_archive"] += 1
            log(f"    [mlab] unreadable archive {Path(path).name}: {e}")
    occurrences = "".join(f"{ip}\t{d}\n" for ip, d in correction.items() if d)
    return (gzip.compress("".join(rows).encode("utf-8"), compresslevel=3),
            gzip.compress(occurrences.encode("utf-8"), compresslevel=3),
            dict(counts))


def build_context(files: list[tuple[Path, str, str]], context: Path,
                  occurrences: Path, limit: int = 0) -> dict:
    """Archives (path, machine, site) -> context file, occurrence file and
    meta. `limit` caps the tracelb tests read (in archive order, one process)."""
    base = trace_base("mlab")
    items = [(i, str(path), vantage_id(machine, site))
             for i, (path, machine, site) in enumerate(files)]
    tmp_context = context.with_name(context.name + ".part")
    tmp_occurrences = occurrences.with_name(occurrences.name + ".part")
    totals: Counter = Counter()
    started = time.monotonic()
    with open(tmp_context, "wb") as fc, open(tmp_occurrences, "wb") as fo:
        fc.write(gzip.compress((CONTEXT_HEADER + "\n").encode("utf-8")))
        fo.write(gzip.compress((OCCURRENCE_HEADER + "\n").encode("utf-8")))
        if limit:
            results = [_convert_archives((items, base, limit))]
            pool = None
        else:
            tasks = [(items[i:i + ARCHIVES_PER_TASK], base, 0)
                     for i in range(0, len(items), ARCHIVES_PER_TASK)]
            pool = ProcessPoolExecutor(max_workers=settings.MLAB_WORKERS)
            results = pool.map(_convert_archives, tasks)
        try:
            for j, (context_gz, occurrences_gz, counts) in enumerate(results, 1):
                fc.write(context_gz)
                fo.write(occurrences_gz)
                totals.update(counts)
                if pool is not None and j % 20 == 0:
                    log(f"      {j} chunks · {totals['tracelb']:,} tests · "
                        f"{totals['links']:,} links "
                        f"({time.monotonic() - started:,.0f}s)")
        finally:
            if pool is not None:
                pool.shutdown()
    tmp_context.replace(context)
    tmp_occurrences.replace(occurrences)
    meta = {"version": CONTEXT_VERSION, "builder": "mlab-python", "limit": limit,
            "archives": totals["archives"], "tests": totals["tests"],
            "cached": totals["cached"], "no_tracelb": totals["no_tracelb"],
            "bad_archive": totals["bad_archive"],
            "measurements": totals["tracelb"],
            "traces": totals["tracelb"],            # measurements, like Atlas
            "link_traces": totals["links"],         # trace ids in the context file
            "hop_slots": totals["node_occ"],        # (test, ip) occurrences
            "raw_lines": totals["tests"], "no_reply": 0,
            "rows": 2 * totals["links"], "multi_ip_slots": 0,
            "reached_traces": totals["reached"],
            "seconds": round(time.monotonic() - started)}
    # the meta file is written last: it marks a complete build
    Path(str(context) + ".meta.json").write_text(
        json.dumps(meta, indent=2, sort_keys=True), encoding="utf-8")
    log(f"    [mlab] context: {meta['archives']:,} archives · "
        f"{meta['tests']:,} tests ({meta['cached']:,} cached skipped) · "
        f"{meta['traces']:,} tracelb -> {meta['link_traces']:,} link "
        f"traces in {meta['seconds']}s -> {context.name}")
    return meta


def _site_coordinates(offline: bool) -> dict[str, tuple[float, float]]:
    from .. import download
    path = None
    if not offline:
        try:
            path = download.fetch_mlab_sites()
        except (urllib.error.URLError, OSError) as e:
            log(f"    [mlab] siteinfo unreachable ({e}) — newest local copy")
    if path is None:
        found = sorted(download.dump_folder("mlab").glob("sites.*.json"))
        path = found[-1] if found else None
    if path is None:
        return {}
    out = {}
    for site in json.loads(path.read_text(encoding="utf-8")):
        if site.get("site") and site.get("latitude") is not None \
                and site.get("longitude") is not None:
            out[site["site"]] = (float(site["latitude"]), float(site["longitude"]))
    return out


def prepare(limit: int = 0, offline: bool = False, pin=None,
            fresh: bool = False) -> Part:
    from .. import download
    root = download.dump_folder("mlab")
    if pin:
        manifest, obtained = Path(pin), "pinned"
    elif offline:
        found = sorted(root.glob("window_*.csv"))
        if not found:
            raise SystemExit("[mlab] offline, and no local window manifest "
                             "(python -m dcgeo2 fetch mlab)")
        manifest, obtained = found[-1], "local"
    else:
        local_names = {p.name for p in root.glob("window_*.csv")}
        manifest = download.fetch_mlab()
        obtained = "local" if manifest.name in local_names else "fetched"

    files, failed, missing = [], 0, 0
    with open(manifest, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            path = manifest.parent / r["path"]
            m = ARCHIVE_NAME.search(path.name)
            if r["status"] != "ok":
                failed += 1
            elif not m or not path.exists():
                missing += 1
            else:
                files.append((path, m.group(1), m.group(2)))
    if failed or missing:
        log(f"    [mlab] {failed:,} archives failed to download, "
            f"{missing:,} missing on disk — left out")
    if not files:
        raise SystemExit(f"[mlab] no readable archive in {manifest.name}")

    start_text, end_text = manifest.stem.removeprefix("window_").split("_")
    start = datetime.strptime(start_text, "%Y%m%dT%H")
    end = datetime.strptime(end_text, "%Y%m%dT%H")
    label = f"mlab-{start_text}-{end_text}"
    settings.CONTEXT.mkdir(parents=True, exist_ok=True)
    stem = settings.CONTEXT / f"{label}{limit_tag(limit)}"
    context = Path(f"{stem}.context.tsv.gz")
    occurrences = Path(f"{stem}.occ.tsv.gz")
    meta = read_meta(context)
    if fresh or meta is None or meta.get("version") != CONTEXT_VERSION \
            or not context.exists() or not occurrences.exists():
        meta = build_context(files, context, occurrences, limit)

    coordinates = _site_coordinates(offline)
    if not coordinates:
        log("    [mlab] no M-Lab site list on disk or online — M-Lab "
            "vantages get no coordinates, their hops no disk")
    vantages, unplaced = {}, set()
    for _path, machine, site in files:
        if site in coordinates:
            vantages[vantage_id(machine, site)] = coordinates[site]
        else:
            unplaced.add(site)
    if unplaced and coordinates:
        log(f"    [mlab] {len(unplaced)} site(s) without coordinates, their "
            f"hops get no disk: {', '.join(sorted(unplaced)[:8])}")
    hours = int((end - start).total_seconds() // 3600)
    window = f"{start:%Y-%m-%d %H:00} -> {end:%Y-%m-%d %H:00} UTC ({hours} h)"
    return Part("mlab", label, f"{end - timedelta(hours=1):%Y-%m-%d}", window,
                obtained, len(files), context, meta, vantages,
                occurrences=occurrences)
