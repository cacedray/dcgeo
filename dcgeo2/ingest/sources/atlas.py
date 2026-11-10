"""RIPE Atlas: one hourly traceroute dump -> one context part.

Atlas is source slot 0: its trace ids are the dump's line numbers and an
Atlas-only trace set is labelled with the dump's name. Probe coordinates
come from the RIPE probe archive (ingest/probe_disks.py).
"""
from __future__ import annotations

import bz2
import gzip
import json
import re
import time
from pathlib import Path

from ... import settings
from ...text import log
from .. import dump_files, parser_tool
from ..context_files import CONTEXT_HEADER, limit_tag, read_meta, rtt_text
from . import Part


def context_path(dump: Path, limit: int = 0) -> Path:
    stem = Path(dump).stem.replace(".bz2", "")
    return settings.CONTEXT / f"{stem}{limit_tag(limit)}.context.tsv.gz"


def _build_with_tool(dump: Path, context: Path, limit: int) -> bool:
    dump = Path(dump).resolve()
    out_dir = context.parent.resolve()
    default = ["docker", "run", "--rm", "-v", f"{dump.parent}:/data:ro",
               "-v", f"{out_dir}:/out", parser_tool.IMAGE, "context",
               f"/data/{dump.name}", "--out", f"/out/{context.name}"]
    if limit:
        default += ["--limit", str(limit)]
    cmd = parser_tool.command("DCGEO_CONTEXT_CMD", default, dir=dump.parent,
                              name=dump.name, out_dir=out_dir,
                              out_name=context.name, limit=limit)
    result = parser_tool.run(cmd)
    if result is None:
        return False
    if result.returncode != 0 or not context.exists():
        if result.stderr:
            log(f"    context tool failed:\n{result.stderr[-1500:]}")
        return False
    for line in (result.stderr or "").strip().splitlines()[-1:]:
        log(f"    {line}")
    return True


def _build_in_python(dump: Path, context: Path, limit: int) -> None:
    """The same rows as the Rust context mode, in one gzip member. Slow on
    a full dump; fine for partial runs and machines without Docker."""
    stats = {"raw_lines": 0, "traces": 0, "hop_slots": 0, "no_reply": 0,
             "rows": 0, "multi_ip_slots": 0, "reached_traces": 0}
    with bz2.open(dump, "rt", encoding="utf-8") as fh, \
            gzip.open(context, "wt", encoding="utf-8", newline="\n") as out:
        out.write(CONTEXT_HEADER + "\n")
        for line_no, line in enumerate(fh, 1):
            if limit and line_no > limit:
                break
            line = line.strip()
            if not line:
                continue
            stats["raw_lines"] += 1
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            stats["traces"] += 1
            dst = record.get("dst_addr") or ""
            reached = bool(record.get("destination_ip_responded"))
            slots = []
            for i, hop_entry in enumerate(record.get("result", [])):
                replies: list[list] = []          # [ip, min rtt, n replies]
                mpls = False
                for reply in hop_entry.get("result", []):
                    ext = reply.get("icmpext")
                    if isinstance(ext, dict) and any(
                            "mpls" in (o or {}) for o in ext.get("obj", [])):
                        mpls = True
                    sender = reply.get("from")
                    if not sender:
                        continue
                    if dst and sender == dst:
                        reached = True
                    rtt = reply.get("rtt")
                    for entry in replies:
                        if entry[0] == sender:
                            entry[2] += 1
                            if rtt is not None and (entry[1] is None or rtt < entry[1]):
                                entry[1] = rtt
                            break
                    else:
                        replies.append([sender, rtt, 1])
                hop = hop_entry.get("hop")
                slots.append((hop if isinstance(hop, int) else i + 1, mpls, replies))
            slots.sort(key=lambda s: s[0])
            if reached:
                stats["reached_traces"] += 1
            msm = record.get("msm_id")
            prb = record.get("prb_id")
            msm = "" if msm is None else msm
            prb = "" if prb is None else prb
            reached_flag = int(reached)
            for hop, mpls, replies in slots:
                stats["hop_slots"] += 1
                mpls_flag = int(mpls)
                prefix = f"{line_no}\t{msm}\t{prb}\t{dst}\t{reached_flag}\t{hop}"
                if not replies:
                    stats["no_reply"] += 1
                    stats["rows"] += 1
                    out.write(f"{prefix}\t\t\t0\t{mpls_flag}\n")
                    continue
                if len(replies) > 1:
                    stats["multi_ip_slots"] += 1
                for ip, rtt, n in replies:
                    stats["rows"] += 1
                    out.write(f"{prefix}\t{ip}\t{rtt_text(rtt)}\t{n}\t{mpls_flag}\n")
    meta = {"version": 1, "dump": str(dump), "builder": "python",
            "limit": limit, **stats}
    Path(str(context) + ".meta.json").write_text(
        json.dumps(meta, indent=2, sort_keys=True), encoding="utf-8")


def ensure_context(dump, limit: int = 0, fresh: bool = False) -> tuple[Path, dict]:
    """The dump's context file, built when missing. Returns (path, meta)."""
    dump = Path(dump)
    settings.CONTEXT.mkdir(parents=True, exist_ok=True)
    context = context_path(dump, limit)
    if fresh or not context.exists() or read_meta(context) is None:
        started = time.monotonic()
        if not _build_with_tool(dump, context, limit):
            log("    context: pure Python (dcgeo-parse not available; build it "
                "with: docker build -t dcgeo-parse dcgeo2/docker/dcgeo-parse/)")
            _build_in_python(dump, context, limit)
        log(f"    context file built in {time.monotonic() - started:,.0f}s "
            f"-> {context.name}")
    meta = read_meta(context)
    if meta is None:
        raise SystemExit(f"context build produced no meta for {context}")
    return context, meta


def prepare(limit: int = 0, offline: bool = False, pin=None,
            fresh: bool = False) -> Part:
    if pin:
        path, obtained = Path(pin), "pinned"
    elif offline:
        path, obtained = dump_files.newest("traceroute"), "local"
        if path is None:
            raise SystemExit("[atlas] offline, and no local traceroute dump")
    else:
        from .. import download
        local_names = {d.path.name for d in dump_files.discover("traceroute")}
        path = download.fetch_traceroute()
        obtained = "local" if path.name in local_names else "fetched"
    context, meta = ensure_context(path, limit, fresh=fresh)
    day = dump_files.name_date(path)
    hour = re.search(r"T(\d{2})(\d{2})", path.name)
    window = f"{day} {hour.group(1)}:{hour.group(2)} UTC +1 h" if hour else day
    return Part("atlas", path.stem.replace(".bz2", ""), day, window, obtained,
                1, context, meta)
