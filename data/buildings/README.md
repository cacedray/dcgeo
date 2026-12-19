# data/buildings

Curated inputs of the merged building list (`python -m dcgeo2 buildings`).

`operator_aliases.csv` maps a brand to the operator key it belongs to now,
so that an OSM object tagged "Interxion" and a PeeringDB facility of the
org "Digital Realty" get the same key. Derivation: the alias table of the
2026-12-01 PeeringDB/OpenStreetMap comparison
(`experiments/dc-datasets/compare/scripts/common.py`, built from the
operators seen in 27 cities and checked against the PeeringDB org list),
moved here so the code holds no operator names.

Columns: `alias` (a normalised word, or a phrase with a space / non-Latin
script, which is matched as a substring of the normalised name),
`operator_key` (the key it maps to), `widen` (1 = also usable as a search
word in the OSM widening pull; 0 = too short or too generic), `note`.

`manual_matches.csv` lists OSM objects matched to a PeeringDB facility by
hand (`match_how = manual`), for facilities without coordinates that the
address rule cannot reach. The three rows are the hand matches of the same
2026-12-01 comparison (REPORT.md section 1); add a row only after checking
name and street on both sides.

Which operators the widening pull searches for is *not* listed here: it is
derived from the PeeringDB dump at run time (orgs that own at least
`DCGEO_WIDEN_MIN_FAC` facilities) and written next to the output as
`widen_operators.csv`.

`rdns_tokens.csv` (used by `buildings place`) lists hostname abbreviations
of datacenter operators and buildings that the building list's own names do
not contain: stock tickers (`eqix`, `inxn`), glued forms (`eqam`) and
building nicknames (`thn` = Telehouse North). Derivation: read off
`city_tokens.csv` of the first `buildings place` run over the frozen base
17-10-2026-indrun-10-47-50 (tokens frequent in one city, used by several
operators) and checked against the building names in `buildings.csv`.
Columns: `token`, `operator_key`, `building_match` (empty = the token stands
for every building of the operator; else a case-insensitive part of the
building's name that picks the one building), `use` (0 = listed but off),
`note`. Every token is still subject to the run's measured token gate.

`report_cities.csv` names the cities `buildings place` breaks out in its
report (label, GeoNames city, country, radius of the area in km).
