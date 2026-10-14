"""Reading RIPE Atlas traceroute dumps — via per-dump CONTEXT FILES.

v1.0 changed the unit of data from "unique IP" to "hop-in-a-trace"
(REWRITE_PLAN §2). A dump is parsed ONCE into a context file — one row per
hop-slot occurrence, no-reply slots included:

    trace_id  msm_id  prb_id  dst  reached  hop  ip  minrtt  nreplies  mpls

Everything downstream is a view over that file: the unique-IP list, the
adjacency store (edge/node TSVs, §2b), the batch scorer's trace walk, the
destination aggregation. The parse itself runs in the compiled helper
(../../utils/dcgeo-parse `context` mode, multi-member gzip, byte-deterministic);
a pure-Python builder remains as the semantic reference and no-docker
fallback. IPs are stored RAW — is_public() filtering always happens HERE,
so filter semantics cannot drift from the legacy parser.

Legacy single-purpose readers (iter_traceroutes / hop_ips) are kept:
`learn traceroutes` and the frozen analyze.py comparisons still use them.
"""
from __future__ import annotations

import bz2
import functools
import gzip
import ipaddress
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

from ..core import config

CTX_HEADER = ("#dcgeo-context v1\ttrace_id\tmsm_id\tprb_id\tdst\treached\t"
              "hop\tip\tminrtt\tnreplies\tmpls")


def iter_traceroutes(path, limit: int = 0):
    """Yield each traceroute record; stop after `limit` (0 = whole dump)."""
    with bz2.open(path, "rt", encoding="utf-8") as fh:
        for count, line in enumerate(fh):
            if limit and count >= limit:
                return
            line = line.strip()
            if line:
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue


@functools.lru_cache(maxsize=1 << 20)
def is_public(ip: str) -> bool:
    """Only globally-routable addresses matter; RFC1918 hops say nothing.
    Memoized: dumps repeat the same routers hundreds of times, so this used
    to burn minutes constructing identical ipaddress objects."""
    try:
        return ipaddress.ip_address(ip).is_global
    except ValueError:
        return False


def hop_ips(record) -> set[str]:
    """All unique public hop IPs of one traceroute record."""
    ips = set()
    for hop in record.get("result", []):
        for probe in hop.get("result", []):
            ip = probe.get("from")
            if ip and is_public(ip):
                ips.add(ip)
    return ips


# ----------------------------------------------------------------------
# docker plumbing (MSYS-safe: resolved absolute paths + NO_PATHCONV)
# ----------------------------------------------------------------------
def _docker_env() -> dict:
    """Git Bash's MSYS layer rewrites `dir:/data` volume args into Windows
    paths, silently creating directories like `dumps;C` (measured — audit
    §5.2). MSYS_NO_PATHCONV=1 turns that off; resolved paths do the rest."""
    return {**os.environ, "MSYS_NO_PATHCONV": "1"}


def _run_helper(cmd: list[str], **kw):
    return subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace",
                          env=_docker_env(), **kw)


# ----------------------------------------------------------------------
# the context file: build (helper or Python), locate, read
# ----------------------------------------------------------------------
def _tag(limit: int) -> str:
    return f".l{limit}" if limit else ""


def context_path(dump: Path, limit: int = 0) -> Path:
    stem = Path(dump).stem.replace(".bz2", "")
    return config.CONTEXT / f"{stem}{_tag(limit)}.context.tsv.gz"


def context_meta(ctx: Path) -> dict | None:
    meta = Path(str(ctx) + ".meta.json")
    if not meta.exists():
        return None
    try:
        return json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _context_helper(dump: Path, ctx: Path, limit: int) -> bool:
    """Build the context file with the compiled helper. DCGEO_CONTEXT_CMD
    overrides the command (placeholders {dir} {name} {out_dir} {out_name}
    {limit}); default is the Docker image built from dcgeo-parse/."""
    dump = Path(dump).resolve()
    out_dir = ctx.parent.resolve()
    tmpl = os.environ.get("DCGEO_CONTEXT_CMD")
    if tmpl:
        cmd = shlex.split(
            tmpl.format(dir=dump.parent, name=dump.name, out_dir=out_dir,
                        out_name=ctx.name, limit=limit),
            posix=(os.name != "nt"))
    else:
        cmd = ["docker", "run", "--rm",
               "-v", f"{dump.parent}:/data:ro",
               "-v", f"{out_dir}:/out",
               "dcgeo-parse", "context", f"/data/{dump.name}",
               "--out", f"/out/{ctx.name}"]
        if limit:
            cmd += ["--limit", str(limit)]
    try:
        r = _run_helper(cmd)
    except OSError:
        return False
    if r.returncode != 0 or not ctx.exists():
        if r.stderr:
            print(f"    context helper failed:\n{r.stderr[-1500:]}",
                  file=sys.stderr)
        return False
    for line in (r.stderr or "").strip().splitlines()[-1:]:
        print(f"    {line}", file=sys.stderr)
    return True


def _context_python(dump: Path, ctx: Path, limit: int) -> None:
    """The reference builder: same rows as the Rust `context` mode, single
    gzip member. Slow on a full dump — meant for slices, tests, and
    machines without Docker."""
    stats = {"raw_lines": 0, "traces": 0, "hop_slots": 0, "no_reply": 0,
             "rows": 0, "multi_ip_slots": 0, "reached_traces": 0}
    with bz2.open(dump, "rt", encoding="utf-8") as fh, \
            gzip.open(ctx, "wt", encoding="utf-8", newline="\n") as out:
        out.write(CTX_HEADER + "\n")
        for line_no, line in enumerate(fh, 1):
            if limit and line_no > limit:
                break
            line = line.strip()
            if not line:
                continue
            stats["raw_lines"] += 1
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            stats["traces"] += 1
            dst = rec.get("dst_addr") or ""
            reached = bool(rec.get("destination_ip_responded"))
            slots = []
            for i, e in enumerate(rec.get("result", [])):
                ips: list[list] = []          # [ip, minrtt, nreplies]
                mpls = False
                for p in e.get("result", []):
                    ext = p.get("icmpext")
                    if isinstance(ext, dict) and any(
                            "mpls" in (o or {}) for o in ext.get("obj", [])):
                        mpls = True
                    f = p.get("from")
                    if not f:
                        continue
                    if dst and f == dst:
                        reached = True
                    rtt = p.get("rtt")
                    for slot in ips:
                        if slot[0] == f:
                            slot[2] += 1
                            if rtt is not None and (slot[1] is None
                                                    or rtt < slot[1]):
                                slot[1] = rtt
                            break
                    else:
                        ips.append([f, rtt, 1])
                hop = e.get("hop")
                slots.append((hop if isinstance(hop, int) else i + 1,
                              mpls, ips))
            slots.sort(key=lambda s: s[0])
            if reached:
                stats["reached_traces"] += 1
            msm = rec.get("msm_id")
            prb = rec.get("prb_id")
            msm = "" if msm is None else msm
            prb = "" if prb is None else prb
            r8 = int(reached)
            for hop, mpls, ips in slots:
                stats["hop_slots"] += 1
                m8 = int(mpls)
                if not ips:
                    stats["no_reply"] += 1
                    stats["rows"] += 1
                    out.write(f"{line_no}\t{msm}\t{prb}\t{dst}\t{r8}\t{hop}"
                              f"\t\t\t0\t{m8}\n")
                    continue
                if len(ips) > 1:
                    stats["multi_ip_slots"] += 1
                for ip, rtt, n in ips:
                    stats["rows"] += 1
                    if rtt is None:
                        rs = ""
                    else:
                        # match Rust f64 Display: no trailing ".0" on whole
                        # numbers (34, not 34.0) — keeps the two builders'
                        # rows string-identical for ordinary RTT values
                        rs = repr(float(rtt))
                        if rs.endswith(".0"):
                            rs = rs[:-2]
                    out.write(f"{line_no}\t{msm}\t{prb}\t{dst}\t{r8}\t{hop}"
                              f"\t{ip}\t{rs}\t{n}\t{m8}\n")
    meta = {"version": 1, "dump": str(dump), "builder": "python",
            "limit": limit, **stats}
    Path(str(ctx) + ".meta.json").write_text(
        json.dumps(meta, indent=2, sort_keys=True), encoding="utf-8")


def ensure_context(dump, limit: int = 0, fresh: bool = False) -> tuple[Path, dict]:
    """The dump's context file, building it if needed. Returns (path, meta)."""
    dump = Path(dump)
    config.CONTEXT.mkdir(parents=True, exist_ok=True)
    ctx = context_path(dump, limit)
    if fresh or not ctx.exists() or context_meta(ctx) is None:
        t0 = time.monotonic()
        if _context_helper(dump, ctx, limit):
            pass
        else:
            print("    context: pure Python (helper unavailable — build it "
                  "with: docker build -t dcgeo-parse utils/dcgeo-parse/)",
                  file=sys.stderr)
            _context_python(dump, ctx, limit)
        print(f"    context file built in {time.monotonic() - t0:,.0f}s "
              f"-> {ctx.name}", file=sys.stderr)
    meta = context_meta(ctx)
    if meta is None:
        raise SystemExit(f"context build produced no meta for {ctx}")
    return ctx, meta


def iter_context(ctx: Path):
    """Stream a context file grouped by trace. Yields
    (trace_id, msm, prb, dst, reached, slots) where slots is a list of
    (hop:int, ip:str, minrtt:float|None, nreplies:int, mpls:bool) in hop
    order — no-reply slots have ip == "".
    """
    cur_id = None
    cur = None
    with gzip.open(ctx, "rt", encoding="utf-8", newline="\n") as fh:
        for line in fh:
            if not line or line.startswith("#"):
                continue
            f = line.rstrip("\n").split("\t")
            if len(f) < 10:
                continue
            tid = f[0]
            if tid != cur_id:
                if cur is not None:
                    yield cur
                cur_id = tid
                cur = (int(tid), f[1], f[2], f[3], f[4] == "1", [])
            cur[5].append((int(f[5]), f[6],
                           float(f[7]) if f[7] else None,
                           int(f[8] or 0), f[9] == "1"))
        if cur is not None:
            yield cur


# ----------------------------------------------------------------------
# the adjacency-store TSVs (edge/node), derived next to the context file
# ----------------------------------------------------------------------
def graph_paths(dump: Path, limit: int = 0) -> tuple[Path, Path, Path]:
    return graph_paths_for(Path(dump).stem.replace(".bz2", ""), limit)


def graph_paths_for(label: str, limit: int = 0) -> tuple[Path, Path, Path]:
    base = config.CONTEXT / f"{label}{_tag(limit)}"
    return (Path(f"{base}.edges.tsv.gz"), Path(f"{base}.nodes.tsv.gz"),
            Path(f"{base}.disks.tsv.gz"))


def _edges_helper(ctx_files: list[Path], out_edges: Path, out_nodes: Path,
                  out_disks: Path) -> bool:
    """Derive edge/node/disk TSVs with the compiled helper. All context
    files must live in one directory (they do: config.CONTEXT)."""
    d = out_edges.parent.resolve()
    tmpl = os.environ.get("DCGEO_EDGES_CMD")
    if tmpl:
        cmd = shlex.split(
            tmpl.format(dir=d, out_edges=out_edges.name,
                        out_nodes=out_nodes.name, out_disks=out_disks.name,
                        inputs=" ".join(c.name for c in ctx_files)),
            posix=(os.name != "nt"))
    else:
        cmd = ["docker", "run", "--rm", "-v", f"{d}:/out",
               "dcgeo-parse", "edges",
               "--out-edges", f"/out/{out_edges.name}",
               "--out-nodes", f"/out/{out_nodes.name}",
               "--out-disks", f"/out/{out_disks.name}",
               *[f"/out/{c.name}" for c in ctx_files]]
    try:
        r = _run_helper(cmd)
    except OSError:
        return False
    if r.returncode != 0 or not out_edges.exists() or not out_nodes.exists():
        if r.stderr:
            print(f"    edges helper failed:\n{r.stderr[-1500:]}",
                  file=sys.stderr)
        return False
    for line in (r.stderr or "").strip().splitlines()[-1:]:
        print(f"    {line}", file=sys.stderr)
    return True


def _edges_python(ctx_files: list[Path], out_edges: Path, out_nodes: Path,
                  out_disks: Path) -> None:
    """Reference derivation — same aggregation as the Rust `edges` mode
    (consecutive responding hops, first-IP-per-slot, self-edges skipped,
    signed deltas, nearest-rank percentiles, 8-probe disk projection),
    Python speed."""
    edges: dict = {}
    nodes: dict = {}

    def tight_update(v: list, prb: int, rtt: float):
        for slot in v:
            if slot[0] == prb:
                if rtt < slot[1]:
                    slot[1] = rtt
                return
        if len(v) < 8:
            v.append([prb, rtt])
            return
        mi = max(range(len(v)), key=lambda i: v[i][1])
        if rtt < v[mi][1]:
            v[mi] = [prb, rtt]

    for fi, ctx in enumerate(ctx_files):
        fbit = 1 << fi
        for _tid, _msm, prb, _dst, _reached, slots in iter_context(ctx):
            try:
                prb_i = int(prb)
            except ValueError:
                prb_i = 0
            seq = []
            last_hop = None
            for hop, ip, rtt, _n, mpls in slots:
                if not ip:
                    continue
                n = nodes.setdefault(ip, [0, set(), 0, []])
                n[0] += 1
                n[1].add(prb_i)
                n[2] |= fbit
                if rtt is not None and rtt > 0:
                    tight_update(n[3], prb_i, rtt)
                if hop == last_hop:
                    continue                    # multi-IP slot: node-only
                last_hop = hop
                seq.append((hop, ip, rtt, mpls))
            for (h_a, a, r_a, m_a), (h_b, b, r_b, m_b) in zip(seq, seq[1:]):
                if a == b:
                    continue                    # no self-edges
                e = edges.setdefault((a, b),
                                     [0, set(), [], None, 0, 0, 0])
                e[0] += 1
                e[1].add(prb_i)
                if r_a is not None and r_b is not None:
                    e[2].append(r_b - r_a)
                gap = h_b - h_a - 1
                if e[3] is None or gap < e[3]:
                    e[3] = gap
                if gap > 0:
                    e[4] += 1
                if m_a or m_b:
                    e[5] += 1
                e[6] |= fbit

    def span(mask: int):
        first = (mask & -mask).bit_length() - 1
        return bin(mask).count("1"), first, mask.bit_length() - 1

    def pctl(sorted_v, q):
        return sorted_v[round((len(sorted_v) - 1) * q)]

    with gzip.open(out_edges, "wt", encoding="utf-8", newline="\n") as w:
        w.write("#dcgeo-edges v1\tip_a\tip_b\tn_traces\tn_probes\tn_files\t"
                "file_first\tfile_last\tdelta_n\tdelta_p10\tdelta_median\t"
                "delta_p90\tmin_hop_gap\tmpls_share\tgap_share\n")
        for (a, b), e in sorted(edges.items()):
            d = sorted(e[2])
            nf, ff, fl = span(e[6])
            p10, med, p90 = ((f"{pctl(d, .10):.3f}", f"{pctl(d, .50):.3f}",
                              f"{pctl(d, .90):.3f}") if d else ("", "", ""))
            w.write(f"{a}\t{b}\t{e[0]}\t{len(e[1])}\t{nf}\t{ff}\t{fl}\t"
                    f"{len(d)}\t{p10}\t{med}\t{p90}\t{e[3] or 0}\t"
                    f"{e[5] / max(e[0], 1):.4f}\t{e[4] / max(e[0], 1):.4f}\n")
    with gzip.open(out_nodes, "wt", encoding="utf-8", newline="\n") as w:
        w.write("#dcgeo-nodes v1\tip\tappearances\tn_probes\tn_files\t"
                "file_first\tfile_last\n")
        for ip, n in sorted(nodes.items()):
            nf, ff, fl = span(n[2])
            w.write(f"{ip}\t{n[0]}\t{len(n[1])}\t{nf}\t{ff}\t{fl}\n")
    with gzip.open(out_disks, "wt", encoding="utf-8", newline="\n") as w:
        w.write("#dcgeo-disks v1\tip\tprb:minrtt,...\n")
        for ip, n in sorted(nodes.items()):
            if not n[3]:
                continue
            t = sorted(n[3], key=lambda s: (s[1], s[0]))
            w.write(ip + "\t"
                    + ",".join(f"{p}:{r:.3f}" for p, r in t) + "\n")


def ensure_graph(dump, limit: int = 0, fresh: bool = False,
                 ctx: Path | None = None) -> tuple[Path, Path, Path]:
    """The dump's edge/node/disk TSVs, deriving them from its context file
    if needed (a one-part trace set). Returns (edges, nodes, disks)."""
    if ctx is None:
        ctx, _ = ensure_context(dump, limit)
    return ensure_graph_set([ctx], Path(dump).stem.replace(".bz2", ""),
                            limit, fresh=fresh)


def ensure_graph_set(ctx_files: list[Path], label: str, limit: int = 0,
                     fresh: bool = False) -> tuple[Path, Path, Path]:
    """Edge/node/disk TSVs derived from SEVERAL context files at once — a
    trace set (collect/preload.py), file index = source. Re-derived when
    missing or older than any of its parts. All parts must sit in
    config.CONTEXT (the helper mounts one directory)."""
    outs = graph_paths_for(label, limit)
    out_edges, out_nodes, out_disks = outs
    if fresh or not all(p.exists() for p in outs) \
            or max(c.stat().st_mtime for c in ctx_files) \
            > min(p.stat().st_mtime for p in outs):
        t0 = time.monotonic()
        if not _edges_helper(list(ctx_files), out_edges, out_nodes,
                             out_disks):
            print("    edges: pure Python (helper unavailable)", file=sys.stderr)
            _edges_python(list(ctx_files), out_edges, out_nodes, out_disks)
        print(f"    adjacency TSVs derived in {time.monotonic() - t0:,.0f}s",
              file=sys.stderr)
    return out_edges, out_nodes, out_disks


def ensure_roles(ctx_files: list[Path], label: str, limit: int = 0,
                 fresh: bool = False) -> Path:
    """<label>.roles.tsv.gz next to the graph TSVs: per responding IP, how
    often it answered AS its trace's target (n_as_destination, once per
    trace) and how often as any other hop (n_as_hop). Counted from the
    context rows' own dst field, so every source (Atlas, M-Lab, scamper)
    marks its destinations without a target list. Re-derived when missing
    or older than any of its parts."""
    out = config.CONTEXT / f"{label}{_tag(limit)}.roles.tsv.gz"
    if (not fresh and out.exists()
            and max(c.stat().st_mtime for c in ctx_files) <= out.stat().st_mtime):
        return out
    t0 = time.monotonic()
    as_dst: dict[str, int] = {}
    as_hop: dict[str, int] = {}
    for i, ctx in enumerate(ctx_files):
        cur, counted = None, False
        with gzip.open(ctx, "rt", encoding="utf-8", newline="\n") as fh:
            for line in fh:
                if not line or line[0] == "#":
                    continue
                f = line.split("\t", 7)
                if len(f) < 8 or not f[6]:
                    continue
                if f[0] != cur:
                    cur, counted = f[0], False
                addr = f[6]
                if addr == f[3]:
                    if not counted:            # once per trace
                        as_dst[addr] = as_dst.get(addr, 0) + 1
                        counted = True
                else:
                    as_hop[addr] = as_hop.get(addr, 0) + 1
    tmp = out.with_suffix(".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8", newline="\n") as fh:
        fh.write("# ip\tn_as_destination\tn_as_hop\n")
        for ip in sorted(as_dst.keys() | as_hop.keys()):
            fh.write(f"{ip}\t{as_dst.get(ip, 0)}\t{as_hop.get(ip, 0)}\n")
    tmp.replace(out)
    print(f"    roles: {len(as_dst):,} destination IPs, "
          f"{len(as_hop):,} hop IPs ({time.monotonic() - t0:,.0f}s)",
          file=sys.stderr)
    return out


def read_roles(path: Path) -> dict[str, tuple[int, int]]:
    """ip -> (n_as_destination, n_as_hop) from an ensure_roles file."""
    return {f[0]: (int(f[1]), int(f[2])) for f in iter_graph_tsv(path)}


def public_node_ips(nodes_tsv: Path) -> set[str]:
    """Every globally-routable IP in a node TSV — the unique hop IPs."""
    return {f[0] for f in iter_graph_tsv(nodes_tsv) if is_public(f[0])}


def iter_graph_tsv(path: Path):
    """Yield the field lists of an edge/node TSV, header skipped."""
    with gzip.open(path, "rt", encoding="utf-8", newline="\n") as fh:
        for line in fh:
            if not line or line.startswith("#"):
                continue
            yield line.rstrip("\n").split("\t")


# ----------------------------------------------------------------------
# whole-dump unique-IP view (a projection of the context/node data)
# ----------------------------------------------------------------------
def unique_hop_ips(path, limit: int = 0) -> tuple[set[str], int]:
    """(all unique public hop IPs, traceroutes parsed) for a whole dump —
    now a view over the dump's context file: the node TSV lists every
    distinct raw `from` value, the meta carries the trace count, and the
    public filter runs here (same place it always did). Falls back to the
    legacy per-record loop only when the context can't be built."""
    path = Path(path)
    try:
        ctx, meta = ensure_context(path, limit)
        _, nodes_tsv, _ = ensure_graph(path, limit, ctx=ctx)
    except SystemExit:
        raise
    except Exception as exc:                    # pragma: no cover - fallback
        print(f"    context path failed ({exc}); legacy per-record parse",
              file=sys.stderr)
        ips: set[str] = set()
        n = 0
        for rec in iter_traceroutes(path, limit):
            ips |= hop_ips(rec)
            n += 1
        return ips, n
    ips = public_node_ips(nodes_tsv)
    print(f"    context: {meta['traces']:,} traces -> {len(ips):,} unique "
          f"public hop IPs", file=sys.stderr)
    return ips, int(meta["traces"])


def unique_dst_ips(path, limit: int = 0) -> dict[str, tuple[int, bool]]:
    """{destination ip: (n_traces, ever_responded)} for a dump — the M7
    population (public only). Uses the compiled `dsts` mode with a cache
    file next to the context data; context-stream fallback."""
    path = Path(path)
    config.CONTEXT.mkdir(parents=True, exist_ok=True)
    stem = path.stem.replace(".bz2", "")
    cache = config.CONTEXT / f"{stem}{_tag(limit)}.dsts.tsv"
    if not cache.exists():
        dump = path.resolve()
        cmd = ["docker", "run", "--rm", "-v", f"{dump.parent}:/data:ro",
               "dcgeo-parse", "dsts", f"/data/{dump.name}"]
        if limit:
            cmd += ["--limit", str(limit)]
        try:
            r = _run_helper(cmd)
        except OSError:
            r = None
        if r is not None and r.returncode == 0 and r.stdout:
            cache.write_text(r.stdout, encoding="utf-8")
        else:
            ctx, _ = ensure_context(path, limit)
            counts: dict[str, list] = {}
            for _tid, _msm, _prb, dst, reached, _slots in iter_context(ctx):
                if dst:
                    e = counts.setdefault(dst, [0, False])
                    e[0] += 1
                    e[1] |= reached
            cache.write_text(
                "".join(f"{d}\t{n}\t{int(r)}\n"
                        for d, (n, r) in sorted(counts.items())),
                encoding="utf-8")
    out: dict[str, tuple[int, bool]] = {}
    for line in cache.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        f = line.split("\t")
        if len(f) >= 3 and is_public(f[0]):
            out[f[0]] = (int(f[1]), f[2] == "1")
    return out
