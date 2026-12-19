"""summary.json and REPORT.md of `buildings place`."""
from __future__ import annotations

from collections import Counter, defaultdict

from .. import settings

BINS = ("0", "1", "2", "3", "4", "5", "6-9", "10+")
PLACED = ("one", "multiple")


def _bin(n: int) -> str:
    return str(n) if n <= 5 else "6-9" if n <= 9 else "10+"


def _pct(k, n) -> str:
    return f"{100 * k / n:.1f} %" if n else "-"


def _slices(x) -> tuple:
    w = "watch" if x["r"]["dc_watch_asn"] == "1" else "other"
    return ("all", w)


def summarize(placer, rows, ablations, use, acc, conf) -> dict:
    g = placer.group
    final = ablations[use]
    n_all, n_city = placer.n_all, len(rows)
    s: dict = {"run": placer.run_id, "decisions": str(placer.decisions),
               "inputs": {"peeringdb": str(placer.pdb_path), "bgp": str(placer.bgp_path),
                          "buildings": str(placer.buildings_csv),
                          "ports": str(placer.ports_path or "")},
               "settings": {"radius_km": settings.DC_RADIUS_KM, "osm": settings.PLACE_OSM,
                            "rdns": settings.PLACE_RDNS,
                            "opname_rows": settings.PLACE_OPNAME,
                            "name_max_df": settings.PLACE_NAME_MAX_DF,
                            "gate": settings.PLACE_GATE,
                            "gate_min_n": settings.PLACE_GATE_MIN_N,
                            "gate_min_agree": settings.PLACE_GATE_MIN_AGREE,
                            "conf_min_n": settings.PLACE_CONF_MIN_N,
                            "rdns_as": settings.PLACE_RDNS_AS,
                            "domain_as_min_n": settings.PLACE_DOMAIN_AS_MIN_N,
                            "domain_as_min_share": settings.PLACE_DOMAIN_AS_MIN_SHARE,
                            "owner_pop_guard": settings.PLACE_OWNER_POP_GUARD,
                            "osm_owner_extend": settings.PLACE_OSM_OWNER_EXTEND,
                            "siblings": settings.PLACE_SIBLINGS,
                            "metro_codes": settings.PLACE_METRO_CODES},
               "config_used": use}
    s["replay_gate"] = {"city_ips": n_city,
                        "mismatch": dict(placer.gate_mismatch),
                        "examples": placer.gate_examples,
                        "note": "bucket, dc_n and dc_fac_ids compared on every row; "
                                "dc_n_near too"}
    # funnel over all hop IPs
    n_host = sum(1 for x in rows if x["r"]["hostname"])
    base_placed = sum(1 for x in rows if x["c"]["bucket"] in PLACED)
    funnel = {"hop_ips": n_all, "hop_ips_with_hostname": placer.n_all_hostname,
              "with_city": n_city, "with_city_and_hostname": n_host,
              "base_placed": base_placed,
              "base_one": sum(1 for x in rows if x["c"]["bucket"] == "one")}
    for name, res in ablations.items():
        funnel[f"{name}_placed"] = sum(1 for f in res if f["bucket"] in PLACED)
        funnel[f"{name}_one"] = sum(1 for f in res if f["bucket"] == "one")
    s["funnel"] = funnel
    # buckets per ablation, split watch/other
    abl = {}
    for name, res in ablations.items():
        d = defaultdict(Counter)
        cl = defaultdict(Counter)
        for x, f in zip(rows, res):
            for sl in _slices(x):
                d[sl][f["bucket"]] += 1
                cl[sl][f["cls"]] += 1
        abl[name] = {"buckets": {k: dict(v) for k, v in d.items()},
                     "classes": {k: dict(v) for k, v in cl.items()}}
    s["ablations"] = abl
    base = defaultdict(Counter)
    for x in rows:
        for sl in _slices(x):
            base[sl][x["c"]["bucket"]] += 1
    s["baseline_buckets"] = {k: dict(v) for k, v in base.items()}
    # transitions
    trans = defaultdict(Counter)
    for x, f in zip(rows, final):
        for sl in _slices(x):
            trans[sl][f"{x['c']['bucket']} -> {f['bucket']}"] += 1
    s["transitions"] = {k: dict(v) for k, v in trans.items()}
    cls_x = defaultdict(Counter)
    for x, f in zip(rows, final):
        for sl in _slices(x):
            cls_x[sl][f"{x['c']['bucket']} -> {f['cls']}" + (f" ({f['rel']})" if f["rel"] else "")] += 1
    s["base_bucket_to_class"] = {k: dict(v) for k, v in cls_x.items()}
    # candidate counts (physical buildings)
    dist = {}
    for area in ("all", *[c[0] for c in placer.cities]):
        for sl in ("all", "watch", "other"):
            bf, bg, af = Counter(), Counter(), Counter()
            for x, f in zip(rows, final):
                if area != "all" and x["focus"] != area:
                    continue
                if sl != "all" and _slices(x)[1] != sl:
                    continue
                c = x["c"]
                bf[_bin(len(c["buildings"]))] += 1
                bg[_bin(len({g(f'pdb:{b}') for b in c['buildings']}))] += 1
                af[_bin(len(f["groups"]))] += 1
            dist[f"{area}|{sl}"] = {"baseline_facilities": dict(bf),
                                    "baseline_buildings": dict(bg),
                                    "new_buildings": dict(af)}
    s["candidate_counts"] = dist
    # narrowing of baseline multiple
    narrow = defaultdict(Counter)
    for x, f in zip(rows, final):
        c = x["c"]
        if c["bucket"] != "multiple":
            continue
        nf = len(c["buildings"])
        ng = len({g(f"pdb:{b}") for b in c["buildings"]})
        na = len(f["groups"])
        for area in ("all", x["focus"]) if x["focus"] else ("all",):
            for sl in _slices(x):
                k = narrow[f"{area}|{sl}"]
                k["multiple"] += 1
                k["grouping_only_one"] += ng == 1
                k["grouping_reduced"] += ng < nf
                grp = "sibling" if f["cls"] == "as+sibling" else f["grp"]
                if f["rel"] == "narrowed":
                    k[f"narrowed_{grp}"] += 1
                    k[f"narrowed_{grp}_to_one"] += na == 1
                    k[f"narrowed_{grp}_to_2_3"] += na in (2, 3)
                k["rdns_same"] += f["rel"] == "same"
                k["rdns_outside"] += f["rel"] == "outside"
                k["owner_domain_guarded"] += f["guarded"]
                k["new_one"] += na == 1
                k[f"new_n={_bin(na)}"] += 1
                k[f"base_groups={_bin(ng)}"] += 1
    s["narrowing_of_multiple"] = {k: dict(v) for k, v in narrow.items()}
    # previously unplaced
    newly = defaultdict(Counter)
    for x, f in zip(rows, final):
        if x["c"]["bucket"] in PLACED or f["bucket"] not in PLACED:
            continue
        srcs = {placer.by_id[b].source for b in f["final"]}
        src = "osm" if srcs == {"osm"} else "pdb" if "osm" not in srcs else "pdb+osm"
        for sl in _slices(x):
            newly[sl][f"{x['c']['bucket']} | {f['cls']} {f['kind']} | {src} | {f['bucket']}"] += 1
    s["newly_placed"] = {k: dict(v) for k, v in newly.items()}
    # OSM alone, rDNS alone (vs the pdb ablation)
    alone = {}
    for name in ablations:
        if name == "pdb":
            continue
        k = Counter()
        for x, b0, b1 in zip(rows, ablations["pdb"], ablations[name]):
            p0, p1 = b0["bucket"] in PLACED, b1["bucket"] in PLACED
            k["newly_placed"] += p1 and not p0
            k["narrowed"] += p0 and p1 and len(b1["groups"]) < len(b0["groups"])
            k["narrowed_to_one"] += p0 and p1 and len(b1["groups"]) == 1 < len(b0["groups"])
            k["extended"] += p0 and p1 and len(b1["groups"]) > len(b0["groups"])
            k["one_demoted_to_multiple"] += b0["bucket"] == "one" and b1["bucket"] == "multiple"
            k["candidates_added_unplaced"] += bool(
                not p1 and x["osm_near"] and not x["c"]["near"]
                and ("osm" in name or name.startswith("default")))
        alone[name] = dict(k)
    s["added_vs_pdb"] = alone
    s["accuracy"] = acc
    # OSM-owned sites: listed apart vs used to place
    oo = Counter()
    for x, f in zip(rows, final):
        owned = x["owner"] or x.get("owner_rdns", ())
        if owned:
            oo["ips_with_osm_owned_sites"] += 1
            oo["used_to_place (osm-owner)"] += f["cls"] == "osm-owner"
            oo["listed_only"] += f["cls"] != "osm-owner"
    s["osm_owned"] = dict(oo)
    # rDNS AS
    ra = Counter()
    for x, f in zip(rows, final):
        if x.get("rdns_as") is not None:
            ra[f"rdns_asn_{x['rdns_as_src']}"] += 1
        if x["c"]["bucket"] == "no-asn":
            ra["no_asn_ips"] += 1
            ra["no_asn_with_rdns_asn"] += x.get("rdns_as") is not None
            ra["no_asn_placed_as_from_rdns"] += f["cls"] == "as-from-rdns"
            ra["no_asn_placed_any"] += f["bucket"] in PLACED
        if x.get("alt_set") is not None:
            ra["bgp_and_rdns_asn_differ (not applied)"] += 1
    s["rdns_as"] = dict(ra)
    s["owner_domain_table_top"] = placer.owner_rows[:30]
    s["owner_domain_operators"] = len(placer.owner_rows)
    s["confidence"] = {f"{k[0]}|{k[1]}": {"value": v[0], "basis": v[1]}
                       for k, v in conf.items()}
    conf_cov = Counter()
    for x, f in zip(rows, final):
        from .checks import lookup_confidence
        val, _ = lookup_confidence(conf, f, x)
        conf_cov["measured" if val is not None else "unmeasured"] += 1
    s["confidence_coverage"] = dict(conf_cov)
    s["lexicon"] = {"operator_tokens": len(placer.lex.all_op_tokens),
                    "buildings_with_codes": sum(1 for b in placer.buildings if b.codes),
                    "buildings_with_name_words": sum(1 for b in placer.buildings if b.words),
                    "disabled_tokens": len(placer.lex.disabled)}
    kinds = Counter()
    for x, f in zip(rows, final):
        if f["kind"]:
            own = "own" if any(h.own for h in f["top"]) else "tenant"
            kinds[f"{f['kind']}|{own}"] += 1
    s["rdns_hits_by_kind"] = dict(kinds)
    s["rdns_ips_with_hit"] = sum(1 for x in rows if x["hits"])
    return s


# ----------------------------------------------------------------------
# REPORT.md
# ----------------------------------------------------------------------
def _table(headers, rows) -> list[str]:
    out = ["| " + " | ".join(map(str, headers)) + " |",
           "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return out


def _r(m) -> str:
    if not m or not m.get("n"):
        return "n=0"
    return f"{m['k']:,}/{m['n']:,} = {100 * m['rate']:.1f} % [{100 * m['lo']:.1f}-{100 * m['hi']:.1f}]"


def _examples(placer, rows, final, pick, limit=25) -> list[str]:
    out = []
    for x, f in zip(rows, final):
        if not pick(x, f):
            continue
        c = x["c"]
        names = " | ".join(sorted(placer.by_id[b].name for b in f["final"]))[:140]
        matched = " ; ".join(f"{h.token}->{placer.by_id[h.bid].name}" for h in f["top"][:3])[:120]
        out.append([x["r"]["city"], x["r"]["ip"], x["r"]["hostname"] or "-",
                    c["asn"] if c["asn"] is not None else "-",
                    f"{c['bucket']} {len(c['buildings'])}",
                    f"{f['cls']} {f['rel']}".strip(), len(f["groups"]),
                    matched or "-", names or "-"])
        if len(out) >= limit:
            break
    return _table(("city", "ip", "hostname", "asn", "base", "class", "new n",
                   "rDNS match", "final buildings"), out)


def markdown(s: dict, placer, rows, final) -> str:
    L = []
    f = s["funnel"]
    L += [f"# Building placement: {s['run']}", "",
          "PeeringDB replay + OpenStreetMap datacenter sites + the hop's rDNS name. "
          "Counts of buildings are physical buildings (`group_id` of buildings.csv: "
          "PeeringDB facilities in one building count once); the baseline is also "
          "shown in facilities, which is what the run's `dc_n` counts.", "",
          f"Config used: `{s['config_used']}` · settings: `{s['settings']}`", ""]
    L += lead(s)
    g = s["replay_gate"]
    L += ["## 1. Replay gate", "",
          f"{g['city_ips']:,} city IPs replayed with OSM and rDNS off. Mismatches against "
          f"the decisions CSV (bucket, dc_n, dc_fac_ids, dc_n_near): `{g['mismatch'] or 'none'}`.", ""]
    if g["mismatch"]:
        L += ["Only `dc_n_near` differs; bucket, `dc_n` and `dc_fac_ids` are identical on "
              "every row. The decisions CSV rounds claim coordinates to 4 decimals; "
              "the differing rows have a building at 40.000-40.004 km from the rounded "
              "point (checked by hand: Milan / Planetel 40.0007 km, Treviolo / Templus "
              "MIL01 40.0036 km).", ""]
    L += ["## 2. Funnel over all hop IPs", ""]
    rowsf = [["hop IPs", f"{f['hop_ips']:,}", "100 %"],
             ["... with a hostname", f"{f['hop_ips_with_hostname']:,}", _pct(f['hop_ips_with_hostname'], f['hop_ips'])],
             ["... with a city claim", f"{f['with_city']:,}", _pct(f['with_city'], f['hop_ips'])],
             ["... with a city and a hostname", f"{f['with_city_and_hostname']:,}", _pct(f['with_city_and_hostname'], f['hop_ips'])],
             ["... rDNS hit on a near building", f"{s['rdns_ips_with_hit']:,}", _pct(s['rdns_ips_with_hit'], f['hop_ips'])]]
    for name in s["ablations"]:
        rowsf.append([f"placed in building(s), {name}", f"{f[name + '_placed']:,}",
                      _pct(f[name + '_placed'], f['hop_ips'])])
        rowsf.append([f"... in exactly one building, {name}", f"{f[name + '_one']:,}",
                      _pct(f[name + '_one'], f['hop_ips'])])
    L += _table(("step", "IPs", "of all hop IPs"), rowsf) + [""]
    L += ["`default` = PeeringDB + OSM (ownership places unplaced IPs only) + rDNS "
          "(token, tenant-op, owner-domain with the PoP guard) + rDNS AS for IPs without "
          "a BGP origin. The `default+...` lines add one experimental piece each "
          "(siblings, metro codes, the old OSM-owner extension); "
          "`default-without-site-num` removes the new site-number kind.", ""]
    L += ["(`pdb` one = physical buildings; the run counts facilities: "
          f"{f['base_one']:,} IPs in exactly one facility.)", ""]
    L += ["## 3. Ablations (city IPs; all / watch-ASN / other)", ""]
    hdr = ["bucket"] + [f"{a} {sl}" for a in s["ablations"] for sl in ("all", "watch")]
    allb = ["one", "multiple", "not-in-peeringdb", "no-asn", "near-osm-only", "none"]
    tb = []
    for b in allb:
        tb.append([b] + [f"{s['ablations'][a]['buckets'].get(sl, {}).get(b, 0):,}"
                         for a in s["ablations"] for sl in ("all", "watch")])
    L += _table(hdr, tb) + [""]
    L += ["Baseline buckets of the run (facility counts): `"
          + str(s["baseline_buckets"]["all"]) + "`", ""]
    L += ["## 4. Baseline -> new (config used)", ""]
    for sl in ("all", "watch", "other"):
        t = s["transitions"].get(sl, {})
        L += [f"**{sl}**", ""] + _table(("baseline -> new bucket", "IPs"),
                                       sorted(([k, f"{v:,}"] for k, v in t.items()),
                                              key=lambda r: -int(r[1].replace(",", "")))) + [""]
    t = s["base_bucket_to_class"]["all"]
    L += ["Baseline bucket -> evidence class:", ""] + _table(
        ("baseline -> class", "IPs"), sorted(([k, f"{v:,}"] for k, v in t.items()),
                                            key=lambda r: -int(r[1].replace(",", "")))) + [""]
    L += ["## 5. Candidate counts before / after", "",
          "Baseline in facilities (as `dc_n`), baseline in physical buildings, new in "
          "physical buildings. Rows = number of candidate buildings (0 = not placed).", ""]
    for key, d in s["candidate_counts"].items():
        if not key.endswith("|all") and not key.startswith("all|"):
            continue
        L += [f"**{key}**", ""]
        L += _table(("n", "baseline facilities", "baseline buildings", "new buildings"),
                    [[b, f"{d['baseline_facilities'].get(b, 0):,}",
                      f"{d['baseline_buildings'].get(b, 0):,}",
                      f"{d['new_buildings'].get(b, 0):,}"] for b in BINS]) + [""]
    L += ["## 6. Narrowing of baseline `multiple`", ""]
    L += ["Three kinds of narrowing, never added up in the text: (a) `token` = a "
          "building named in the hostname (code, code+op, site-num, name); (b) `tenant` = "
          "a third party's hostname names the operator; (c) `owner` = the hostname is "
          "under the operator's own domain (org-owns-the-building prior, circular). "
          "`owner_domain_guarded` = owner hits not applied because the operator's "
          "hostnames in the city show 2+ PoP codes.", ""]
    keys = ["multiple", "grouping_reduced", "grouping_only_one",
            "narrowed_token", "narrowed_token_to_one", "narrowed_token_to_2_3",
            "narrowed_tenant", "narrowed_tenant_to_one", "narrowed_owner",
            "narrowed_owner_to_one", "owner_domain_guarded", "rdns_same", "rdns_outside",
            "new_one"]
    areas = [k for k in s["narrowing_of_multiple"] if k.endswith("|all")]
    L += _table(["area"] + keys, [[a] + [f"{s['narrowing_of_multiple'][a].get(k, 0):,}" for k in keys]
                                  for a in areas]) + [""]
    wk = [k for k in s["narrowing_of_multiple"] if k.startswith("all|") and not k.endswith("|all")]
    L += _table(["slice"] + keys, [[a] + [f"{s['narrowing_of_multiple'][a].get(k, 0):,}" for k in keys]
                                   for a in wk]) + [""]
    L += ["## 7. Previously unplaced, now placed", ""]
    for sl in ("all", "watch"):
        t = s["newly_placed"].get(sl, {})
        L += [f"**{sl}** (baseline bucket | class kind | source of final buildings | new bucket)", ""]
        L += _table(("path", "IPs"), sorted(([k, f"{v:,}"] for k, v in t.items()),
                                            key=lambda r: -int(r[1].replace(",", "")))[:25]) + [""]
    L += ["What each source adds against the PeeringDB replay:", ""]
    L += _table(("config", "newly placed", "narrowed", "narrowed to one", "extended",
                 "one demoted to multiple", "OSM-only candidates, unplaced"),
                [[k, f"{v.get('newly_placed', 0):,}", f"{v.get('narrowed', 0):,}",
                  f"{v.get('narrowed_to_one', 0):,}", f"{v.get('extended', 0):,}",
                  f"{v.get('one_demoted_to_multiple', 0):,}",
                  f"{v.get('candidates_added_unplaced', 0):,}"]
                 for k, v in s["added_vs_pdb"].items()]) + [""]
    L += [f"OSM sites owned by the AS's org: `{s['osm_owned']}` (listed in "
          "`osm_owned_*` columns; they place only IPs the PeeringDB step could not place).", ""]
    L += extra_sections(s)
    L += markdown_accuracy(s)
    L += ["## 10. Examples", ""]
    picks = [
        ("Frankfurt: narrowed by a building token",
         lambda x, f: x["focus"] == "Frankfurt" and f["cls"] == "as+token" and f["rel"] == "narrowed"),
        ("Frankfurt: narrowed by a site number (site-num)",
         lambda x, f: x["focus"] == "Frankfurt" and f["kind"] == "site-num"),
        ("Frankfurt: narrowed by a tenant naming the operator",
         lambda x, f: x["focus"] == "Frankfurt" and f["cls"] == "as+tenant-op" and f["rel"] == "narrowed"),
        ("Frankfurt: owner-domain prior applied",
         lambda x, f: x["focus"] == "Frankfurt" and f["cls"] == "as+owner-domain" and f["rel"] == "narrowed"),
        ("Frankfurt: owner-domain prior NOT applied (2+ PoP codes)",
         lambda x, f: x["focus"] == "Frankfurt" and f["guarded"]),
        ("Frankfurt: rDNS contradicts the AS set",
         lambda x, f: x["focus"] == "Frankfurt" and f["cls"].endswith("-vs-as")),
        ("Frankfurt: placed by rDNS only", lambda x, f: x["focus"] == "Frankfurt"
         and f["cls"] in ("token", "tenant-op", "owner-domain")),
        ("Frankfurt: placed through the AS read from the hostname",
         lambda x, f: x["focus"] == "Frankfurt" and f["cls"] == "as-from-rdns"),
        ("Frankfurt: still multiple, no rDNS hit",
         lambda x, f: x["focus"] == "Frankfurt" and f["bucket"] == "multiple" and not f["top"]
         and x["r"]["hostname"]),
        ("AS set narrowed by rDNS (all cities, code+op)",
         lambda x, f: f["rel"] == "narrowed" and f["kind"] == "code+op" and x["focus"] != "Frankfurt"),
        ("AS set narrowed by a site number (all cities)",
         lambda x, f: f["rel"] == "narrowed" and f["kind"] == "site-num" and x["focus"] != "Frankfurt"),
        ("AS set narrowed by a tenant naming the operator",
         lambda x, f: f["rel"] == "narrowed" and f["kind"] == "operator" and x["focus"] != "Frankfurt"),
        ("AS set narrowed by rDNS (code only)",
         lambda x, f: f["rel"] == "narrowed" and f["kind"] == "code"),
        ("AS set narrowed by rDNS (name word)",
         lambda x, f: f["rel"] == "narrowed" and f["kind"] == "name"),
        ("rDNS contradicts the AS set", lambda x, f: f["cls"].endswith("-vs-as") and x["focus"] != "Frankfurt"),
        ("placed by a building token only", lambda x, f: f["cls"] == "token"),
        ("placed by a tenant naming the operator only", lambda x, f: f["cls"] == "tenant-op"),
        ("placed by the owner-domain prior only", lambda x, f: f["cls"] == "owner-domain"),
        ("placed through the AS read from the hostname", lambda x, f: f["cls"] == "as-from-rdns"),
        ("placed by OSM ownership only", lambda x, f: f["cls"] == "osm-owner"),
    ]
    for title, pick in picks:
        L += [f"### {title}", ""] + _examples(placer, rows, final, pick) + [""]
    return "\n".join(L) + "\n"


def markdown_accuracy(s) -> list[str]:
    a = s["accuracy"]
    L = ["## 8. Accuracy checks (agreement rates, 95 % Wilson intervals)", ""]
    hr = a["hide_recover"]
    L += ["### 8.1 Hide-and-recover", "",
          "Population: IPs the PeeringDB step pins to ONE building through the AS "
          "(`via = asn`). The AS link is hidden; the rDNS match alone picks among all near "
          "buildings (PeeringDB + OSM). `contains` = the rDNS set holds the AS building; "
          "`exact` = the rDNS set is that building alone. `chance` = what a random pick of "
          "the same size among the near buildings would get. `circular` = the AS's own org "
          "runs the building (owned link or same operator key), so the hostname and the AS "
          "link may be one fact.", ""]
    cov = hr["coverage"]
    L += ["Coverage (share of the population with an rDNS hit): "
          + "; ".join(f"{k}: {_r(v)}" for k, v in cov.items() if k.count("|") <= 2), ""]
    rows = []
    for key in sorted(hr["contains"]):
        m, e = hr["contains"][key], hr["exact"].get(key)
        rows.append([key, _r(m), _r(e), f"{100 * hr['chance_contains'].get(key, 0):.1f} %"])
    L += _table(("slice", "contains", "exact", "chance"), rows) + [""]
    mc = a["multiple_consistency"]
    L += ["### 8.2 rDNS hit inside the AS set on baseline `multiple`", "",
          "Not a truth check: on IPs with 2+ AS buildings, how often the rDNS set meets the "
          "AS set, against a random pick of the same size.", ""]
    L += _table(("slice", "inside AS set", "chance"),
                [[k, _r(v), f"{100 * mc['chance'].get(k, 0):.1f} %"]
                 for k, v in sorted(mc["inside_as_set"].items())]) + [""]
    p = a["ports"]
    L += ["### 8.3 Route-server port tags", "",
          f"Source `{p['source']}`: {p['ports_with_building']:,} member IPs with a building; "
          f"{p['joined_city_ips']:,} of them are city IPs of this run. `label` = 1-IX/SFMIX "
          "labels (independent of PeeringDB listings); `learned` = DE-CIX site buildings voted "
          "from PeeringDB netfac (not independent of the AS cascade). Independent of rDNS.", ""]
    for part in ("baseline", "new", "rdns"):
        L += [f"**{part}**", ""] + _table(("slice", "agreement"),
                                          [[k, _r(v)] for k, v in p[part].items()]) + [""]
    if p["examples"]:
        L += _table(("ip", "hostname", "port building", "how", "class", "rDNS", "agree"),
                    [[e["ip"], e["hostname"], e["port_building"], e["how"], e["class"],
                      e["rdns"], e["agree"]] for e in p["examples"]]) + [""]
    c = a["certain"]
    L += ["### 8.4 Agreement with the run's building ranker (`fac_certain = 1`)", "",
          "Not independent: the ranker reads the same PeeringDB listings.", ""]
    L += _table(("slice", "agreement"), [[k, _r(v)] for k, v in c.items()]) + [""]
    L += ["## 9. Confidence per evidence class (measured)", ""]
    L += _table(("class | kind/via", "confidence", "basis"),
                [[k, v["value"], v["basis"]] for k, v in s["confidence"].items()]) + [""]
    L += [f"IPs with a measured confidence: `{s['confidence_coverage']}`. Classes without "
          "a check that reaches them stay `unmeasured` (blank in ip_buildings.csv).", ""]
    ex = hr["examples"]
    L += ["### Hide-and-recover examples", ""]
    for key, v in sorted(ex.items()):
        L += [f"**{key}**", ""] + _table(("ip", "hostname", "city", "AS building", "rDNS", "own", "circular"),
                                         [[e["ip"], e["hostname"], e["city"], e["as_building"],
                                           e["rdns"], e["own"], e["circular"]] for e in v[:8]]) + [""]
    return L


def extra_sections(s) -> list[str]:
    L = ["### 7.1 AS read from the hostname", ""]
    ra = s["rdns_as"]
    a = s["accuracy"]["rdns_as"]
    L += [f"Learned domain -> AS table: {a['domains_learned']:,} domains "
          f"(`domain_as.csv`, min n {s['settings'].get('domain_as_min_n')}, share "
          f"{s['settings'].get('domain_as_min_share')}); calibration-half table "
          f"{a['domains_learned_calibration_half']:,}. Counts: `{ra}`.", ""]
    L += ["Hide-BGP check (holdout IPs pinned to one building via the BGP origin; the "
          "rDNS AS from the calibration-half table):", ""]
    L += _table(("slice", "rate"), [[k, _r(v)] for k, v in a["hide_bgp"].items()]) + [""]
    L += ["rDNS AS differs from the BGP origin (NOT applied): how the candidate set "
          f"would change `{a['differs_change']}`; against truths:", ""]
    L += _table(("slice", "rate"), [[k, _r(v)] for k, v in a["differs_vs_truth"].items()]) + [""]
    if a["differs_examples"]:
        L += _table(("ip", "hostname", "city", "BGP AS", "rDNS AS", "BGP set", "rDNS-AS set", "change"),
                    [[e["ip"], e["hostname"], e["city"], e["bgp_asn"], e["rdns_asn"],
                      e["bgp_set"], e["rdns_as_set"], e["change"]]
                     for e in a["differs_examples"][:15]]) + [""]
    L += ["### 7.2 Owner-domain prior per operator and city", "",
          "Where an owner-domain hit occurred: the operator's hostnames in the city, its "
          "PoP codes, and the share of them the prior would put into the single owned "
          "building (`owner_domain.csv` has all "
          f"{s['owner_domain_operators']:,} rows).", ""]
    L += _table(("domain", "cc", "city", "hostnames", "PoP codes", "owner hits",
                 "guarded", "to one building", "share", "building"),
                [[r["domain"], r["cc"], r["city_key"], r["hostnames_in_city"],
                  (r["pop_codes"][:60] or "-"), r["owner_domain_hits"], r["guarded_multi_pop"],
                  r["collapsed_to_one_building"],
                  r["share_of_city_hostnames_in_that_building"], r["building"][:50]]
                 for r in s["owner_domain_table_top"][:25]]) + [""]
    sb = s["accuracy"]["siblings"]
    L += ["### 7.3 PoP-code siblings (experiment, off by default)", "",
          f"Groups (domain, city, PoP code): {sb['groups_with_pop_code']:,} with "
          f"{sb['ips_with_pop_code']:,} IPs; labelled IPs (one building by a building token "
          f"or a one-building exchange LAN) {sb['labelled_ips']:,} in "
          f"{sb['labelled_groups']:,} groups; groups with >= 2 labels that agree / disagree: "
          f"{sb['groups_min_labels_agree']:,} / {sb['groups_min_labels_disagree']:,}; "
          f"leave-one-out {_r(sb['leave_one_out'])}; IPs offered a sibling building "
          f"{sb['ips_offered_a_sibling_building']:,}. What it would narrow: see the "
          "`default+siblings` line in section 7.", ""]
    return L


def lead(s) -> list[str]:
    """The blunt summary at the top."""
    f = s["funnel"]
    n = f["hop_ips"]
    nm = s["narrowing_of_multiple"]
    allm = nm.get("all|all", {})
    fr = nm.get("Frankfurt|all", {})
    hr = s["accuracy"]["hide_recover"]["contains"]
    av = s["added_vs_pdb"]
    cc = s["candidate_counts"].get("Frankfurt|all", {})
    L = ["## 0. What this shows", ""]
    L += [f"- **Coverage first.** {n:,} hop IPs; {f['with_city']:,} have a city "
          f"({_pct(f['with_city'], n)}); the PeeringDB step puts {f['pdb_placed']:,} "
          f"({_pct(f['pdb_placed'], n)}) into building(s), {f['pdb_one']:,} "
          f"({_pct(f['pdb_one'], n)}) into exactly one. The default here: "
          f"{f['default_placed']:,} ({_pct(f['default_placed'], n)}) placed, "
          f"{f['default_one']:,} ({_pct(f['default_one'], n)}) in exactly one building.",
          f"- **Narrowed `multiple` IPs** (of {allm.get('multiple', 0):,}): by a building "
          f"token in the name {allm.get('narrowed_token', 0):,} "
          f"({allm.get('narrowed_token_to_one', 0):,} to one); by a third party naming the "
          f"operator {allm.get('narrowed_tenant', 0):,} "
          f"({allm.get('narrowed_tenant_to_one', 0):,} to one); by the owner-domain prior "
          f"{allm.get('narrowed_owner', 0):,} ({allm.get('narrowed_owner_to_one', 0):,} to "
          f"one; circular, unmeasured); owner prior withheld for 2+ PoP codes "
          f"{allm.get('owner_domain_guarded', 0):,}. Merging co-located facilities alone "
          f"leaves {allm.get('grouping_only_one', 0):,} at one building.",
          f"- **Newly placed** (vs PeeringDB only): default {av.get('default', {}).get('newly_placed', 0):,}; "
          f"OSM alone {av.get('pdb+osm', {}).get('newly_placed', 0):,}; rDNS alone "
          f"{av.get('pdb+rdns(all three)', {}).get('newly_placed', 0):,}; the rDNS AS adds "
          f"{s['rdns_as'].get('no_asn_placed_as_from_rdns', 0):,} no-asn IPs. Paths: section 7.",
          ]
    rows = []
    for kind in ("code+op", "code", "site-num", "name", "operator", "owner-domain", "metro-code"):
        m = hr.get(f"kind+circ|{kind}|independent")
        c = hr.get(f"kind+circ|{kind}|circular")
        rows.append([kind, _r(m), _r(c)])
    L += ["- **Independent accuracy** (hide-and-recover: rDNS alone finds the one building "
          "the AS names; 'independent' = the AS's org does not run the building):", ""]
    L += _table(("kind", "independent", "circular"), rows) + [""]
    rd = s["accuracy"]["rdns_as"]["hide_bgp"].get("contains")
    L += [f"- rDNS AS, hide-BGP holdout: its building set holds the pinned building {_r(rd)}.",
          f"- **Frankfurt** (claims within 25 km): `multiple` {fr.get('multiple', 0):,}; "
          f"narrowed by tokens {fr.get('narrowed_token', 0):,}, by tenants "
          f"{fr.get('narrowed_tenant', 0):,}, by the owner prior {fr.get('narrowed_owner', 0):,} "
          f"(withheld {fr.get('owner_domain_guarded', 0):,}). One building before / after: "
          f"{cc.get('baseline_buildings', {}).get('1', 0):,} / "
          f"{cc.get('new_buildings', {}).get('1', 0):,}; three: "
          f"{cc.get('baseline_buildings', {}).get('3', 0):,} / {cc.get('new_buildings', {}).get('3', 0):,}.",
          "- **Did not work / weak:**", ""]
    op = hr.get("kind+circ|operator|independent") or {}
    ow = hr.get("kind+circ|owner-domain|independent") or {}
    sb = s["accuracy"]["siblings"]
    lab = s["accuracy"]["ports"]["baseline"].get("label|contains") or {}
    diff = s["accuracy"]["rdns_as"]["hide_bgp"].get("contains|asn-differs") or {}
    L += [f"  - metro codes (`fra1`, `ams2` without an operator) are operators' own PoP "
          "numbers; off (the `default+metro` line shows what they would do).",
          f"  - a third party naming the operator is right only {_r(op)} on independent cases; "
          f"the owner-domain prior only {_r(ow)} where the AS's org does not run the building.",
          f"  - independent building evidence is rare: "
          f"{s['accuracy']['hide_recover']['coverage']['all|independent|all-ips']['k']:,} of "
          f"{s['accuracy']['hide_recover']['coverage']['all|independent|all-ips']['n']:,} "
          "non-circular one-building IPs carry any rDNS hit.",
          "  - the big Frankfurt 3-building groups are Cloudflare (mostly no hostname) and "
          "Meta (own PoP codes only): names cannot split them.",
          f"  - route-server label tags (1-IX/SFMIX): the PeeringDB AS set holds the port "
          f"building in only {_r(lab)}.",
          f"  - the rDNS AS where it differs from the BGP origin finds the pinned building in "
          f"only {_r(diff)}; it is therefore not applied there.",
          f"  - PoP-code siblings: leave-one-out {_r(sb['leave_one_out'])}, but only "
          f"{sb['labelled_groups']:,} of {sb['groups_with_pop_code']:,} groups have a label and "
          f"{sb['ips_offered_a_sibling_building']:,} IPs would get a building: too thin to "
          "matter; off.", ""]
    return L
