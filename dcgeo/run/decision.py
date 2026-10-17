"""The decision table (plan D3): one row per unique public hop IP of a run,
every input and every intermediate decision as a column.

The stages do not write files of their own any more; they talk to ONE
recorder (`DecisionTable`) through the methods below, each stage filling
only its own column group:

    A  identity + instruments   pass 0 (graph, disks, BGP) + reverse-DNS
    B  candidates + fusion      the LAST pass that fused this IP
    C  lock decision            every pass, with the refusal codes
    D  dialects                 rules that fired / tokens this IP taught
    E  inheritance              the G=1 neighbor attempt
    F  verdict                  what the run finally says about the IP
    G  facility                 the PeeringDB building rank (locks only)
    H  comparison               IPinfo, written LAST, every column cmp_*
    I  datacenter               every city claim -> PeeringDB buildings
                                (run/datacenter.py; appended after H)

At the end of the run the table is written once: into the run DB as
table `decision` (keyed run_id, ip — the `run` flywheel stacks runs) and
exported as one plain CSV, sorted by IP, csv.writer, into the run's
folder: output/runs/<run>/<run>.decisions.csv with <run>.decisions.manifest.json
beside it naming the inputs. The CSV is the readable artifact; the table is the
queryable one; `find` renders the same row the batch wrote.

Variable-length material (candidate lists, evidence units, passes,
dialect hits, facility signals) lives in JSON columns so the fixed
columns stay flat. Column names and codes are frozen in
dcgeo/DECISION_TABLE.md (generated from COLUMNS below — tests/test_engine
keeps the two in step): adding a column is a documented change, renaming
one is not allowed.
"""
from __future__ import annotations

import csv
import ipaddress
import json
import time
from collections import Counter, defaultdict
from pathlib import Path

from ..core import config
from ..hostname import places, tokenize
from ..hostname.domains import registered_domain
from .geometry import city_coords
from ..compare import grade
from ..core.text import haversine_km
from ..store import db as dbm


GROUPS = {
    "A": "identity + instruments (pass 0, reverse-DNS)",
    "B": "candidates + fusion (the last pass that fused this IP)",
    "C": "lock decision (every pass)",
    "D": "dialects",
    "E": "inheritance (G=1)",
    "F": "verdict",
    "G": "facility (gen-0 city locks at/above the facility floor)",
    "H": "comparison — IPinfo, opened after prediction (cmp_*)",
    "I": "datacenter (every city claim -> PeeringDB buildings, run/datacenter.py)",
    "J": "role + prior knowledge (the trace set's own targets; what the DB knew at run start)",
}

# (group, column, SQL type, meaning). Order = CSV column order.
COLUMNS = [
    # ---- A ---------------------------------------------------------------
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
    # ---- B ---------------------------------------------------------------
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
    # ---- C ---------------------------------------------------------------
    ("C", "lock_class", "TEXT", "ixp / dns_airport / dns_clli / dns_city / dialect_rule / disk / neighbor (dns_locode before 2.2.0); empty = never locked"),
    ("C", "lock_generation", "INTEGER", "0 = class+disk or physics; 1 = inherited from a gen-0 neighbor"),
    ("C", "lock_pass", "INTEGER", "the pass that locked the IP"),
    ("C", "lock_T", "REAL", "the T floor of that pass"),
    ("C", "lock_token", "TEXT", "the hostname token of the class evidence (empty for ixp / disk / neighbor)"),
    ("C", "lock_detail", "TEXT", "the class evidence's note"),
    ("C", "lock_refused", "TEXT", "JSON list of refusal codes from the LAST gen-0 attempt (empty when locked): no-verdict, no-disk, outside-disk, class-outside-disk, city-fragment, airport-no-corroboration, below-T, no-class"),
    ("C", "passes", "TEXT", "JSON list of [pass, T, p, city, result, codes] for every pass that fused this IP; result = lock:<class> / refused / inherit / inherit-refused / raised:<class> (a rule mined later in the run raised the lock's p, same place)"),
    # ---- D ---------------------------------------------------------------
    ("D", "dialect_hits", "TEXT", "JSON list of [operator, token, city, cc, n, holdout] for every stored dialect rule the hostname matched"),
    ("D", "taught_tokens", "TEXT", "tokens of THIS IP's gen-0 lock that support a stored dialect rule (space-joined)"),
    ("D", "dialect_note", "TEXT", "gen0-teach / dialect-taught / inherited / empty (not locked)"),
    # ---- E ---------------------------------------------------------------
    ("E", "anchor_cities_any", "INTEGER", "distinct gen-0 anchor cities adjacent in the graph (any delta)"),
    ("E", "anchor_cities_in_budget", "INTEGER", "of those, within the |delta median| budget"),
    ("E", "ambiguity_flag", "INTEGER", "1 = adjacent to >= 2 distinct anchor cities (backbone/anycast look); inherits nothing"),
    ("E", "neighbor_anchor_city", "TEXT", "the single anchor city offered (when exactly one was in budget)"),
    ("E", "neighbor_anchor_cc", "TEXT", "its country"),
    ("E", "neighbor_delta_ms", "REAL", "|delta median| to that anchor, ms"),
    ("E", "neighbor_n_obs", "INTEGER", "edge observations behind the delta"),
    ("E", "inherit_result", "TEXT", "locked / already-locked / no-disk / not-located / disagrees / below-T / outside-disk / empty (no attempt)"),
    # ---- F ---------------------------------------------------------------
    ("F", "status", "TEXT", "locked-gen0 / locked-gen1 / verdict (located, not locked) / vetoed (every candidate outside the disk, p = 0) / silent (no candidate at all)"),
    ("F", "city", "TEXT", "the run's city claim (empty for country-only or silent)"),
    ("F", "cc", "TEXT", "the run's country claim"),
    ("F", "lat", "REAL", "claim coordinates (the lock's when locked)"),
    ("F", "lon", "REAL", ""),
    ("F", "p", "REAL", "raw fused probability (no calibration exists)"),
    ("F", "granularity", "TEXT", "city / metro / region / country"),
    ("F", "radius_km", "REAL", "the claim's radius as the fuser states it"),
    ("F", "sources", "TEXT", "evidence sources behind the claim, '+'-joined"),
    # ---- G ---------------------------------------------------------------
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
    # ---- H ---------------------------------------------------------------
    ("H", "cmp_epoch", "TEXT", "IPinfo epoch compared against"),
    ("H", "cmp_city", "TEXT", "IPinfo's city"),
    ("H", "cmp_cc", "TEXT", "IPinfo's country"),
    ("H", "cmp_lat", "REAL", "IPinfo's coordinates"),
    ("H", "cmp_lon", "REAL", ""),
    ("H", "cmp_level", "TEXT", "level the claim was compared at: city / region / country"),
    ("H", "cmp_agree_exact", "INTEGER", "1 = same city name (city_match) or same country for country claims"),
    ("H", "cmp_agree_40km", "INTEGER", "1 = exact or within METRO_KM (40 km)"),
    ("H", "cmp_dist_km", "REAL", "distance between our claim and IPinfo's point"),
    ("H", "cmp_ours_in_disk", "INTEGER", "1 = our claim lies inside the IP's disk (+slack); empty without a disk or claim"),
    ("H", "cmp_ipinfo_in_disk", "INTEGER", "1 = IPinfo's point lies inside the disk; empty without a disk"),
    ("H", "cmp_adjudication", "TEXT", "agree / ours-fits / ipinfo-fits / both-fit / neither / no-disk / no-claim / ungradable / no-ipinfo"),
    ("H", "cmp_bulk_cell", "INTEGER", "1 = IPinfo row sits in a flagged bulk-default (operator x city) cell"),
    # ---- I ---------------------------------------------------------------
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
_IDX = {n: i for i, n in enumerate(NAMES)}
# per-column casts so the CSV written by the run and a later re-export
# from the SQLite table print identically (REAL 50 -> 50.0 both ways)
_CAST = [float if t == "REAL" else int if t == "INTEGER" else None
         for _g, _n, t, _m in COLUMNS]
_JSON = {"separators": (",", ":"), "ensure_ascii": False}

REFUSAL_CODES = ("no-verdict", "no-disk", "outside-disk", "class-outside-disk",
                 "city-fragment", "airport-no-corroboration", "below-T",
                 "no-class")


def _r(x, nd=4):
    return None if x is None else round(x, nd)


def _flag(x):
    return None if x is None else int(bool(x))


def _in_disk(coord, disk) -> bool:
    return (coord is not None and disk is not None
            and haversine_km((disk[0], disk[1]), coord)
            <= disk[2] + config.DISK_SLACK_KM)


class _BgpIndex:
    """prefix_origin in memory: (plen, masked start) -> (origin, agreement).
    One dict lookup per stored prefix length instead of ~24 SQL point
    queries per IP (540k IPs x 24 queries was the slow way)."""

    def __init__(self, conn):
        self.by_ver: dict = {4: {}, 6: {}}
        plens: dict = {4: set(), 6: set()}
        for ver, plen, start, origin, agr in conn.execute(
                "SELECT version, prefixlen, start, origin, agreement "
                "FROM prefix_origin"):
            self.by_ver[ver][(plen, bytes(start))] = (origin, agr)
            plens[ver].add(plen)
        self.plens = {v: sorted(s, reverse=True) for v, s in plens.items()}
        self.n = sum(len(d) for d in self.by_ver.values())

    def lookup(self, ip: str):
        if not self.n:
            return None
        key, ver = dbm.ip_key(ip)
        if key is None:
            return None
        bits = len(key) * 8
        n = int.from_bytes(key, "big")
        table = self.by_ver.get(ver, {})
        for plen in self.plens.get(ver, ()):
            shift = bits - plen
            hit = table.get((plen, ((n >> shift) << shift)
                             .to_bytes(bits // 8, "big")))
            if hit:
                return hit
        return None


class DecisionTable:
    """The recorder every stage talks to, and the writer at the end."""

    def __init__(self, run_id: str, ips):
        self.run_id = run_id
        self.ips = sorted(ips)
        self.host_by_ip: dict = {}
        self.status_by_ip: dict = {}
        self.ptr_source = ""
        self._scored: dict = {}                 # ip -> group B (+ refusals)
        self._passes: dict = defaultdict(list)  # ip -> [[pass, T, p, ...]]
        self._inherit: dict = {}                # ip -> group E
        self._tokens: dict = {}                 # ip -> A token columns
        self._dialect: dict = {}                # ip -> (hits, taught)
        self._fac: dict = {}                    # ip -> group G
        self._cmp: dict = {}                    # ip -> group H
        self._dc: dict = {}                     # ip -> group I
        self._roles: dict = {}                  # ip -> (n_as_dst, n_as_hop)
        self._prior: dict | None = None         # ledger.prior_state(); None = fresh
        self._nodes: dict | None = None
        self.cmp_epoch = None

    # ------------------------------------------------------------------
    # pass 0 — role in the trace set + what the DB knew at run start
    # ------------------------------------------------------------------
    def roles(self, roles: dict) -> None:
        """roles = TraceSet.roles(): ip -> (n_as_destination, n_as_hop)."""
        self._roles = roles

    def prior(self, prior: dict | None) -> None:
        """prior = store.ledger.prior_state() (None on a fresh DB)."""
        self._prior = prior

    # ------------------------------------------------------------------
    # stage 2 — reverse-DNS
    # ------------------------------------------------------------------
    def resolved(self, host_by_ip: dict, status_by_ip: dict,
                 resolver_stats: dict) -> None:
        self.host_by_ip = host_by_ip
        self.status_by_ip = status_by_ip
        self.ptr_source = ("cache" if (resolver_stats or {}).get("from_cache")
                           else "live")

    # ------------------------------------------------------------------
    # stage 3 — the lock loop (called by lock.score_ips / inherit_pass)
    # ------------------------------------------------------------------
    def scored(self, ip: str, pass_no: int, T: float, cands, v: dict,
               disk, lock_row, reasons, kind: str = "score") -> None:
        """One fusion of one IP: the candidates as offered, the fused
        verdict, and the lock decision with its refusal codes."""
        cj = []
        n_veto = 0
        for c in cands:
            in_disk = None
            km_out = None
            if disk is not None and c.lat is not None and c.source != "disk":
                d = haversine_km((disk[0], disk[1]), (c.lat, c.lon))
                in_disk = d <= disk[2] + config.DISK_SLACK_KM
                if not in_disk:
                    km_out = round(d - disk[2])
                    n_veto += 1
            cj.append([c.source, c.token or "", c.city, c.country,
                       _r(c.lat), _r(c.lon), round(c.weight, 3),
                       _flag(in_disk), km_out])
        fus = v.get("fusion") or {}
        conf = v.get("conflicts") or []
        ixp = next((c for c in cands if c.source == "ixp"), None)
        self._scored[ip] = {
            "ixp": ((ixp.detail or "", ixp.city, ixp.country) if ixp
                    else None),
            "scored_pass": pass_no,
            "candidates": json.dumps(cj, **_JSON),
            "n_candidates": len(cands),
            "n_vetoed": n_veto,
            "evidence_units": json.dumps(
                fus.get("evidence_units") or fus.get("weights") or {}, **_JSON),
            "country_boosters": fus.get("country_boosters", 0),
            "top1_city": v.get("city") or "",
            "top1_cc": v.get("country") or "",
            "top1_p": v.get("probability"),
            "top2_city": conf[0]["city"] if len(conf) > 0 else "",
            "top2_p": conf[0]["probability"] if len(conf) > 0 else None,
            "top3_city": conf[1]["city"] if len(conf) > 1 else "",
            "top3_p": conf[1]["probability"] if len(conf) > 1 else None,
            "fusion_formula": fus.get("formula") or "",
            "radius_km": v.get("radius_km"),
            "lock_T": T,
            "lock_refused": list(reasons or ()),
        }
        if lock_row:
            result = ("inherit" if kind == "inherit" else
                      f"raised:{lock_row['class']}" if kind == "upgrade" else
                      f"lock:{lock_row['class']}")
        else:
            result = "inherit-refused" if kind == "inherit" else "refused"
        self._passes[ip].append([pass_no, T, v.get("probability"),
                                 v.get("city") or "", result,
                                 list(reasons or ())])

    def neighbors(self, ip: str, n_any: int, n_budget: int) -> None:
        """What the graph offered: adjacent gen-0 anchor cities."""
        e = self._inherit.setdefault(ip, {})
        e.update(anchor_cities_any=n_any, anchor_cities_in_budget=n_budget,
                 ambiguity_flag=int(n_any >= 2))

    def inherited(self, ip: str, city: str, cc: str, delta_ms: float,
                  n_obs: int, result: str) -> None:
        """The G=1 attempt on one IP and how it ended (see inherit_result)."""
        e = self._inherit.setdefault(ip, {})
        e.update(neighbor_anchor_city=city, neighbor_anchor_cc=cc,
                 neighbor_delta_ms=_r(delta_ms, 3), neighbor_n_obs=n_obs,
                 inherit_result=result)

    # ------------------------------------------------------------------
    # stage 3b — dialects (after the final re-mine)
    # ------------------------------------------------------------------
    def dialects(self, conn, dialects: dict, locks: dict) -> None:
        """Tokenize every hostname once (group A token columns), record
        which stored dialect rules fired on it (D) and, for gen-0 teach
        locks, which of its tokens support a stored rule."""
        from . import dialect as dialectmod
        blocked = places.blocked_tokens(conn)
        stored: dict = defaultdict(set)
        for r in conn.execute("SELECT operator, token FROM dialect_rule"):
            stored[r["operator"]].add(r["token"])
        for ip, host in self.host_by_ip.items():
            if not host:
                continue
            full, windows, whole = tokenize.geo_tokens(host)
            op = registered_domain(host)
            self._tokens[ip] = (
                op, " ".join(sorted(full)), " ".join(sorted(whole)),
                len(windows), " ".join(sorted(t for t in full if t in blocked)))
            rules = dialects.get(op) or {}
            hits = [[op, tok, r["city"], r.get("country") or "", r.get("n"),
                     _r(r.get("holdout_accuracy"), 3)]
                    for tok, r in sorted(rules.items()) if tok in full]
            taught = ""
            L = locks.get(ip)
            if L and L["generation"] == 0 and L["class"] != "dialect_rule" \
                    and op in stored:
                taught = " ".join(sorted(
                    dialectmod._teach_tokens(host, op) & stored[op]))
            if hits or taught:
                self._dialect[ip] = (json.dumps(hits, **_JSON) if hits else "",
                                     taught)

    # ------------------------------------------------------------------
    # stage 4 — facility
    # ------------------------------------------------------------------
    def facility(self, ip: str, r: dict | None) -> None:
        """r = locate.facility.rank(...) result, or None for 'no listing'."""
        if r is None or not r.get("facilities"):
            self._fac[ip] = {"fac_eligible": 1, "fac_no_listing": 1}
            return
        facs = r["facilities"]
        top = facs[0]
        second = facs[1] if len(facs) > 1 else None
        self._fac[ip] = {
            "fac_eligible": 1, "fac_no_listing": 0,
            "fac_n_in_city": r.get("total_in_city", len(facs)),
            "fac_top1_id": top["fac_id"], "fac_top1_name": top["name"],
            "fac_top1_score": top["score"],
            "fac_top2_name": second["name"] if second else "",
            "fac_top2_score": second["score"] if second else None,
            "fac_margin": round(top["score"] - (second["score"] if second
                                                else 0.0), 3),
            "fac_certain": int(bool(r.get("certain"))),
            "fac_signals": json.dumps(
                [f"{s['source']}:{s['weight']}" for s in top["signals"]],
                **_JSON),
        }

    def datacenter(self, ip: str, r: dict) -> None:
        """r = run.datacenter.Datacenters.place(...): group I as-is."""
        self._dc[ip] = r

    # ------------------------------------------------------------------
    # stage 5 — comparison (IPinfo after prediction)
    # ------------------------------------------------------------------
    def compare(self, conn, epoch: str, truth_map: dict, verdicts: dict,
                bulk_flagged: set) -> Counter:
        """For every IP IPinfo covers: its claim, agreement with ours at
        the claim's own level, and the physics adjudication — who lies
        inside the hop's disk. Returns the adjudication counts."""
        self.cmp_epoch = epoch
        nodes = self.nodes(conn)
        adj = Counter()
        for ip in self.ips:
            t = truth_map.get(ip)
            if t is None:
                continue
            h = {"cmp_epoch": epoch, "cmp_city": t["city"] or "",
                 "cmp_cc": (t["country"] or "").upper(),
                 "cmp_lat": _r(t["lat"]), "cmp_lon": _r(t["lon"]),
                 "cmp_bulk_cell": int(ip in bulk_flagged)}
            nd = nodes.get(ip)
            disk = None
            if nd and nd[3] is not None and not nd[6]:
                disk = (nd[4], nd[5], nd[3])
            theirs = ((t["lat"], t["lon"]) if t["lat"] is not None else None)
            if disk is not None and theirs is not None:
                h["cmp_ipinfo_in_disk"] = int(_in_disk(theirs, disk))
            v = verdicts.get(ip)
            if not v or not v.get("located") or (v.get("p") or 0) <= 0:
                h["cmp_adjudication"] = "no-claim"
            else:
                g = grade.grade_one(conn, v, t)
                ours = ((v["lat"], v["lon"]) if v.get("lat") is not None
                        else (city_coords(conn, v["city"], v["country"])
                              if v.get("city") else None))
                if disk is not None and ours is not None:
                    h["cmp_ours_in_disk"] = int(_in_disk(ours, disk))
                if g is None:
                    h["cmp_adjudication"] = "ungradable"
                else:
                    h.update(cmp_level=g["level"],
                             cmp_agree_exact=int(bool(g["exact"])),
                             cmp_agree_40km=int(bool(g["metro"])),
                             cmp_dist_km=_r(g["dist"], 1))
                    if g["metro"]:
                        a = "agree"
                    elif disk is None:
                        a = "no-disk"
                    else:
                        oi = h.get("cmp_ours_in_disk") == 1
                        ti = h.get("cmp_ipinfo_in_disk") == 1
                        a = ("both-fit" if oi and ti else "ours-fits" if oi
                             else "ipinfo-fits" if ti else "neither")
                    h["cmp_adjudication"] = a
            adj[h["cmp_adjudication"]] += 1
            self._cmp[ip] = h
        return adj

    # ------------------------------------------------------------------
    # the write
    # ------------------------------------------------------------------
    def nodes(self, conn) -> dict:
        """ip -> (appearances, n_probes, is_skeleton, disk_r, disk_lat,
        disk_lon, anycast) — read once, shared by compare and write."""
        if self._nodes is None:
            self._nodes = {r[0]: tuple(r[1:]) for r in conn.execute(
                "SELECT ip, appearances, n_probes, is_skeleton, "
                "disk_radius_km, disk_lat, disk_lon, anycast_suspect "
                "FROM node")}
        return self._nodes

    def _row(self, ip, nd, degree, bgp, v, L) -> list:
        d: dict = {"ip": ip}
        try:
            d["ip_version"] = ipaddress.ip_address(ip).version
        except ValueError:
            d["ip_version"] = None
        if nd:
            (d["appearances"], d["n_probes"], d["is_skeleton"],
             d["disk_radius_km"], d["disk_lat"], d["disk_lon"],
             d["anycast_suspect"]) = nd
        d["degree"] = degree
        host = self.host_by_ip.get(ip) or ""
        d["hostname"] = host
        d["ptr_status"] = self.status_by_ip.get(ip) or ""
        d["ptr_source"] = self.ptr_source
        tk = self._tokens.get(ip)
        if tk:
            (d["operator"], d["tokens_full"], d["tokens_whole_labels"],
             d["tokens_windows_n"], d["tokens_blocked"]) = tk
        elif host:
            d["operator"] = registered_domain(host)
        if bgp is not None:
            hit = bgp.lookup(ip)
            if hit:
                d["bgp_origin_asn"], d["bgp_agreement"] = hit
        s = self._scored.get(ip)
        if s:
            for k, val in s.items():
                if k == "lock_refused":
                    d[k] = json.dumps(val, **_JSON) if val else ""
                elif k in ("radius_km", "lock_T", "ixp"):
                    continue
                else:
                    d[k] = val
            if s["ixp"]:
                d["ixp_ix_name"], d["ixp_city"], d["ixp_cc"] = s["ixp"]
        p = self._passes.get(ip)
        if p:
            d["passes"] = json.dumps(p, **_JSON)
        if L:
            d["lock_class"] = L["class"]
            d["lock_generation"] = L["generation"]
            d["lock_pass"] = L["pass"]
            d["lock_T"] = (s or {}).get("lock_T")
            d["lock_token"] = L.get("token") or ""
            d["lock_detail"] = L.get("detail") or ""
            d["lock_refused"] = ""
            d["dialect_note"] = ("inherited" if L["generation"] == 1 else
                                 "dialect-taught" if L["class"] == "dialect_rule"
                                 else "gen0-teach")
        dl = self._dialect.get(ip)
        if dl:
            d["dialect_hits"], d["taught_tokens"] = dl
        e = self._inherit.get(ip)
        if e:
            d.update(e)
        # ---- F: the verdict -------------------------------------------
        if L:
            d["status"] = f"locked-gen{L['generation']}"
        elif v and v.get("located"):
            d["status"] = "verdict" if (v.get("p") or 0) > 0 else "vetoed"
        else:
            d["status"] = "silent"
        if v and v.get("located"):
            d["city"] = v.get("city") or ""
            d["cc"] = v.get("country") or ""
            d["lat"] = _r(L["lat"] if L else v.get("lat"))
            d["lon"] = _r(L["lon"] if L else v.get("lon"))
            d["p"] = v.get("p")
            d["granularity"] = v.get("granularity") or ""
            d["radius_km"] = (s or {}).get("radius_km")
            d["sources"] = "+".join(v.get("sources") or ())
        f = self._fac.get(ip)
        if f:
            d.update(f)
        dc = self._dc.get(ip)
        if dc:
            d.update(dc)
        h = self._cmp.get(ip)
        if h:
            d.update(h)
        elif self.cmp_epoch:
            d["cmp_epoch"] = self.cmp_epoch
            d["cmp_adjudication"] = "no-ipinfo"
        # ---- J: role + prior knowledge --------------------------------
        n_dst, n_hop = self._roles.get(ip, (0, 0))
        if n_dst or n_hop:
            d["role"] = ("both" if n_dst and n_hop else
                         "destination" if n_dst else "hop")
            d["n_as_destination"], d["n_as_hop"] = n_dst, n_hop
        if self._prior is not None:
            d["prior_seen"] = int(ip in self._prior["seen"])
            pl = self._prior["locks"].get(ip)
            d["prior_locked"] = int(pl is not None)
            if pl:
                (d["prior_run"], d["prior_lock_class"], d["prior_city"],
                 d["prior_cc"], d["prior_lat"], d["prior_lon"]) = pl
                if None not in (pl[4], pl[5], d.get("lat"), d.get("lon")):
                    d["prior_dist_km"] = _r(haversine_km(
                        (pl[4], pl[5]), (d["lat"], d["lon"])), 1)
        row = []
        for n, cast in zip(NAMES, _CAST):
            x = d.get(n)
            row.append(x if x is None or cast is None else cast(x))
        return row

    def write(self, conn, verdicts: dict, locks: dict, manifest: dict,
              out_dir: Path | None = None) -> dict:
        """Write table `decision` for this run and the CSV + manifest.
        Returns {csv, manifest, rows, columns, status, seconds}."""
        t0 = time.monotonic()
        out_dir = out_dir or (config.RUNS / self.run_id)
        out_dir.mkdir(parents=True, exist_ok=True)
        nodes = self.nodes(conn)
        degree: Counter = Counter()
        for a, b in conn.execute("SELECT ip_a, ip_b FROM edge"):
            degree[a] += 1
            degree[b] += 1
        bgp = _BgpIndex(conn)
        ensure_table(conn)
        conn.execute("DELETE FROM decision WHERE run_id=?", (self.run_id,))
        ins = (f"INSERT INTO decision(run_id,{','.join(NAMES)}) VALUES "
               f"({','.join('?' * (len(NAMES) + 1))})")
        csv_path = out_dir / f"{self.run_id}.decisions.csv"
        status: Counter = Counter()
        i_status = _IDX["status"]
        batch = []
        with open(csv_path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(NAMES)
            for ip in self.ips:
                row = self._row(ip, nodes.get(ip), degree.get(ip, 0), bgp,
                                verdicts.get(ip), locks.get(ip))
                status[row[i_status]] += 1
                w.writerow(["" if x is None else x for x in row])
                batch.append((self.run_id, *row))
                if len(batch) >= 20000:
                    conn.executemany(ins, batch)
                    batch = []
            if batch:
                conn.executemany(ins, batch)
        conn.commit()
        del bgp
        man_path = out_dir / f"{self.run_id}.decisions.manifest.json"
        man_path.write_text(json.dumps(
            {"run_id": self.run_id, "rows": len(self.ips),
             "columns": NAMES, "status": dict(status),
             "cmp_epoch": self.cmp_epoch, "inputs": manifest},
            indent=2, default=str), encoding="utf-8")
        return {"csv": str(csv_path), "manifest": str(man_path),
                "rows": len(self.ips), "columns": len(NAMES),
                "status": dict(status),
                "seconds": round(time.monotonic() - t0, 1)}


# ----------------------------------------------------------------------
# readers: the table in a DB
# ----------------------------------------------------------------------
def ensure_table(conn) -> None:
    cols = ", ".join(f"{n} {t}" for _g, n, t, _m in COLUMNS)
    conn.execute(f"CREATE TABLE IF NOT EXISTS decision (run_id TEXT NOT NULL, "
                 f"{cols}, PRIMARY KEY (run_id, ip)) WITHOUT ROWID")
    # a DB written before a column existed (the `run` flywheel stacks runs
    # in one table) gains it empty for its old runs
    have = {r[1] for r in conn.execute("PRAGMA table_info(decision)")}
    for _g, n, typ, _m in COLUMNS:
        if n not in have:
            conn.execute(f"ALTER TABLE decision ADD COLUMN {n} {typ}")


def has_table(conn) -> bool:
    return bool(conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='decision'"
    ).fetchone())


def runs(conn) -> list[str]:
    """Run ids in this DB, oldest first — by the time in the id, not its
    spelling (day-first names do not sort as text)."""
    from ..store.ledger import run_sort_key
    if not has_table(conn):
        return []
    return sorted((r[0] for r in conn.execute(
        "SELECT DISTINCT run_id FROM decision")), key=run_sort_key)


def latest_run(conn) -> str | None:
    rs = runs(conn)
    return rs[-1] if rs else None


def fetch(conn, ip: str, run_id: str | None = None) -> dict | None:
    """The stored row of one IP, grouped by column group — what `find`
    renders so the interactive and batch paths cannot drift."""
    if not has_table(conn):
        return None
    run_id = run_id or latest_run(conn)
    if not run_id:
        return None
    r = conn.execute("SELECT * FROM decision WHERE run_id=? AND ip=?",
                     (run_id, ip)).fetchone()
    if not r:
        return None
    out: dict = {"run_id": run_id}
    for g, n, _t, _m in COLUMNS:
        val = r[n]
        if val in (None, ""):
            continue
        if _t == "TEXT" and isinstance(val, str) and val[:1] in "[{":
            try:
                val = json.loads(val)
            except ValueError:
                pass
        out.setdefault(GROUPS[g], {})[n] = val
    return out


def export(conn, run_id: str, path: Path) -> int:
    """Re-export a stored run's table as the CSV (same columns, same order)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(NAMES)
        for r in conn.execute(
                f"SELECT {','.join(NAMES)} FROM decision WHERE run_id=? "
                f"ORDER BY ip", (run_id,)):
            w.writerow(["" if x is None else x for x in r])
            n += 1
    return n


def summary(conn, run_id: str) -> dict:
    """The funnel as group-bys over `decision` alone — the numbers the run
    report prints, re-derived from the table."""
    def q(sql, *a):
        return conn.execute(sql, (run_id, *a)).fetchall()

    def one(sql, *a):
        return q(sql, *a)[0][0]

    out: dict = {"run_id": run_id}
    out["rows"] = one("SELECT COUNT(*) FROM decision WHERE run_id=?")
    out["occurrences"] = one("SELECT COALESCE(SUM(appearances),0) FROM decision "
                             "WHERE run_id=?")
    out["has_hostname"] = one("SELECT COUNT(*) FROM decision WHERE run_id=? "
                              "AND hostname!=''")
    out["ptr_status"] = {r[0] or "": r[1] for r in q(
        "SELECT ptr_status, COUNT(*) FROM decision WHERE run_id=? "
        "GROUP BY 1 ORDER BY 2 DESC")}
    out["with_disk"] = one("SELECT COUNT(*) FROM decision WHERE run_id=? "
                           "AND disk_radius_km IS NOT NULL")
    out["anycast_suspects"] = one("SELECT COUNT(*) FROM decision WHERE "
                                  "run_id=? AND anycast_suspect=1")
    out["status"] = {r[0]: r[1] for r in q(
        "SELECT status, COUNT(*) FROM decision WHERE run_id=? GROUP BY 1 "
        "ORDER BY 2 DESC")}
    out["status_occurrences"] = {r[0]: r[1] or 0 for r in q(
        "SELECT status, SUM(appearances) FROM decision WHERE run_id=? "
        "GROUP BY 1 ORDER BY 2 DESC")}
    out["locked"] = one("SELECT COUNT(*) FROM decision WHERE run_id=? AND "
                        "lock_class!=''")
    out["lock_class"] = {r[0]: r[1] for r in q(
        "SELECT lock_class, COUNT(*) FROM decision WHERE run_id=? AND "
        "lock_class!='' GROUP BY 1 ORDER BY 2 DESC")}
    out["lock_generation"] = {r[0]: r[1] for r in q(
        "SELECT lock_generation, COUNT(*) FROM decision WHERE run_id=? AND "
        "lock_class!='' GROUP BY 1")}
    out["locks_by_pass"] = {r[0]: {"gen0": r[1], "gen1": r[2]} for r in q(
        "SELECT lock_pass, SUM(lock_generation=0), SUM(lock_generation=1) "
        "FROM decision WHERE run_id=? AND lock_class!='' GROUP BY 1 "
        "ORDER BY 1")}
    refusals: Counter = Counter()
    for (s,) in q("SELECT lock_refused FROM decision WHERE run_id=? AND "
                  "lock_refused!=''"):
        for code in json.loads(s):
            refusals[code] += 1
    out["refusals"] = dict(refusals.most_common())
    out["ambiguity_flags"] = one("SELECT COUNT(*) FROM decision WHERE "
                                 "run_id=? AND ambiguity_flag=1")
    out["inherit_result"] = {r[0]: r[1] for r in q(
        "SELECT inherit_result, COUNT(*) FROM decision WHERE run_id=? AND "
        "inherit_result!='' GROUP BY 1 ORDER BY 2 DESC")}
    out["dialect_hit_rows"] = one("SELECT COUNT(*) FROM decision WHERE "
                                  "run_id=? AND dialect_hits!=''")
    out["facility"] = {
        "eligible": one("SELECT COUNT(*) FROM decision WHERE run_id=? AND "
                        "fac_eligible=1"),
        "certain": one("SELECT COUNT(*) FROM decision WHERE run_id=? AND "
                       "fac_certain=1"),
        "no_listing": one("SELECT COUNT(*) FROM decision WHERE run_id=? AND "
                          "fac_no_listing=1"),
    }
    cmp_rows = one("SELECT COUNT(*) FROM decision WHERE run_id=? AND "
                   "cmp_city!=''")
    out["compare"] = {"epoch": one("SELECT MAX(cmp_epoch) FROM decision WHERE "
                                   "run_id=?"),
                      "ipinfo_rows": cmp_rows}
    if cmp_rows:
        def agree(where):
            r = q("SELECT COUNT(*), SUM(cmp_agree_exact), SUM(cmp_agree_40km) "
                  "FROM decision WHERE run_id=? AND cmp_level='city' AND "
                  + where)[0]
            n, ex, me = r[0], r[1] or 0, r[2] or 0
            return {"n": n, "exact": round(ex / n, 4) if n else None,
                    "within_40km": round(me / n, 4) if n else None}
        out["compare"]["all_claims"] = agree("1=1")
        out["compare"]["claims_p70"] = agree("p>=0.7")
        out["compare"]["locks"] = agree("lock_class!=''")
        out["compare"]["locks_p70"] = agree("lock_class!='' AND p>=0.7")
        out["compare"]["adjudication"] = {r[0]: r[1] for r in q(
            "SELECT cmp_adjudication, COUNT(*) FROM decision WHERE run_id=? "
            "AND cmp_adjudication!='' GROUP BY 1 ORDER BY 2 DESC")}
        out["compare"]["ipinfo_in_disk"] = {
            "n": one("SELECT COUNT(*) FROM decision WHERE run_id=? AND "
                     "cmp_ipinfo_in_disk IS NOT NULL"),
            "inside": one("SELECT COUNT(*) FROM decision WHERE run_id=? AND "
                          "cmp_ipinfo_in_disk=1")}
        out["compare"]["ours_in_disk"] = {
            "n": one("SELECT COUNT(*) FROM decision WHERE run_id=? AND "
                     "cmp_ours_in_disk IS NOT NULL"),
            "inside": one("SELECT COUNT(*) FROM decision WHERE run_id=? AND "
                          "cmp_ours_in_disk=1")}
        out["compare"]["bulk_cell_rows"] = one(
            "SELECT COUNT(*) FROM decision WHERE run_id=? AND cmp_bulk_cell=1")
    return out


def render_summary(s: dict) -> str:
    from dcgeo.core import text as t
    L = [t.title(f"DECISION TABLE — {s['run_id']}")]
    n = s["rows"]
    L.append(t.kv("rows (unique hop IPs)", f"{n:,}  ·  occurrences "
                  f"{s['occurrences']:,}"))
    L.append(t.kv("has hostname", f"{s['has_hostname']:,}  "
                  f"({t.pct(s['has_hostname'], n)})"))
    L.append(t.kv("ptr status", " · ".join(f"{k or '(none)'} {v:,}"
                                           for k, v in s["ptr_status"].items())))
    L.append(t.kv("with disk", f"{s['with_disk']:,}  ({t.pct(s['with_disk'], n)})"
                  f"  ·  anycast suspects {s['anycast_suspects']:,}"))
    L.append(t.section("status"))
    occ = s["occurrences"] or 1
    L.append(t.table([[k, f"{v:,}", t.pct(v, n),
                       t.pct(s["status_occurrences"].get(k, 0), occ)]
                      for k, v in s["status"].items()],
                     headers=("status", "IPs", "of IPs", "of occurrences")))
    L.append(t.section("locks"))
    L.append(t.kv("locked", f"{s['locked']:,}  ({t.pct(s['locked'], n)})  ·  "
                  + " · ".join(f"gen{g} {v:,}" for g, v in
                               sorted(s["lock_generation"].items()))))
    L.append(t.kv("by class", " · ".join(f"{k} {v:,}" for k, v in
                                         s["lock_class"].items())))
    L.append(t.kv("by pass", " · ".join(
        f"pass {p}: +{v['gen0']:,} gen-0 / +{v['gen1']:,} gen-1"
        for p, v in s["locks_by_pass"].items())))
    L.append(t.kv("refusals (last try)", " · ".join(
        f"{k} {v:,}" for k, v in s["refusals"].items()) or "none"))
    L.append(t.kv("ambiguity flags", f"{s['ambiguity_flags']:,}"))
    L.append(t.kv("inherit attempts", " · ".join(
        f"{k} {v:,}" for k, v in s["inherit_result"].items()) or "none"))
    L.append(t.kv("dialect hits", f"{s['dialect_hit_rows']:,} rows"))
    f = s["facility"]
    L.append(t.section("facility"))
    L.append(t.kv("ranked", f"{f['eligible']:,} eligible -> certain "
                  f"{f['certain']:,} · no listing {f['no_listing']:,}"))
    c = s["compare"]
    L.append(t.section(f"comparison — IPinfo {c.get('epoch') or '(none)'}"))
    L.append(t.kv("IPinfo rows", f"{c['ipinfo_rows']:,}"))
    if c.get("adjudication"):
        rows = []
        for name in ("all_claims", "claims_p70", "locks", "locks_p70"):
            a = c[name]
            rows.append([name, f"{a['n']:,}",
                         f"{a['exact']:.1%}" if a["exact"] is not None else "-",
                         f"{a['within_40km']:.1%}"
                         if a["within_40km"] is not None else "-"])
        L.append(t.table(rows, headers=("city claims", "n", "exact",
                                        "<=40 km")))
        L.append(t.kv("adjudication", " · ".join(
            f"{k} {v:,}" for k, v in c["adjudication"].items())))
        d = c["ipinfo_in_disk"]
        L.append(t.kv("IPinfo inside disk", f"{d['inside']:,} of {d['n']:,}  "
                      f"({t.pct(d['inside'], d['n'])})"))
        d = c["ours_in_disk"]
        L.append(t.kv("ours inside disk", f"{d['inside']:,} of {d['n']:,}  "
                      f"({t.pct(d['inside'], d['n'])})"))
        L.append(t.kv("bulk-cell rows", f"{c['bulk_cell_rows']:,}"))
    L.append(t.rule())
    return "\n".join(L)


DOC_PATH = Path(__file__).resolve().parents[1] / "DECISION_TABLE.md"


def write_doc(path: Path | None = None) -> Path:
    """Regenerate DECISION_TABLE.md from COLUMNS (LF line ends)."""
    path = path or DOC_PATH
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(markdown())
    return path


def markdown() -> str:
    """DECISION_TABLE.md — generated from COLUMNS so the doc cannot drift."""
    L = ["# The decision table", "",
         "One row per unique public hop IP of a run. Written by "
         "`dcgeo/run/decision.py` at the end of `indrun` / `run` into "
         "the run DB (table `decision`, keyed `run_id, ip`) and exported as "
         "plain CSV into the run folder, `dcgeo/output/runs/<run>/"
         "<run>.decisions.csv` (sorted by IP, `csv.writer`, gitignored, "
         "regenerable with `python -m dcgeo --db <db> decisions --export`), "
         "with `<run>.decisions.manifest.json` beside it.", "",
         "Each stage fills only its own column group and never rewrites an "
         "earlier one. `find <ip>` renders the stored row. Empty cell = the "
         "stage had nothing to say (no hostname, no disk, never scored, ...). "
         "Adding a column is a documented change (edit `COLUMNS`, regenerate "
         "this file with `python -m dcgeo decisions --doc`); renaming one "
         "is not allowed.", "",
         f"{len(COLUMNS)} columns.", ""]
    for g, title in GROUPS.items():
        L.append(f"## {g} · {title}")
        L.append("")
        L.append("| column | type | meaning |")
        L.append("|---|---|---|")
        for gg, n, typ, meaning in COLUMNS:
            if gg == g:
                L.append(f"| `{n}` | {typ} | {meaning} |")
        L.append("")
    L += ["## Codes", "",
          "**status** — `locked-gen0` class+disk or physics lock · "
          "`locked-gen1` inherited from one adjacent gen-0 anchor · "
          "`verdict` located but never locked · `vetoed` every candidate "
          "outside the disk (p = 0) · `silent` no candidate at all.", "",
          "**lock_refused / passes codes** — " + " · ".join(
              f"`{c}`" for c in REFUSAL_CODES) + ". `no-class`: no "
          "lock-eligible evidence class argued for the winning place; "
          "`class-outside-disk`: a class candidate existed but its own "
          "coordinates fall outside the disk; `city-fragment`: dns_city "
          "hit is not the full city word; `airport-no-corroboration`: "
          "airport code without a country token or a second city-granular "
          "token; `below-T`: eligible class found, fused p under the pass "
          "floor.", "",
          "**inherit_result** — `locked` · `already-locked` · `no-disk` · "
          "`not-located` · `disagrees` (the fused verdict names another "
          "city than the anchor) · `below-T` · `outside-disk`.", "",
          "**cmp_adjudication** — `agree` (≤ 40 km or same name) · "
          "`ours-fits` only our claim lies in the disk · `ipinfo-fits` · "
          "`both-fit` · `neither` · `no-disk` · `no-claim` (we placed "
          "nothing) · `ungradable` (IPinfo has no city for a city claim) · "
          "`no-ipinfo` (IPinfo has no row).", ""]
    return "\n".join(L)
