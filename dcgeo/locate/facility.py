"""From a city verdict to a ranked list of BUILDINGS (PeeringDB facilities).

Once the city is settled the answer set becomes finite: PeeringDB lists the
datacenters of that metro. This module scores each of them against every
scrap of facility-level evidence we hold, the same way the city scorer works
— independent signals fused with noisy-OR, weIGHTS measured, evidence kept:

    fac_brand    the hostname carries the facility OPERATOR's brand token
                 ("eqx", "eqix", "telehouse", "dlr", ...). Measured in
                 archive/experiment/md/DC_TOKEN_FINDINGS.md: 79-84% of anchored brand
                 hits are city-consistent -> weight 0.75.
    fac_code     a hostname label part equals a facility CODE that appears
                 in this facility's PeeringDB name ("fr5" -> "Equinix FR5 -
                 Frankfurt"), counted only when the brand also matches
                 (ungated codes = router numbering, measured unusable).
    fac_ixp      the IP sits in an exchange LAN and PeeringDB (ixfac) says
                 the exchange is housed in this building. Exchanges span
                 several buildings per metro, so medium weight.
    fac_netfac   the hostname's operator (registered domain -> network
                 website -> ASN) is listed as present in this building.
                 Presence lists are broad, so low weight.
    fac_bgp      the IP's BGP origin ASN (prefix_origin, `learn bgp`) is
                 present in exactly ONE building of this city — the only
                 facility-level signal that needs NO hostname at all.
                 Measured on hostname-proven hops (ASN_FACILITY_FINDINGS):
                 55% right raw, with every miss coming from a handful of
                 ASNs now in config.BGP_EXCLUDE_ASNS. fac_bgp_set is the
                 diluted 2-3-buildings variant (in-set rate 87%, split).
    fac_org      the operator's ORG (chain ASN -> network.org_id) OWNS this
                 building — facility.org_id matches. Ownership reaches what
                 netfac never lists: Lumen's org owns 49 DCs with zero
                 netfac rows; Hetzner's FSN1/NBG1/HEL1 server campuses are
                 org-owned only. Measured 78% single-pin on certain truth
                 (ORG_FACILITY_FINDINGS) -> 0.70; fac_org_set when the org
                 owns 2-3 in the city. Ownership also GATES fac_code in
                 place of the curated brand list ("fsn1" matches "Hetzner
                 Online FSN1" because Hetzner's org owns it).
    fac_org_sib  a SIBLING ASN of the same org has a netfac row here
                 (Linode inherits Akamai presence). Measured at/below
                 netfac strength -> 0.30, and skipped when netfac/BGP
                 already voted for this building.
    fac_popular  static prior: buildings hosting many networks are far more
                 likely last-hop destinations than empty ones. Scaled by
                 sqrt(tenant count), capped low — a tiebreaker, not evidence.
    fac_lone     it is the only listed facility in the city: whatever lands
                 in this city lands here (as far as PeeringDB knows).

The contract stands: one signal per evidence kind, all fused the same way.
fac_bgp does NOT count as hard evidence for the certainty gate — presence
lists say "this network is in this building", not "this router is".
"""
from __future__ import annotations

import re
from collections import defaultdict

from ..core import config
from ..hostname.domains import registered_domain
from ..hostname.gazetteer import city_match, norm
from ..store import db as dbm

# Curated colo-brand aliases (from archive/experiment/scripts/dc_tokens.py). Each alias maps
# to the substrings that identify the OWNING ORG in PeeringDB — acquisitions
# included (Interxion and TeleCity facilities live under Digital Realty).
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

# facility codes: same shape + interface-word stoplist as the experiment
_CODE_RE = re.compile(r"\b([A-Za-z]{2,4}[0-9]{1,3})\b")
_CODE_LETTER_STOP = {
    "ae", "xe", "ge", "te", "et", "gi", "fa", "po", "be", "so", "hu", "lo",
    "cr", "er", "br", "gw", "bb", "ce", "pe", "vl", "ve", "ar", "sw", "rt",
    "irb", "eth", "edge", "core", "host", "pos", "lag", "mx", "ex",
}


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _host_parts(hostname: str, drop_domain=True) -> set[str]:
    """Label parts + letter runs of the hostname, minus the registered
    domain's own labels (equinix.com must not brand-match itself here —
    the caller weighs domain-scope separately if it ever wants to)."""
    host = (hostname or "").lower()
    if not host:
        return set()
    if drop_domain:
        dom = registered_domain(host)
        if host.endswith("." + dom):
            host = host[: -len(dom) - 1]
    parts = set()
    for p in re.split(r"[^a-z0-9]+", host):
        if p:
            parts.add(p)
            parts.update(re.findall(r"[a-z]+", p))
    return parts


def _fac_codes(name: str) -> set[str]:
    out = set()
    for code in _CODE_RE.findall(name or ""):
        letters = re.match(r"[a-zA-Z]+", code).group(0).lower()
        if letters not in _CODE_LETTER_STOP:
            out.add(code.lower())
    return out


def _popularity(conn) -> dict:
    """fac_id -> number of networks present (netfac tenants). Cached per
    connection (M6): two DBs in one process no longer share a copy."""
    c = dbm.cache(conn, "facility")
    if "pop" not in c:
        c["pop"] = {r["fac_id"]: r["c"] for r in conn.execute(
            "SELECT fac_id, COUNT(*) c FROM netfac GROUP BY fac_id")}
    return c["pop"]


def _noisy_or(weights) -> float:
    p = 1.0
    for w in weights:
        p *= (1.0 - max(0.0, min(0.99, w)))
    return 1.0 - p


def domain_asns(conn, hostname: str) -> list[int]:
    """The hostname's operator ASNs, via PeeringDB network websites."""
    if not hostname:
        return []
    dom = registered_domain(hostname)
    base = dom.split(".")[0]
    if len(base) < 4:
        return []
    return [r["asn"] for r in conn.execute(
        "SELECT asn FROM network WHERE website LIKE ? LIMIT 8",
        (f"%{base}%",))]


def rank(conn, city: str, country: str = "", hostname: str | None = None,
         ip: str | None = None, asns: list[int] | None = None,
         limit: int = 8, facs=None) -> dict:
    """Rank the PeeringDB facilities of `city` against all evidence.

    Returns {"city", "country", "facilities": [{fac_id, name, org, score,
    signals: [{source, weight, detail}]}...], "certain": bool, "statement"}.

    `facs` lets bulk callers (the census experiment) pass the city's
    facility rows from a prebuilt index instead of re-scanning the whole
    facility table per call. Rows must include org_id (the fac_org signal
    checks ownership per candidate).
    """
    cc = (country or "").upper()
    if facs is None:
        facs = [f for f in conn.execute(
            "SELECT fac_id, name, city, country, lat, lon, org_id, org_name "
            "FROM facility")
            if f["city"] and city_match(f["city"], city)
            and (not cc or (f["country"] or "").upper() == cc)]
    if not facs:
        return {"city": city, "country": cc, "facilities": [],
                "certain": False,
                "statement": f"PeeringDB lists no facility in {city}"}

    parts = _host_parts(hostname or "")
    matched_aliases = {a for a in BRAND_ALIASES
                       if a in parts or (len(a) >= 7 and hostname
                                         and a in _squash(hostname))}

    ix_ids, ix_names = set(), {}
    if ip:
        row = dbm.lpm(conn, "ixp_prefix", ip)
        if row and row["ix_id"] is not None:
            ix_ids.add(row["ix_id"])
            ix_names[row["ix_id"]] = row["ix_name"] or f"ix {row['ix_id']}"
    housed = defaultdict(set)                     # fac_id -> {ix_id}
    if ix_ids:
        q = ",".join("?" * len(ix_ids))
        for r in conn.execute(
                f"SELECT ix_id, fac_id FROM ixfac WHERE ix_id IN ({q})",
                sorted(ix_ids)):
            housed[r["fac_id"]].add(r["ix_id"])

    if asns is None:
        asns = domain_asns(conn, hostname or "")
    present = defaultdict(set)                    # fac_id -> {asn}
    if asns:
        q = ",".join("?" * len(asns))
        for r in conn.execute(
                f"SELECT asn, fac_id FROM netfac WHERE asn IN ({q})",
                sorted(asns)):
            present[r["fac_id"]].add(r["asn"])

    # BGP origin: which of this city's buildings house the network that
    # ORIGINATES the IP's prefix? Unanimous-vote prefixes only; excluded
    # ASNs (measured wrong / hyperscaler peering-only rows) never vote;
    # 4+ listed buildings say nothing (pure dilution).
    bgp_asn, bgp_in_city, origin_asn = None, frozenset(), None
    if ip:
        po = dbm.lpm_exact(conn, "prefix_origin", ip)
        if (po and po["agreement"] >= 0.999
                and po["origin"] not in config.BGP_EXCLUDE_ASNS):
            origin_asn = po["origin"]
            asn_facs = dbm.cache(conn, "facility").setdefault("asn_facs", {})
            fac_ids = asn_facs.get(origin_asn)
            if fac_ids is None:
                fac_ids = asn_facs[origin_asn] = frozenset(
                    r["fac_id"] for r in conn.execute(
                        "SELECT fac_id FROM netfac WHERE asn=?",
                        (origin_asn,)))
            in_city = fac_ids & {f["fac_id"] for f in facs}
            if 0 < len(in_city) <= 3:
                bgp_asn, bgp_in_city = origin_asn, frozenset(in_city)

    # The org chain: domain ASNs + BGP origin resolve to their PeeringDB
    # ORG. The org may OWN buildings outright (a presence link netfac never
    # lists) and its other ASNs' netfac rows count as sibling presence.
    chain_asns = set(asns or [])
    if origin_asn is not None:
        chain_asns.add(origin_asn)
    op_orgs, org_sib_ids = frozenset(), frozenset()
    if chain_asns:
        org_cache = dbm.cache(conn, "facility").setdefault("orgs", {})
        key = frozenset(chain_asns)
        cached = org_cache.get(key)
        if cached is None:
            q = ",".join("?" * len(chain_asns))
            op_orgs = frozenset(r["org_id"] for r in conn.execute(
                f"SELECT DISTINCT org_id FROM network WHERE asn IN ({q}) "
                f"AND org_id IS NOT NULL", sorted(chain_asns)))
            if op_orgs:
                # two indexed lookups, NOT a join: org -> member ASNs
                # (idx_network_org) -> their netfac rows (idx_netfac_asn)
                qo = ",".join("?" * len(op_orgs))
                siblings = [r["asn"] for r in conn.execute(
                    f"SELECT asn FROM network WHERE org_id IN ({qo})",
                    sorted(op_orgs)) if r["asn"] not in chain_asns]
                if siblings:
                    qa = ",".join("?" * len(siblings))
                    org_sib_ids = frozenset(
                        r["fac_id"] for r in conn.execute(
                            f"SELECT DISTINCT fac_id FROM netfac "
                            f"WHERE asn IN ({qa})", sorted(siblings)))
            org_cache[key] = (op_orgs, org_sib_ids)
        else:
            op_orgs, org_sib_ids = cached
    n_owned = sum(1 for f in facs if f["org_id"] in op_orgs) if op_orgs else 0

    pop = _popularity(conn)
    lone = len(facs) == 1
    scored = []
    for f in facs:
        org_sq = _squash(f["org_name"]) + _squash(f["name"])
        org_owned = bool(op_orgs) and f["org_id"] in op_orgs
        sigs = []
        for alias in sorted(matched_aliases):
            if any(b in org_sq for b in BRAND_ALIASES[alias]):
                sigs.append(("fac_brand", config.PRIORS["fac_brand"],
                             f"hostname token '{alias}' names {f['org_name'] or f['name']}"))
                break
        # codes count when gated: by a brand token, or by ORG OWNERSHIP —
        # "fsn1" matches "Hetzner Online FSN1" without hetzner ever being
        # in the curated alias list, because the operator's org owns it
        if sigs or org_owned:
            codes = _fac_codes(f["name"]) & parts
            if codes:
                sigs.append(("fac_code", config.PRIORS["fac_code"],
                             f"facility code '{sorted(codes)[0]}' in hostname"
                             + ("" if sigs else
                                " (gated by the operator org owning this "
                                "building)")))
        if f["fac_id"] in housed:
            names = ", ".join(ix_names[i] for i in sorted(housed[f["fac_id"]]))
            sigs.append(("fac_ixp", config.PRIORS["fac_ixp"],
                         f"IP is on {names}, which is housed here"))
        if f["fac_id"] in present:
            a = sorted(present[f["fac_id"]])[0]
            sigs.append(("fac_netfac", config.PRIORS["fac_netfac"],
                         f"operator AS{a} lists presence here"))
        if f["fac_id"] in bgp_in_city:
            k = len(bgp_in_city)
            if k == 1:
                sigs.append(("fac_bgp", config.PRIORS["asn_facility"],
                             f"BGP origin AS{bgp_asn} is present in only "
                             f"this building in {city}"))
            else:
                sigs.append(("fac_bgp_set", 0.35 if k == 2 else 0.25,
                             f"BGP origin AS{bgp_asn} is present in {k} "
                             f"buildings in {city}"))
        if org_owned:
            if n_owned == 1:
                sigs.append(("fac_org", config.PRIORS["fac_org"],
                             f"the operator's org owns this building — its "
                             f"only one in {city}"))
            elif n_owned <= 3:
                sigs.append(("fac_org_set", 0.35 if n_owned == 2 else 0.25,
                             f"the operator's org owns {n_owned} buildings "
                             f"in {city}"))
        elif (f["fac_id"] in org_sib_ids and f["fac_id"] not in present
              and f["fac_id"] not in bgp_in_city):
            sigs.append(("fac_org_sib", config.PRIORS["fac_org_sib"],
                         "a sibling ASN of the operator's org is present "
                         "here"))
        if lone:
            sigs.append(("fac_lone", config.PRIORS["fac_lone"],
                         f"only PeeringDB facility in {city}"))
        tenants = pop.get(f["fac_id"], 0)
        if tenants:
            w = min(0.25, 0.03 * tenants ** 0.5)
            sigs.append(("fac_popular", round(w, 3),
                         f"{tenants} networks present"))
        scored.append({
            "fac_id": f["fac_id"], "name": f["name"],
            "org": f["org_name"] or "", "lat": f["lat"], "lon": f["lon"],
            "score": round(_noisy_or([w for _, w, _ in sigs]), 3),
            "signals": [{"source": s, "weight": w, "detail": d}
                        for s, w, d in sigs],
        })
    # Metro codes cross city lines: "eqx-ny6" is Equinix NY6 in SECAUCUS,
    # not New York City. When the brand matched, check that brand's other
    # facilities in the country for a code match — building evidence beats
    # the city boundary.
    if matched_aliases and parts:
        in_list = {s["fac_id"] for s in scored}
        want = tuple(b for a in matched_aliases for b in BRAND_ALIASES[a])
        for f in conn.execute(
                "SELECT fac_id, name, city, country, lat, lon, org_name "
                "FROM facility WHERE country=? AND fac_id NOT IN "
                f"({','.join('?' * len(in_list)) or 'NULL'})",
                ([cc or ""] + sorted(in_list)) if in_list else [cc or ""]):
            org_sq = _squash(f["org_name"]) + _squash(f["name"])
            if not any(b in org_sq for b in want):
                continue
            codes = _fac_codes(f["name"]) & parts
            if not codes:
                continue
            sigs = [("fac_brand", config.PRIORS["fac_brand"],
                     f"hostname names {f['org_name'] or f['name']}"),
                    ("fac_code", config.PRIORS["fac_code"],
                     f"facility code '{sorted(codes)[0]}' in hostname — "
                     f"NOTE: building is in {f['city']}, not {city} "
                     f"(metro code)")]
            scored.append({
                "fac_id": f["fac_id"], "name": f["name"],
                "org": f["org_name"] or "", "lat": f["lat"], "lon": f["lon"],
                "score": round(_noisy_or([w for _, w, _ in sigs]), 3),
                "signals": [{"source": s, "weight": w, "detail": d}
                            for s, w, d in sigs],
            })

    scored.sort(key=lambda s: (-s["score"], -pop.get(s["fac_id"], 0),
                               s["name"] or ""))

    top = scored[0]
    second = scored[1]["score"] if len(scored) > 1 else 0.0
    # M5: fac_code LOST its certainty-gate power. The audit found the
    # org-gated code path shipped with certainty on ZERO validated cases
    # (39% of the census's "certain" buildings rode on it) and no accuracy
    # column exists anywhere for facility codes. Codes still score; only
    # brand and IXP-housing evidence can make a pin "certain", and a code
    # no longer waives the score-margin requirement. Re-promotion needs a
    # measured precision on >= 100 anchored cases (report/facility stats).
    hard_evidence = any(s["source"] in ("fac_brand", "fac_ixp")
                        for s in top["signals"])
    certain = (top["score"] >= 0.70 and hard_evidence
               and (len(scored) == 1 or top["score"] - second >= 0.25))
    if certain:
        why = "; ".join(s["detail"] for s in top["signals"]
                        if s["source"] != "fac_popular")
        statement = (f"{top['name']} ({top['org']}) — score {top['score']:.2f}: "
                     f"{why}")
    else:
        statement = (f"{len(scored)} candidate facilities in {city}; "
                     f"best guess {top['name']} at {top['score']:.2f}")
    return {"city": city, "country": cc, "facilities": scored[:limit],
            "total_in_city": len(scored), "certain": certain,
            "statement": statement}
