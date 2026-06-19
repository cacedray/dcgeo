"""Experiment: does IXP peering-LAN matching improve hop geolocation coverage?

We have tried three location signals for traceroute hops, each strictly adding
to the last:

  peering   reverse-DNS hostname token matches a PeeringDB facility CITY token
  +airport  ... or matches an IATA airport code of a facility city
  +ixp      ... or the hop IP falls inside an IXP peering-LAN prefix, which
            anchors it to that exchange's metro (ixp_prefix_match)

The first two are the existing `geomatch.py` passes (token-based, so they only
ever fire on hops that resolved to a hostname). The third, new signal works
directly on the IP and therefore also reaches hops that have no usable PTR.

This script measures, over the unique public hop IPs of the first N Atlas
traceroutes, how many IPs each cumulative condition can place in a metro, and in
particular how many *new* IPs the IXP anchor contributes.

It reuses the untouched modules and writes only into ./out:
  * atlas_tokenize  -- traceroute parsing, zdns reverse DNS, hostname tokenizer
  * geomatch        -- PeeringDB facility-city vocab + IATA airport codes
  * ixp_prefix_match-- the IXP peering-LAN longest-prefix-match index
"""

import csv
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent          # experiment/
ROOT = HERE.parent                              # repo root
# Import the untouched pipeline modules from the repo root and the ixp/ folder.
for p in (str(ROOT), str(ROOT / "ixp"), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

import atlas_tokenize as atlas          # noqa: E402  (parsing / zdns / tokenizer)
import geomatch                         # noqa: E402  (peering + airport vocab)
import ixp_prefix_match as ixp          # noqa: E402  (IXP peering-LAN index)

OUT = HERE / "out"
DEFAULT_LIMIT = 3000                    # number of Atlas traceroutes to read


def resolve(ips):
    """Reverse-resolve IPs via zdns; fall back to gethostbyaddr.

    atlas_tokenize.resolve_ptr_zdns shells out to zdns. If the docker daemon is
    down or the image is missing it returns *nothing* rather than raising (its
    own fallback only triggers when the docker binary is absent), so we treat an
    empty result as "zdns unavailable" and run the gethostbyaddr thread pool.
    """
    host_by_ip = atlas.resolve_ptr_zdns(ips)
    if host_by_ip:
        return host_by_ip, "zdns"
    with ThreadPoolExecutor(max_workers=atlas.WORKERS) as pool:
        pairs = pool.map(lambda ip: (ip, atlas.reverse_dns(ip)), ips)
    return {ip: host for ip, host in pairs if host}, "gethostbyaddr"


def load_hops(dump, limit):
    """Return (sorted unique public hop IPs, {ip: hostname|None}, resolver).

    Resolution is cached per limit in ./out so re-runs don't re-resolve. The
    cache lists every hop IP (hostname blank when it has no PTR) so we keep the
    full IP universe, not just the resolved subset.
    """
    OUT.mkdir(exist_ok=True)
    cache = OUT / f"hop_resolved.{limit}.csv"
    if cache.exists():
        with open(cache, newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        universe = [r["ip"] for r in rows]
        host_by_ip = {r["ip"]: (r["hostname"] or None) for r in rows}
        return universe, host_by_ip, "cache"

    ips = set()
    for record in atlas.iter_traceroutes(dump, limit):
        ips |= atlas.hop_ips(record)
    universe = sorted(ips)
    resolved, resolver = resolve(universe)
    host_by_ip = {ip: resolved.get(ip) for ip in universe}
    with open(cache, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["ip", "hostname"])
        writer.writerows([ip, host_by_ip[ip] or ""] for ip in universe)
    return universe, host_by_ip, resolver


def pct(n, total):
    return f"{100 * n / total:.1f}%" if total else "n/a"


def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_LIMIT
    dump = Path(sys.argv[2]) if len(sys.argv) > 2 else atlas.IN

    # 1. Hop IP universe + reverse DNS (cached).
    universe, host_by_ip, resolver = load_hops(dump, limit)
    resolved = {ip for ip, h in host_by_ip.items() if h}

    # 2. Peering + airport vocab, built exactly as geomatch does (so the
    #    "peering"/"+airport" numbers stay comparable to that experiment).
    city_tokens_raw, city_names = geomatch.load_facility_cities()
    city_to_iata = geomatch.load_city_to_iata()
    iata_codes, _ = geomatch.iata_for_facility_cities(city_names, city_to_iata)
    city_tokens = {t for t in city_tokens_raw
                   if len(t) >= 3 and t not in geomatch.GENERIC_CITY_WORDS}

    # 3. IXP peering-LAN index (built once, reused for every hop IP).
    ix_index = ixp.build_index()

    # 4. Evaluate the three signals per hop IP.
    peering_hit, airport_hit, ixp_hit = set(), set(), set()
    per_hop = []
    for ip in universe:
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
        per_hop.append((ip, host or "", " ".join(sorted(toks)),
                        int(bool(mc)), int(bool(mi)), int(m is not None),
                        m.ix_id if m else "", m.ix_name if m else "",
                        m.city if m else "", m.country if m else ""))

    total = len(universe)
    cov_peering = peering_hit
    cov_airport = peering_hit | airport_hit
    cov_all = peering_hit | airport_hit | ixp_hit
    ixp_new = ixp_hit - (peering_hit | airport_hit)      # IPs only IXP locates
    ixp_no_ptr = {ip for ip in ixp_hit if ip not in resolved}
    ixp_and_dns = ixp_hit & (peering_hit | airport_hit)  # cross-validated

    lines = []

    def out(s=""):
        print(s)
        lines.append(s)

    out("=" * 68)
    out("IXP peering-LAN matching vs reverse-DNS geolocation  (coverage)")
    out("=" * 68)
    out(f"Atlas traceroutes read         : {limit}")
    out(f"unique public hop IPs          : {total}")
    out(f"  with a PTR hostname ({resolver:<13}): "
        f"{len(resolved)}  ({pct(len(resolved), total)})")
    out("")
    out("How many hop IPs each signal locates (share of all hop IPs):")
    out(f"  IXP peering-LAN hit          : {len(ixp_hit):>6}  ({pct(len(ixp_hit), total)})")
    out(f"    ... of which have NO PTR   : {len(ixp_no_ptr):>6}  "
        f"(DNS could not even resolve these)")
    out(f"    ... also caught by DNS     : {len(ixp_and_dns):>6}  (cross-validated metro)")
    out("")
    out("Cumulative coverage  (peering -> +airport -> +ixp = all):")
    out(f"  peering            : {len(cov_peering):>6}  ({pct(len(cov_peering), total)})")
    out(f"  peering + airport  : {len(cov_airport):>6}  ({pct(len(cov_airport), total)})"
        f"   (+{len(cov_airport) - len(cov_peering)})")
    out(f"  all (+ ixp)        : {len(cov_all):>6}  ({pct(len(cov_all), total)})"
        f"   (+{len(cov_all) - len(cov_airport)})")
    out("")
    out(f"IXP's marginal gain over DNS   : +{len(ixp_new)} hop IPs "
        f"({pct(len(ixp_new), total)} of all hops) that nothing else located")
    if len(cov_airport):
        out(f"relative improvement +airport->all: "
            f"+{100 * (len(cov_all) - len(cov_airport)) / len(cov_airport):.1f}% "
            f"more located hops")
    out("")
    out("Same, but counting only the resolved hops (comparable to geomatch):")
    rtot = len(resolved)
    out(f"  resolved hops                : {rtot}")
    out(f"  peering            : {len(peering_hit):>6}  ({pct(len(peering_hit), rtot)})")
    out(f"  peering + airport  : {len(peering_hit | airport_hit):>6}  "
        f"({pct(len(peering_hit | airport_hit), rtot)})")
    out("=" * 68)

    (OUT / "ixp_coverage_report.txt").write_text("\n".join(lines), encoding="utf-8")
    with open(OUT / "ixp_coverage.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["ip", "hostname", "tokens", "peering_hit", "airport_hit",
                    "ixp_hit", "ix_id", "ix_name", "ixp_city", "ixp_country"])
        w.writerows(per_hop)

    print(f"\nwrote {OUT / 'ixp_coverage_report.txt'} and "
          f"{OUT / 'ixp_coverage.csv'}")


if __name__ == "__main__":
    main()
