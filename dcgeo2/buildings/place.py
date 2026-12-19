"""Building placement over a stored run: PeeringDB + OpenStreetMap + rDNS.

    python -m dcgeo2 buildings place --base <run folder> [--out DIR]

For every hop IP with a city claim in the run's decision table:

  1. PeeringDB  the run's datacenter step, replayed exactly (replay.py):
                near buildings, exchange-LAN housing, AS presence + org
                ownership -> the AS set S.
  2. OSM        OSM-only datacenter sites within DC_RADIUS_KM extend the
                candidate list ("near"). An OSM site joins the AS set only
                through ownership: its operator key equals the key of the
                AS's PeeringDB org or network name (O, "osm-owner").
  3. rDNS       the hostname matched against the lexicon of the near
                buildings (lexicon.py) -> the rDNS set R, with the
                strongest match kind (code+op / code / name / operator).

Combination (per IP; counts are physical buildings = group_id). The rDNS
match kinds fall into three groups that are never mixed in the counts:
token (code+op / code / site-num / name: a building named in the hostname),
tenant-op (a third party names the operator it sits with) and owner-domain
(the hostname is under the operator's own domain: the org-owns-the-building
prior, circular with the AS link; not applied when the operator's hostnames
in the city carry 2+ PoP codes).

  as+<group>       R meets the AS set: final = the AS buildings in R's groups
                   (rdns_vs_as = narrowed / same)
  <group>-vs-as    R and the AS set are disjoint: final = the AS set
  token / tenant-op / owner-domain   no AS set, R placed it
  as               AS / exchange set only
  as-from-rdns     no BGP origin; the AS read from the hostname placed it
  osm-owner        only OSM sites owned by the AS's org placed it (they never
                   join a PeeringDB set unless PLACE_OSM_OWNER_EXTEND=1)
  as+sibling       (experiment) narrowed by its PoP-code siblings
  near / none      not placed, near candidates listed / nothing near

Token gate: rDNS tokens (kind:token) whose agreement with the AS set is
below PLACE_GATE_MIN_AGREE on the calibration half of the AS-placed IPs
(hash of the IP, PLACE_GATE_MIN_N hits or more) are switched off; every
accuracy number is also given on the other half (holdout).
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import time
from collections import Counter, defaultdict
from pathlib import Path

from .. import settings
from ..hostname.gazetteer import normalize_name
from ..hostname.tokens import geo_tokens
from ..pipeline.geometry import city_coords, haversine_km
from ..text import log
from . import checks, extras, lexicon, replay, report
from .widen import place_words

NEW_BUCKETS = ("one", "multiple", "not-in-peeringdb", "no-asn", "near-osm-only", "none")
BASE_BUCKETS = ("one", "multiple", "not-in-peeringdb", "no-asn", "none")
GROUP_CLASS = {"token": ("as+token", "token-vs-as", "token"),
               "tenant": ("as+tenant-op", "tenant-op-vs-as", "tenant-op"),
               "owner": ("as+owner-domain", "owner-domain-vs-as", "owner-domain"),
               "metro": ("as+metro", "metro-vs-as", "metro")}
TOKEN = set(lexicon.TOKEN_KINDS)
MAX_LIST = 30
REPORT_CITIES_CSV = settings.REFERENCE_DATA / "buildings" / "report_cities.csv"


def calibration_half(ip: str) -> bool:
    """Stable split of IPs into a calibration and a holdout half."""
    return hashlib.blake2b(ip.encode(), digest_size=2).digest()[0] % 2 == 0


def _float(x):
    return float(x) if x not in ("", None) else None


class OsmNear:
    """OSM-only sites within the radius of a point."""

    def __init__(self, buildings, radius_km: float):
        self.r = radius_km
        self.grid = defaultdict(list)
        for b in buildings:
            if b.source == "osm" and b.lat is not None:
                self.grid[(math.floor(b.lat), math.floor(b.lon))].append(b)
        self.cache = {}

    def near(self, lat, lon) -> tuple:
        if lat is None:
            return ()
        key = (round(lat, 4), round(lon, 4))
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        dlat = self.r / 111.0
        dlon = min(180.0, self.r / (111.32 * max(math.cos(math.radians(lat)), 0.01)))
        out = []
        for i in range(math.floor(lat - dlat), math.floor(lat + dlat) + 1):
            for j in range(math.floor(lon - dlon), math.floor(lon + dlon) + 1):
                for b in self.grid.get((i, (j + 180) % 360 - 180), ()):
                    if haversine_km((lat, lon), (b.lat, b.lon)) <= self.r:
                        out.append(b)
        self.cache[key] = hit = tuple(out)
        return hit


def metro_letters() -> frozenset:
    """IATA metro codes and airport codes: letters a site code shares with
    the PoP numbering of operators ("fra", "ams", "lon")."""
    from ..hostname.gazetteer import _read_airports
    from ..ingest import place_tables
    return frozenset(place_tables.metro_codes()) | frozenset(
        a[0] for a in _read_airports()[2])


def report_cities(conn) -> list[tuple]:
    """(label, lat, lon) of the cities the report breaks out
    (data/buildings/report_cities.csv)."""
    out = []
    if not REPORT_CITIES_CSV.exists():
        return out
    with open(REPORT_CITIES_CSV, encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            point = city_coords(conn, r["city"], r["cc"])
            if point:
                out.append((r["label"], point[0], point[1], float(r["within_km"])))
    return out


class Placer:
    def __init__(self, base: Path, buildings_csv: Path, pdb=None, bgp=None,
                 ports=None):
        self.decisions = replay.decisions_file(base)
        self.run_id = self.decisions.name.replace(".decisions.csv", "")
        inputs = replay.run_inputs(self.decisions)
        self.pdb_path = replay.find_dump("peeringdb", pdb, inputs.get("peeringdb"))
        self.bgp_path = replay.find_dump("bgp", bgp, inputs.get("bgp"))
        self.cascade = replay.Cascade(self.pdb_path, self.bgp_path)
        self.buildings_csv = Path(buildings_csv)
        self.buildings = lexicon.load_buildings(self.buildings_csv,
                                                settings.PLACE_OPNAME)
        self.by_id = {b.bid: b for b in self.buildings}
        self.place_words = place_words()
        self.metro_letters = metro_letters()
        self.pop_codes = extras.PopCodes()
        self.osm = OsmNear(self.buildings, settings.DC_RADIUS_KM)
        self.ports_path = ports
        self.cities = report_cities(self.cascade.conn)
        self.lex = None
        self.kinds = set(lexicon.KINDS) - (set() if settings.PLACE_METRO_CODES
                                           else {"metro-code"})

    # -- per IP --------------------------------------------------------
    def city_of(self, lat, lon) -> str:
        if lat is None:
            return ""
        for label, clat, clon, within in self.cities:
            if abs(lat - clat) < 1 and haversine_km((lat, lon), (clat, clon)) <= within:
                return label
        return ""

    def as_keys(self, asn) -> set:
        """Operator keys of the AS: of its PeeringDB org name and network name."""
        if asn is None:
            return set()
        from .operators import op_key
        from .operators import GENERIC_TERMS, STOP
        keys = {op_key(self.cascade.org_of_asn(asn)), op_key(self.cascade.as_name.get(asn, ""))}
        # a key that is a legal form, a generic word or a place ("pt" of
        # "PT. Cyberindo", "telecom") links unrelated orgs: unusable
        return {k for k in keys if len(k) >= 3 and k not in STOP
                and k not in GENERIC_TERMS and k not in self.place_words}

    def first_pass(self) -> list[dict]:
        """Cascade, OSM near, OSM ownership and hostname pieces of every
        city IP; also counts all hop IPs."""
        csv.field_size_limit(1 << 30)
        rows = []
        self.n_all = 0
        self.n_all_hostname = 0
        self.gate_mismatch = Counter()
        self.gate_examples = []
        keys_cache = {}
        self.domain_counts = defaultdict(Counter)
        self.domain_counts_cal = defaultdict(Counter)
        with open(self.decisions, encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh):
                self.n_all += 1
                if r["hostname"]:
                    self.n_all_hostname += 1
                    if r["bgp_origin_asn"] and r["operator"]:
                        asn0 = int(r["bgp_origin_asn"])
                        self.domain_counts[r["operator"]][asn0] += 1
                        if calibration_half(r["ip"]):
                            self.domain_counts_cal[r["operator"]][asn0] += 1
                if not r["dc_bucket"]:
                    continue
                lat, lon = _float(r["lat"]), _float(r["lon"])
                c = self.cascade.cascade(r["ip"], r["city"], r["cc"], lat, lon)
                same = (c["bucket"] == r["dc_bucket"], len(c["buildings"]) == int(r["dc_n"]),
                        self.cascade.fac_ids_text(c["buildings"]) == r["dc_fac_ids"],
                        len(c["near"]) == int(r["dc_n_near"]))
                if not all(same):
                    self.gate_mismatch[",".join(
                        n for n, ok in zip(("bucket", "n", "fac_ids", "n_near"), same)
                        if not ok)] += 1
                    if len(self.gate_examples) < 30:
                        self.gate_examples.append(
                            {"ip": r["ip"], "city": r["city"], "lat": r["lat"],
                             "lon": r["lon"], "base": [r["dc_bucket"], r["dc_n"],
                                                       r["dc_n_near"]],
                             "replay": [c["bucket"], len(c["buildings"]),
                                        len(c["near"])]})
                if lat is None:
                    point = city_coords(self.cascade.conn, r["city"], r["cc"])
                    plat, plon = point if point else (None, None)
                else:
                    plat, plon = lat, lon
                osm_near = self.osm.near(plat, plon)
                asn = c["asn"]
                owner = ()
                if asn is not None and c["via"] != "ixp" and osm_near:
                    if asn not in keys_cache:
                        keys_cache[asn] = self.as_keys(asn)
                    ks = keys_cache[asn]
                    owner = tuple(b.bid for b in osm_near if b.op_key and b.op_key in ks)
                city_key = normalize_name(r["city"])
                rows.append({
                    "city_key": city_key,
                    "dom_city": (r["operator"], r["cc"], city_key),
                    "pop": extras.pop_code(r["hostname"], self.pop_codes, plat, plon)
                    if r["hostname"] else "",
                    "r": {k: r[k] for k in (
                        "ip", "hostname", "operator", "city", "cc", "role", "status",
                        "fac_top1_id", "fac_top1_name", "fac_certain", "dc_watch_asn",
                        "dc_via")},
                    "lat": plat, "lon": plon, "c": c, "osm_near": osm_near,
                    "owner": owner, "focus": self.city_of(plat, plon),
                    "calib": calibration_half(r["ip"]),
                })
        return rows

    def enrich(self, rows) -> None:
        """rDNS AS, its cascade sets, OSM sites owned by it, PoP guard."""
        mn, ms = settings.PLACE_DOMAIN_AS_MIN_N, settings.PLACE_DOMAIN_AS_MIN_SHARE
        self.domain_as = extras.learn_domain_as(self.domain_counts, mn, ms)
        self.domain_as_cal = extras.learn_domain_as(self.domain_counts_cal, mn, ms)
        keys_cache = {}

        def keys(a):
            if a not in keys_cache:
                keys_cache[a] = self.as_keys(a)
            return keys_cache[a]

        for x in rows:
            h, dom, c = x["r"]["hostname"], x["r"]["operator"], x["c"]
            x["rdns_as"] = x["rdns_as_src"] = x["rdns_as_cal"] = None
            if not h:
                continue
            exp = extras.explicit_asn(h)
            learned = self.domain_as.get(dom)
            cal = self.domain_as_cal.get(dom)
            x["rdns_as"] = exp or (learned[0] if learned else None)
            x["rdns_as_src"] = "explicit" if exp else "domain" if learned else None
            x["rdns_as_cal"] = exp or (cal[0] if cal else None)
            rd = x["rdns_as"]
            if rd is None or not (c["near"] or x["osm_near"]):
                continue
            if c["bucket"] == "no-asn":
                x["rdns_as_set"] = self.cascade.as_part(rd, c["near"])
                ks = keys(rd)
                x["owner_rdns"] = tuple(b.bid for b in x["osm_near"]
                                        if b.op_key and b.op_key in ks)
            elif c["asn"] is not None and rd != c["asn"] and c["via"] != "ixp":
                x["alt_set"] = self.cascade.as_part(rd, c["near"])
        self.pops = extras.owner_pop_counts(rows)
        for x in rows:
            x["multi_pop"] = len([k for k in self.pops.get(x["dom_city"], ()) if k]) >= 2

    def build_lexicon(self, disabled=frozenset()):
        self.lex = lexicon.Lexicon(self.buildings, self.place_words,
                                   settings.PLACE_NAME_MAX_DF, disabled,
                                   self.metro_letters)
        self.op_tokens = self.lex.all_op_tokens

    def near_buildings(self, x) -> list:
        return [self.by_id[f"pdb:{f}"] for f in x["c"]["near"]] + list(x["osm_near"])

    def match_all(self, rows) -> None:
        for x in rows:
            h = x["r"]["hostname"]
            if not h:
                x["hits"] = []
                continue
            if "pieces" not in x:
                x["pieces"] = lexicon.hostname_pieces(h, self.op_tokens)
            x["hits"] = lexicon.match(x["pieces"], self.near_buildings(x), self.lex)

    # -- combination ----------------------------------------------------
    def group(self, bid) -> str:
        return self.by_id[bid].group

    def configs(self) -> dict:
        """The ablation configurations; 'default' is what the settings say."""
        three = TOKEN | {"operator", "owner-domain"}
        base = {"osm": False, "kinds": frozenset(), "rdns_as": False,
                "siblings": False, "extend": False}
        default = {"osm": settings.PLACE_OSM,
                   "kinds": frozenset(self.kinds) if settings.PLACE_RDNS else frozenset(),
                   "rdns_as": settings.PLACE_RDNS_AS, "siblings": settings.PLACE_SIBLINGS,
                   "extend": settings.PLACE_OSM_OWNER_EXTEND}
        return {
            "pdb": base,
            "pdb+osm": dict(base, osm=True),
            "pdb+rdns-token": dict(base, kinds=frozenset(TOKEN)),
            "pdb+rdns-token+tenant": dict(base, kinds=frozenset(TOKEN | {"operator"})),
            "pdb+rdns(all three)": dict(base, kinds=frozenset(three)),
            "pdb+osm+rdns": dict(base, osm=True, kinds=frozenset(three)),
            "pdb+osm+rdns+rdns-as": dict(base, osm=True, kinds=frozenset(three),
                                         rdns_as=True),
            "default": default,
            "default-without-site-num": dict(default, kinds=default["kinds"] - {"site-num"}),
            "default+siblings": dict(default, siblings=True),
            "default+metro": dict(default, kinds=default["kinds"] | {"metro-code"}),
            "default+osm-owner-extend": dict(default, extend=True),
        }

    def combine(self, x, cfg: dict) -> dict:
        c = x["c"]
        S = {f"pdb:{f}" for f in c["buildings"]}
        as_src = c["via"]
        if not S and cfg["rdns_as"] and x.get("rdns_as_set"):
            S = {f"pdb:{f}" for f in x["rdns_as_set"]}
            as_src = "rdns-as"
        O = set()
        if cfg["osm"]:
            O = set(x["owner"]) or (set(x.get("owner_rdns", ())) if cfg["rdns_as"] else set())
        A = (S | O) if cfg["extend"] else (S if S else O)
        from_owner = not S and bool(O)
        hits = [h for h in x["hits"] if h.kind in cfg["kinds"]
                and (cfg["osm"] or not h.bid.startswith("osm:"))]
        guarded = False
        if (settings.PLACE_OWNER_POP_GUARD and x.get("multi_pop")
                and any(h.kind == "owner-domain" for h in hits)):
            hits = [h for h in hits if h.kind != "owner-domain"]
            guarded = True
        kind, top = lexicon.strongest(hits)
        grp = lexicon.GROUP.get(kind, "")
        R = {h.bid for h in top}
        rel = ""
        if R and A:
            gR = {self.group(b) for b in R}
            inter = {b for b in A if self.group(b) in gR}
            if inter:
                final, cls = inter, GROUP_CLASS[grp][0]
                rel = "narrowed" if len({self.group(b) for b in inter}) < len(
                    {self.group(b) for b in A}) else "same"
            else:
                final, cls, rel = A, GROUP_CLASS[grp][1], "outside"
        elif R:
            final, cls = R, GROUP_CLASS[grp][2]
        elif A:
            final = A
            cls = ("osm-owner" if from_owner else "as-from-rdns" if as_src == "rdns-as"
                   else "as+osm" if cfg["extend"] and S and (O - S) else "as")
            sib = x.get("sib") if cfg["siblings"] else None
            if sib and S:
                inter = {b for b in A if self.group(b) == sib}
                if inter:
                    final, cls = inter, "as+sibling"
                    rel = "narrowed" if len({self.group(b) for b in inter}) < len(
                        {self.group(b) for b in A}) else "same"
        else:
            final = set()
            near_n = len(c["near"]) + (len(x["osm_near"]) if cfg["osm"] else 0)
            cls = "near" if near_n else "none"
        groups = {self.group(b) for b in final}
        if groups:
            bucket = "one" if len(groups) == 1 else "multiple"
        elif c["bucket"] in ("not-in-peeringdb", "no-asn"):
            bucket = c["bucket"]
        elif cls == "near":
            bucket = "near-osm-only"
        else:
            bucket = "none"
        return {"cls": cls, "bucket": bucket, "final": final, "groups": groups,
                "kind": kind, "grp": grp, "top": top, "rel": rel, "A": A, "R": R,
                "O": O, "as_src": as_src, "guarded": guarded}

    # -- gate ------------------------------------------------------------
    def gate(self, rows) -> tuple[frozenset, list[dict]]:
        """Switch off rDNS tokens that disagree with the AS set on the
        calibration half."""
        agree, total = Counter(), Counter()
        for x in rows:
            if not x["calib"] or not x["hits"] or not x["c"]["buildings"]:
                continue
            S_groups = {self.group(f"pdb:{f}") for f in x["c"]["buildings"]}
            per_token = defaultdict(bool)
            for h in x["hits"]:
                key = f"{h.kind}:{h.token}"
                per_token[key] |= self.group(h.bid) in S_groups
            for key, ok in per_token.items():
                total[key] += 1
                agree[key] += ok
        disabled, table = set(), []
        for key, n in total.items():
            rate = agree[key] / n
            off = n >= settings.PLACE_GATE_MIN_N and rate < settings.PLACE_GATE_MIN_AGREE
            if off:
                disabled.add(key)
            table.append({"token": key, "calib_hits_on_as_placed": n,
                          "agree_with_as": agree[key], "rate": round(rate, 4),
                          "disabled": int(off)})
        table.sort(key=lambda t: (-t["calib_hits_on_as_placed"], t["token"]))
        return frozenset(disabled), table

    # -- run ---------------------------------------------------------------
    def run(self, out_dir: Path) -> dict:
        started = time.monotonic()
        out_dir.mkdir(parents=True, exist_ok=True)
        log(f"[buildings place] {self.run_id}: {len(self.buildings):,} buildings "
            f"(operator-name-match {'on' if settings.PLACE_OPNAME else 'off'})")
        rows = self.first_pass()
        log(f"    {self.n_all:,} hop IPs · {len(rows):,} with a city · replay "
            f"mismatches {sum(self.gate_mismatch.values()):,} "
            f"({time.monotonic() - started:.0f}s)")
        self.enrich(rows)
        self.build_lexicon()
        self.match_all(rows)
        disabled, gate_table = self.gate(rows) if settings.PLACE_GATE else (frozenset(), [])
        log(f"    token gate: {len(disabled)} of {len(gate_table)} tokens off")
        self.build_lexicon(disabled)
        self.match_all(rows)
        log(f"    rDNS matched ({time.monotonic() - started:.0f}s)")

        cfgs = self.configs()
        nosib = dict(cfgs["default"], siblings=False)
        base_final = [self.combine(x, nosib) for x in rows]
        self.sib = extras.siblings(self, rows, base_final)
        for i, b in self.sib["propagate"].items():
            rows[i]["sib"] = b
        ablations = {name: [self.combine(x, cfg) for x in rows]
                     for name, cfg in cfgs.items()}
        use = "default"
        final = ablations[use]
        for x, f in zip(rows, final):
            x["owner_hit"] = any(h.kind == "owner-domain" for h in x["hits"])
            x["owner_guarded"] = f["guarded"]
        log(f"    combined ({time.monotonic() - started:.0f}s)")
        acc = checks.run_checks(self, rows, final, self.ports_path)
        conf = checks.confidence_table(acc)
        self.write_gate(out_dir / "token_gate.csv", gate_table)
        n_dom = extras.write_domain_as(out_dir / "domain_as.csv", self.domain_as,
                                       self.domain_counts)
        self.owner_rows = extras.owner_table(self, rows, final, self.pops,
                                             out_dir / "owner_domain.csv")
        n_rows = self.write_ip_rows(out_dir / "ip_buildings.csv", rows, final, conf)
        n_tok = self.write_city_tokens(out_dir / "city_tokens.csv", rows)
        summary = report.summarize(self, rows, ablations, use, acc, conf)
        summary["files"] = {"ip_buildings.csv": n_rows, "city_tokens.csv": n_tok,
                            "token_gate.csv": len(gate_table), "domain_as.csv": n_dom,
                            "owner_domain.csv": len(self.owner_rows)}
        summary["seconds"] = round(time.monotonic() - started)
        (out_dir / "summary.json").write_text(
            json.dumps(summary, indent=2, ensure_ascii=False, default=str),
            encoding="utf-8")
        (out_dir / "REPORT.md").write_text(report.markdown(summary, self, rows, final),
                                           encoding="utf-8")
        log(f"    -> {out_dir} ({summary['seconds']}s)")
        return summary

    # -- outputs -------------------------------------------------------------
    def write_gate(self, path, table) -> None:
        with open(path, "w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=["token", "calib_hits_on_as_placed",
                                               "agree_with_as", "rate", "disabled"])
            w.writeheader()
            w.writerows(table)

    def names(self, ids) -> tuple[str, str, str]:
        bs = sorted((self.by_id[b] for b in ids), key=lambda b: (b.group, b.bid))
        bs = bs[:MAX_LIST]
        return (" ".join(b.bid for b in bs), " | ".join(b.name for b in bs),
                " ".join(b.source for b in bs))

    def leftover(self, x) -> str:
        toks = geo_tokens(x["r"]["hostname"]).tokens
        used = set()
        for h in x["hits"]:
            for part in h.token.replace("domain:", "").split("+"):
                used.add(part)
        b = self.lex.bad_words
        return " ".join(sorted(t for t in toks if t not in used and t not in b))

    def write_ip_rows(self, path, rows, final, conf) -> int:
        cols = ["cc", "city_key", "city", "ip", "hostname", "operator", "asn", "as_name",
                "role", "status", "focus_city", "base_bucket", "base_via", "base_n",
                "base_n_buildings", "new_bucket", "evidence", "rdns_group", "rdns_vs_as",
                "new_n_buildings", "new_n", "confidence", "confidence_basis",
                "cand_ids", "cand_names", "cand_sources", "n_near_pdb", "n_near_osm",
                "rdns_kind", "rdns_own_domain", "rdns_matched", "rdns_n_hits",
                "pop_code", "owner_domain_multi_pop", "owner_domain_guarded",
                "rdns_asn", "rdns_asn_source", "rdns_asn_differs_from_bgp",
                "rdns_asn_alt_n_buildings", "rdns_asn_alt_names",
                "osm_owned_n", "osm_owned_ids", "osm_owned_names", "sibling_building",
                "leftover_tokens", "watch_asn", "fac_top1_name", "fac_certain"]
        order = sorted(range(len(rows)), key=lambda i: (
            rows[i]["r"]["cc"], rows[i]["city_key"], rows[i]["r"]["operator"],
            rows[i]["r"]["hostname"], rows[i]["r"]["ip"]))
        with open(path, "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(cols)
            for i in order:
                x, f = rows[i], final[i]
                r, c = x["r"], x["c"]
                base_groups = {self.group(f"pdb:{b}") for b in c["buildings"]}
                ids = f["final"] if f["final"] else (
                    {f"pdb:{b}" for b in c["near"]} | {b.bid for b in x["osm_near"]})
                cid, cname, csrc = self.names(ids)
                own = sorted({int(h.own) for h in f["top"]})
                # the hits that survived into the final set first
                kept = {self.group(b) for b in f["final"]}
                shown = sorted(f["top"], key=lambda h: (self.group(h.bid) not in kept, h.bid))
                matched = " ; ".join(
                    ("" if self.group(h.bid) in kept else "(not kept) ")
                    + f"{h.token} -> {self.by_id[h.bid].name} [{h.bid}]"
                    for h in shown[:10])
                cval, cbasis = checks.lookup_confidence(conf, f, x)
                asn = c["asn"]
                rd = x.get("rdns_as")
                alt = x.get("alt_set")
                owned = sorted(x["owner"] or x.get("owner_rdns", ()))
                sib = x.get("sib")
                w.writerow([
                    r["cc"], x["city_key"], r["city"], r["ip"], r["hostname"],
                    r["operator"], "" if asn is None else asn,
                    self.cascade.as_name.get(asn, "") if asn is not None else "",
                    r["role"], r["status"], x["focus"], c["bucket"], c["via"],
                    len(c["buildings"]), len(base_groups), f["bucket"], f["cls"],
                    f["grp"], f["rel"], len(f["groups"]), len(f["final"]),
                    "" if cval is None else cval, cbasis,
                    cid if f["final"] or len(ids) <= MAX_LIST else cid + " ...",
                    cname, csrc, len(c["near"]), len(x["osm_near"]),
                    f["kind"], "/".join("own" if o else "tenant" for o in own),
                    matched, len(x["hits"]), x["pop"], int(x.get("multi_pop", False)),
                    int(f["guarded"]), "" if rd is None else rd, x.get("rdns_as_src") or "",
                    int(rd is not None and asn is not None and rd != asn),
                    "" if alt is None else len({self.group(f"pdb:{b}") for b in alt}),
                    "" if not alt else " | ".join(sorted(self.by_id[f"pdb:{b}"].name
                                                         for b in alt)[:8]),
                    len(owned), " ".join(owned[:MAX_LIST]),
                    " | ".join(self.by_id[b].name for b in owned[:MAX_LIST]),
                    self.by_id[sib].name if sib and sib in self.by_id else (sib or ""),
                    self.leftover(x) if r["hostname"] else "",
                    r["dc_watch_asn"], r["fac_top1_name"], r["fac_certain"]])
        return len(order)

    def write_city_tokens(self, path, rows) -> int:
        """Per city: hostname tokens frequent there and rare elsewhere."""
        world, world_n = Counter(), 0
        city_tok = defaultdict(Counter)
        city_ops = defaultdict(lambda: defaultdict(set))
        city_asn = defaultdict(lambda: defaultdict(set))
        city_n = Counter()
        city_near = defaultdict(set)
        label = {}
        for x in rows:
            r = x["r"]
            if not r["hostname"]:
                continue
            key = (r["cc"], normalize_name(r["city"]))
            label.setdefault(key, r["city"])
            toks = geo_tokens(r["hostname"]).tokens
            world_n += 1
            city_n[key] += 1
            for t in toks:
                world[t] += 1
                city_tok[key][t] += 1
                city_ops[key][t].add(r["operator"])
                city_asn[key][t].add(x["c"]["asn"])
            if len(city_near[key]) < 2000:
                city_near[key].update(f"pdb:{f}" for f in x["c"]["near"])
                city_near[key].update(b.bid for b in x["osm_near"])
        out = []
        min_n = settings.PLACE_TOKEN_MIN_N
        for key, counter in city_tok.items():
            n = city_n[key]
            known = {}
            for bid in city_near[key]:
                b = self.by_id[bid]
                for t in b.op_tokens:
                    known.setdefault(t, f"operator {b.op_key}")
                for t in b.codes:
                    known.setdefault(t, f"code of {b.name}")
                for t in b.words:
                    known.setdefault(t, f"name word of {b.name}")
            for t, k in counter.items():
                ops = len(city_ops[key][t])
                if k < min_n or ops < 2:
                    continue
                lift = (k / n) / (world[t] / world_n)
                if lift < settings.PLACE_TOKEN_MIN_LIFT:
                    continue
                out.append([key[0], label[key], t, k, ops, len(city_asn[key][t]),
                            world[t], round(lift, 1), n,
                            known.get(t, ""), int(t in self.place_words)])
        out.sort(key=lambda r: (r[0], r[1].lower(), -r[7] * math.log(r[3] + 1)))
        with open(path, "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["cc", "city", "token", "count", "operators", "asns",
                        "count_world", "lift", "city_hostnames",
                        "known_in_city_lexicon", "is_place_name"])
            w.writerows(out)
        return len(out)
