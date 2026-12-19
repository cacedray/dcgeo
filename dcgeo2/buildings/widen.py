"""The OSM fetch of `python -m dcgeo2 buildings fetch`, with the widening pull.

The widening pull looks for objects that are not tagged as a datacenter but
carry a datacenter operator's name. The operators come from the PeeringDB
dump (orgs owning at least WIDEN_MIN_FAC facilities, see
operators.pdb_operators); the list, with the reason a key was not searched
for, is written to BUILDINGS/widen_operators.csv.
"""
from __future__ import annotations

import csv
from pathlib import Path

from .. import settings
from ..ingest import osm
from ..ingest.peeringdb import _read_dump
from ..text import log
from . import operators


def place_words() -> frozenset:
    """Normalised names of GeoNames places (cities15000) and countries."""
    out = set()
    with open(settings.GEONAMES, encoding="utf-8") as fh:
        for line in fh:
            c = line.split("\t")
            if len(c) > 2:
                out.update(" ".join(operators.words(n)) for n in (c[1], c[2]))
    with open(settings.REFERENCE_TABLES / "countries.csv", encoding="utf-8",
              newline="") as fh:
        out.update(" ".join(operators.words(r["name"])) for r in csv.DictReader(fh))
    out.discard("")
    return frozenset(out)


def widen_operators(facilities: list[dict], day: str) -> list[dict]:
    """The operator rows of the widening pull from the PeeringDB `fac`
    rows (needs the tagged extract of `day`, whose operator keys gate the
    search terms)."""
    tagged = [o for o in osm.load_objects(day) if o["osm_kind"] == osm.KIND_TAGGED]
    osm_keys = frozenset(operators.osm_key(o["tags"]) for o in tagged)
    return operators.pdb_operators(facilities, settings.WIDEN_MIN_FAC,
                                   place_words(), osm_keys)


def write_operators(rows: list[dict], terms: list[str], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = ["key", "term", "searchable", "why_not", "facilities", "orgs"]
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        for r in rows:
            w.writerow([r[c] for c in header])
        keys = {r["term"] for r in rows}
        for term in terms:
            if term not in keys:
                w.writerow(["", term, 1, "", "", "alias (data/buildings/operator_aliases.csv)"])


def fetch(pdb_path: Path | None, day: str | None, widen: bool, budget_s: float,
          dry: bool = False) -> dict:
    out = {osm.TAGGED: osm.fetch(day=day, dry=dry)}
    if dry or not widen:
        return out
    day = day or osm.extract_dates()[0]
    if pdb_path is None:
        raise SystemExit("--widen needs a PeeringDB dump (--peeringdb or a local dump)")
    rows = widen_operators(_read_dump(Path(pdb_path)).get("fac", []), day)
    terms = operators.widen_terms(rows)
    listing = settings.BUILDINGS / "widen_operators.csv"
    write_operators(rows, terms, listing)
    log(f"[osm] widening: {sum(r['searchable'] for r in rows)} of {len(rows)} PeeringDB "
        f"operators searchable, {len(terms)} terms -> {listing}")
    pattern = operators.word_pattern(terms)
    log(f"[osm] widening pull ({len(pattern):,}-character pattern, "
        f"budget {budget_s / 60:.0f} min)")
    out[osm.OPNAME] = osm.fetch_opname(day, pattern, budget_s)
    return out
