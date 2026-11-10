"""Rank the PeeringDB buildings of a locked city for one hop.

Each building collects evidence and is scored with noisy-OR:

  fac_brand    the hostname names the building's operator (eqx, telehouse)
  fac_code     ... plus a facility code from its name ("fr5"); also counted
               when the operator's PeeringDB org owns the building
  fac_ixp      the IP is on an exchange LAN housed in this building
  fac_netfac   the hostname operator's ASN lists presence here
  fac_bgp      the BGP origin ASN is present in only this building of the
               city (fac_bgp_set: in 2-3 of them)
  fac_org      the operator's org owns this building, its only one in the
               city (fac_org_set: one of 2-3)
  fac_org_sib  a sibling ASN of the same org is present here
  fac_lone     the only building PeeringDB lists in the city
  fac_popular  a small prior that grows with the number of tenants

A building is "certain" only on brand or exchange evidence, with a score of
at least 0.70 and a margin of 0.25 over the runner-up.
"""
from __future__ import annotations

import re
import time
from collections import Counter, defaultdict

from .. import settings
from ..hostname.gazetteer import names_match, normalize_name
from ..hostname.operator import registered_domain
from ..storage.database import memo, prefix_containing, range_containing
from ..text import log
from .fusion import noisy_or

# Hostname brand tokens -> substrings of the owning org's name in PeeringDB.
BRAND_ALIASES = {
    "equinix": ("equinix",), "eqix": ("equinix",), "eqx": ("equinix",),
    "ibx": ("equinix",),
    "interxion": ("interxion", "digitalrealty"),
    "inxn": ("interxion", "digitalrealty"), "itx": ("interxion", "digitalrealty"),
    "telecity": ("telecity", "digitalrealty"),
    "digitalrealty": ("digitalrealty",), "dlr": ("digitalrealty",),
    "telx": ("digitalrealty", "telx"), "dupontfabros": ("digitalrealty",),
    "telehouse": ("telehouse", "kddi"),
    "coresite": ("coresite",), "cyrusone": ("cyrusone",),
    "cologix": ("cologix",), "databank": ("databank",),
    "edgeconnex": ("edgeconnex",), "vantage": ("vantage",),
    "globalswitch": ("globalswitch",),
    "ironmountain": ("ironmountain",), "imdc": ("ironmountain",),
    "flexential": ("flexential",), "tierpoint": ("tierpoint",),
    "qts": ("qts",), "supernap": ("switch",), "netrality": ("netrality",),
    "eshelter": ("eshelter", "nttglobaldatacenters", "nttdata"),
    "nextdc": ("nextdc",), "airtrunk": ("airtrunk",),
    "ascenty": ("ascenty",), "maincubes": ("maincubes",),
    "atman": ("atman",), "itenos": ("itenos",), "stackinfra": ("stack",),
    "sttgdc": ("sttelemedia", "stt"),
}

FACILITY_CODE = re.compile(r"\b([A-Za-z]{2,4}[0-9]{1,3})\b")
# letter parts of codes that are interface or router names, not buildings
NOT_A_FACILITY_CODE = {
    "ae", "xe", "ge", "te", "et", "gi", "fa", "po", "be", "so", "hu", "lo",
    "cr", "er", "br", "gw", "bb", "ce", "pe", "vl", "ve", "ar", "sw", "rt",
    "irb", "eth", "edge", "core", "host", "pos", "lag", "mx", "ex",
}


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _hostname_parts(hostname: str) -> set[str]:
    """Label parts and their letter runs, without the registered domain."""
    host = (hostname or "").lower()
    if not host:
        return set()
    domain = registered_domain(host)
    if host.endswith("." + domain):
        host = host[: -len(domain) - 1]
    parts = set()
    for part in re.split(r"[^a-z0-9]+", host):
        if part:
            parts.add(part)
            parts.update(re.findall(r"[a-z]+", part))
    return parts


def _facility_codes(name: str) -> set[str]:
    out = set()
    for code in FACILITY_CODE.findall(name or ""):
        letters = re.match(r"[a-zA-Z]+", code).group(0).lower()
        if letters not in NOT_A_FACILITY_CODE:
            out.add(code.lower())
    return out


def _tenant_counts(conn) -> dict:
    """fac_id -> number of networks present."""
    table = memo(conn, "facility")
    if "tenants" not in table:
        table["tenants"] = {r["fac_id"]: r["c"] for r in conn.execute(
            "SELECT fac_id, COUNT(*) c FROM netfac GROUP BY fac_id")}
    return table["tenants"]


def domain_asns(conn, hostname: str) -> list[int]:
    """ASNs whose PeeringDB website contains the hostname's domain name."""
    if not hostname:
        return []
    base = registered_domain(hostname).split(".")[0]
    if len(base) < 4:
        return []
    return [r["asn"] for r in conn.execute(
        "SELECT asn FROM network WHERE website LIKE ? LIMIT 8", (f"%{base}%",))]


def _origin_buildings(conn, ip, facs) -> tuple:
    """(origin ASN usable for the org chain, the ASN that votes, its 1-3
    buildings in this city). Only unanimous origins outside BGP_EXCLUDE_ASNS
    count; an origin present in 4+ buildings of the city does not vote."""
    route = prefix_containing(conn, "prefix_origin", ip)
    if not (route and route["agreement"] >= 0.999
            and route["origin"] not in settings.BGP_EXCLUDE_ASNS):
        return None, None, frozenset()
    origin = route["origin"]
    by_asn = memo(conn, "facility").setdefault("asn_facilities", {})
    fac_ids = by_asn.get(origin)
    if fac_ids is None:
        fac_ids = by_asn[origin] = frozenset(
            r["fac_id"] for r in conn.execute(
                "SELECT fac_id FROM netfac WHERE asn=?", (origin,)))
    in_city = fac_ids & {f["fac_id"] for f in facs}
    if 0 < len(in_city) <= 3:
        return origin, origin, frozenset(in_city)
    return origin, None, frozenset()


def _org_chain(conn, chain_asns: set) -> tuple[frozenset, frozenset]:
    """(org ids of these ASNs, buildings where sibling ASNs of those orgs are
    present)."""
    cache = memo(conn, "facility").setdefault("orgs", {})
    key = frozenset(chain_asns)
    if key in cache:
        return cache[key]
    q = ",".join("?" * len(chain_asns))
    orgs = frozenset(r["org_id"] for r in conn.execute(
        f"SELECT DISTINCT org_id FROM network WHERE asn IN ({q}) "
        f"AND org_id IS NOT NULL", sorted(chain_asns)))
    sibling_buildings = frozenset()
    if orgs:
        qo = ",".join("?" * len(orgs))
        siblings = [r["asn"] for r in conn.execute(
            f"SELECT asn FROM network WHERE org_id IN ({qo})", sorted(orgs))
            if r["asn"] not in chain_asns]
        if siblings:
            qa = ",".join("?" * len(siblings))
            sibling_buildings = frozenset(r["fac_id"] for r in conn.execute(
                f"SELECT DISTINCT fac_id FROM netfac WHERE asn IN ({qa})",
                sorted(siblings)))
    cache[key] = (orgs, sibling_buildings)
    return orgs, sibling_buildings


def _scored(f, signals) -> dict:
    return {"fac_id": f["fac_id"], "name": f["name"], "org": f["org_name"] or "",
            "lat": f["lat"], "lon": f["lon"],
            "score": round(noisy_or([w for _s, w, _d in signals]), 3),
            "signals": [{"source": s, "weight": w, "detail": d}
                        for s, w, d in signals]}


def rank_buildings(conn, city: str, country: str = "", hostname: str | None = None,
                   ip: str | None = None, asns: list[int] | None = None,
                   limit: int = 8, facs=None) -> dict:
    """Score the PeeringDB buildings of `city` for one hop.

    Returns {city, country, facilities: [{fac_id, name, org, score, signals}],
    total_in_city, certain, statement}. `facs` are the city's facility rows
    when the caller has them indexed already.
    """
    cc = (country or "").upper()
    if facs is None:
        facs = [f for f in conn.execute(
            "SELECT fac_id, name, city, country, lat, lon, org_id, org_name "
            "FROM facility")
            if f["city"] and names_match(f["city"], city)
            and (not cc or (f["country"] or "").upper() == cc)]
    if not facs:
        return {"city": city, "country": cc, "facilities": [], "certain": False,
                "statement": f"PeeringDB lists no facility in {city}"}

    parts = _hostname_parts(hostname or "")
    brands = {a for a in BRAND_ALIASES
              if a in parts or (len(a) >= 7 and hostname and a in _squash(hostname))}

    exchange_ids, exchange_names = set(), {}
    if ip:
        row = range_containing(conn, "ixp_prefix", ip)
        if row and row["ix_id"] is not None:
            exchange_ids.add(row["ix_id"])
            exchange_names[row["ix_id"]] = row["ix_name"] or f"ix {row['ix_id']}"
    housing = defaultdict(set)                      # fac_id -> {ix_id}
    if exchange_ids:
        q = ",".join("?" * len(exchange_ids))
        for r in conn.execute(f"SELECT ix_id, fac_id FROM ixfac "
                              f"WHERE ix_id IN ({q})", sorted(exchange_ids)):
            housing[r["fac_id"]].add(r["ix_id"])

    if asns is None:
        asns = domain_asns(conn, hostname or "")
    present = defaultdict(set)                      # fac_id -> {asn}
    if asns:
        q = ",".join("?" * len(asns))
        for r in conn.execute(f"SELECT asn, fac_id FROM netfac "
                              f"WHERE asn IN ({q})", sorted(asns)):
            present[r["fac_id"]].add(r["asn"])

    origin, bgp_asn, bgp_buildings = ((None, None, frozenset()) if not ip
                                      else _origin_buildings(conn, ip, facs))

    chain_asns = set(asns or [])
    if origin is not None:
        chain_asns.add(origin)
    owner_orgs, sibling_buildings = ((frozenset(), frozenset()) if not chain_asns
                                     else _org_chain(conn, chain_asns))
    n_owned = (sum(1 for f in facs if f["org_id"] in owner_orgs)
               if owner_orgs else 0)

    tenants = _tenant_counts(conn)
    only_building = len(facs) == 1
    priors = settings.PRIORS
    scored = []
    for f in facs:
        org_text = _squash(f["org_name"]) + _squash(f["name"])
        owned = bool(owner_orgs) and f["org_id"] in owner_orgs
        signals = []
        for alias in sorted(brands):
            if any(b in org_text for b in BRAND_ALIASES[alias]):
                signals.append(("fac_brand", priors["fac_brand"],
                                f"hostname token '{alias}' names "
                                f"{f['org_name'] or f['name']}"))
                break
        if signals or owned:
            matched_codes = _facility_codes(f["name"]) & parts
            if matched_codes:
                signals.append(("fac_code", priors["fac_code"],
                                f"facility code '{sorted(matched_codes)[0]}' in hostname"
                                + ("" if signals else
                                   " (gated by the operator org owning this "
                                   "building)")))
        if f["fac_id"] in housing:
            names = ", ".join(exchange_names[i] for i in sorted(housing[f["fac_id"]]))
            signals.append(("fac_ixp", priors["fac_ixp"],
                            f"IP is on {names}, which is housed here"))
        if f["fac_id"] in present:
            asn = sorted(present[f["fac_id"]])[0]
            signals.append(("fac_netfac", priors["fac_netfac"],
                            f"operator AS{asn} lists presence here"))
        if f["fac_id"] in bgp_buildings:
            k = len(bgp_buildings)
            if k == 1:
                signals.append(("fac_bgp", priors["asn_facility"],
                                f"BGP origin AS{bgp_asn} is present in only "
                                f"this building in {city}"))
            else:
                signals.append(("fac_bgp_set", 0.35 if k == 2 else 0.25,
                                f"BGP origin AS{bgp_asn} is present in {k} "
                                f"buildings in {city}"))
        if owned:
            if n_owned == 1:
                signals.append(("fac_org", priors["fac_org"],
                                f"the operator's org owns this building — its "
                                f"only one in {city}"))
            elif n_owned <= 3:
                signals.append(("fac_org_set", 0.35 if n_owned == 2 else 0.25,
                                f"the operator's org owns {n_owned} buildings "
                                f"in {city}"))
        elif (f["fac_id"] in sibling_buildings and f["fac_id"] not in present
              and f["fac_id"] not in bgp_buildings):
            signals.append(("fac_org_sib", priors["fac_org_sib"],
                            "a sibling ASN of the operator's org is present here"))
        if only_building:
            signals.append(("fac_lone", priors["fac_lone"],
                            f"only PeeringDB facility in {city}"))
        n_tenants = tenants.get(f["fac_id"], 0)
        if n_tenants:
            signals.append(("fac_popular",
                            round(min(0.25, 0.03 * n_tenants ** 0.5), 3),
                            f"{n_tenants} networks present"))
        scored.append(_scored(f, signals))

    # Metro codes cross city lines ("eqx-ny6" is Equinix NY6 in Secaucus):
    # with a brand match, look for a code match in that brand's buildings
    # elsewhere in the country.
    if brands and parts:
        listed = {s["fac_id"] for s in scored}
        wanted = tuple(b for a in brands for b in BRAND_ALIASES[a])
        placeholders = ",".join("?" * len(listed)) or "NULL"
        params = ([cc or ""] + sorted(listed)) if listed else [cc or ""]
        for f in conn.execute(
                "SELECT fac_id, name, city, country, lat, lon, org_name "
                f"FROM facility WHERE country=? AND fac_id NOT IN ({placeholders})",
                params):
            org_text = _squash(f["org_name"]) + _squash(f["name"])
            if not any(b in org_text for b in wanted):
                continue
            matched_codes = _facility_codes(f["name"]) & parts
            if not matched_codes:
                continue
            scored.append(_scored(f, [
                ("fac_brand", priors["fac_brand"],
                 f"hostname names {f['org_name'] or f['name']}"),
                ("fac_code", priors["fac_code"],
                 f"facility code '{sorted(matched_codes)[0]}' in hostname — "
                 f"NOTE: building is in {f['city']}, not {city} (metro code)")]))

    scored.sort(key=lambda s: (-s["score"], -tenants.get(s["fac_id"], 0),
                               s["name"] or ""))
    top = scored[0]
    second = scored[1]["score"] if len(scored) > 1 else 0.0
    hard_evidence = any(s["source"] in ("fac_brand", "fac_ixp")
                        for s in top["signals"])
    certain = (top["score"] >= 0.70 and hard_evidence
               and (len(scored) == 1 or top["score"] - second >= 0.25))
    if certain:
        why = "; ".join(s["detail"] for s in top["signals"]
                        if s["source"] != "fac_popular")
        statement = f"{top['name']} ({top['org']}) — score {top['score']:.2f}: {why}"
    else:
        statement = (f"{len(scored)} candidate facilities in {city}; "
                     f"best guess {top['name']} at {top['score']:.2f}")
    return {"city": city, "country": cc, "facilities": scored[:limit],
            "total_in_city": len(scored), "certain": certain,
            "statement": statement}


def rank_locked_buildings(conn, locks: dict, host_by_ip: dict,
                          min_p: float = 0.7, table=None) -> dict:
    """Rank buildings for every generation-0 city lock with p >= min_p.
    Cities are matched to PeeringDB by exact normalized name here."""
    started = time.monotonic()
    facilities_by_city = defaultdict(list)
    for f in conn.execute("SELECT fac_id, name, city, country, lat, lon, "
                          "org_id, org_name FROM facility"):
        if f["city"]:
            facilities_by_city[(normalize_name(f["city"]),
                                (f["country"] or "").upper())].append(f)
    asns_by_domain: dict = {}
    stats = Counter()
    top_buildings: Counter = Counter()
    certain_examples = []
    for ip in sorted(locks):
        lock = locks[ip]
        if lock.generation != 0 or not lock.city or (lock.p or 0) < min_p:
            continue
        stats["eligible"] += 1
        facs = facilities_by_city.get((normalize_name(lock.city),
                                       (lock.country or "").upper()))
        if not facs:
            stats["no_listing"] += 1
            if table is not None:
                table.record_facility(ip, None)
            continue
        host = host_by_ip.get(ip)
        domain = registered_domain(host) if host else ""
        if domain not in asns_by_domain:
            asns_by_domain[domain] = domain_asns(conn, host or "")
        result = rank_buildings(conn, lock.city, lock.country, hostname=host,
                                ip=ip, asns=asns_by_domain[domain], facs=facs)
        if table is not None:
            table.record_facility(ip, result)
        if result["certain"]:
            stats["certain"] += 1
            if len(certain_examples) < 5:
                certain_examples.append({"ip": ip, "statement": result["statement"]})
        else:
            stats["guess"] += 1
        if result["facilities"]:
            top_buildings[result["facilities"][0]["name"]] += 1
    out = {**stats, "top_buildings": top_buildings.most_common(8),
           "certain_examples": certain_examples,
           "seconds": round(time.monotonic() - started)}
    log(f"    facilities: {stats['eligible']:,} eligible locks -> "
        f"{stats['certain']:,} certain · {stats['guess']:,} guess · "
        f"{stats['no_listing']:,} no listing ({out['seconds']}s)")
    return out
