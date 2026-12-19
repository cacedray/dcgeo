"""The merged building list: PeeringDB facilities and OSM datacenter sites.

    python -m dcgeo2 buildings build [--peeringdb F] [--osm-date D]

One row per PeeringDB facility (building_id "pdb:<fac_id>") and one row per
OSM site that matches no facility (building_id "osm:<site>"). Facilities
that are the same physical building (within 60 m or same address) stay
separate rows, because tenants, exchanges and the existing datacenter step
are keyed by fac_id; they share `group_id` ("pdb:<smallest fac_id>") and
list each other in `pdb_fac_ids`.

source
  pdb    no datacenter-tagged OSM object matches the facility's building
  both   at least one tagged OSM object matches it (osm_ids, osm_* names)
  osm    a tagged OSM site with no PeeringDB match, or (osm_kind =
         operator-name-match) a site from the widening pull
Matches from the widening pull never make a facility "both"; they are
listed apart in opname_osm_ids / opname_names. Drop rows with osm_kind =
operator-name-match and ignore the opname_* columns to exclude that pull.

match_how is the best rule of the facility's group: address, footprint,
operator, unnamed (the rules of the 2026-12 comparison), manual
(data/buildings/manual_matches.csv) or name-code (added here, see sites.py).
OSM objects of a matched site that match nothing themselves (other halls of
the campus) are listed in osm_linked_ids / osm_linked_names of the group
nearest to them, not in the name columns.

Matching and grouping rules: buildings/sites.py. Outputs (BUILDINGS folder):
buildings.csv, osm_objects.csv, match_pairs.csv, buildings.manifest.json.
"""
from __future__ import annotations

import csv
import json
import time
from collections import Counter, defaultdict
from pathlib import Path

from .. import settings
from ..ingest import osm
from ..ingest.peeringdb import _read_dump
from ..text import log
from . import operators, sites
from .sites import GridIndex, distance_m

SEP = " | "
MANUAL_CSV = settings.REFERENCE_DATA / "buildings" / "manual_matches.csv"

COLUMNS = [
    "building_id", "source", "osm_kind", "group_id", "group_size", "pdb_fac_ids",
    "pdb_campus_id", "pdb_campus_name", "osm_site", "osm_ids", "osm_linked_ids",
    "opname_osm_ids",
    "name", "pdb_name", "pdb_aka", "pdb_name_long",
    "osm_name", "osm_alt_name", "osm_short_name", "osm_ref", "osm_operator",
    "osm_brand", "osm_owner", "osm_other_names", "osm_linked_names", "opname_names",
    "org_name", "operator_key", "clli", "npanxx", "website",
    "address", "postcode", "city", "state", "country", "continent",
    "lat", "lon", "coord_source", "tenants", "exchanges",
    "match_how", "match_dist_m", "nearest_pdb_fac_id", "nearest_pdb_m",
    "osm_building", "osm_telecom", "lifecycle", "bbox_diag_m",
]
OSM_NAME_TAGS = ("name", "alt_name", "short_name", "ref", "operator", "brand", "owner")
OTHER_NAME_TAGS = ("official_name", "old_name", "loc_name", "int_name", "name:en")


def _join(values) -> str:
    """Unique non-empty values in first-seen order, joined with ' | '."""
    seen = []
    for v in values:
        v = (v or "").strip()
        if v and v not in seen:
            seen.append(v)
    return SEP.join(seen)


# ----------------------------------------------------------------------
# Inputs
# ----------------------------------------------------------------------
def load_pdb(path: Path) -> tuple[list[dict], dict]:
    """PeeringDB facilities with tenant and exchange counts (netfac / ixfac
    rows with status ok, as the datacenter step counts them)."""
    data = _read_dump(Path(path))
    networks = {n["id"] for n in data.get("net", [])}
    tenants = Counter(r["fac_id"] for r in data.get("netfac", [])
                      if r.get("status", "ok") == "ok" and r["net_id"] in networks)
    exchanges = Counter(r["fac_id"] for r in data.get("ixfac", [])
                        if r.get("status", "ok") == "ok")
    campus = {c["id"]: c.get("name") or "" for c in data.get("campus", [])}
    orgs = {o["id"]: o.get("name") or "" for o in data.get("org", [])}
    out = []
    for f in data.get("fac", []):
        located = f.get("latitude") is not None and f.get("longitude") is not None
        org_name = f.get("org_name") or orgs.get(f.get("org_id"), "")
        out.append({
            "fac_id": f["id"], "name": f.get("name") or "", "aka": f.get("aka") or "",
            "name_long": f.get("name_long") or "", "org_id": f.get("org_id"),
            "org_name": org_name, "clli": f.get("clli") or "",
            "npanxx": f.get("npanxx") or "", "website": f.get("website") or "",
            "address": ", ".join(x for x in (f.get("address1"), f.get("address2")) if x),
            "postcode": f.get("zipcode") or "", "city": f.get("city") or "",
            "state": f.get("state") or "", "country": (f.get("country") or "").upper(),
            "lat": f["latitude"] if located else None,
            "lon": f["longitude"] if located else None,
            "campus_id": f.get("campus_id") or "",
            "campus_name": campus.get(f.get("campus_id"), ""),
            "tenants": tenants.get(f["id"], 0), "exchanges": exchanges.get(f["id"], 0),
            "op_key": operators.op_key(org_name, f.get("name")),
            "op_key_name": operators.op_key(f.get("name")),
            "addr_key": sites.address_key(f.get("address1") or ""),
            "city_key": operators.fold(f.get("city") or "").strip(),
        })
    return out, data


class Places:
    """Nearest GeoNames place (data/cities15000.txt) and continents
    (data/reference/countries.csv) for OSM objects."""

    def __init__(self):
        rows = []
        with open(settings.GEONAMES, encoding="utf-8") as fh:
            for line in fh:
                c = line.rstrip("\n").split("\t")
                if len(c) > 8:
                    rows.append(((c[1], c[8]), float(c[4]), float(c[5])))
        self.index = GridIndex(rows, 25_000)
        self.continent = {}
        countries = settings.REFERENCE_TABLES / "countries.csv"
        with open(countries, encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh):
                self.continent[r["iso2"]] = r["continent"]

    def nearest(self, lat, lon):
        """((city, cc), km) of the nearest place within 300 km, else (None, None)."""
        for radius in (25_000, 100_000, 300_000):
            hits = self.index.within(lat, lon, radius)
            if hits:
                return hits[0][1], round(hits[0][0] / 1000, 1)
        return None, None


def opname_keep(obj: dict, searched: frozenset) -> bool:
    """Whether an object of the widening pull stays in the list: its own
    operator key must be one of the searched operators (the regex also hits
    "Sigma Phi Epsilon" for "epsilon"), and it must be a building, office,
    telecom object or industrial area, not only a man_made antenna, mast or
    street cabinet (man_made=works stays)."""
    t = obj["tags"]
    structure = (any(k in t for k in ("building", "office", "telecom"))
                 or t.get("landuse") == "industrial" or t.get("man_made") == "works")
    return structure and obj["op_key"] in searched


def load_osm(day: str, places: Places, searched=None) -> tuple[list[dict], int]:
    """OSM objects of one extract date with country, city, keys and site,
    and the number of widening-pull objects dropped by opname_keep()."""
    objects = osm.load_objects(day)
    for o in objects:
        o["op_key"] = operators.osm_key(o["tags"])
    before = len(objects)
    if searched is not None:
        objects = [o for o in objects if o["osm_kind"] == osm.KIND_TAGGED
                   or opname_keep(o, searched)]
    dropped = before - len(objects)
    for o in objects:
        t = o["tags"]
        o["addr_key"] = (sites.address_key(t.get("addr:street", ""),
                                           t.get("addr:housenumber", ""))
                         if t.get("addr:street") else None)
        place_key, _ = places.nearest(o["lat"], o["lon"])
        place, cc = place_key or (None, None)
        o["place_city"] = place
        tagged_cc = (t.get("addr:country") or "").strip().upper()
        o["country"] = tagged_cc if tagged_cc in places.continent else (cc or "")
        o["city"] = t.get("addr:city") or place or ""
        o["city_source"] = "addr:city" if t.get("addr:city") else "nearest-place"
    sites.group_osm_sites(objects)
    return objects, dropped


# ----------------------------------------------------------------------
# Matching
# ----------------------------------------------------------------------
def manual_matches() -> dict:
    """{osm_id: [fac_id]} from data/buildings/manual_matches.csv."""
    out = defaultdict(list)
    if MANUAL_CSV.exists():
        with open(MANUAL_CSV, encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh):
                out[r["osm_id"].strip()].append(int(r["fac_id"]))
    return out


def match(objects: list[dict], facilities: list[dict]) -> None:
    """Set `matches` [(rank, distance or None, how, fac index)] on every
    OSM object, best first, and nearest_fac / nearest_m."""
    located = [i for i, f in enumerate(facilities) if f["lat"] is not None]
    index = GridIndex(((i, facilities[i]["lat"], facilities[i]["lon"]) for i in located),
                      sites.ADDRESS_MATCH_M)
    by_fac = {f["fac_id"]: i for i, f in enumerate(facilities)}
    manual = manual_matches()
    unlocated = defaultdict(list)
    for i, f in enumerate(facilities):
        if f["lat"] is None and f["addr_key"]:
            unlocated[f["addr_key"]].append(i)
    for o in objects:
        near = index.within(o["lat"], o["lon"], sites.ADDRESS_MATCH_M)
        o["nearest_fac"], o["nearest_m"] = (near[0][1], near[0][0]) if near else (None, None)
        found = []
        for d, i in near:
            how = sites.match_how(o, facilities[i], d)
            if how:
                found.append((sites.MATCH_RANK[how], d, how, i))
        # a facility without coordinates: same address, same country, same city
        city = operators.fold(o["city"]).strip()
        place = operators.fold(o["place_city"] or "").strip()
        for i in unlocated.get(o["addr_key"], ()) if o["addr_key"] else ():
            f = facilities[i]
            if f["country"] == o["country"] and f["city_key"] in (city, place):
                found.append((sites.MATCH_RANK["address"], None, "address", i))
        for fac_id in manual.get(o["osm_id"], ()):
            i = by_fac.get(fac_id)
            if i is not None and all(m[3] != i for m in found):
                found.append((sites.MATCH_RANK["manual"], None, "manual", i))
        found.sort(key=lambda m: (m[0], m[1] if m[1] is not None else 0))
        o["matches"] = found
    _match_codes(objects, facilities, located)
    if any(o["nearest_fac"] is None for o in objects):
        # nearest facility beyond 1 km, for the OSM-only rows
        wide = GridIndex(((i, facilities[i]["lat"], facilities[i]["lon"]) for i in located),
                         20_000)
        for o in objects:
            if o["nearest_fac"] is None:
                hits = wide.within(o["lat"], o["lon"], 20_000)
                if hits:
                    o["nearest_fac"], o["nearest_m"] = hits[0][1], hits[0][0]


def _match_codes(objects, facilities, located) -> None:
    """The name-code rule (sites.CODE_MATCH_M) for the sites no other rule
    matched: same site code and compatible operator within 5 km."""
    index = GridIndex(((i, facilities[i]["lat"], facilities[i]["lon"]) for i in located),
                      sites.CODE_MATCH_M)
    codes = {}
    by_site = defaultdict(list)
    for o in objects:
        by_site[o["site"]].append(o)
    for members in by_site.values():
        if any(o["matches"] for o in members):
            continue
        for o in members:
            t = o["tags"]
            mine = sites.site_codes(" ".join(t.get(k, "") for k in ("name", "ref", "short_name")),
                                    o["op_key"])
            if not mine or not o["op_key"]:
                continue
            for d, i in index.within(o["lat"], o["lon"], sites.CODE_MATCH_M):
                f = facilities[i]
                if not (operators.compatible(o["op_key"], f["op_key"])
                        or operators.compatible(o["op_key"], f["op_key_name"])):
                    continue
                if i not in codes:
                    codes[i] = sites.site_codes(f"{f['name']} {f['aka']}", f["op_key"])
                if mine & codes[i]:
                    o["matches"].append((sites.MATCH_RANK["name-code"], d, "name-code", i))


def _attach(objects: list[dict], facilities: list[dict]) -> dict:
    """OSM objects per PeeringDB group: {group: {"direct": [...], "linked": [...]}}
    per osm_kind. Direct = the object matches a facility of the group.
    Linked = an unmatched object of a site that has matched objects; it joins
    the group of the nearest matched object of its site (another hall of the
    same campus, never a facility match of its own)."""
    fac_group = [f["group"] for f in facilities]
    out = defaultdict(lambda: defaultdict(list))
    by_site = defaultdict(list)
    for o in objects:
        by_site[o["site"]].append(o)
        for _, d, how, i in o["matches"]:
            out[fac_group[i]][(o["osm_kind"], "direct")].append((o, how, d))
    for members in by_site.values():
        matched = [o for o in members if o["matches"]]
        if not matched:
            continue
        for o in members:
            if o["matches"]:
                continue
            nearest = min(matched, key=lambda m: distance_m(o["lat"], o["lon"],
                                                            m["lat"], m["lon"]))
            group = fac_group[nearest["matches"][0][3]]
            out[group][(o["osm_kind"], "linked")].append((o, "site", None))
    return out


# ----------------------------------------------------------------------
# Rows
# ----------------------------------------------------------------------
def _names(objs, tag) -> str:
    return _join(o["tags"].get(tag) for o in objs)


def _other_names(objs) -> str:
    return _join(v for o in objs for k, v in o["tags"].items()
                 if k in OTHER_NAME_TAGS or (k.startswith("name:") and k != "name:en"))


def pdb_rows(facilities, attached, continent) -> list[dict]:
    groups = defaultdict(list)
    for f in facilities:
        groups[f["group"]].append(f)
    rows = []
    for f in facilities:
        members = groups[f["group"]]
        a = attached.get(f["group"], {})
        direct = a.get((osm.KIND_TAGGED, "direct"), [])
        linked = a.get((osm.KIND_TAGGED, "linked"), [])
        opname = (a.get((osm.KIND_OPNAME, "direct"), [])
                  + a.get((osm.KIND_OPNAME, "linked"), []))
        objs = _unique([o for o, _, _ in direct])
        best = min(direct, key=lambda x: (sites.MATCH_RANK[x[1]],
                                          x[2] if x[2] is not None else 0), default=None)
        lat, lon, coord = f["lat"], f["lon"], "pdb"
        if lat is None:
            coord = "none"
            if objs:
                lat, lon, coord = objs[0]["lat"], objs[0]["lon"], "osm"
        rows.append({
            "building_id": f"pdb:{f['fac_id']}", "source": "both" if objs else "pdb",
            "osm_kind": osm.KIND_TAGGED if objs else "",
            "group_id": f"pdb:{f['group']}", "group_size": len(members),
            "pdb_fac_ids": " ".join(str(m["fac_id"]) for m in sorted(members, key=lambda m: m["fac_id"])),
            "pdb_campus_id": f["campus_id"], "pdb_campus_name": f["campus_name"],
            "osm_site": _join(o["site"] for o in objs),
            "osm_ids": " ".join(o["osm_id"] for o in objs),
            "osm_linked_ids": " ".join(o["osm_id"] for o in _unique([o for o, _, _ in linked])),
            "opname_osm_ids": " ".join(o["osm_id"] for o in _unique([o for o, _, _ in opname])),
            "name": f["name"], "pdb_name": f["name"], "pdb_aka": f["aka"],
            "pdb_name_long": f["name_long"],
            **{f"osm_{t}": _names(objs, t) for t in OSM_NAME_TAGS},
            "osm_other_names": _other_names(objs),
            "osm_linked_names": _join(o["tags"].get("name") or o["tags"].get("ref")
                                      for o, _, _ in linked),
            "opname_names": _join(o["tags"].get("name") or o["tags"].get("operator")
                                  for o, _, _ in opname),
            "org_name": f["org_name"], "operator_key": f["op_key"], "clli": f["clli"],
            "npanxx": f["npanxx"], "website": f["website"], "address": f["address"],
            "postcode": f["postcode"], "city": f["city"], "state": f["state"],
            "country": f["country"], "continent": continent.get(f["country"], ""),
            "lat": lat, "lon": lon, "coord_source": coord,
            "tenants": f["tenants"], "exchanges": f["exchanges"],
            "match_how": best[1] if best else "",
            "match_dist_m": round(best[2]) if best and best[2] is not None else "",
            "nearest_pdb_fac_id": "", "nearest_pdb_m": "",
            "osm_building": _names(objs, "building"), "osm_telecom": _names(objs, "telecom"),
            "lifecycle": _join(o["lifecycle"] for o in objs),
            "bbox_diag_m": max((o["bbox_diag_m"] or 0 for o in objs), default=""),
        })
    return rows


def _unique(objs):
    seen, out = set(), []
    for o in objs:
        if o["osm_id"] not in seen:
            seen.add(o["osm_id"])
            out.append(o)
    return out


def osm_rows(objects, facilities, continent) -> list[dict]:
    """One row per OSM site none of whose objects matches a facility."""
    by_site = defaultdict(list)
    for o in objects:
        by_site[o["site"]].append(o)
    rows = []
    for site, objs in by_site.items():
        if any(o["matches"] for o in objs):
            continue
        rep = max(objs, key=lambda o: (bool(o["tags"].get("name")),
                                       bool(o["tags"].get("operator")),
                                       o["bbox_diag_m"] or 0))
        t = rep["tags"]
        near = min((o for o in objs if o["nearest_fac"] is not None),
                   key=lambda o: o["nearest_m"], default=None)
        address = " ".join(x for x in (t.get("addr:housenumber"), t.get("addr:street")) if x)
        rows.append({
            "building_id": f"osm:{site}", "source": "osm", "osm_kind": rep["osm_kind"],
            "group_id": f"osm:{site}", "group_size": 1, "pdb_fac_ids": "",
            "pdb_campus_id": "", "pdb_campus_name": "", "osm_site": site,
            "osm_ids": " ".join(o["osm_id"] for o in objs),
            "osm_linked_ids": "", "opname_osm_ids": "",
            "name": t.get("name") or t.get("operator") or t.get("ref") or "",
            "pdb_name": "", "pdb_aka": "", "pdb_name_long": "",
            **{f"osm_{tag}": _names(objs, tag) for tag in OSM_NAME_TAGS},
            "osm_other_names": _other_names(objs), "osm_linked_names": "", "opname_names": "",
            "org_name": "", "operator_key": rep["op_key"], "clli": "", "npanxx": "",
            "website": _names(objs, "website"), "address": address,
            "postcode": t.get("addr:postcode", ""), "city": rep["city"],
            "state": t.get("addr:state", ""), "country": rep["country"],
            "continent": continent.get(rep["country"], ""),
            "lat": rep["lat"], "lon": rep["lon"], "coord_source": "osm",
            "tenants": "", "exchanges": "", "match_how": "", "match_dist_m": "",
            "nearest_pdb_fac_id": facilities[near["nearest_fac"]]["fac_id"] if near else "",
            "nearest_pdb_m": round(near["nearest_m"]) if near else "",
            "osm_building": _names(objs, "building"), "osm_telecom": _names(objs, "telecom"),
            "lifecycle": _join(o["lifecycle"] for o in objs),
            "bbox_diag_m": max((o["bbox_diag_m"] or 0 for o in objs), default=""),
        })
    rows.sort(key=lambda r: (r["osm_kind"] != osm.KIND_TAGGED, r["country"], r["city"],
                             r["building_id"]))
    return rows


# ----------------------------------------------------------------------
# The command
# ----------------------------------------------------------------------
def _write_csv(path: Path, header, rows) -> None:
    tmp = path.with_suffix(path.suffix + ".part")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        for r in rows:
            w.writerow([r.get(c, "") for c in header] if isinstance(r, dict) else r)
    tmp.replace(path)


def searched_keys(pdb_facilities: list[dict], day: str) -> frozenset:
    """Operator keys the widening pull searched for, plus their aliases
    (the same derivation as widen.widen_operators)."""
    from .widen import widen_operators
    rows = widen_operators(pdb_facilities, day)
    keys = {r["key"] for r in rows if r["searchable"]}
    return frozenset(keys)


def build(pdb_path: Path, day: str | None = None, out_dir: Path | None = None) -> dict:
    """Build buildings.csv and its companions; returns the manifest."""
    started = time.monotonic()
    out_dir = Path(out_dir or settings.BUILDINGS)
    out_dir.mkdir(parents=True, exist_ok=True)
    days = osm.extract_dates()
    day = day or (days[0] if days else None)
    if not day or day not in days:
        raise SystemExit(f"no OSM extract{' for ' + day if day else ''} in {osm.folder()}"
                         " — run `python -m dcgeo2 buildings fetch` first")
    log(f"[buildings] PeeringDB {pdb_path.name} + OSM {day}")
    facilities, raw = load_pdb(pdb_path)
    sites.group_pdb_buildings(facilities)
    places = Places()
    searched = searched_keys(raw["fac"], day)
    objects, dropped = load_osm(day, places, searched)
    match(objects, facilities)
    attached = _attach(objects, facilities)
    rows = (pdb_rows(facilities, attached, places.continent)
            + osm_rows(objects, facilities, places.continent))
    _write_csv(out_dir / "buildings.csv", COLUMNS, rows)
    _write_objects(out_dir / "osm_objects.csv", objects, facilities)
    _write_pairs(out_dir / "match_pairs.csv", objects, facilities)
    manifest = _manifest(pdb_path, day, facilities, objects, rows, places)
    manifest["osm"]["opname_dropped_by_filter"] = dropped
    manifest["osm"]["opname_searched_keys"] = len(searched)
    parts = {p.name.split(".")[2] for _, p in osm.extract_files(day)}
    manifest["osm"]["opname_bands_missing"] = [
        b for b in osm.BANDS if f"{osm.OPNAME}-{b}" not in parts
        and not {f"{osm.OPNAME}-{b}-south", f"{osm.OPNAME}-{b}-north"} <= parts]
    manifest["osm"]["opname_parts_present"] = sorted(x for x in parts
                                                     if x.startswith(osm.OPNAME))
    manifest["seconds"] = round(time.monotonic() - started)
    (out_dir / "buildings.manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    c = manifest["rows"]["by_source"]
    log(f"    {len(rows):,} rows -> {out_dir / 'buildings.csv'}  "
        + " · ".join(f"{k} {v:,}" for k, v in c.items()))
    return manifest


def _write_objects(path, objects, facilities) -> None:
    header = ["osm_id", "osm_type", "osm_kind", "site", "lat", "lon", "bbox_diag_m",
              "country", "city", "city_source", "op_key", "name", "operator",
              "telecom", "building", "addr_street", "addr_housenumber", "lifecycle",
              "matched_fac_ids", "best_match_how", "nearest_fac_id", "nearest_m"]
    rows = []
    for o in objects:
        t = o["tags"]
        rows.append([o["osm_id"], o["osm_type"], o["osm_kind"], o["site"], o["lat"],
                     o["lon"], o["bbox_diag_m"] if o["bbox_diag_m"] is not None else "",
                     o["country"], o["city"], o["city_source"], o["op_key"],
                     t.get("name", ""), t.get("operator", ""), t.get("telecom", ""),
                     t.get("building", ""), t.get("addr:street", ""),
                     t.get("addr:housenumber", ""), o["lifecycle"],
                     " ".join(str(facilities[m[3]]["fac_id"]) for m in o["matches"]),
                     o["matches"][0][2] if o["matches"] else "",
                     facilities[o["nearest_fac"]]["fac_id"] if o["nearest_fac"] is not None else "",
                     round(o["nearest_m"]) if o["nearest_m"] is not None else ""])
    _write_csv(path, header, rows)


def _write_pairs(path, objects, facilities) -> None:
    header = ["osm_id", "osm_kind", "osm_name", "osm_operator", "fac_id", "fac_name",
              "fac_org", "dist_m", "how"]
    rows = [[o["osm_id"], o["osm_kind"], o["tags"].get("name", ""),
             o["tags"].get("operator", ""), facilities[i]["fac_id"],
             facilities[i]["name"], facilities[i]["org_name"],
             round(d) if d is not None else "", how]
            for o in objects for _, d, how, i in o["matches"]]
    _write_csv(path, header, rows)


def _manifest(pdb_path, day, facilities, objects, rows, places) -> dict:
    tagged = [o for o in objects if o["osm_kind"] == osm.KIND_TAGGED]
    opname = [o for o in objects if o["osm_kind"] == osm.KIND_OPNAME]
    groups = Counter(f["group"] for f in facilities)
    pdb = [r for r in rows if r["building_id"].startswith("pdb:")]
    by_group_source = {}
    for r in pdb:
        by_group_source[r["group_id"]] = r["source"]
    continent = Counter()
    for r in rows:
        if r["building_id"].startswith("osm:") or r["group_id"] == r["building_id"]:
            continent[(r["continent"] or "??", r["source"], r["osm_kind"])] += 1
    meta = osm.extract_meta(day)
    return {
        "built_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "inputs": {"peeringdb": str(pdb_path), "osm_date": day,
                   "osm_files": [str(p) for _, p in osm.extract_files(day)],
                   "osm_parts": [{k: m.get(k) for k in ("part", "endpoint", "fetched_utc",
                                                        "timestamp_osm_base", "elements")}
                                 for m in meta],
                   "geonames": str(settings.GEONAMES),
                   "aliases": str(operators.ALIASES_CSV)},
        "thresholds_m": {"pdb_same_building": sites.PDB_SAME_BUILDING_M,
                         "pdb_same_address": sites.PDB_SAME_ADDRESS_M,
                         "osm_site_same_operator": sites.SITE_SAME_OPERATOR_M,
                         "osm_site_unnamed": sites.SITE_UNNAMED_M,
                         "match_footprint": sites.FOOTPRINT_M,
                         "match_operator_or_unnamed": sites.MATCH_M,
                         "match_address_within": sites.ADDRESS_MATCH_M},
        "pdb": {"facilities": len(facilities),
                "without_coordinates": sum(f["lat"] is None for f in facilities),
                "buildings": len(groups),
                "facilities_in_shared_buildings": sum(n for n in groups.values() if n > 1),
                "shared_buildings": sum(1 for n in groups.values() if n > 1),
                "buildings_matched_to_tagged_osm": sum(1 for s in by_group_source.values()
                                                       if s == "both")},
        "osm": {"tagged_objects": len(tagged),
                "tagged_by_type": dict(Counter(o["osm_type"] for o in tagged)),
                "telecom_data_center": sum(o["tags"].get("telecom") == "data_center" for o in tagged),
                "building_data_center": sum(o["tags"].get("building") == "data_center" for o in tagged),
                "both_tags": sum(o["tags"].get("telecom") == "data_center"
                                 and o["tags"].get("building") == "data_center" for o in tagged),
                "tagged_sites": len({o["site"] for o in tagged}),
                "tagged_objects_matched": sum(bool(o["matches"]) for o in tagged),
                "tagged_sites_matched": len({o["site"] for o in tagged if o["matches"]}),
                "best_match_how": dict(Counter(o["matches"][0][2] for o in tagged if o["matches"])),
                "opname_objects": len(opname),
                "opname_sites": len({o["site"] for o in opname}),
                "opname_objects_matched": sum(bool(o["matches"]) for o in opname)},
        "rows": {"total": len(rows),
                 "by_source": dict(Counter(r["source"] for r in rows)),
                 "by_source_kind": {f"{s}/{k or '-'}": n for (s, k), n in
                                    Counter((r["source"], r["osm_kind"]) for r in rows).items()},
                 "physical_buildings_by_continent": {
                     f"{c}/{s}/{k or '-'}": n for (c, s, k), n in sorted(continent.items())}},
    }
