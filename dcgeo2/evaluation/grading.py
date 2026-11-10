"""Grade the run's claims against IPinfo, after the run has decided.

Each claim is graded at its own level: city and metro claims against
IPinfo's city (same name, or within METRO_KM), region claims against its
region, country claims against its country. Results are reported per tier
and never blended.
"""
from __future__ import annotations

from collections import Counter, defaultdict

from .. import settings
from ..hostname.gazetteer import names_match, normalize_name
from ..hostname.operator import registered_domain
from ..pipeline.geometry import city_coords, haversine_km
from ..storage.database import range_containing

THRESHOLDS = [round(x * 0.05, 2) for x in range(20)]          # 0.00 .. 0.95

# bulk-default cell detector (see bulk_default_ips)
BULK_MIN_ROWS = 200            # a cell this big qualifies regardless of its share
BULK_MIN_SPREAD = 5            # cities our verdicts name for the operator
BULK_CONFIDENT_P = 0.7
BULK_MIN_CONFIDENT = 30
BULK_MIN_DISAGREEMENT = 0.6


def grade_claim(conn, verdict, truth) -> dict | None:
    """Compare one verdict with one IPinfo row at the verdict's level.
    None when IPinfo has nothing to compare at that level."""
    level = verdict.granularity or ("city" if verdict.city else "country")
    same_country = (bool(verdict.country) and bool(truth["country"])
                    and verdict.country == (truth["country"] or "").upper())

    if level in ("city", "metro"):
        if not truth["city"]:
            return None
        exact = names_match(verdict.city, truth["city"] or "")
        distance = None
        point = ((verdict.lat, verdict.lon) if verdict.lat is not None
                 else city_coords(conn, verdict.city, verdict.country))
        if point and truth["lat"] is not None:
            distance = haversine_km(point, (truth["lat"], truth["lon"]))
        metro = exact or (distance is not None and distance <= settings.METRO_KM)
        return {"level": "city", "exact": exact, "metro": metro,
                "cc_ok": same_country, "dist": distance}
    if level == "region":
        region = truth["region"] if "region" in truth.keys() else None
        if not region:
            if not truth["country"]:
                return None
            return {"level": "country", "exact": same_country,
                    "metro": same_country, "cc_ok": same_country, "dist": None}
        ok = same_country and (normalize_name(verdict.city) == normalize_name(region)
                               or names_match(verdict.city, region))
        return {"level": "region", "exact": ok, "metro": ok,
                "cc_ok": same_country, "dist": None}
    if not truth["country"]:
        return None
    return {"level": "country", "exact": same_country, "metro": same_country,
            "cc_ok": same_country, "dist": None}


def bulk_default_ips(truth_map: dict, host_by_ip: dict,
                     verdicts: dict | None = None) -> tuple[set, list]:
    """IPs whose IPinfo row sits in a suspected bulk-default cell: one
    (operator, IPinfo city) cell that

      (a) holds >= BULK_SHARE of the operator's IPinfo rows (or >= 200),
      (b) belongs to an operator our verdicts (p >= 0.5) place in >= 5 cities,
      (c) where >= 60% of our confident verdicts (p >= 0.7, at least 30)
          name a different city.

    Returns (flagged IPs, cell table). Without verdicts only (a) applies.
    """
    cells: dict[str, Counter] = defaultdict(Counter)
    members: dict[tuple, list] = defaultdict(list)
    predicted_cities: dict[str, set] = defaultdict(set)
    for ip, truth in truth_map.items():
        host = host_by_ip.get(ip)
        if not host or not truth["city"]:
            continue
        operator = registered_domain(host)
        cell = (normalize_name(truth["city"]), (truth["country"] or "").upper())
        cells[operator][cell] += 1
        members[(operator, cell)].append(ip)
        if verdicts is not None:
            v = verdicts.get(ip)
            if v and v.city and v.p >= 0.5:
                predicted_cities[operator].add(normalize_name(v.city))

    flagged: set = set()
    table = []
    for operator, counts in cells.items():
        n_operator = sum(counts.values())
        if n_operator < settings.BULK_MIN_N:
            continue
        for cell, n in counts.most_common(3):
            share = n / n_operator
            if share < settings.BULK_SHARE and n < BULK_MIN_ROWS:
                continue
            row = {"operator": operator, "city": cell[0], "cc": cell[1],
                   "share": round(share, 3), "n": n}
            if verdicts is None:
                flagged.update(members[(operator, cell)])
                table.append(row)
                continue
            spread = len(predicted_cities.get(operator, ()))
            if spread < BULK_MIN_SPREAD:
                continue
            confident = disagree = 0
            for ip in members[(operator, cell)]:
                v = verdicts.get(ip)
                if not v or not v.city or v.p < BULK_CONFIDENT_P:
                    continue
                confident += 1
                if normalize_name(v.city) != cell[0] \
                        and not names_match(v.city, cell[0]):
                    disagree += 1
            if confident < BULK_MIN_CONFIDENT or disagree / confident < BULK_MIN_DISAGREEMENT:
                continue
            row.update(operator_names_n_cities=spread, confident=confident,
                       disagree_rate=round(disagree / confident, 3))
            flagged.update(members[(operator, cell)])
            table.append(row)
    table.sort(key=lambda r: -r["n"])
    return flagged, table


def grade_tier(conn, verdicts: dict, truth_map: dict, host_by_ip: dict,
               appearances: dict | None = None) -> dict:
    """Grade every located verdict against one truth tier. Returns plain
    numbers for the report, plus the per-claim rows under "rows"."""
    flagged, bulk_table = bulk_default_ips(truth_map, host_by_ip, verdicts)

    rows = []
    by_level = Counter()
    n_truth = sum(1 for ip in verdicts if ip in truth_map)
    for ip, v in verdicts.items():
        if not v.located:
            continue
        truth = truth_map.get(ip)
        if truth is None:
            continue
        g = grade_claim(conn, v, truth)
        if g is None:
            continue
        by_level[g["level"]] += 1
        rows.append({"ip": ip, "p": v.p, "sources": "+".join(v.sources),
                     "level": g["level"], "exact": g["exact"],
                     "metro": g["metro"], "cc_ok": g["cc_ok"], "dist": g["dist"],
                     "bulk": ip in flagged,
                     "w": (appearances or {}).get(ip, 1)})

    def count(selection, threshold, key):
        chosen = [r for r in selection if r["p"] >= threshold]
        return len(chosen), sum(1 for r in chosen if r[key])

    city_rows = [r for r in rows if r["level"] == "city"]
    clean_rows = [r for r in city_rows if not r["bulk"]]
    curve = []
    for threshold in THRESHOLDS:
        n, exact = count(city_rows, threshold, "exact")
        _, metro = count(city_rows, threshold, "metro")
        n_clean, exact_clean = count(clean_rows, threshold, "exact")
        _, metro_clean = count(clean_rows, threshold, "metro")
        curve.append({"thr": threshold, "n": n,
                      "exact": exact / n if n else None,
                      "metro": metro / n if n else None,
                      "n_ctrl": n_clean,
                      "exact_ctrl": exact_clean / n_clean if n_clean else None,
                      "metro_ctrl": metro_clean / n_clean if n_clean else None})

    combos: dict[str, dict] = {}
    for r in city_rows:
        c = combos.setdefault(r["sources"], {"n": 0, "exact": 0, "metro": 0,
                                             "sum_p": 0.0})
        c["n"] += 1
        c["exact"] += r["exact"]
        c["metro"] += r["metro"]
        c["sum_p"] += r["p"]
    combo_table = []
    for sources, c in sorted(combos.items(), key=lambda kv: -kv[1]["n"]):
        mean_p = c["sum_p"] / c["n"]
        accuracy = c["exact"] / c["n"]
        combo_table.append({"combo": sources, "n": c["n"],
                            "mean_p": round(mean_p, 3),
                            "exact": round(accuracy, 3),
                            "metro": round(c["metro"] / c["n"], 3),
                            "gap_pp": round(100 * (mean_p - accuracy), 1)})

    n_country = len(rows)
    ok_country = sum(1 for r in rows if r["cc_ok"])

    def headline(threshold=0.7):
        chosen = [r for r in city_rows if r["p"] >= threshold]
        out = {"n": len(chosen)}
        if chosen:
            out["exact"] = round(sum(r["exact"] for r in chosen) / len(chosen), 4)
            out["metro"] = round(sum(r["metro"] for r in chosen) / len(chosen), 4)
            controlled = [r for r in chosen if not r["bulk"]]
            if controlled:
                out["exact_bulk_controlled"] = round(
                    sum(r["exact"] for r in controlled) / len(controlled), 4)
                out["metro_bulk_controlled"] = round(
                    sum(r["metro"] for r in controlled) / len(controlled), 4)
                out["n_bulk_controlled"] = len(controlled)
        return out

    def weighted(selection, key):
        total = sum(r["w"] for r in selection)
        return (sum(r["w"] for r in selection if r[key]) / total) if total else None

    distances = sorted(r["dist"] for r in city_rows if r["dist"] is not None)
    median = distances[len(distances) // 2] if distances else None

    return {
        "n_truth": n_truth,
        "graded": len(rows),
        "graded_by_level": dict(by_level),
        "country_over_all_located": {
            "n": n_country, "ok": ok_country,
            "accuracy": round(ok_country / n_country, 4) if n_country else None},
        "headline_p70": headline(0.7),
        "median_err_km": round(median, 1) if median is not None else None,
        "pr_curve": curve,
        "combos": combo_table[:20],
        "bulk_cells": bulk_table[:10],
        "bulk_flagged_ips": len(flagged),
        "per_occurrence": {"exact_all": weighted(city_rows, "exact"),
                           "metro_all": weighted(city_rows, "metro")},
        "rows": rows,
    }


def exchange_lan_truth(conn, verdicts: dict) -> dict:
    """An IPinfo-free tier: the PeeringDB city of the exchange LAN an IP is
    on, for every verdict IP inside one."""
    out = {}
    for ip in verdicts:
        row = range_containing(conn, "ixp_prefix", ip)
        if row and row["city"]:
            out[ip] = {"city": row["city"], "region": None,
                       "country": (row["country"] or "").upper(),
                       "lat": None, "lon": None}
    return out


def without_rows(tier: dict) -> dict:
    """The tier without its per-claim rows (for JSON)."""
    return {k: v for k, v in tier.items() if k != "rows"}
