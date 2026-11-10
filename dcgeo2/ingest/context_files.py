"""Context files: the one format every traceroute source is converted to.

One row per hop occurrence (silent hops included, with an empty ip):

    trace_id  msm_id  prb_id  dst  reached  hop  ip  minrtt  nreplies  mpls

From the context files of a trace set this module derives the path graph
(edge, node and disk TSVs) and each IP's role (destination or hop). The
derivation runs in dcgeo-parse when available; the Python version below
produces the same files and is used as the fallback.
"""
from __future__ import annotations

import functools
import gzip
import ipaddress
import json
import time
from pathlib import Path

from .. import settings
from ..text import log
from . import parser_tool

CONTEXT_HEADER = ("#dcgeo-context v1\ttrace_id\tmsm_id\tprb_id\tdst\treached\t"
                  "hop\tip\tminrtt\tnreplies\tmpls")
TIGHTEST_PROBES = 8     # per IP, the tightest RTTs from this many probes


@functools.lru_cache(maxsize=1 << 20)
def is_public(ip: str) -> bool:
    """Only globally routable addresses are located."""
    try:
        return ipaddress.ip_address(ip).is_global
    except ValueError:
        return False


def limit_tag(limit: int) -> str:
    """File-name tag of a partial parse: ".l20000", or "" for a full one."""
    return f".l{limit}" if limit else ""


def rtt_text(value) -> str:
    """Format an RTT the way the Rust parser does (34, not 34.0)."""
    if value is None:
        return ""
    s = repr(float(value))
    return s[:-2] if s.endswith(".0") else s


def read_meta(context: Path) -> dict | None:
    """The <context>.meta.json written next to a finished context file."""
    meta = Path(str(context) + ".meta.json")
    if not meta.exists():
        return None
    try:
        return json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def iter_tsv(path: Path):
    """Field lists of a gzipped TSV, comment lines skipped."""
    with gzip.open(path, "rt", encoding="utf-8", newline="\n") as fh:
        for line in fh:
            if not line or line.startswith("#"):
                continue
            yield line.rstrip("\n").split("\t")


def iter_traces(context: Path):
    """Traces of a context file as (trace_id, msm, prb, dst, reached, hops),
    hops = [(hop, ip, minrtt or None, nreplies, mpls)] in hop order."""
    current_id = None
    current = None
    for f in iter_tsv(context):
        if len(f) < 10:
            continue
        if f[0] != current_id:
            if current is not None:
                yield current
            current_id = f[0]
            current = (int(f[0]), f[1], f[2], f[3], f[4] == "1", [])
        current[5].append((int(f[5]), f[6], float(f[7]) if f[7] else None,
                           int(f[8] or 0), f[9] == "1"))
    if current is not None:
        yield current


# ----------------------------------------------------------------------
# the path graph
# ----------------------------------------------------------------------
def graph_files(label: str, limit: int = 0) -> tuple[Path, Path, Path]:
    base = settings.CONTEXT / f"{label}{limit_tag(limit)}"
    return (Path(f"{base}.edges.tsv.gz"), Path(f"{base}.nodes.tsv.gz"),
            Path(f"{base}.disks.tsv.gz"))


def _outdated(outputs, inputs) -> bool:
    return (not all(p.exists() for p in outputs)
            or max(p.stat().st_mtime for p in inputs)
            > min(p.stat().st_mtime for p in outputs))


def derive_graph(contexts: list[Path], label: str, limit: int = 0,
                 fresh: bool = False) -> tuple[Path, Path, Path]:
    """Edge, node and disk TSVs of a trace set, rebuilt when missing or
    older than one of its context files. All context files must be in
    settings.CONTEXT (the tool mounts one folder)."""
    outputs = graph_files(label, limit)
    if fresh or _outdated(outputs, contexts):
        started = time.monotonic()
        if not _derive_graph_with_tool(list(contexts), *outputs):
            log("    edges: pure Python (dcgeo-parse not available)")
            _derive_graph_in_python(list(contexts), *outputs)
        log(f"    path graph files derived in {time.monotonic() - started:,.0f}s")
    return outputs


def _derive_graph_with_tool(contexts, edges: Path, nodes: Path, disks: Path) -> bool:
    folder = edges.parent.resolve()
    cmd = parser_tool.command(
        "DCGEO_EDGES_CMD",
        ["docker", "run", "--rm", "-v", f"{folder}:/out", parser_tool.IMAGE,
         "edges", "--out-edges", f"/out/{edges.name}",
         "--out-nodes", f"/out/{nodes.name}", "--out-disks", f"/out/{disks.name}",
         *[f"/out/{c.name}" for c in contexts]],
        dir=folder, out_edges=edges.name, out_nodes=nodes.name,
        out_disks=disks.name, inputs=" ".join(c.name for c in contexts))
    result = parser_tool.run(cmd)
    if result is None:
        return False
    if result.returncode != 0 or not edges.exists() or not nodes.exists():
        if result.stderr:
            log(f"    edges tool failed:\n{result.stderr[-1500:]}")
        return False
    for line in (result.stderr or "").strip().splitlines()[-1:]:
        log(f"    {line}")
    return True


def _keep_tightest(observations: list, probe: int, rtt: float) -> None:
    """Keep each IP's lowest RTT for up to TIGHTEST_PROBES probes."""
    for slot in observations:
        if slot[0] == probe:
            if rtt < slot[1]:
                slot[1] = rtt
            return
    if len(observations) < TIGHTEST_PROBES:
        observations.append([probe, rtt])
        return
    loosest = max(range(len(observations)), key=lambda i: observations[i][1])
    if rtt < observations[loosest][1]:
        observations[loosest] = [probe, rtt]


def _derive_graph_in_python(contexts, edges_out: Path, nodes_out: Path,
                            disks_out: Path) -> None:
    """Edges between consecutive answering hops (first IP of a multi-IP
    slot, no self-edges), signed RTT deltas with nearest-rank percentiles,
    node counts and the tightest probe RTTs per IP."""
    edges: dict = {}   # (a, b) -> [traces, probes, deltas, min gap, gap traces, mpls traces, file mask]
    nodes: dict = {}   # ip -> [appearances, probes, file mask, tightest]

    for file_index, context in enumerate(contexts):
        file_bit = 1 << file_index
        for _tid, _msm, prb, _dst, _reached, hops in iter_traces(context):
            try:
                probe = int(prb)
            except ValueError:
                probe = 0
            answering = []
            last_hop = None
            for hop, ip, rtt, _n, mpls in hops:
                if not ip:
                    continue
                node = nodes.setdefault(ip, [0, set(), 0, []])
                node[0] += 1
                node[1].add(probe)
                node[2] |= file_bit
                if rtt is not None and rtt > 0:
                    _keep_tightest(node[3], probe, rtt)
                if hop == last_hop:
                    continue                  # extra IPs of one slot: node only
                last_hop = hop
                answering.append((hop, ip, rtt, mpls))
            for (hop_a, a, rtt_a, mpls_a), (hop_b, b, rtt_b, mpls_b) in zip(
                    answering, answering[1:]):
                if a == b:
                    continue
                edge = edges.setdefault((a, b), [0, set(), [], None, 0, 0, 0])
                edge[0] += 1
                edge[1].add(probe)
                if rtt_a is not None and rtt_b is not None:
                    edge[2].append(rtt_b - rtt_a)
                gap = hop_b - hop_a - 1
                if edge[3] is None or gap < edge[3]:
                    edge[3] = gap
                if gap > 0:
                    edge[4] += 1
                if mpls_a or mpls_b:
                    edge[5] += 1
                edge[6] |= file_bit

    def file_span(mask: int):
        first = (mask & -mask).bit_length() - 1
        return bin(mask).count("1"), first, mask.bit_length() - 1

    def percentile(ordered, q):
        return ordered[round((len(ordered) - 1) * q)]

    with gzip.open(edges_out, "wt", encoding="utf-8", newline="\n") as w:
        w.write("#dcgeo-edges v1\tip_a\tip_b\tn_traces\tn_probes\tn_files\t"
                "file_first\tfile_last\tdelta_n\tdelta_p10\tdelta_median\t"
                "delta_p90\tmin_hop_gap\tmpls_share\tgap_share\n")
        for (a, b), e in sorted(edges.items()):
            deltas = sorted(e[2])
            n_files, first, last = file_span(e[6])
            if deltas:
                p10, median, p90 = (f"{percentile(deltas, q):.3f}"
                                    for q in (0.10, 0.50, 0.90))
            else:
                p10 = median = p90 = ""
            w.write(f"{a}\t{b}\t{e[0]}\t{len(e[1])}\t{n_files}\t{first}\t{last}\t"
                    f"{len(deltas)}\t{p10}\t{median}\t{p90}\t{e[3] or 0}\t"
                    f"{e[5] / max(e[0], 1):.4f}\t{e[4] / max(e[0], 1):.4f}\n")
    with gzip.open(nodes_out, "wt", encoding="utf-8", newline="\n") as w:
        w.write("#dcgeo-nodes v1\tip\tappearances\tn_probes\tn_files\t"
                "file_first\tfile_last\n")
        for ip, n in sorted(nodes.items()):
            n_files, first, last = file_span(n[2])
            w.write(f"{ip}\t{n[0]}\t{len(n[1])}\t{n_files}\t{first}\t{last}\n")
    with gzip.open(disks_out, "wt", encoding="utf-8", newline="\n") as w:
        w.write("#dcgeo-disks v1\tip\tprb:minrtt,...\n")
        for ip, n in sorted(nodes.items()):
            if not n[3]:
                continue
            tightest = sorted(n[3], key=lambda s: (s[1], s[0]))
            w.write(ip + "\t" + ",".join(f"{p}:{r:.3f}" for p, r in tightest) + "\n")


def public_node_ips(nodes_tsv: Path) -> set[str]:
    """The unique public hop IPs of a trace set."""
    return {f[0] for f in iter_tsv(nodes_tsv) if is_public(f[0])}


# ----------------------------------------------------------------------
# roles: destination or hop
# ----------------------------------------------------------------------
def derive_roles(contexts: list[Path], label: str, limit: int = 0,
                 fresh: bool = False) -> Path:
    """<label>.roles.tsv.gz: per answering IP, how often it answered as its
    trace's destination (once per trace) and how often as another hop."""
    out = settings.CONTEXT / f"{label}{limit_tag(limit)}.roles.tsv.gz"
    if (not fresh and out.exists()
            and max(c.stat().st_mtime for c in contexts) <= out.stat().st_mtime):
        return out
    started = time.monotonic()
    as_destination: dict[str, int] = {}
    as_hop: dict[str, int] = {}
    for context in contexts:
        current, counted = None, False
        with gzip.open(context, "rt", encoding="utf-8", newline="\n") as fh:
            for line in fh:
                if not line or line[0] == "#":
                    continue
                f = line.split("\t", 7)
                if len(f) < 8 or not f[6]:
                    continue
                if f[0] != current:
                    current, counted = f[0], False
                ip = f[6]
                if ip == f[3]:
                    if not counted:
                        as_destination[ip] = as_destination.get(ip, 0) + 1
                        counted = True
                else:
                    as_hop[ip] = as_hop.get(ip, 0) + 1
    tmp = out.with_suffix(".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8", newline="\n") as fh:
        fh.write("# ip\tn_as_destination\tn_as_hop\n")
        for ip in sorted(as_destination.keys() | as_hop.keys()):
            fh.write(f"{ip}\t{as_destination.get(ip, 0)}\t{as_hop.get(ip, 0)}\n")
    tmp.replace(out)
    log(f"    roles: {len(as_destination):,} destination IPs, {len(as_hop):,} "
        f"hop IPs ({time.monotonic() - started:,.0f}s)")
    return out


def read_roles(path: Path) -> dict[str, tuple[int, int]]:
    """ip -> (n_as_destination, n_as_hop)."""
    return {f[0]: (int(f[1]), int(f[2])) for f in iter_tsv(path)}
