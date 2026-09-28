"""M-Lab as a traceroute source: a window of scamper1 archives -> one part.

scamper1 is the traceroute every M-Lab server runs back toward each NDT
client, in scamper's tracelb (MDA) form: a graph of nodes and links, not one
path. Each test becomes ONE 2-HOP TRACE PER LINK (parent, child) — the retro
runs' transcoding (commit 883bdf7) — so every branch edge lands in the
adjacency store: the parent's rtt is its minimum inbound reply, the child's
the link's minimum reply. Edge counts are right as they are (a link occurs
once per test); NODE counts are not: a mid-path router sits in two or more
link traces of one test. So the part also writes an OCCURRENCE FILE,
<label>.occ.tsv.gz (ip, tests - rows), which graph.load applies: an M-Lab
node's `appearances` = the tests it was seen in, as an Atlas node's = the
traceroute hop slots it was seen in. Likewise the part's `traces` count is
tests; `link_traces` is how many trace_ids the context file holds.

Measured on 60 archives of 2026-09-14: 83% of tests are CachedResult copies
of another test's trace (skipped), the rest carry a median 6 links. Plain
stdlib parsing (tarfile + json, both C underneath) converts an hour of
archives in ~22 s in a process pool — no helper image needed at this size.

Vantages: every server is a pseudo-probe standing at its site (M-Lab
siteinfo coordinates), numbered VANTAGE_BASE + a code built from the site
and machine names — stable from run to run, never an Atlas probe id.
"""
from __future__ import annotations

import csv
import gzip
import json
import re
import sys
import tarfile
import time
import urllib.error
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from ...core import config
from .. import atlas, fetch
from . import VANTAGE_BASE, Part, trace_base

_MACHINE = re.compile(r"-scamper1-(mlab\d+)-([a-z]{3}[0-9a-z]*)-")
PER_ARCHIVE = 10 ** 6        # trace_id room per archive (a day: ~3k each)
_CHUNK = 64                  # archives per pool task
_VERSION = 2                 # 2: occurrence file + traces = tests
OCC_HEADER = "#dcgeo-occ v1\tip\tdelta"


def _log(msg):
    print(msg, file=sys.stderr, flush=True)


def vantage_id(machine: str, site: str) -> int:
    """mlab2 + prg03 -> a stable pseudo-probe id above VANTAGE_BASE."""
    letters = ((ord(site[0]) - 97) * 26 + ord(site[1]) - 97) * 26 \
        + ord(site[2]) - 97
    rest = int(site[3:5] or "0", 36)
    return VANTAGE_BASE + (letters * 1296 + rest) * 10 \
        + int(machine[4:] or 0) % 10


def _rtt(r) -> str:
    """Rust f64 Display, like the Atlas builder: 34, not 34.0."""
    if r is None:
        return ""
    s = repr(float(r))
    return s[:-2] if s.endswith(".0") else s


def _emit(rec: dict, prb: int, tid0: int,
          out: list) -> tuple[int, bool, dict[str, int]]:
    """One tracelb record -> 2-hop rows, one trace per link.
    Returns (links written, destination reached, rows written per IP)."""
    dst = rec.get("dst") or ""
    best_in: dict[str, float] = {}
    links = []                  # (parent, parent q_ttl, child, child ttl, rtt)
    addrs = set()
    for node in rec.get("nodes") or []:
        pa = node.get("addr")
        if not pa or pa == "*":          # "*" = a hop that never answered
            continue
        addrs.add(pa)
        qttl = node.get("q_ttl")
        for linkset in node.get("links") or []:
            for lk in linkset or []:
                ca = lk.get("addr")
                if not ca or ca == "*":
                    continue
                addrs.add(ca)
                rtts, cttl = [], None
                for pr in lk.get("probes") or []:
                    t = pr.get("ttl")
                    if isinstance(t, int):
                        cttl = t if cttl is None else min(cttl, t)
                    for rp in pr.get("replies") or []:
                        r = rp.get("rtt")
                        if isinstance(r, (int, float)):
                            rtts.append(float(r))
                crtt = min(rtts) if rtts else None
                if crtt is not None and crtt < best_in.get(ca, float("inf")):
                    best_in[ca] = crtt
                links.append((pa, qttl, ca, cttl, crtt))
    reached = dst in addrs
    r8 = int(reached)
    rows_by_ip: dict[str, int] = {}
    n = 0
    for pa, qttl, ca, cttl, crtt in links:
        if pa == ca:
            continue
        hop = cttl if isinstance(cttl, int) and cttl > 1 else (
            qttl + 1 if isinstance(qttl, int) else 2)
        tid = tid0 + n
        out.append(f"{tid}\t0\t{prb}\t{dst}\t{r8}\t{hop - 1}\t{pa}\t"
                   f"{_rtt(best_in.get(pa))}\t1\t0\n")
        out.append(f"{tid}\t0\t{prb}\t{dst}\t{r8}\t{hop}\t{ca}\t"
                   f"{_rtt(crtt)}\t1\t0\n")
        rows_by_ip[pa] = rows_by_ip.get(pa, 0) + 1
        rows_by_ip[ca] = rows_by_ip.get(ca, 0) + 1
        n += 1
    return n, reached, rows_by_ip


def _convert(task) -> tuple[bytes, bytes, dict]:
    """A chunk of archives -> a gzip member of context rows, a gzip member
    of occurrence corrections (ip, tests - rows; only where they differ),
    and counts. Runs in a worker; trace_ids come from the archive index, so
    the output does not depend on how the work was split."""
    items, base, limit = task
    st: Counter = Counter()
    out: list[str] = []
    delta: dict[str, int] = {}
    for idx, path, prb in items:
        if limit and st["tracelb"] >= limit:
            break
        tid0 = base + idx * PER_ARCHIVE
        k = 0
        st["archives"] += 1
        try:
            with tarfile.open(path, "r:gz") as tf:
                for m in tf:
                    if not m.isfile() or not m.name.endswith(".jsonl"):
                        continue
                    lines = tf.extractfile(m).read().splitlines()
                    st["tests"] += 1
                    try:
                        meta = json.loads(lines[0]) if lines else {}
                    except json.JSONDecodeError:
                        meta = {}
                    if meta.get("CachedResult"):
                        st["cached"] += 1
                        continue
                    rec = None
                    for ln in lines[1:]:
                        if b'"type":"tracelb"' in ln[:60]:
                            try:
                                rec = json.loads(ln)
                            except json.JSONDecodeError:
                                pass
                            break
                    if rec is None:
                        st["no_tracelb"] += 1
                        continue
                    n, reached, rows_by_ip = _emit(rec, prb, tid0 + k, out)
                    k += n
                    st["tracelb"] += 1
                    st["links"] += n
                    st["node_occ"] += len(rows_by_ip)
                    st["reached"] += int(reached)
                    for ip, r in rows_by_ip.items():
                        if r != 1:
                            delta[ip] = delta.get(ip, 0) + 1 - r
                    if k >= PER_ARCHIVE:
                        raise OverflowError(f"{path}: over {PER_ARCHIVE} links")
                    if limit and st["tracelb"] >= limit:
                        break
        except (OSError, EOFError, tarfile.TarError) as e:
            st["bad_archive"] += 1
            _log(f"    [mlab] unreadable archive {Path(path).name}: {e}")
    occ = "".join(f"{ip}\t{d}\n" for ip, d in delta.items() if d)
    return (gzip.compress("".join(out).encode("utf-8"), compresslevel=3),
            gzip.compress(occ.encode("utf-8"), compresslevel=3), dict(st))


def build_context(files: list[tuple[Path, str, str]], ctx: Path, occ: Path,
                  limit: int = 0) -> dict:
    """Archives (path, machine, site) -> the part's context file, its
    occurrence file and meta. `limit` caps the tracelb tests read (in
    archive order, one process)."""
    base = trace_base("mlab")
    items = [(i, str(p), vantage_id(machine, site))
             for i, (p, machine, site) in enumerate(files)]
    tmp_ctx = ctx.with_name(ctx.name + ".part")
    tmp_occ = occ.with_name(occ.name + ".part")
    tot: Counter = Counter()
    t0 = time.monotonic()
    with open(tmp_ctx, "wb") as fc, open(tmp_occ, "wb") as fo:
        fc.write(gzip.compress((atlas.CTX_HEADER + "\n").encode("utf-8")))
        fo.write(gzip.compress((OCC_HEADER + "\n").encode("utf-8")))
        if limit:
            results = [_convert((items, base, limit))]
            pool = None
        else:
            tasks = [(items[i:i + _CHUNK], base, 0)
                     for i in range(0, len(items), _CHUNK)]
            pool = ProcessPoolExecutor(max_workers=config.MLAB_WORKERS)
            results = pool.map(_convert, tasks)
        try:
            for j, (gz_ctx, gz_occ, st) in enumerate(results, 1):
                fc.write(gz_ctx)
                fo.write(gz_occ)
                tot.update(st)
                if pool is not None and j % 20 == 0:
                    _log(f"      {j} chunks · {tot['tracelb']:,} tests · "
                         f"{tot['links']:,} links "
                         f"({time.monotonic() - t0:,.0f}s)")
        finally:
            if pool is not None:
                pool.shutdown()
    tmp_ctx.replace(ctx)
    tmp_occ.replace(occ)
    meta = {"version": _VERSION, "builder": "mlab-python", "limit": limit,
            "archives": tot["archives"], "tests": tot["tests"],
            "cached": tot["cached"], "no_tracelb": tot["no_tracelb"],
            "bad_archive": tot["bad_archive"],
            "measurements": tot["tracelb"],
            "traces": tot["tracelb"],           # measurements, like Atlas
            "link_traces": tot["links"],        # trace_ids in the context file
            "hop_slots": tot["node_occ"],       # (test, ip) occurrences
            "raw_lines": tot["tests"], "no_reply": 0,
            "rows": 2 * tot["links"], "multi_ip_slots": 0,
            "reached_traces": tot["reached"],
            "seconds": round(time.monotonic() - t0)}
    # the meta is written last: its presence marks a complete build
    Path(str(ctx) + ".meta.json").write_text(
        json.dumps(meta, indent=2, sort_keys=True), encoding="utf-8")
    _log(f"    [mlab] context: {meta['archives']:,} archives · "
         f"{meta['tests']:,} tests ({meta['cached']:,} cached skipped) · "
         f"{meta['traces']:,} tracelb -> {meta['link_traces']:,} link "
         f"traces in {meta['seconds']}s -> {ctx.name}")
    return meta


def _site_coords(offline: bool) -> dict[str, tuple[float, float]]:
    path = None
    if not offline:
        try:
            path = fetch.fetch_mlab_sites()
        except (urllib.error.URLError, OSError) as e:
            _log(f"    [mlab] siteinfo unreachable ({e}) — newest local copy")
    if path is None:
        found = sorted(fetch.dest("mlab").glob("sites.*.json"))
        path = found[-1] if found else None
    if path is None:
        return {}
    out = {}
    for s in json.loads(path.read_text(encoding="utf-8")):
        if s.get("site") and s.get("latitude") is not None \
                and s.get("longitude") is not None:
            out[s["site"]] = (float(s["latitude"]), float(s["longitude"]))
    return out


def prepare(limit: int = 0, offline: bool = False, pin=None,
            fresh: bool = False) -> Part:
    root = fetch.dest("mlab")
    if pin:
        manifest, obtained = Path(pin), "pinned"
    elif offline:
        found = sorted(root.glob("window_*.csv"))
        if not found:
            raise SystemExit("[mlab] offline, and no local window manifest "
                             "(python -m dcgeo fetch mlab)")
        manifest, obtained = found[-1], "local"
    else:
        had = {p.name for p in root.glob("window_*.csv")}
        manifest = fetch.fetch_mlab()
        obtained = "local" if manifest.name in had else "fetched"

    files, failed, missing = [], 0, 0
    with open(manifest, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            p = manifest.parent / r["path"]
            m = _MACHINE.search(p.name)
            if r["status"] != "ok":
                failed += 1
            elif not m or not p.exists():
                missing += 1
            else:
                files.append((p, m.group(1), m.group(2)))
    if failed or missing:
        _log(f"    [mlab] {failed:,} archives failed to download, "
             f"{missing:,} missing on disk — left out")
    if not files:
        raise SystemExit(f"[mlab] no readable archive in {manifest.name}")

    start_s, end_s = manifest.stem.removeprefix("window_").split("_")
    start = datetime.strptime(start_s, "%Y%m%dT%H")
    end = datetime.strptime(end_s, "%Y%m%dT%H")
    label = f"mlab-{start_s}-{end_s}"
    config.CONTEXT.mkdir(parents=True, exist_ok=True)
    stem = config.CONTEXT / f"{label}{atlas._tag(limit)}"
    ctx = Path(f"{stem}.context.tsv.gz")
    occ = Path(f"{stem}.occ.tsv.gz")
    meta = atlas.context_meta(ctx)
    if fresh or meta is None or meta.get("version") != _VERSION \
            or not ctx.exists() or not occ.exists():
        meta = build_context(files, ctx, occ, limit)

    coords = _site_coords(offline)
    if not coords:
        _log("    [mlab] no M-Lab site list on disk or online — M-Lab "
             "vantages get no coordinates, their hops no disk")
    vantages, unplaced = {}, set()
    for _p, machine, site in files:
        if site in coords:
            vantages[vantage_id(machine, site)] = coords[site]
        else:
            unplaced.add(site)
    if unplaced and coords:
        _log(f"    [mlab] {len(unplaced)} site(s) without coordinates, their "
             f"hops get no disk: {', '.join(sorted(unplaced)[:8])}")
    hours = int((end - start).total_seconds() // 3600)
    window = f"{start:%Y-%m-%d %H:00} -> {end:%Y-%m-%d %H:00} UTC ({hours} h)"
    return Part("mlab", label, f"{end - timedelta(hours=1):%Y-%m-%d}",
                window, obtained, len(files), ctx, meta, vantages, occ=occ)
