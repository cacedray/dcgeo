"""Grouping and matching: OSM objects -> sites, PeeringDB facilities ->
buildings, and the rule that says an OSM object and a PeeringDB facility
are the same building.

The rules and thresholds are those of the 2026-12 comparison
(experiments/dc-datasets/compare, REPORT.md sections 1 and 8, scripts
s05_match.py / s10_world_match.py); the threshold study there found no clean
gap in the distance histogram and a headline that did not move between
150 and 250 m, so 200 m was kept. The name-code rule (CODE_MATCH_M) is new.
"""
from __future__ import annotations

import math
import re
from collections import defaultdict

from .operators import compatible, fold

EARTH_M = 6371008.8

# PeeringDB: entries this close, or at the same street address, are one building.
PDB_SAME_BUILDING_M = 60.0
PDB_SAME_ADDRESS_M = 1000.0      # same address counts within 1 km (or same city name)
# OSM sites.
SITE_SAME_OPERATOR_M = 300.0     # objects of one operator within 300 m = one site
SITE_UNNAMED_M = 150.0           # objects without operator: join the nearest keyed one
# Matching an OSM object to a PeeringDB facility.
FOOTPRINT_M = 75.0               # this close = same building, whatever the names say
MATCH_M = 200.0                  # up to here with a compatible operator, or OSM unnamed
ADDRESS_MATCH_M = 1000.0         # equal address, if within this distance
# Not from the 2026-12 comparison (added here): an OSM site the rules above
# leave unmatched still matches a facility of a compatible operator within
# 5 km whose name carries the same site code ("Digital Realty AMS18").
CODE_MATCH_M = 5000.0
MATCH_RANK = {"address": 0, "footprint": 1, "operator": 2, "unnamed": 3, "manual": 4,
              "name-code": 5}
SITE_CODE = re.compile(r"(?<![a-z0-9])([a-z]{2,4})[ -]?0*(\d{1,2})(?![0-9])")

STREET_WORDS = frozenset("""street st road rd avenue ave av court ct drive dr way lane
ln boulevard blvd place pl parkway pkwy highway hwy str strasse straat weg laan rue
via calle avenida north south east west n s e w nw ne sw se""".split())


def distance_m(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return EARTH_M * 2 * math.asin(min(1.0, math.sqrt(a)))


def address_key(street: str, number: str = ""):
    """(first house number, sorted street words) or None:
    "Kruppstraße 121-127" and "121 Kruppstr." give the same key."""
    s = fold(f"{number} {street}").replace("ß", "ss")
    s = re.sub(r"stra(ss|s)e\b", " str", s)
    s = re.sub(r"str\.", " str", s)
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    toks = s.split()
    numbers = [t for t in toks if re.match(r"^\d+[a-z]?$", t)]
    core = [t for t in toks if not re.match(r"^\d", t) and t not in STREET_WORDS
            and len(t) > 1]
    if not numbers or not core:
        return None
    return re.match(r"\d+", numbers[0]).group(), " ".join(sorted(core))


class GridIndex:
    """Points on a lat/lon grid for "everything within r metres" queries."""

    def __init__(self, items, cell_m: float):
        """items: iterable of (key, lat, lon)."""
        self.cell = cell_m / 111_000
        self.cell_m = cell_m
        self.grid = defaultdict(list)
        for key, lat, lon in items:
            self.grid[self._cell(lat, lon)].append((key, lat, lon))

    def _cell(self, lat, lon):
        return math.floor(lat / self.cell), math.floor(lon / self.cell)

    def within(self, lat, lon, metres: float):
        """[(distance_m, key)] of the points within `metres`, nearest first."""
        rows = math.ceil(metres / self.cell_m)
        cols = math.ceil(rows / max(math.cos(math.radians(lat)), 0.01))
        cy, cx = self._cell(lat, lon)
        out = []
        for y in range(cy - rows, cy + rows + 1):
            for x in range(cx - cols, cx + cols + 1):
                for key, plat, plon in self.grid.get((y, x), ()):
                    d = distance_m(lat, lon, plat, plon)
                    if d <= metres:
                        out.append((d, key))
        out.sort(key=lambda t: t[0])
        return out


class Union:
    """Union-find over 0..n-1."""

    def __init__(self, n: int):
        self.parent = list(range(n))

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def join(self, a: int, b: int) -> None:
        self.parent[self.find(a)] = self.find(b)

    def groups(self, members) -> list[list[int]]:
        out = defaultdict(list)
        for i in members:
            out[self.find(i)].append(i)
        return list(out.values())


def _osm_id_order(osm_id: str):
    return "nwr".index(osm_id[0]), int(osm_id[1:])


def group_osm_sites(objects: list[dict]) -> None:
    """Set `site` on every OSM object (in place).

    Objects need lat, lon, osm_id, osm_kind and op_key ('' = no operator):
      * objects with the same operator key within 300 m are one site;
      * an object without key joins the nearest keyed object within 150 m;
        the remaining unkeyed objects within 150 m of each other group.
    Tagged objects and operator-name matches are grouped apart, so a
    low-precision match never changes a tagged site. A site is named after
    its smallest OSM id: "w123" (tagged) or "opname-n456".
    """
    by_kind = defaultdict(list)
    for i, o in enumerate(objects):
        by_kind[o["osm_kind"]].append(i)
    for kind, members in by_kind.items():
        index = GridIndex(((i, objects[i]["lat"], objects[i]["lon"]) for i in members),
                          SITE_SAME_OPERATOR_M)
        union = Union(len(objects))
        attached = set()
        for i in members:
            o = objects[i]
            near = [(d, j) for d, j in index.within(o["lat"], o["lon"], SITE_SAME_OPERATOR_M)
                    if j != i]
            if o["op_key"]:
                for d, j in near:
                    if objects[j]["op_key"] == o["op_key"]:
                        union.join(i, j)
            else:
                keyed = [(d, j) for d, j in near if objects[j]["op_key"] and d <= SITE_UNNAMED_M]
                if keyed:
                    union.join(i, keyed[0][1])
                    attached.add(i)
        for i in members:
            o = objects[i]
            if o["op_key"] or i in attached:
                continue
            for d, j in index.within(o["lat"], o["lon"], SITE_UNNAMED_M):
                if j != i and not objects[j]["op_key"] and j not in attached:
                    union.join(i, j)
        prefix = "" if kind == "tagged" else "opname-"
        for group in union.groups(members):
            site = prefix + min((objects[i]["osm_id"] for i in group), key=_osm_id_order)
            for i in group:
                objects[i]["site"] = site


def group_pdb_buildings(facilities: list[dict]) -> None:
    """Set `group` on every PeeringDB facility (in place): facilities within
    60 m of each other, or at the same address (same country and city name,
    or within 1 km), are one physical building. The group is named after its
    smallest fac_id. Facilities need fac_id, lat/lon (or None), addr_key,
    country and city_key."""
    union = Union(len(facilities))
    located = [i for i, f in enumerate(facilities) if f["lat"] is not None]
    index = GridIndex(((i, facilities[i]["lat"], facilities[i]["lon"]) for i in located),
                      PDB_SAME_BUILDING_M)
    for i in located:
        f = facilities[i]
        for d, j in index.within(f["lat"], f["lon"], PDB_SAME_BUILDING_M):
            if j != i:
                union.join(i, j)
    by_address = defaultdict(list)
    for i, f in enumerate(facilities):
        if f["addr_key"]:
            by_address[f["addr_key"]].append(i)
    for members in by_address.values():
        for x, i in enumerate(members):
            for j in members[:x]:
                a, b = facilities[i], facilities[j]
                same_city = (a["country"] == b["country"] and a["city_key"]
                             and a["city_key"] == b["city_key"])
                near = (a["lat"] is not None and b["lat"] is not None
                        and distance_m(a["lat"], a["lon"], b["lat"], b["lon"])
                        <= PDB_SAME_ADDRESS_M)
                if same_city or near:
                    union.join(i, j)
    for group in union.groups(range(len(facilities))):
        name = min(facilities[i]["fac_id"] for i in group)
        for i in group:
            facilities[i]["group"] = name


def site_codes(text: str, op_key: str = "") -> frozenset:
    """Site codes in a name: "Equinix FR5", "AMS-18", "MIL01" -> fr5, ams18,
    mil1. A token that is part of the operator key ("data4") is not a code."""
    out = set()
    for letters, number in SITE_CODE.findall(fold(text)):
        code = f"{letters}{int(number)}"
        if not (op_key and (code in op_key or letters in op_key)):
            out.add(code)
    return frozenset(out)


def match_how(osm: dict, fac: dict, d) -> str:
    """How an OSM object and a PeeringDB facility are the same building, or
    '' when they are not:

      address    equal address key (and, with coordinates, within 1 km)
      footprint  centres at most 75 m apart, whatever the names say
      operator   75-200 m with compatible operator keys
      unnamed    75-200 m and the OSM object has no operator key
    75-200 m with two different known operators is a neighbour, not a match.
    `d` is the distance in metres, None for a facility without coordinates.
    """
    if osm["addr_key"] and osm["addr_key"] == fac["addr_key"] and (
            d is None or d <= ADDRESS_MATCH_M):
        return "address"
    if d is None:
        return ""
    if d <= FOOTPRINT_M:
        return "footprint"
    if d <= MATCH_M:
        if compatible(osm["op_key"], fac["op_key"]) or compatible(osm["op_key"],
                                                                 fac["op_key_name"]):
            return "operator"
        if not osm["op_key"]:
            return "unnamed"
    return ""
