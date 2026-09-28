"""Our own scamper campaign as a traceroute source: warts files -> one part.

A campaign machine (campaign/trace_campaign.py) probes a target list with
scamper and keeps one warts file per chunk of targets. `sc_warts2json` in
the scamper-bp image reads them (utils/scamper/); each trace becomes the
Atlas-shaped rows: one row per TTL up to the last reply, a silent TTL as an
empty row, the destination's echo reply as a hop row at its TTL, as Atlas
has it. One reply per TTL: the campaign probes once per hop (-q 1).

The campaign machine is ONE vantage: a pseudo-probe numbered above the
M-Lab block (SCAMPER_VANTAGE_BASE + the source address) at
config.SCAMPER_VANTAGE_LAT/LON, so every hop gets a path disk around it.

Input: `pin` = a directory of *.warts (or one file). Without a pin, the
newest directory under dumps/scamper/ that holds warts files. There is no
fetch: the campaign data is ours and lives where it was pulled to.
"""
from __future__ import annotations

import gzip
import hashlib
import ipaddress
import json
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from ...core import config
from .. import atlas
from . import VANTAGE_BASE, Part, trace_base

_VERSION = 1
SCAMPER_VANTAGE_BASE = VANTAGE_BASE * 100      # above every M-Lab id
_IMAGE = ["docker", "run", "--rm", "-i", "scamper-bp", "sc_warts2json"]


def _log(msg):
    print(msg, file=sys.stderr, flush=True)


def vantage_id(src: str) -> int:
    try:
        return SCAMPER_VANTAGE_BASE + int(ipaddress.ip_address(src)) % 10 ** 8
    except ValueError:
        return SCAMPER_VANTAGE_BASE


def _rtt(r) -> str:
    """Rust f64 Display, like the Atlas builder: 34, not 34.0."""
    if r is None:
        return ""
    s = repr(float(r))
    return s[:-2] if s.endswith(".0") else s


def _traces(warts: Path):
    with open(warts, "rb") as fh:
        p = subprocess.run(_IMAGE, stdin=fh, capture_output=True, check=True)
    for line in p.stdout.decode("utf-8", "replace").splitlines():
        rec = json.loads(line)
        if rec.get("type") == "trace":
            yield rec


def _convert(task) -> tuple[bytes, dict]:
    """One warts file -> gzip member of context rows + counts."""
    idx, path, tid0, cap = task
    out, st = [], Counter()
    for n, rec in enumerate(_traces(Path(path))):
        if cap and n >= cap:
            break
        dst = rec.get("dst") or ""
        by_ttl: dict[int, tuple[str, object]] = {}
        for h in rec.get("hops") or []:
            by_ttl.setdefault(h["probe_ttl"], (h.get("addr") or "", h.get("rtt")))
        reached = any(a == dst for a, _r in by_ttl.values())
        prb = vantage_id(rec.get("src") or "")
        tid = tid0 + n
        for ttl in range(1, max(by_ttl, default=0) + 1):
            addr, rtt = by_ttl.get(ttl, ("", None))
            out.append(f"{tid}\t0\t{prb}\t{dst}\t{int(reached)}\t{ttl}\t{addr}\t"
                       f"{_rtt(rtt) if addr else ''}\t{1 if addr else 0}\t0\n")
            st["hop_slots"] += 1
            st["no_reply"] += not addr
        st["traces"] += 1
        st["reached"] += reached
        st["stop:" + (rec.get("stop_reason") or "?")] += 1
        if n == 0:
            st["first_start"] = int((rec.get("start") or {}).get("sec") or 0)
            st["src:" + (rec.get("src") or "")] += 1
    return gzip.compress("".join(out).encode("utf-8")), dict(st)


def _inputs(pin) -> tuple[list[Path], str]:
    if pin:
        p = Path(pin)
        files = sorted(p.glob("*.warts")) if p.is_dir() else [p]
        return files, "pinned"
    root = config.DUMPS / "scamper"
    dirs = sorted((d for d in root.glob("*") if d.is_dir()
                   and any(d.rglob("*.warts"))), key=lambda d: d.name) \
        if root.exists() else []
    if not dirs:
        raise SystemExit("[scamper] no warts directory under dumps/scamper/ "
                         "— pin one (run --pin scamper=<dir>)")
    return sorted(dirs[-1].rglob("*.warts")), "local"


def prepare(limit: int = 0, offline: bool = False, pin=None,
            fresh: bool = False) -> Part:
    files, obtained = _inputs(pin)
    if not files:
        raise SystemExit(f"[scamper] no *.warts in {pin}")
    if limit:
        files = files[:1]
    # the label names the campaign, not the folder: its date + source address
    first = next(_traces(files[0]))
    src = first.get("src") or "unknown"
    t0s = int((first.get("start") or {}).get("sec") or 0)
    day = datetime.fromtimestamp(t0s, timezone.utc)
    label = f"scamper-{day:%Y%m%d}-{src.replace('.', '-').replace(':', '-')}"
    sig = hashlib.sha256("".join(
        f"{f.name}:{f.stat().st_size}" for f in files).encode()).hexdigest()[:16]

    config.CONTEXT.mkdir(parents=True, exist_ok=True)
    ctx = Path(f"{config.CONTEXT / label}{atlas._tag(limit)}.context.tsv.gz")
    meta = atlas.context_meta(ctx)
    if (fresh or meta is None or meta.get("version") != _VERSION
            or meta.get("inputs_sig") != sig or not ctx.exists()):
        meta = _build(files, ctx, limit, sig)
    lat, lon = config.SCAMPER_VANTAGE_LAT, config.SCAMPER_VANTAGE_LON
    vantages = {vantage_id(s): (lat, lon) for s in meta.get("sources") or [src]}
    return Part("scamper", label, f"{day:%Y-%m-%d}",
                f"{meta['window']} · vantage {src} at {lat:.4f}, {lon:.4f}",
                obtained, len(files), ctx, meta, vantages)


def _build(files: list[Path], ctx: Path, limit: int, sig: str) -> dict:
    base = trace_base("scamper")
    tasks = [(i, str(f), base + i * 10 ** 7, limit) for i, f in enumerate(files)]
    tmp = ctx.with_name(ctx.name + ".part")
    tot: Counter = Counter()
    t0 = time.monotonic()
    starts = []
    with open(tmp, "wb") as fc, ProcessPoolExecutor(max_workers=4) as pool:
        fc.write(gzip.compress((atlas.CTX_HEADER + "\n").encode("utf-8")))
        for gz, st in pool.map(_convert, tasks):
            fc.write(gz)
            starts.append(st.pop("first_start", 0))
            tot.update(st)
    tmp.replace(ctx)
    t_first = min(s for s in starts if s) if any(starts) else 0
    meta = {"version": _VERSION, "builder": "scamper-sc_warts2json",
            "limit": limit, "inputs_sig": sig, "files": len(files),
            "traces": tot["traces"], "raw_lines": tot["traces"],
            "hop_slots": tot["hop_slots"], "no_reply": tot["no_reply"],
            "rows": tot["hop_slots"], "multi_ip_slots": 0,
            "reached_traces": tot["reached"],
            "stop_reasons": {k[5:]: v for k, v in tot.items()
                             if k.startswith("stop:")},
            "sources": sorted(k[4:] for k in tot if k.startswith("src:")),
            "window": (datetime.fromtimestamp(t_first, timezone.utc)
                       .strftime("from %Y-%m-%d %H:%M UTC")
                       if t_first else "unknown"),
            "seconds": round(time.monotonic() - t0)}
    # the meta is written last: its presence marks a complete build
    Path(str(ctx) + ".meta.json").write_text(
        json.dumps(meta, indent=2, sort_keys=True), encoding="utf-8")
    _log(f"    [scamper] context: {meta['files']:,} warts files · "
         f"{meta['traces']:,} traces ({meta['reached_traces']:,} reached "
         f"the destination) in {meta['seconds']}s -> {ctx.name}")
    return meta
