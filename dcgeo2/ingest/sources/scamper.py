"""Our own scamper campaign: a folder of warts files -> one context part.

`sc_warts2json` from the scamper-bp Docker image (docker/scamper/) reads
the binary warts files; there is no Python fallback, so this source needs
Docker. Each trace becomes one row per TTL up to the last reply, with
silent TTLs as empty rows (the campaign sends one probe per hop).

The campaign machine is one vantage point at settings.SCAMPER_VANTAGE_*.

Input: `pin` is a folder of *.warts or one file; otherwise the newest
folder under dumps/scamper/ that contains warts files.
"""
from __future__ import annotations

import gzip
import hashlib
import ipaddress
import json
import subprocess
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from ... import settings
from ...text import log
from ..context_files import CONTEXT_HEADER, limit_tag, read_meta, rtt_text
from . import VANTAGE_BASE, Part, trace_base

CONTEXT_VERSION = 1
SCAMPER_VANTAGE_BASE = VANTAGE_BASE * 100        # above every M-Lab id
WARTS_TO_JSON = ["docker", "run", "--rm", "-i", "scamper-bp", "sc_warts2json"]
TRACES_PER_FILE = 10 ** 7


def vantage_id(source_address: str) -> int:
    try:
        return SCAMPER_VANTAGE_BASE + int(ipaddress.ip_address(source_address)) % 10 ** 8
    except ValueError:
        return SCAMPER_VANTAGE_BASE


def _traces(warts: Path):
    with open(warts, "rb") as fh:
        result = subprocess.run(WARTS_TO_JSON, stdin=fh, capture_output=True,
                                check=True)
    for line in result.stdout.decode("utf-8", "replace").splitlines():
        record = json.loads(line)
        if record.get("type") == "trace":
            yield record


def _convert_file(task) -> tuple[bytes, dict]:
    """One warts file -> a gzip member of context rows and counts."""
    path, first_trace_id, cap = task
    rows, counts = [], Counter()
    for n, record in enumerate(_traces(Path(path))):
        if cap and n >= cap:
            break
        dst = record.get("dst") or ""
        by_ttl: dict[int, tuple[str, object]] = {}
        for hop in record.get("hops") or []:
            by_ttl.setdefault(hop["probe_ttl"], (hop.get("addr") or "", hop.get("rtt")))
        reached = any(address == dst for address, _rtt in by_ttl.values())
        probe = vantage_id(record.get("src") or "")
        trace_id = first_trace_id + n
        for ttl in range(1, max(by_ttl, default=0) + 1):
            address, rtt = by_ttl.get(ttl, ("", None))
            rows.append(f"{trace_id}\t0\t{probe}\t{dst}\t{int(reached)}\t{ttl}\t"
                        f"{address}\t{rtt_text(rtt) if address else ''}\t"
                        f"{1 if address else 0}\t0\n")
            counts["hop_slots"] += 1
            counts["no_reply"] += not address
        counts["traces"] += 1
        counts["reached"] += reached
        counts["stop:" + (record.get("stop_reason") or "?")] += 1
        if n == 0:
            counts["first_start"] = int((record.get("start") or {}).get("sec") or 0)
            counts["src:" + (record.get("src") or "")] += 1
    return gzip.compress("".join(rows).encode("utf-8")), dict(counts)


def _input_files(pin) -> tuple[list[Path], str]:
    if pin:
        path = Path(pin)
        return (sorted(path.glob("*.warts")) if path.is_dir() else [path]), "pinned"
    root = settings.DUMPS / "scamper"
    folders = sorted((d for d in root.glob("*")
                      if d.is_dir() and any(d.rglob("*.warts"))),
                     key=lambda d: d.name) if root.exists() else []
    if not folders:
        raise SystemExit("[scamper] no warts folder under dumps/scamper/ "
                         "— pin one (run --pin scamper=<dir>)")
    return sorted(folders[-1].rglob("*.warts")), "local"


def _build(files: list[Path], context: Path, limit: int, signature: str) -> dict:
    base = trace_base("scamper")
    tasks = [(str(f), base + i * TRACES_PER_FILE, limit)
             for i, f in enumerate(files)]
    tmp = context.with_name(context.name + ".part")
    totals: Counter = Counter()
    started = time.monotonic()
    starts = []
    with open(tmp, "wb") as fc, ProcessPoolExecutor(max_workers=4) as pool:
        fc.write(gzip.compress((CONTEXT_HEADER + "\n").encode("utf-8")))
        for member, counts in pool.map(_convert_file, tasks):
            fc.write(member)
            starts.append(counts.pop("first_start", 0))
            totals.update(counts)
    tmp.replace(context)
    first_start = min(s for s in starts if s) if any(starts) else 0
    meta = {"version": CONTEXT_VERSION, "builder": "scamper-sc_warts2json",
            "limit": limit, "inputs_sig": signature, "files": len(files),
            "traces": totals["traces"], "raw_lines": totals["traces"],
            "hop_slots": totals["hop_slots"], "no_reply": totals["no_reply"],
            "rows": totals["hop_slots"], "multi_ip_slots": 0,
            "reached_traces": totals["reached"],
            "stop_reasons": {k[5:]: v for k, v in totals.items()
                             if k.startswith("stop:")},
            "sources": sorted(k[4:] for k in totals if k.startswith("src:")),
            "window": (datetime.fromtimestamp(first_start, timezone.utc)
                       .strftime("from %Y-%m-%d %H:%M UTC")
                       if first_start else "unknown"),
            "seconds": round(time.monotonic() - started)}
    # the meta file is written last: it marks a complete build
    Path(str(context) + ".meta.json").write_text(
        json.dumps(meta, indent=2, sort_keys=True), encoding="utf-8")
    log(f"    [scamper] context: {meta['files']:,} warts files · "
        f"{meta['traces']:,} traces ({meta['reached_traces']:,} reached "
        f"the destination) in {meta['seconds']}s -> {context.name}")
    return meta


def prepare(limit: int = 0, offline: bool = False, pin=None,
            fresh: bool = False) -> Part:
    files, obtained = _input_files(pin)
    if not files:
        raise SystemExit(f"[scamper] no *.warts in {pin}")
    if limit:
        files = files[:1]
    # the label names the campaign: the date and source address of its first trace
    first = next(_traces(files[0]))
    source_address = first.get("src") or "unknown"
    start = int((first.get("start") or {}).get("sec") or 0)
    day = datetime.fromtimestamp(start, timezone.utc)
    label = (f"scamper-{day:%Y%m%d}-"
             f"{source_address.replace('.', '-').replace(':', '-')}")
    signature = hashlib.sha256("".join(
        f"{f.name}:{f.stat().st_size}" for f in files).encode()).hexdigest()[:16]

    settings.CONTEXT.mkdir(parents=True, exist_ok=True)
    context = Path(f"{settings.CONTEXT / label}{limit_tag(limit)}.context.tsv.gz")
    meta = read_meta(context)
    if (fresh or meta is None or meta.get("version") != CONTEXT_VERSION
            or meta.get("inputs_sig") != signature or not context.exists()):
        meta = _build(files, context, limit, signature)
    lat, lon = settings.SCAMPER_VANTAGE_LAT, settings.SCAMPER_VANTAGE_LON
    vantages = {vantage_id(s): (lat, lon)
                for s in meta.get("sources") or [source_address]}
    return Part("scamper", label, f"{day:%Y-%m-%d}",
                f"{meta['window']} · vantage {source_address} at {lat:.4f}, {lon:.4f}",
                obtained, len(files), context, meta, vantages)
