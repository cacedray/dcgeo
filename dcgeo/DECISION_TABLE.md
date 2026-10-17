# The decision table

One row per unique public hop IP of a run. Written by `dcgeo/run/decision.py` at the end of `indrun` / `run` into the run DB (table `decision`, keyed `run_id, ip`) and exported as plain CSV into the run folder, `dcgeo/output/runs/<run>/<run>.decisions.csv` (sorted by IP, `csv.writer`, gitignored, regenerable with `python -m dcgeo --db <db> decisions --export`), with `<run>.decisions.manifest.json` beside it.

Each stage fills only its own column group and never rewrites an earlier one. `find <ip>` renders the stored row. Empty cell = the stage had nothing to say (no hostname, no disk, never scored, ...). Adding a column is a documented change (edit `COLUMNS`, regenerate this file with `python -m dcgeo decisions --doc`); renaming one is not allowed.

110 columns.

## A · identity + instruments (pass 0, reverse-DNS)

| column | type | meaning |
|---|---|---|
| `ip` | TEXT | the hop IP; one row per unique public hop IP |
| `ip_version` | INTEGER | 4 or 6 |
| `appearances` | INTEGER | measurements the IP occurs in: Atlas hop slots, M-Lab tests (node table) |
| `n_probes` | INTEGER | distinct probes that saw the IP |
| `degree` | INTEGER | distinct neighbors in the path-union graph (both directions) |
| `is_skeleton` | INTEGER | 1 = high recurrence x degree (node table) |
| `hostname` | TEXT | reverse-DNS name, empty when none |
| `ptr_status` | TEXT | resolver status: NOERROR / NXDOMAIN / TIMEOUT / ... (empty from an old cache) |
| `ptr_source` | TEXT | live (zdns this run) or cache (a reused resolution file) |
| `operator` | TEXT | registered domain of the hostname |
| `tokens_full` | TEXT | geo-candidate tokens of the hostname (space-joined, sorted) |
| `tokens_whole_labels` | TEXT | the subset that was an entire dot-label |
| `tokens_windows_n` | INTEGER | number of 4-6 char windows offered to the CLLI decoder |
| `tokens_blocked` | TEXT | tokens the frozen poison list silenced |
| `ixp_ix_name` | TEXT | exchange whose peering LAN contains the IP (PeeringDB LPM) |
| `ixp_city` | TEXT | the LAN's PeeringDB city |
| `ixp_cc` | TEXT | the LAN's country |
| `bgp_origin_asn` | INTEGER | origin ASN of the covering announced prefix (bview majority) |
| `bgp_agreement` | REAL | share of collector peers agreeing on that origin (1.0 = unanimous) |
| `disk_radius_km` | REAL | tightest sound probe path disk, km (100 km/ms x min RTT) |
| `disk_lat` | REAL | disk center = the probe's latitude |
| `disk_lon` | REAL | disk center = the probe's longitude |
| `anycast_suspect` | INTEGER | 1 = two disks from distinct probes cannot intersect; the disk then constrains nothing |

## B · candidates + fusion (the last pass that fused this IP)

| column | type | meaning |
|---|---|---|
| `scored_pass` | INTEGER | the pass whose fusion this group shows (the last one that touched the IP) |
| `candidates` | TEXT | JSON list of [source, token, city, cc, lat, lon, weight, in_disk, km_outside]; in_disk null = no coordinates or no disk |
| `n_candidates` | INTEGER | candidates offered to the fuser |
| `n_vetoed` | INTEGER | candidates outside the disk (+slack): weight set to 0 by the fuser |
| `evidence_units` | TEXT | JSON {unit: weight}; tok:<token> or src:<source> — one vote per unit |
| `country_boosters` | INTEGER | 0.10 country-consistency boosters applied to the winner |
| `top1_city` | TEXT | winning place |
| `top1_cc` | TEXT | winning place's country |
| `top1_p` | REAL | noisy-OR probability of the winner |
| `top2_city` | TEXT | runner-up place |
| `top2_p` | REAL | its probability |
| `top3_city` | TEXT | third place |
| `top3_p` | REAL | its probability |
| `fusion_formula` | TEXT | the noisy-OR product as printed by the fuser |

## C · lock decision (every pass)

| column | type | meaning |
|---|---|---|
| `lock_class` | TEXT | ixp / dns_airport / dns_clli / dns_city / dialect_rule / disk / neighbor (dns_locode before 2.2.0); empty = never locked |
| `lock_generation` | INTEGER | 0 = class+disk or physics; 1 = inherited from a gen-0 neighbor |
| `lock_pass` | INTEGER | the pass that locked the IP |
| `lock_T` | REAL | the T floor of that pass |
| `lock_token` | TEXT | the hostname token of the class evidence (empty for ixp / disk / neighbor) |
| `lock_detail` | TEXT | the class evidence's note |
| `lock_refused` | TEXT | JSON list of refusal codes from the LAST gen-0 attempt (empty when locked): no-verdict, no-disk, outside-disk, class-outside-disk, city-fragment, airport-no-corroboration, below-T, no-class |
| `passes` | TEXT | JSON list of [pass, T, p, city, result, codes] for every pass that fused this IP; result = lock:<class> / refused / inherit / inherit-refused / raised:<class> (a rule mined later in the run raised the lock's p, same place) |

## D · dialects

| column | type | meaning |
|---|---|---|
| `dialect_hits` | TEXT | JSON list of [operator, token, city, cc, n, holdout] for every stored dialect rule the hostname matched |
| `taught_tokens` | TEXT | tokens of THIS IP's gen-0 lock that support a stored dialect rule (space-joined) |
| `dialect_note` | TEXT | gen0-teach / dialect-taught / inherited / empty (not locked) |

## E · inheritance (G=1)

| column | type | meaning |
|---|---|---|
| `anchor_cities_any` | INTEGER | distinct gen-0 anchor cities adjacent in the graph (any delta) |
| `anchor_cities_in_budget` | INTEGER | of those, within the |delta median| budget |
| `ambiguity_flag` | INTEGER | 1 = adjacent to >= 2 distinct anchor cities (backbone/anycast look); inherits nothing |
| `neighbor_anchor_city` | TEXT | the single anchor city offered (when exactly one was in budget) |
| `neighbor_anchor_cc` | TEXT | its country |
| `neighbor_delta_ms` | REAL | |delta median| to that anchor, ms |
| `neighbor_n_obs` | INTEGER | edge observations behind the delta |
| `inherit_result` | TEXT | locked / already-locked / no-disk / not-located / disagrees / below-T / outside-disk / empty (no attempt) |

## F · verdict

| column | type | meaning |
|---|---|---|
| `status` | TEXT | locked-gen0 / locked-gen1 / verdict (located, not locked) / vetoed (every candidate outside the disk, p = 0) / silent (no candidate at all) |
| `city` | TEXT | the run's city claim (empty for country-only or silent) |
| `cc` | TEXT | the run's country claim |
| `lat` | REAL | claim coordinates (the lock's when locked) |
| `lon` | REAL |  |
| `p` | REAL | raw fused probability (no calibration exists) |
| `granularity` | TEXT | city / metro / region / country |
| `radius_km` | REAL | the claim's radius as the fuser states it |
| `sources` | TEXT | evidence sources behind the claim, '+'-joined |

## G · facility (gen-0 city locks at/above the facility floor)

| column | type | meaning |
|---|---|---|
| `fac_eligible` | INTEGER | 1 = gen-0 city lock at/above the facility floor (--fac-min-p) |
| `fac_no_listing` | INTEGER | 1 = PeeringDB lists no facility in the lock city |
| `fac_n_in_city` | INTEGER | facilities ranked in that city |
| `fac_top1_id` | INTEGER | PeeringDB fac_id of the best building |
| `fac_top1_name` | TEXT | its name |
| `fac_top1_score` | REAL | its noisy-OR score |
| `fac_top2_name` | TEXT | runner-up building |
| `fac_top2_score` | REAL | its score |
| `fac_margin` | REAL | top1 - top2 |
| `fac_certain` | INTEGER | 1 = certainty gate passed (brand / IXP-housing evidence, score >= 0.70, margin >= 0.25) |
| `fac_signals` | TEXT | JSON list of source:weight behind the top building |

## H · comparison — IPinfo, opened after prediction (cmp_*)

| column | type | meaning |
|---|---|---|
| `cmp_epoch` | TEXT | IPinfo epoch compared against |
| `cmp_city` | TEXT | IPinfo's city |
| `cmp_cc` | TEXT | IPinfo's country |
| `cmp_lat` | REAL | IPinfo's coordinates |
| `cmp_lon` | REAL |  |
| `cmp_level` | TEXT | level the claim was compared at: city / region / country |
| `cmp_agree_exact` | INTEGER | 1 = same city name (city_match) or same country for country claims |
| `cmp_agree_40km` | INTEGER | 1 = exact or within METRO_KM (40 km) |
| `cmp_dist_km` | REAL | distance between our claim and IPinfo's point |
| `cmp_ours_in_disk` | INTEGER | 1 = our claim lies inside the IP's disk (+slack); empty without a disk or claim |
| `cmp_ipinfo_in_disk` | INTEGER | 1 = IPinfo's point lies inside the disk; empty without a disk |
| `cmp_adjudication` | TEXT | agree / ours-fits / ipinfo-fits / both-fit / neither / no-disk / no-claim / ungradable / no-ipinfo |
| `cmp_bulk_cell` | INTEGER | 1 = IPinfo row sits in a flagged bulk-default (operator x city) cell |

## I · datacenter (every city claim -> PeeringDB buildings, run/datacenter.py)

| column | type | meaning |
|---|---|---|
| `dc_bucket` | TEXT | one / multiple / not-in-peeringdb (AS known, city has buildings, none lists the AS) / no-asn (no exchange LAN, no announced prefix) / none (no PeeringDB building within DC_RADIUS_KM); empty = no city claim |
| `dc_via` | TEXT | ixp (the exchange LAN's housing buildings) / asn (origin AS presence or org ownership); empty unless one/multiple |
| `dc_as_links` | TEXT | presence (netfac) / owned (the AS's org owns it) / presence+owned — what tied the AS to the buildings |
| `dc_n_near` | INTEGER | PeeringDB buildings within DC_RADIUS_KM of the city claim (+ coordinate-less ones filed under its name) |
| `dc_n` | INTEGER | buildings the evidence left (1 = one, 2+ = multiple) |
| `dc_fac_ids` | TEXT | JSON list of those PeeringDB fac_ids, busiest (most networks present) first, at most 30 |
| `dc_names` | TEXT | their names, first 5, ' | '-joined |
| `dc_as_in_peeringdb` | INTEGER | 1 = the origin AS has a PeeringDB network record; empty = no origin |
| `dc_watch_asn` | INTEGER | 1 = origin AS on DC_WATCH_ASNS (clouds + fac_bgp measured-wrong); flagged, never dropped |

## J · role + prior knowledge (the trace set's own targets; what the DB knew at run start)

| column | type | meaning |
|---|---|---|
| `role` | TEXT | hop / destination / both — destination = answered as the target of a trace in this run's trace set; both = also answered as an intermediate hop of another trace |
| `n_as_destination` | INTEGER | traces whose target this IP is and that it answered (once per trace; M-Lab: per link trace) |
| `n_as_hop` | INTEGER | hop occurrences where this IP was NOT the trace's target |
| `prior_seen` | INTEGER | 1 = an earlier run in this DB already held the IP (hostname corpus at run start); empty = fresh DB (indrun) |
| `prior_locked` | INTEGER | 1 = an earlier run in this DB locked the IP; empty = fresh DB |
| `prior_run` | TEXT | the run of that lock (the newest earlier one) |
| `prior_lock_class` | TEXT | its lock class |
| `prior_city` | TEXT | its city |
| `prior_cc` | TEXT | its country |
| `prior_lat` | REAL | its coordinates |
| `prior_lon` | REAL |  |
| `prior_dist_km` | REAL | distance from that lock to this run's claim (lat/lon of group F); empty when either is missing |

## Codes

**status** — `locked-gen0` class+disk or physics lock · `locked-gen1` inherited from one adjacent gen-0 anchor · `verdict` located but never locked · `vetoed` every candidate outside the disk (p = 0) · `silent` no candidate at all.

**lock_refused / passes codes** — `no-verdict` · `no-disk` · `outside-disk` · `class-outside-disk` · `city-fragment` · `airport-no-corroboration` · `below-T` · `no-class`. `no-class`: no lock-eligible evidence class argued for the winning place; `class-outside-disk`: a class candidate existed but its own coordinates fall outside the disk; `city-fragment`: dns_city hit is not the full city word; `airport-no-corroboration`: airport code without a country token or a second city-granular token; `below-T`: eligible class found, fused p under the pass floor.

**inherit_result** — `locked` · `already-locked` · `no-disk` · `not-located` · `disagrees` (the fused verdict names another city than the anchor) · `below-T` · `outside-disk`.

**cmp_adjudication** — `agree` (≤ 40 km or same name) · `ours-fits` only our claim lies in the disk · `ipinfo-fits` · `both-fit` · `neither` · `no-disk` · `no-claim` (we placed nothing) · `ungradable` (IPinfo has no city for a city claim) · `no-ipinfo` (IPinfo has no row).
