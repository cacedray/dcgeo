"""Scaled, watchable runner for the IXP-vs-DNS hop geolocation experiment.

Same measurement as ixp_coverage.py, but built to be started from the terminal
at large scale: you set a traceroute limit, watch live progress + speed for each
phase, and get a nice overview of what it found at the end.

    python experiment/ixp_scan.py 100000        # first 100k traceroutes
    python experiment/ixp_scan.py 0              # the whole dump

The limit stops the run at whichever comes first: the limit is reached, or the
dump is exhausted. Progress/speed are printed to stderr; the final report goes
to stdout and is saved (with a per-hop CSV) under ./out.

Reuses the untouched pipeline modules:
  atlas_tokenize  -- traceroute parsing, zdns reverse DNS, hostname tokenizer
  geomatch        -- PeeringDB facility-city vocab + IATA airport codes
  ixp_prefix_match-- the IXP peering-LAN longest-prefix-match index
"""

import argparse
import csv
import json
import shlex
import subprocess
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

HERE = Path(__file__).resolve().parent          # experiment/
ROOT = HERE.parent                              # repo root
for p in (str(ROOT), str(ROOT / "ixp"), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

import atlas_tokenize as atlas          # noqa: E402
import geomatch                         # noqa: E402
import ixp_prefix_match as ixp          # noqa: E402

# UTF-8 out so non-ASCII exchange/metro names (São Paulo, Zürich, ...) and the
# progress bars never crash a cp1252 Windows console.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

OUT = HERE / "out"
DEFAULT_LIMIT = 100000


def fmt_dur(s: float) -> str:
    if s < 60:
        return f"{s:.1f}s"
    m, sec = divmod(int(s), 60)
    if m < 60:
        return f"{m}m{sec:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h{m:02d}m{sec:02d}s"


def bar(frac: float, width: int = 22) -> str:
    fill = max(0, min(width, round(frac * width)))
    return "█" * fill + "░" * (width - fill)


class Progress:
    """Throttled single-line progress to stderr (\\r on a TTY, lines otherwise)."""

    def __init__(self, label: str, total: int | None = None):
        self.label = label
        self.total = total
        self.start = time.monotonic()
        self.last = 0.0
        self.n = 0
        self.tty = bool(getattr(sys.stderr, "isatty", lambda: False)())

    def update(self, n: int, suffix: str = "") -> None:
        now = time.monotonic()
        self.n = n
        if now - self.last < 0.25 and n != self.total:
            return
        self.last = now
        self._render(n, suffix, final=False)

    def finish(self, n: int, suffix: str = "") -> float:
        self.n = n
        self._render(n, suffix, final=True)
        return time.monotonic() - self.start

    def _render(self, n: int, suffix: str, final: bool) -> None:
        el = time.monotonic() - self.start
        rate = n / el if el > 0 else 0
        body = (f"{n:,}/{self.total:,} ({100 * n / self.total:4.1f}%)"
                if self.total else f"{n:,}")
        line = f"  {self.label:<20} {body:<22} {rate:>10,.0f}/s  {fmt_dur(el):>7}  {suffix}"
        if self.tty and not final:
            print(line[:120].ljust(80), end="\r", file=sys.stderr, flush=True)
        else:
            print(line.rstrip(), file=sys.stderr, flush=True)


def resolve_with_progress(ips: list[str]) -> tuple[dict[str, str], str]:
    """Reverse-resolve via zdns with a live counter; fall back to gethostbyaddr.

    Streams IPs into zdns and reads its JSONL as it comes so the rate is visible.
    If zdns yields nothing (docker daemon down / image missing), runs the
    gethostbyaddr thread pool instead -- also with progress.
    """
    mode = (["--name-servers", atlas.ZDNS_NAMESERVERS] if atlas.ZDNS_NAMESERVERS
            else ["--iterative"])
    cmd = (shlex.split(atlas.ZDNS_CMD) + ["PTR", *mode,
           "--threads", str(atlas.ZDNS_THREADS), "--retries", str(atlas.ZDNS_RETRIES)])
    proc = None
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
    except (FileNotFoundError, OSError):
        proc = None

    if proc is not None:
        host_by_ip: dict[str, str] = {}

        def feed():
            try:
                for ip in ips:
                    proc.stdin.write(ip + "\n")
                proc.stdin.close()
            except (BrokenPipeError, OSError):
                pass

        writer = threading.Thread(target=feed, daemon=True)
        writer.start()
        prog = Progress("resolve (zdns)", total=len(ips))
        seen = 0
        for line in proc.stdout:
            seen += 1
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            host = atlas._ptr_answer(record)   # reuse the dump's PTR record parser
            if host:
                host_by_ip[record.get("name")] = host
            if seen % 500 == 0:
                prog.update(seen, f"| {len(host_by_ip):,} with PTR")
        proc.wait()
        writer.join()
        prog.finish(seen, f"| {len(host_by_ip):,} with PTR")
        if host_by_ip:
            return host_by_ip, "zdns"
        print("  zdns produced nothing (docker down?) -> gethostbyaddr fallback",
              file=sys.stderr)

    host_by_ip = {}
    prog = Progress("resolve (socket)", total=len(ips))
    done = 0
    with ThreadPoolExecutor(max_workers=atlas.WORKERS) as pool:
        futures = {pool.submit(atlas.reverse_dns, ip): ip for ip in ips}
        for fut in as_completed(futures):
            done += 1
            host = fut.result()
            if host:
                host_by_ip[futures[fut]] = host
            if done % 200 == 0:
                prog.update(done, f"| {len(host_by_ip):,} with PTR")
    prog.finish(done, f"| {len(host_by_ip):,} with PTR")
    return host_by_ip, "gethostbyaddr"


def gather_hops(dump: Path, limit: int, fresh: bool):
    """Return (universe, host_by_ip, n_traceroutes, exhausted, resolver, parse_t, resolve_t).

    Resolution is cached per limit under ./out so a re-run (or a crash after the
    slow part) doesn't re-resolve. Pass --fresh to force a full live run.
    """
    OUT.mkdir(exist_ok=True)
    cache = OUT / f"scan_resolved.{limit}.csv"
    meta_f = OUT / f"scan_resolved.{limit}.meta.json"
    if not fresh and cache.exists() and meta_f.exists():
        meta = json.loads(meta_f.read_text(encoding="utf-8"))
        with open(cache, newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        universe = [r["ip"] for r in rows]
        host_by_ip = {r["ip"]: (r["hostname"] or None) for r in rows}
        print(f"  using cached resolution: {len(universe):,} hop IPs "
              f"(--fresh to redo)", file=sys.stderr)
        return (universe, host_by_ip, meta["traceroutes"],
                meta["dump_exhausted"], meta["resolver"] + " (cache)", 0.0, 0.0)

    prog = Progress("parse traceroutes")
    ips: set[str] = set()
    n = 0
    for record in atlas.iter_traceroutes(dump, limit):
        ips |= atlas.hop_ips(record)
        n += 1
        if n % 200 == 0:
            prog.update(n, f"| {len(ips):,} uniq IPs")
    parse_t = prog.finish(n, f"| {len(ips):,} uniq IPs")
    universe = sorted(ips)
    exhausted = (limit == 0) or (n < limit)   # ran out of dump before the limit

    t1 = time.monotonic()
    host_by_ip, resolver = resolve_with_progress(universe)
    resolve_t = time.monotonic() - t1

    with open(cache, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["ip", "hostname"])
        writer.writerows([ip, host_by_ip.get(ip) or ""] for ip in universe)
    meta_f.write_text(json.dumps(
        {"traceroutes": n, "dump_exhausted": exhausted, "resolver": resolver}),
        encoding="utf-8")
    return universe, host_by_ip, n, exhausted, resolver, parse_t, resolve_t


def pct(n: int, total: int) -> str:
    return f"{100 * n / total:.1f}%" if total else "n/a"


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("limit", type=int, nargs="?", default=DEFAULT_LIMIT,
                    help="max Atlas traceroutes to read (0 = whole dump). "
                         "Stops at the limit or when the dump is exhausted.")
    ap.add_argument("--dump", type=Path, default=atlas.IN,
                    help="Atlas traceroute dump (.bz2)")
    ap.add_argument("--fresh", action="store_true",
                    help="ignore the cached resolution and re-resolve live")
    ap.add_argument("--no-csv", action="store_true",
                    help="skip writing the per-hop CSV (large at scale)")
    args = ap.parse_args()

    t_start = time.monotonic()
    print(f"IXP coverage scan  ·  dump={args.dump.name}  ·  limit="
          f"{'whole dump' if args.limit == 0 else f'{args.limit:,}'}", file=sys.stderr)

    # 1. Hop IP universe + reverse DNS.
    (universe, host_by_ip, n_tr, exhausted, resolver,
     parse_t, resolve_t) = gather_hops(args.dump, args.limit, args.fresh)

    # 2. Peering + airport vocab (same construction as geomatch).
    city_tokens_raw, city_names = geomatch.load_facility_cities()
    iata_codes, _ = geomatch.iata_for_facility_cities(
        city_names, geomatch.load_city_to_iata())
    city_tokens = {t for t in city_tokens_raw
                   if len(t) >= 3 and t not in geomatch.GENERIC_CITY_WORDS}

    # 3. IXP peering-LAN index (built once).
    print("  building IXP peering-LAN index ...", file=sys.stderr)
    t_idx = time.monotonic()
    ix_index = ixp.build_index()
    index_t = time.monotonic() - t_idx
    print(f"  IXP index ready: {ix_index.count:,} prefixes  ({fmt_dur(index_t)})",
          file=sys.stderr)

    # 4. Evaluate the three signals per hop IP.
    peering_hit, airport_hit, ixp_hit = set(), set(), set()
    ix_names, metros = Counter(), Counter()
    per_hop = []
    prog = Progress("match hop IPs", total=len(universe))
    for i, ip in enumerate(universe, 1):
        host = host_by_ip.get(ip)
        toks = set(atlas.tokenize(host)) if host else set()
        mc = toks & city_tokens
        mi = toks & iata_codes
        m = ix_index.match(ip)
        if mc:
            peering_hit.add(ip)
        if mi:
            airport_hit.add(ip)
        if m is not None:
            ixp_hit.add(ip)
            ix_names[m.ix_name] += 1
            metros[f"{m.city}, {m.country}"] += 1
        if not args.no_csv:
            per_hop.append((ip, host or "", " ".join(sorted(toks)),
                            int(bool(mc)), int(bool(mi)), int(m is not None),
                            m.ix_id if m else "", m.ix_name if m else "",
                            m.city if m else "", m.country if m else ""))
        if i % 5000 == 0:
            prog.update(i)
    match_t = prog.finish(len(universe))

    # --- metrics ---
    total = len(universe)
    resolved = {ip for ip, h in host_by_ip.items() if h}
    cov_peering = peering_hit
    cov_airport = peering_hit | airport_hit
    cov_all = peering_hit | airport_hit | ixp_hit
    ixp_new = ixp_hit - cov_airport
    ixp_no_ptr = {ip for ip in ixp_hit if ip not in resolved}
    ixp_xval = ixp_hit & cov_airport
    wall = time.monotonic() - t_start

    if args.limit == 0:
        scope = f"whole dump ({n_tr:,} traceroutes)"
    elif exhausted:
        scope = f"dump exhausted at {n_tr:,} (limit was {args.limit:,})"
    else:
        scope = f"limit reached ({n_tr:,})"

    lines = []

    def out(s=""):
        print(s)
        lines.append(s)

    out("=" * 70)
    out(f" IXP coverage scan  —  {args.dump.name}")
    out("=" * 70)
    out(f" traceroutes parsed : {n_tr:,}   ({scope})")
    out(f" unique hop IPs     : {total:,}")
    out(f" resolved hops      : {len(resolved):,}   ({pct(len(resolved), total)} via {resolver})")
    out(f" wall time          : {fmt_dur(wall)}   "
        f"(parse {fmt_dur(parse_t)} · resolve {fmt_dur(resolve_t)} · "
        f"index {fmt_dur(index_t)} · match {fmt_dur(match_t)})")
    if parse_t:
        out(f" throughput         : {n_tr / parse_t:,.0f} traceroutes/s parsed"
            + (f" · {len(universe) / resolve_t:,.0f} IPs/s resolved" if resolve_t else ""))
    out("")
    out(" cumulative coverage (share of all hop IPs)")
    out(f"   peering          {bar(len(cov_peering) / total)} "
        f"{pct(len(cov_peering), total):>6}  {len(cov_peering):,}")
    out(f"   + airport        {bar(len(cov_airport) / total)} "
        f"{pct(len(cov_airport), total):>6}  {len(cov_airport):,}   "
        f"(+{len(cov_airport) - len(cov_peering):,})")
    out(f"   + ixp  (all)     {bar(len(cov_all) / total)} "
        f"{pct(len(cov_all), total):>6}  {len(cov_all):,}   "
        f"(+{len(cov_all) - len(cov_airport):,})")
    out("")
    out(f" IXP peering-LAN hits : {len(ixp_hit):,}  ({pct(len(ixp_hit), total)} of all hops)")
    out(f"   no PTR (DNS blind) : {len(ixp_no_ptr):,}")
    out(f"   cross-validated    : {len(ixp_xval):,}  (DNS agrees a metro is there)")
    out(f"   net new vs DNS     : {len(ixp_new):,}  "
        f"({pct(len(ixp_new), total)} of all hops nothing else placed)")
    if len(cov_airport):
        out(f"   relative gain      : +{100 * (len(cov_all) - len(cov_airport)) / len(cov_airport):.1f}%"
            f" more located hops over peering+airport")
    out("")
    out(" top exchanges hit              top metros hit")
    top_ix = ix_names.most_common(8)
    top_mt = metros.most_common(8)
    for i in range(max(len(top_ix), len(top_mt))):
        left = f"{top_ix[i][0][:24]:<24} {top_ix[i][1]:>6,}" if i < len(top_ix) else ""
        right = f"{top_mt[i][0][:22]:<22} {top_mt[i][1]:>6,}" if i < len(top_mt) else ""
        out(f"   {left:<33} {right}")
    out("=" * 70)

    (OUT / "ixp_scan_report.txt").write_text("\n".join(lines), encoding="utf-8")
    if not args.no_csv:
        with open(OUT / "ixp_scan.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["ip", "hostname", "tokens", "peering_hit", "airport_hit",
                        "ixp_hit", "ix_id", "ix_name", "ixp_city", "ixp_country"])
            w.writerows(per_hop)
        print(f"\nsaved {OUT / 'ixp_scan_report.txt'} and {OUT / 'ixp_scan.csv'}",
              file=sys.stderr)
    else:
        print(f"\nsaved {OUT / 'ixp_scan_report.txt'}", file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        sys.exit(130)
