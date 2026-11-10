"""The decision table: one row per hop IP with every input and decision.

The pipeline stages report to one DecisionTable through its record_*
methods; at the end of the run it is written once, as table `decision` in
the run database and as <run>.decisions.csv (sorted by IP) with a manifest.

Column groups:
    A  identity and instruments    F  verdict
    B  candidates and fusion       G  facility rank
    C  lock decision               H  comparison with IPinfo (cmp_*)
    D  dialect rules               I  datacenter step (dc_*)
    E  inheritance from neighbors  J  role in the trace set + prior knowledge

The column reference DECISION_TABLE.md is generated from COLUMNS
(`python -m dcgeo2 export --doc`). Columns may be added, never renamed.
"""
from __future__ import annotations

import csv
import ipaddress
import json
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from .. import settings
from ..evaluation.grading import grade_claim
from ..hostname.operator import registered_domain
from ..hostname.readings import blocked_tokens
from ..hostname.tokens import geo_tokens
from ..pipeline.dialects import teaching_tokens
from ..pipeline.geometry import Disk, city_coords, haversine_km, inside_disk
from ..pipeline.locking import INHERIT_RESULTS, REFUSAL_CODES
from ..storage.database import PrefixIndex
from ..storage.ledger import run_sort_key

GROUPS = {
    "A": "identity + instruments (pass 0, reverse-DNS)",
    "B": "candidates + fusion (the last pass that fused this IP)",
    "C": "lock decision (every pass)",
    "D": "dialects",
    "E": "inheritance (G=1)",
    "F": "verdict",
    "G": "facility (gen-0 city locks at/above the facility floor)",
    "H": "comparison — IPinfo, opened after prediction (cmp_*)",
    "I": "datacenter (every city claim -> PeeringDB buildings, pipeline/datacenters.py)",
    "J": "role + prior knowledge (the trace set's own targets; what the DB knew at run start)",
}

# (group, column, SQL type, meaning), in CSV column order.
COLUMNS = [
    ("A", "ip", "TEXT", "the hop IP; one row per unique public hop IP"),
    ("A", "ip_version", "INTEGER", "4 or 6"),
    ("A", "appearances", "INTEGER", "measurements the IP occurs in: Atlas hop slots, M-Lab tests (node table)"),
    ("A", "n_probes", "INTEGER", "distinct probes that saw the IP"),
    ("A", "degree", "INTEGER", "distinct neighbors in the path-union graph (both directions)"),
    ("A", "is_skeleton", "INTEGER", "1 = high recurrence x degree (node table)"),
    ("A", "hostname", "TEXT", "reverse-DNS name, empty when none"),
    ("A", "ptr_status", "TEXT", "resolver status: NOERROR / NXDOMAIN / TIMEOUT / ... (empty from an old cache)"),
    ("A", "ptr_source", "TEXT", "live (zdns this run) or cache (a reused resolution file)"),
    ("A", "operator", "TEXT", "registered domain of the hostname"),
    ("A", "tokens_full", "TEXT", "geo-candidate tokens of the hostname (space-joined, sorted)"),
    ("A", "tokens_whole_labels", "TEXT", "the subset that was an entire dot-label"),
    ("A", "tokens_windows_n", "INTEGER", "number of 4-6 char windows offered to the CLLI decoder"),
    ("A", "tokens_blocked", "TEXT", "tokens the frozen poison list silenced"),
    ("A", "ixp_ix_name", "TEXT", "exchange whose peering LAN contains the IP (PeeringDB LPM)"),
    ("A", "ixp_city", "TEXT", "the LAN's PeeringDB city"),
    ("A", "ixp_cc", "TEXT", "the LAN's country"),
    ("A", "bgp_origin_asn", "INTEGER", "origin ASN of the covering announced prefix (bview majority)"),
    ("A", "bgp_agreement", "REAL", "share of collector peers agreeing on that origin (1.0 = unanimous)"),
    ("A", "disk_radius_km", "REAL", "tightest sound probe path disk, km (100 km/ms x min RTT)"),
    ("A", "disk_lat", "REAL", "disk center = the probe's latitude"),
    ("A", "disk_lon", "REAL", "disk center = the probe's longitude"),
    ("A", "anycast_suspect", "INTEGER", "1 = two disks from distinct probes cannot intersect; the disk then constrains nothing"),
    ("B", "scored_pass", "INTEGER", "the pass whose fusion this group shows (the last one that touched the IP)"),
    ("B", "candidates", "TEXT", "JSON list of [source, token, city, cc, lat, lon, weight, in_disk, km_outside]; in_disk null = no coordinates or no disk"),
    ("B", "n_candidates", "INTEGER", "candidates offered to the fuser"),
    ("B", "n_vetoed", "INTEGER", "candidates outside the disk (+slack): weight set to 0 by the fuser"),
    ("B", "evidence_units", "TEXT", "JSON {unit: weight}; tok:<token> or src:<source> — one vote per unit"),
    ("B", "country_boosters", "INTEGER", "0.10 country-consistency boosters applied to the winner"),
    ("B", "top1_city", "TEXT", "winning place"),
    ("B", "top1_cc", "TEXT", "winning place's country"),
    ("B", "top1_p", "REAL", "noisy-OR probability of the winner"),
    ("B", "top2_city", "TEXT", "runner-up place"),
    ("B", "top2_p", "REAL", "its probability"),
    ("B", "top3_city", "TEXT", "third place"),
    ("B", "top3_p", "REAL", "its probability"),
    ("B", "fusion_formula", "TEXT", "the noisy-OR product as printed by the fuser"),
    ("C", "lock_class", "TEXT", "ixp / dns_airport / dns_clli / dns_city / dialect_rule / disk / neighbor; empty = never locked"),
    ("C", "lock_generation", "INTEGER", "0 = class+disk or physics; 1 = inherited from a gen-0 neighbor"),
    ("C", "lock_pass", "INTEGER", "the pass that locked the IP"),
    ("C", "lock_T", "REAL", "the T floor of that pass"),
    ("C", "lock_token", "TEXT", "the hostname token of the class evidence (empty for ixp / disk / neighbor)"),
    ("C", "lock_detail", "TEXT", "the class evidence's note"),
    ("C", "lock_refused", "TEXT", "JSON list of refusal codes from the LAST gen-0 attempt (empty when locked): no-verdict, no-disk, outside-disk, class-outside-disk, city-fragment, airport-no-corroboration, below-T, no-class"),
    ("C", "passes", "TEXT", "JSON list of [pass, T, p, city, result, codes] for every pass that fused this IP; result = lock:<class> / refused / inherit / inherit-refused / raised:<class> (a rule mined later in the run raised the lock's p, same place)"),
    ("D", "dialect_hits", "TEXT", "JSON list of [operator, token, city, cc, n, holdout] for every stored dialect rule the hostname matched"),
    ("D", "taught_tokens", "TEXT", "tokens of THIS IP's gen-0 lock that support a stored dialect rule (space-joined)"),
    ("D", "dialect_note", "TEXT", "gen0-teach / dialect-taught / inherited / empty (not locked)"),
    ("E", "anchor_cities_any", "INTEGER", "distinct gen-0 anchor cities adjacent in the graph (any delta)"),
    ("E", "anchor_cities_in_budget", "INTEGER", "of those, within the |delta median| budget"),
    ("E", "ambiguity_flag", "INTEGER", "1 = adjacent to >= 2 distinct anchor cities (backbone/anycast look); inherits nothing"),
    ("E", "neighbor_anchor_city", "TEXT", "the single anchor city offered (when exactly one was in budget)"),
    ("E", "neighbor_anchor_cc", "TEXT", "its country"),
    ("E", "neighbor_delta_ms", "REAL", "|delta median| to that anchor, ms"),
    ("E", "neighbor_n_obs", "INTEGER", "edge observations behind the delta"),
    ("E", "inherit_result", "TEXT", "locked / no-disk / not-located / disagrees / below-T / outside-disk / empty (no attempt)"),
    ("F", "status", "TEXT", "locked-gen0 / locked-gen1 / verdict (located, not locked) / vetoed (every candidate outside the disk, p = 0) / silent (no candidate at all)"),
    ("F", "city", "TEXT", "the run's city claim (empty for country-only or silent)"),
    ("F", "cc", "TEXT", "the run's country claim"),
    ("F", "lat", "REAL", "claim coordinates (the lock's when locked)"),
    ("F", "lon", "REAL", ""),
    ("F", "p", "REAL", "raw fused probability (no calibration exists)"),
    ("F", "granularity", "TEXT", "city / metro / region / country"),
    ("F", "radius_km", "REAL", "the claim's radius as the fuser states it"),
    ("F", "sources", "TEXT", "evidence sources behind the claim, '+'-joined"),
    ("G", "fac_eligible", "INTEGER", "1 = gen-0 city lock at/above the facility floor (--fac-min-p)"),
    ("G", "fac_no_listing", "INTEGER", "1 = PeeringDB lists no facility in the lock city"),
    ("G", "fac_n_in_city", "INTEGER", "facilities ranked in that city"),
    ("G", "fac_top1_id", "INTEGER", "PeeringDB fac_id of the best building"),
    ("G", "fac_top1_name", "TEXT", "its name"),
    ("G", "fac_top1_score", "REAL", "its noisy-OR score"),
    ("G", "fac_top2_name", "TEXT", "runner-up building"),
    ("G", "fac_top2_score", "REAL", "its score"),
    ("G", "fac_margin", "REAL", "top1 - top2"),
    ("G", "fac_certain", "INTEGER", "1 = certainty gate passed (brand / IXP-housing evidence, score >= 0.70, margin >= 0.25)"),
    ("G", "fac_signals", "TEXT", "JSON list of source:weight behind the top building"),
    ("H", "cmp_epoch", "TEXT", "IPinfo epoch compared against"),
    ("H", "cmp_city", "TEXT", "IPinfo's city"),
    ("H", "cmp_cc", "TEXT", "IPinfo's country"),
    ("H", "cmp_lat", "REAL", "IPinfo's coordinates"),
    ("H", "cmp_lon", "REAL", ""),
    ("H", "cmp_level", "TEXT", "level the claim was compared at: city / region / country"),
    ("H", "cmp_agree_exact", "INTEGER", "1 = same city name (names_match) or same country for country claims"),
    ("H", "cmp_agree_40km", "INTEGER", "1 = exact or within METRO_KM (40 km)"),
    ("H", "cmp_dist_km", "REAL", "distance between our claim and IPinfo's point"),
    ("H", "cmp_ours_in_disk", "INTEGER", "1 = our claim lies inside the IP's disk (+slack); empty without a disk or claim"),
    ("H", "cmp_ipinfo_in_disk", "INTEGER", "1 = IPinfo's point lies inside the disk; empty without a disk"),
    ("H", "cmp_adjudication", "TEXT", "agree / ours-fits / ipinfo-fits / both-fit / neither / no-disk / no-claim / ungradable / no-ipinfo"),
    ("H", "cmp_bulk_cell", "INTEGER", "1 = IPinfo row sits in a flagged bulk-default (operator x city) cell"),
    ("I", "dc_bucket", "TEXT", "one / multiple / not-in-peeringdb (AS known, city has buildings, none lists the AS) / no-asn (no exchange LAN, no announced prefix) / none (no PeeringDB building within DC_RADIUS_KM); empty = no city claim"),
    ("I", "dc_via", "TEXT", "ixp (the exchange LAN's housing buildings) / asn (origin AS presence or org ownership); empty unless one/multiple"),
    ("I", "dc_as_links", "TEXT", "presence (netfac) / owned (the AS's org owns it) / presence+owned — what tied the AS to the buildings"),
    ("I", "dc_n_near", "INTEGER", "PeeringDB buildings within DC_RADIUS_KM of the city claim (+ coordinate-less ones filed under its name)"),
    ("I", "dc_n", "INTEGER", "buildings the evidence left (1 = one, 2+ = multiple)"),
    ("I", "dc_fac_ids", "TEXT", "JSON list of those PeeringDB fac_ids, busiest (most networks present) first, at most 30"),
    ("I", "dc_names", "TEXT", "their names, first 5, ' | '-joined"),
    ("I", "dc_as_in_peeringdb", "INTEGER", "1 = the origin AS has a PeeringDB network record; empty = no origin"),
    ("I", "dc_watch_asn", "INTEGER", "1 = origin AS on DC_WATCH_ASNS (clouds + fac_bgp measured-wrong); flagged, never dropped"),
    ("J", "role", "TEXT", "hop / destination / both — destination = answered as the target of a trace in this run's trace set; both = also answered as an intermediate hop of another trace"),
    ("J", "n_as_destination", "INTEGER", "traces whose target this IP is and that it answered (once per trace; M-Lab: per link trace)"),
    ("J", "n_as_hop", "INTEGER", "hop occurrences where this IP was NOT the trace's target"),
    ("J", "prior_seen", "INTEGER", "1 = an earlier run in this DB already held the IP (hostname corpus at run start); empty = fresh DB (indrun)"),
    ("J", "prior_locked", "INTEGER", "1 = an earlier run in this DB locked the IP; empty = fresh DB"),
    ("J", "prior_run", "TEXT", "the run of that lock (the newest earlier one)"),
    ("J", "prior_lock_class", "TEXT", "its lock class"),
    ("J", "prior_city", "TEXT", "its city"),
    ("J", "prior_cc", "TEXT", "its country"),
    ("J", "prior_lat", "REAL", "its coordinates"),
    ("J", "prior_lon", "REAL", ""),
    ("J", "prior_dist_km", "REAL", "distance from that lock to this run's claim (lat/lon of group F); empty when either is missing"),
]
NAMES = [c[1] for c in COLUMNS]
# Cast each value to its column type so the CSV written by the run and a
# later re-export from SQLite print identically (REAL 50 -> 50.0).
CASTS = [float if t == "REAL" else int if t == "INTEGER" else None
         for _g, _n, t, _m in COLUMNS]
JSON_STYLE = {"separators": (",", ":"), "ensure_ascii": False}
DOC_PATH = Path(__file__).resolve().parents[1] / "DECISION_TABLE.md"


def _rounded(x, digits=4):
    return None if x is None else round(x, digits)


def _flag(x):
    return None if x is None else int(bool(x))


class NodeRow(NamedTuple):
    appearances: int
    n_probes: int
    is_skeleton: int
    disk_radius_km: float | None
    disk_lat: float | None
    disk_lon: float | None
    anycast_suspect: int


@dataclass
class FusionRecord:
    """The latest fusion of one IP: its group-B columns plus what other
    groups take from it."""
    columns: dict
    exchange: tuple | None   # (name, city, country) of the IP's exchange LAN
    radius_km: float | None
    floor: float
    refusals: list


class DecisionTable:
    """Collects what every stage did with every IP, then writes the table."""

    def __init__(self, run_id: str, ips):
        self.run_id = run_id
        self.ips = sorted(ips)
        self.host_by_ip: dict = {}
        self.status_by_ip: dict = {}
        self.ptr_source = ""
        self.cmp_epoch = None
        self._fusion: dict = {}                 # ip -> FusionRecord
        self._passes: dict = defaultdict(list)  # ip -> [[pass, T, p, city, result, codes]]
        self._inheritance: dict = {}            # ip -> group E
        self._tokens: dict = {}                 # ip -> group A token columns
        self._dialect: dict = {}                # ip -> (hits json, taught tokens)
        self._facility: dict = {}               # ip -> group G
        self._comparison: dict = {}             # ip -> group H
        self._datacenter: dict = {}             # ip -> group I
        self._roles: dict = {}                  # ip -> (n as destination, n as hop)
        self._prior: dict | None = None
        self._nodes: dict | None = None

    # ---- trace set and prior knowledge ---------------------------------
    def record_roles(self, roles: dict) -> None:
        self._roles = roles

    def record_prior(self, prior: dict | None) -> None:
        self._prior = prior

    # ---- reverse DNS ---------------------------------------------------
    def record_resolution(self, host_by_ip: dict, status_by_ip: dict,
                          resolver_stats: dict) -> None:
        self.host_by_ip = host_by_ip
        self.status_by_ip = status_by_ip
        self.ptr_source = ("cache" if (resolver_stats or {}).get("from_cache")
                           else "live")

    # ---- the lock loop -------------------------------------------------
    def record_fusion(self, ip: str, pass_no: int, floor: float, cands, fusion,
                      disk, lock, reasons, kind: str = "score") -> None:
        """One fusion of one IP and its lock decision. `kind` is "score",
        "inherit" or "upgrade"."""
        listed = []
        n_vetoed = 0
        for c in cands:
            in_disk = None
            km_outside = None
            if disk is not None and c.lat is not None and c.source != "disk":
                d = haversine_km((disk.lat, disk.lon), (c.lat, c.lon))
                in_disk = d <= disk.radius_km + settings.DISK_SLACK_KM
                if not in_disk:
                    km_outside = round(d - disk.radius_km)
                    n_vetoed += 1
            listed.append([c.source, c.token or "", c.city, c.country,
                           _rounded(c.lat), _rounded(c.lon), round(c.weight, 3),
                           _flag(in_disk), km_outside])
        runner_ups = fusion.runner_ups
        exchange = next((c for c in cands if c.source == "ixp"), None)
        self._fusion[ip] = FusionRecord(
            columns={
                "scored_pass": pass_no,
                "candidates": json.dumps(listed, **JSON_STYLE),
                "n_candidates": len(cands),
                "n_vetoed": n_vetoed,
                "evidence_units": json.dumps(fusion.evidence_units, **JSON_STYLE),
                "country_boosters": fusion.country_boosters,
                "top1_city": fusion.city or "",
                "top1_cc": fusion.country or "",
                "top1_p": fusion.probability,
                "top2_city": runner_ups[0][0] if len(runner_ups) > 0 else "",
                "top2_p": runner_ups[0][2] if len(runner_ups) > 0 else None,
                "top3_city": runner_ups[1][0] if len(runner_ups) > 1 else "",
                "top3_p": runner_ups[1][2] if len(runner_ups) > 1 else None,
                "fusion_formula": fusion.formula,
            },
            exchange=((exchange.detail or "", exchange.city, exchange.country)
                      if exchange else None),
            radius_km=fusion.radius_km,
            floor=floor,
            refusals=list(reasons or ()))
        if lock:
            result = ("inherit" if kind == "inherit" else
                      f"raised:{lock.lock_class}" if kind == "upgrade" else
                      f"lock:{lock.lock_class}")
        else:
            result = "inherit-refused" if kind == "inherit" else "refused"
        self._passes[ip].append([pass_no, floor, fusion.probability,
                                 fusion.city or "", result, list(reasons or ())])

    def record_neighbors(self, ip: str, n_any: int, n_in_budget: int) -> None:
        entry = self._inheritance.setdefault(ip, {})
        entry.update(anchor_cities_any=n_any, anchor_cities_in_budget=n_in_budget,
                     ambiguity_flag=int(n_any >= 2))

    def record_inheritance(self, ip: str, city: str, cc: str, delta_ms: float,
                           n_obs: int, result: str) -> None:
        entry = self._inheritance.setdefault(ip, {})
        entry.update(neighbor_anchor_city=city, neighbor_anchor_cc=cc,
                     neighbor_delta_ms=_rounded(delta_ms, 3),
                     neighbor_n_obs=n_obs, inherit_result=result)

    # ---- dialect rules (after the final mining) ------------------------
    def record_dialects(self, conn, rules: dict, locks: dict) -> None:
        """Token columns for every hostname, the rules it matched and, for
        teaching locks, which of its tokens support a stored rule."""
        blocked = blocked_tokens(conn)
        stored: dict = defaultdict(set)
        for r in conn.execute("SELECT operator, token FROM dialect_rule"):
            stored[r["operator"]].add(r["token"])
        for ip, host in self.host_by_ip.items():
            if not host:
                continue
            parsed = geo_tokens(host)
            operator = registered_domain(host)
            self._tokens[ip] = (
                operator, " ".join(sorted(parsed.tokens)),
                " ".join(sorted(parsed.whole_labels)), len(parsed.windows),
                " ".join(sorted(t for t in parsed.tokens if t in blocked)))
            operator_rules = rules.get(operator) or {}
            hits = [[operator, token, r["city"], r.get("country") or "", r.get("n"),
                     _rounded(r.get("holdout_accuracy"), 3)]
                    for token, r in sorted(operator_rules.items())
                    if token in parsed.tokens]
            taught = ""
            lock = locks.get(ip)
            if lock and lock.generation == 0 and lock.lock_class != "dialect_rule" \
                    and operator in stored:
                taught = " ".join(sorted(teaching_tokens(host, operator)
                                         & stored[operator]))
            if hits or taught:
                self._dialect[ip] = (json.dumps(hits, **JSON_STYLE) if hits else "",
                                     taught)

    # ---- buildings -----------------------------------------------------
    def record_facility(self, ip: str, ranking: dict | None) -> None:
        """`ranking` from facilities.rank_buildings, or None for no listing."""
        if ranking is None or not ranking.get("facilities"):
            self._facility[ip] = {"fac_eligible": 1, "fac_no_listing": 1}
            return
        facs = ranking["facilities"]
        top = facs[0]
        second = facs[1] if len(facs) > 1 else None
        self._facility[ip] = {
            "fac_eligible": 1, "fac_no_listing": 0,
            "fac_n_in_city": ranking.get("total_in_city", len(facs)),
            "fac_top1_id": top["fac_id"], "fac_top1_name": top["name"],
            "fac_top1_score": top["score"],
            "fac_top2_name": second["name"] if second else "",
            "fac_top2_score": second["score"] if second else None,
            "fac_margin": round(top["score"] - (second["score"] if second else 0.0), 3),
            "fac_certain": int(bool(ranking.get("certain"))),
            "fac_signals": json.dumps(
                [f"{s['source']}:{s['weight']}" for s in top["signals"]],
                **JSON_STYLE),
        }

    def record_datacenter(self, ip: str, result: dict) -> None:
        self._datacenter[ip] = result

    # ---- comparison with IPinfo ----------------------------------------
    def record_comparison(self, conn, epoch: str, truth_map: dict,
                          verdicts: dict, bulk_flagged: set) -> Counter:
        """For every IP IPinfo covers: its claim, agreement at our claim's
        level, and which of the two lies inside the hop's disk. Returns the
        adjudication counts."""
        self.cmp_epoch = epoch
        nodes = self.nodes(conn)
        counts = Counter()
        for ip in self.ips:
            truth = truth_map.get(ip)
            if truth is None:
                continue
            h = {"cmp_epoch": epoch, "cmp_city": truth["city"] or "",
                 "cmp_cc": (truth["country"] or "").upper(),
                 "cmp_lat": _rounded(truth["lat"]), "cmp_lon": _rounded(truth["lon"]),
                 "cmp_bulk_cell": int(ip in bulk_flagged)}
            node = nodes.get(ip)
            disk = None
            if node and node.disk_radius_km is not None and not node.anycast_suspect:
                disk = Disk(node.disk_lat, node.disk_lon, node.disk_radius_km)
            theirs = (truth["lat"], truth["lon"]) if truth["lat"] is not None else None
            if disk is not None and theirs is not None:
                h["cmp_ipinfo_in_disk"] = int(inside_disk(theirs, disk))
            v = verdicts.get(ip)
            if not v or not v.located or (v.p or 0) <= 0:
                h["cmp_adjudication"] = "no-claim"
            else:
                grade = grade_claim(conn, v, truth)
                ours = ((v.lat, v.lon) if v.lat is not None
                        else (city_coords(conn, v.city, v.country) if v.city else None))
                if disk is not None and ours is not None:
                    h["cmp_ours_in_disk"] = int(inside_disk(ours, disk))
                if grade is None:
                    h["cmp_adjudication"] = "ungradable"
                else:
                    h.update(cmp_level=grade["level"],
                             cmp_agree_exact=int(bool(grade["exact"])),
                             cmp_agree_40km=int(bool(grade["metro"])),
                             cmp_dist_km=_rounded(grade["dist"], 1))
                    if grade["metro"]:
                        outcome = "agree"
                    elif disk is None:
                        outcome = "no-disk"
                    else:
                        ours_in = h.get("cmp_ours_in_disk") == 1
                        theirs_in = h.get("cmp_ipinfo_in_disk") == 1
                        outcome = ("both-fit" if ours_in and theirs_in else
                                   "ours-fits" if ours_in else
                                   "ipinfo-fits" if theirs_in else "neither")
                    h["cmp_adjudication"] = outcome
            counts[h["cmp_adjudication"]] += 1
            self._comparison[ip] = h
        return counts

    # ---- writing -------------------------------------------------------
    def nodes(self, conn) -> dict:
        """ip -> NodeRow, read once."""
        if self._nodes is None:
            self._nodes = {r[0]: NodeRow(*r[1:]) for r in conn.execute(
                "SELECT ip, appearances, n_probes, is_skeleton, "
                "disk_radius_km, disk_lat, disk_lon, anycast_suspect FROM node")}
        return self._nodes

    def _row(self, ip, node, degree, origins, verdict, lock) -> list:
        d: dict = {"ip": ip}
        try:
            d["ip_version"] = ipaddress.ip_address(ip).version
        except ValueError:
            d["ip_version"] = None
        if node:
            (d["appearances"], d["n_probes"], d["is_skeleton"], d["disk_radius_km"],
             d["disk_lat"], d["disk_lon"], d["anycast_suspect"]) = node
        d["degree"] = degree
        host = self.host_by_ip.get(ip) or ""
        d["hostname"] = host
        d["ptr_status"] = self.status_by_ip.get(ip) or ""
        d["ptr_source"] = self.ptr_source
        tokens = self._tokens.get(ip)
        if tokens:
            (d["operator"], d["tokens_full"], d["tokens_whole_labels"],
             d["tokens_windows_n"], d["tokens_blocked"]) = tokens
        elif host:
            d["operator"] = registered_domain(host)
        route = origins.lookup(ip) if len(origins) else None
        if route:
            d["bgp_origin_asn"], d["bgp_agreement"] = route

        fusion = self._fusion.get(ip)
        if fusion:
            d.update(fusion.columns)
            d["lock_refused"] = (json.dumps(fusion.refusals, **JSON_STYLE)
                                 if fusion.refusals else "")
            if fusion.exchange:
                d["ixp_ix_name"], d["ixp_city"], d["ixp_cc"] = fusion.exchange
        passes = self._passes.get(ip)
        if passes:
            d["passes"] = json.dumps(passes, **JSON_STYLE)
        if lock:
            d["lock_class"] = lock.lock_class
            d["lock_generation"] = lock.generation
            d["lock_pass"] = lock.pass_no
            d["lock_T"] = fusion.floor if fusion else None
            d["lock_token"] = lock.token or ""
            d["lock_detail"] = lock.detail or ""
            d["lock_refused"] = ""
            d["dialect_note"] = ("inherited" if lock.generation == 1 else
                                 "dialect-taught" if lock.lock_class == "dialect_rule"
                                 else "gen0-teach")
        dialect = self._dialect.get(ip)
        if dialect:
            d["dialect_hits"], d["taught_tokens"] = dialect
        d.update(self._inheritance.get(ip) or {})

        if lock:
            d["status"] = f"locked-gen{lock.generation}"
        elif verdict and verdict.located:
            d["status"] = "verdict" if (verdict.p or 0) > 0 else "vetoed"
        else:
            d["status"] = "silent"
        if verdict and verdict.located:
            d["city"] = verdict.city or ""
            d["cc"] = verdict.country or ""
            d["lat"] = _rounded(lock.lat if lock else verdict.lat)
            d["lon"] = _rounded(lock.lon if lock else verdict.lon)
            d["p"] = verdict.p
            d["granularity"] = verdict.granularity or ""
            d["radius_km"] = fusion.radius_km if fusion else None
            d["sources"] = "+".join(verdict.sources or ())

        d.update(self._facility.get(ip) or {})
        d.update(self._datacenter.get(ip) or {})
        comparison = self._comparison.get(ip)
        if comparison:
            d.update(comparison)
        elif self.cmp_epoch:
            d["cmp_epoch"] = self.cmp_epoch
            d["cmp_adjudication"] = "no-ipinfo"

        n_destination, n_hop = self._roles.get(ip, (0, 0))
        if n_destination or n_hop:
            d["role"] = ("both" if n_destination and n_hop else
                         "destination" if n_destination else "hop")
            d["n_as_destination"], d["n_as_hop"] = n_destination, n_hop
        if self._prior is not None:
            d["prior_seen"] = int(ip in self._prior["seen"])
            prior_lock = self._prior["locks"].get(ip)
            d["prior_locked"] = int(prior_lock is not None)
            if prior_lock:
                (d["prior_run"], d["prior_lock_class"], d["prior_city"],
                 d["prior_cc"], d["prior_lat"], d["prior_lon"]) = prior_lock
                if None not in (prior_lock[4], prior_lock[5], d.get("lat"), d.get("lon")):
                    d["prior_dist_km"] = _rounded(haversine_km(
                        (prior_lock[4], prior_lock[5]), (d["lat"], d["lon"])), 1)

        return [x if x is None or cast is None else cast(x)
                for x, cast in ((d.get(n), cast) for n, cast in zip(NAMES, CASTS))]

    def write(self, conn, verdicts: dict, locks: dict, manifest: dict,
              out_dir: Path) -> dict:
        """Write table `decision` for this run plus the CSV and its manifest."""
        started = time.monotonic()
        out_dir.mkdir(parents=True, exist_ok=True)
        nodes = self.nodes(conn)
        degree: Counter = Counter()
        for a, b in conn.execute("SELECT ip_a, ip_b FROM edge"):
            degree[a] += 1
            degree[b] += 1
        origins = PrefixIndex(
            (version, plen, start, (origin, agreement))
            for version, plen, start, origin, agreement in conn.execute(
                "SELECT version, prefixlen, start, origin, agreement "
                "FROM prefix_origin"))
        ensure_table(conn)
        conn.execute("DELETE FROM decision WHERE run_id=?", (self.run_id,))
        insert = (f"INSERT INTO decision(run_id,{','.join(NAMES)}) VALUES "
                  f"({','.join('?' * (len(NAMES) + 1))})")
        csv_path = out_dir / f"{self.run_id}.decisions.csv"
        status: Counter = Counter()
        status_index = NAMES.index("status")
        batch = []
        with open(csv_path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(NAMES)
            for ip in self.ips:
                row = self._row(ip, nodes.get(ip), degree.get(ip, 0), origins,
                                verdicts.get(ip), locks.get(ip))
                status[row[status_index]] += 1
                writer.writerow(["" if x is None else x for x in row])
                batch.append((self.run_id, *row))
                if len(batch) >= 20000:
                    conn.executemany(insert, batch)
                    batch = []
            if batch:
                conn.executemany(insert, batch)
        conn.commit()
        manifest_path = out_dir / f"{self.run_id}.decisions.manifest.json"
        manifest_path.write_text(json.dumps(
            {"run_id": self.run_id, "rows": len(self.ips), "columns": NAMES,
             "status": dict(status), "cmp_epoch": self.cmp_epoch,
             "inputs": manifest}, indent=2, default=str), encoding="utf-8")
        return {"csv": str(csv_path), "manifest": str(manifest_path),
                "rows": len(self.ips), "columns": len(NAMES),
                "status": dict(status),
                "seconds": round(time.monotonic() - started, 1)}


# ----------------------------------------------------------------------
# the stored table
# ----------------------------------------------------------------------
def ensure_table(conn) -> None:
    columns = ", ".join(f"{n} {t}" for _g, n, t, _m in COLUMNS)
    conn.execute(f"CREATE TABLE IF NOT EXISTS decision (run_id TEXT NOT NULL, "
                 f"{columns}, PRIMARY KEY (run_id, ip)) WITHOUT ROWID")
    # databases from before a column existed get it, empty for older runs
    have = {r[1] for r in conn.execute("PRAGMA table_info(decision)")}
    for _g, name, sql_type, _m in COLUMNS:
        if name not in have:
            conn.execute(f"ALTER TABLE decision ADD COLUMN {name} {sql_type}")


def stored_runs(conn) -> list[str]:
    """Run ids with a decision table in this database, oldest first."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                        "AND name='decision'").fetchone():
        return []
    return sorted((r[0] for r in conn.execute(
        "SELECT DISTINCT run_id FROM decision")), key=run_sort_key)


def export_csv(conn, run_id: str, path: Path) -> int:
    """Write a stored run's decision table as CSV again."""
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(NAMES)
        for r in conn.execute(f"SELECT {','.join(NAMES)} FROM decision "
                              f"WHERE run_id=? ORDER BY ip", (run_id,)):
            writer.writerow(["" if x is None else x for x in r])
            n += 1
    return n


def write_column_reference(path: Path | None = None) -> Path:
    """Regenerate DECISION_TABLE.md from COLUMNS."""
    path = path or DOC_PATH
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(column_reference())
    return path


def column_reference() -> str:
    lines = [
        "# The decision table", "",
        "One row per unique public hop IP of a run. Written at the end of "
        "`indrun` / `run` into the run database (table `decision`, keyed "
        "`run_id, ip`) and as plain CSV into the run folder, "
        "`dcgeo2/output/runs/<run>/<run>.decisions.csv` (sorted by IP), with "
        "`<run>.decisions.manifest.json` beside it. "
        "`python -m dcgeo2 --db <db> export` writes the CSV again.", "",
        "Each stage fills only its own column group. An empty cell means the "
        "stage had nothing to say (no hostname, no disk, never scored, ...). "
        "Columns may be added (edit `COLUMNS` in "
        "`dcgeo2/export/decision_table.py`, then run "
        "`python -m dcgeo2 export --doc`), never renamed.", "",
        f"{len(COLUMNS)} columns.", ""]
    for group, title in GROUPS.items():
        lines += [f"## {group} · {title}", "", "| column | type | meaning |",
                  "|---|---|---|"]
        lines += [f"| `{n}` | {t} | {meaning} |"
                  for g, n, t, meaning in COLUMNS if g == group]
        lines.append("")
    lines += [
        "## Codes", "",
        "**status** — `locked-gen0` class+disk or physics lock · "
        "`locked-gen1` inherited from one adjacent gen-0 anchor · "
        "`verdict` located but never locked · `vetoed` every candidate "
        "outside the disk (p = 0) · `silent` no candidate at all.", "",
        "**lock_refused / passes codes** — "
        + " · ".join(f"`{c}`" for c in REFUSAL_CODES)
        + ". `no-class`: no lock-eligible evidence class argued for the "
        "winning place; `class-outside-disk`: a class candidate existed but "
        "its own coordinates fall outside the disk; `city-fragment`: dns_city "
        "hit is not the full city word; `airport-no-corroboration`: airport "
        "code without a country token or a second city-granular token; "
        "`below-T`: eligible class found, fused p under the pass floor.", "",
        "**inherit_result** — "
        + " · ".join(f"`{c}`" for c in INHERIT_RESULTS)
        + ". `disagrees`: the fused verdict names another city than the "
        "anchor; `not-located`: no verdict with a city.", "",
        "**cmp_adjudication** — `agree` (≤ 40 km or same name) · "
        "`ours-fits` only our claim lies in the disk · `ipinfo-fits` · "
        "`both-fit` · `neither` · `no-disk` · `no-claim` (we placed nothing) "
        "· `ungradable` (IPinfo has no city for a city claim) · `no-ipinfo` "
        "(IPinfo has no row).", ""]
    return "\n".join(lines)
