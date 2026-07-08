"""From a city verdict to a ranked list of BUILDINGS (PeeringDB facilities).

Once the city is settled the answer set becomes finite: PeeringDB lists the
datacenters of that metro. This module scores each of them against every
scrap of facility-level evidence we hold, the same way the city scorer works
— independent signals fused with noisy-OR, weIGHTS measured, evidence kept:

    fac_brand    the hostname carries the facility OPERATOR's brand token
                 ("eqx", "eqix", "telehouse", "dlr", ...). Measured in
                 experiment/DC_TOKEN_FINDINGS.md: 79-84% of anchored brand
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
    fac_popular  static prior: buildings hosting many networks are far more
                 likely last-hop destinations than empty ones. Scaled by
                 sqrt(tenant count), capped low — a tiebreaker, not evidence.
    fac_lone     it is the only listed facility in the city: whatever lands
                 in this city lands here (as far as PeeringDB knows).

Next week BGP arrives: origin-ASN -> netfac becomes one more signal function
here (same shape as fac_netfac, fed by announced-prefix data) — nothing else
changes. That is the contract: one function per evidence kind, all fused the
same way.
"""
from __future__ import annotations

import re
from collections import defaultdict

from .. import config
from ..hostname.domains import registered_domain
from ..hostname.gazetteer import city_match, norm
from ..store import db as dbm

# Curated colo-brand aliases (from experiment/dc_tokens.py). Each alias maps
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


_POP_CACHE: dict | None = None


def _popularity(conn) -> dict:
    """fac_id -> number of networks present (netfac tenants)."""
    global _POP_CACHE
    if _POP_CACHE is None:
        _POP_CACHE = {r["fac_id"]: r["c"] for r in conn.execute(
            "SELECT fac_id, COUNT(*) c FROM netfac GROUP BY fac_id")}
    return _POP_CACHE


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
    facility table per call.
    """
    cc = (country or "").upper()
    if facs is None:
        facs = [f for f in conn.execute(
            "SELECT fac_id, name, city, country, lat, lon, org_name "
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

    pop = _popularity(conn)
    lone = len(facs) == 1
    scored = []
    for f in facs:
        org_sq = _squash(f["org_name"]) + _squash(f["name"])
        sigs = []
        for alias in sorted(matched_aliases):
            if any(b in org_sq for b in BRAND_ALIASES[alias]):
                sigs.append(("fac_brand", config.PRIORS["fac_brand"],
                             f"hostname token '{alias}' names {f['org_name'] or f['name']}"))
                break
        if sigs:                                  # codes only count brand-gated
            codes = _fac_codes(f["name"]) & parts
            if codes:
                sigs.append(("fac_code", config.PRIORS["fac_code"],
                             f"facility code '{sorted(codes)[0]}' in hostname"))
        if f["fac_id"] in housed:
            names = ", ".join(ix_names[i] for i in sorted(housed[f["fac_id"]]))
            sigs.append(("fac_ixp", config.PRIORS["fac_ixp"],
                         f"IP is on {names}, which is housed here"))
        if f["fac_id"] in present:
            a = sorted(present[f["fac_id"]])[0]
            sigs.append(("fac_netfac", config.PRIORS["fac_netfac"],
                         f"operator AS{a} lists presence here"))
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
    hard_evidence = any(s["source"] in ("fac_brand", "fac_code", "fac_ixp")
                        for s in top["signals"])
    has_code = any(s["source"] == "fac_code" for s in top["signals"])
    certain = (top["score"] >= 0.70 and hard_evidence
               and (len(scored) == 1 or top["score"] - second >= 0.25
                    or has_code))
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
