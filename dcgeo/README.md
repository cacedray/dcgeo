# dcgeo — datacenter geolocation by locks, dialects and a decision table (2.0)

Answers **"where is this hop IP?"** — a city **lock** with its evidence on
record, then a ranked guess at the **building** (PeeringDB facility). One
Python package, one SQLite state file per world. IPinfo is a **comparator**
that is opened after prediction; it never scores.

The pre-2.0 engine (`v1`, IPinfo-taught operator rules, one-shot fusion,
calibration) lives under the git tag `v1.0-final`; its numbers reproduce
from there and from the archived reports. Nothing of it is in this tree.

## Quick start

```powershell
# from dcgeo/
python -m dcgeo info                     # what's configured, what's reachable
python -m dcgeo fetch                    # newest dumps + probe coords + gazetteer files
python -m dcgeo indrun                   # fresh world: dump -> locks -> dialects -> compare -> decision table
python -m dcgeo --db dcgeo/output/runs/<run>/<run>.db decisions        # <run> = 15-09-2026-indrun-16-42-07
python -m dcgeo --db dcgeo/output/runs/<run>/<run>.db find 80.81.192.10
python -m dcgeo traceroute 1.1.1.1       # live trace from the house vantage
```

Global flag (before the command): `--db PATH` points at another state file.

## The pipeline (`run/stages.py`)

```
preload      every traceroute source -> one CONTEXT part each (Atlas hour:
              dcgeo-parse context; M-Lab day: one 2-hop trace per tracelb
              link, servers as vantages at their site) -> ONE graph from
              all parts + <label>.preload.csv (collect/preload.py)
  └─ pass 0   INSTRUMENTS, no cities: path-union graph (nodes/edges with
              appearance counts and delta distributions), probe PATH DISKS
              (100 km/ms × min RTT around the probe; anycast flagged when two
              disks cannot intersect), reverse-DNS with status, IXP LAN
              candidate, BGP origin
  └─ pass 1   LOCK = evidence class + probe disk + T floor  (generation 0)
              classes: ixp · dns_airport (needs a country token: fra+de)
              · dns_clli · FULL dns_city word · dialect_rule (dns_locode
              only corroborates: it reads words like front/delta/dedic);
              physics-only locks: a sound disk ≤ 100 km names the METRO
              (most PeeringDB buildings within 40 km of the nearest city).
              IXP keeps its 0.90 as evidence — it must sit inside the
              disk like everything else.
  └─ dialect  mine (operator, token) → city from GEN-0 LOCKS ONLY. Never
              from IPinfo, never from inherited cities, never from locks a
              dialect taught. Gates: n ≥ 5 supporters, purity ≥ 0.8,
              holdout-ON-LOCKS ≥ 0.7, both judged by PLACE (40 km), and
              no rule for a token on ≥ 70 % of the operator's hostnames
              (naming skeleton). Persisted: runs teach each other.
  └─ pass 2+  T drops per schedule; dialects fire; a lock that a NEW rule
              hits is re-scored and keeps the higher p (same place); G=1
              inheritance from gen-0 locks (single adjacent anchor city,
              |Δmedian| ≤ 1 ms, 2 ms on the edge into a traced
              destination, disk-checked) locks at p ≥ 0.75. Gen-1 never
              anchors, never teaches. Stop on flatten.
  └─ facility rank PeeringDB buildings for confident gen-0 city locks
              (brand / IXP-housing certainty gate)
  └─ datacenters  EVERY city claim -> PeeringDB buildings within 40 km:
              exchange LAN -> its buildings, else origin AS -> buildings it
              is listed in or its org owns. one / multiple /
              not-in-peeringdb / no-asn / none (run/datacenter.py)
  └─ compare  the comparator DB is opened NOW: IPinfo tiers (all claims,
              locks only), the IPinfo-independent IXP-LAN tier (dns side),
              and per IP the ADJUDICATION — who lies inside the hop's disk
  └─ decision ONE ROW PER HOP IP with every input and every decision:
              table `decision` in the run DB + runs/<run>/<run>.decisions.csv
```

Two protocols share the engine:

| mode | DB | dialects | meaning |
|---|---|---|---|
| `indrun` | fresh folder (`output/runs/15-09-2026-indrun-16-42-07/`), refuses prior state | start **empty** | "what does one trace set (newest Atlas hour + M-Lab day) teach from nothing?" — the fair paper number |
| `run` | the flywheel DB (`data/dcgeo.db`, or `--db`) | **load + apply** in pass 1; gen-0 locks extend the ledger; the table is re-derived from the pooled ledger | the flywheel across dumps |
| `traceroute` / `find` | same DB | stored dialects apply | the house is a **G=1 probe** at `DCGEO_VANTAGE_LAT/LON` (default Kassel); every live hop gets a house disk; locks land in the ledger |

Probes are **required**: no path disk → no lock, ever. `--use-cache`
(indrun) and `--truth-db` reuse an existing resolution / comparator DB —
engineering shortcuts, stamped in the manifest; a paper run uses neither.

## The decision table

Every stage records what it did with every IP into one recorder
(`run/decision.py`); at the end the run writes it once, as table
`decision` (keyed `run_id, ip`) and as plain CSV, one row per unique public
hop IP, sorted by IP: `dcgeo/output/runs/<run>/<run>.decisions.csv` (+ a manifest
naming the inputs). Column groups: **A** identity + instruments (PTR
status, tokens, poison-blocked tokens, IXP LAN, BGP origin, disk, anycast)
· **B** candidates and fusion (every candidate with its in-disk flag,
evidence units, top-3) · **C** the lock decision with the refusal codes of
every pass · **D** dialect hits / taught tokens · **E** the G=1 attempt ·
**F** the verdict (status, city, p, granularity) · **G** the facility rank
· **H** the IPinfo comparison, written last (`cmp_*`: agreement at the
claim's level, distance, who lies inside the disk, adjudication) · **I**
the datacenter step for every city claim (`dc_*`: bucket, how, which
buildings, watch-list AS).

The full column reference with codes is [`DECISION_TABLE.md`](DECISION_TABLE.md),
generated from `decision.COLUMNS` (`python -m dcgeo decisions --doc`; a test
fails when it is stale). The run report and the `decisions` summary are
group-bys over this table.

## Where the place data comes from

No city, country or coordinate is written in code.
`prerun/read_place_tables.py` reads four small tables that
`prerun/build_place_tables.py` derives from published
sources, and `data/reference/MANIFEST.json` records every source's URL,
licence, byte size, sha256 and download date next to them:

| table | rows | derived from |
|---|---|---|
| `countries.csv` | 252 | GeoNames `countryInfo.txt` — ISO 3166-1 alpha-2/alpha-3, name, capital, continent (CC BY 4.0) |
| `subdivisions.csv` | 4,678 | ISO 3166-2 codes from the UN/LOCODE subdivision list, joined to GeoNames `ADM1` for coordinates and population (ODC-PDDL + CC BY 4.0) |
| `metro_codes.csv` | 9,639 | OpenTravelData `optd_por_public.csv` — every IATA code whose location type is a CITY, with its travel page rank (CC BY-SA 3.0) |
| `clli_cities.csv` | 29 | **the one curated table.** The CLLI city dictionary is proprietary to iconectiv and the FCC publishes switch codes, not city codes, so these rows are hand-collected from observed carrier hostnames — each verified against GeoNames and superseded per operator by mined dialects. |

```powershell
python -m dcgeo reference              # sources, hashes, row counts, policy
python -m dcgeo reference --refresh    # re-download and re-derive
```

The raw downloads (GeoNames `allCountries.zip` is 421 MB) land in
`dcgeo/input/reference_raw/` and are gitignored; the derived tables and the
manifest are versioned.

**The reading policy** is separate from the data and lives in
`hostname/decode.py` + `core/config.py`, because having a code is not the
same as being able to read it in a router name:

* an **IATA city code** is read only above `DCGEO_METRO_MIN_RANK` (0.05)
  of OpenTravelData's travel page rank. The data separates cleanly there:
  every metro the old hand-written table listed scores ≥ 0.157, while the
  three-letter codes that are really network vocabulary score exactly 0.0
  — `ntt` (Niuatoputapu, Tonga), `gtt` (Georgetown), `msw` (Massawa),
  `rcr`, `fab` (Farnborough). 446 codes are readable, up from the 16 that
  were typed by hand, and Frankfurt, Amsterdam, Los Angeles, Atlanta and
  Dallas are now among them.
* a **subdivision code** must be ≥ 3 letters and must carry coordinates,
  because 807 of the 876 three-letter ISO 3166-2 codes are also IATA codes
  (`AF-FRA` is Farāh province). These readings ride at the
  corroboration-only `dns_region` prior, are collision-scaled by
  population when several countries share a code (`tas` is Tasmania and
  Tasman), can never lock a hop alone, and must sit inside the hop's probe
  disk like everything else.
* **ISO 3166-1 alpha-3** codes are NOT read (`DCGEO_ALPHA3_COUNTRY=1`
  enables them). Measured on the 2026-08-24 corpus, the reading fires on
  9,058 hostnames and its top hits are network vocabulary: `nic` (network
  interface card) as Nicaragua, `sdn` (software-defined network) as Sudan,
  `gin` as Guinea.
* a **2-letter country code** is read only as an entire dot-label, and
  never for `bb`/`gw`/`cr`, whose network meaning towers over the country.
* a **CLLI code** is decoded only when the 4-char head is a known city
  element AND the 2-char tail is a real subdivision of that city's
  country. The candidate now carries the CITY's coordinates; the old table
  had none and substituted the state centroid, putting Boston in the
  middle of Massachusetts.

## Commands

| command | what it does |
|---|---|
| `info` | engine knobs, DB state, newest inputs, live tool checks, priors |
| `init [--peeringdb] [--bgp]` | build the reference tables into the flywheel DB |
| `dumps [kind]` | list every dump file dcgeo can find (newest **by name-date**) |
| `reference [--refresh]` | the published place tables: sources, licences, hashes, row counts, reading policy |
| `fetch [kind] [--dry]` | **download** the newest inputs (atlas, mlab, peeringdb, bgp, probes, gazetteer files; ipinfo once a token is set) |
| `indrun [limit] [--sources atlas,mlab] [--pin SOURCE=PATH …] [--offline] [--dump …] [--probes …] [--ipinfo …] [--truth-db … --epoch …] [--use-cache]` | independent run, fresh DB — preload first gathers the traceroutes (newest Atlas hour + newest M-Lab day, fetched when missing; `--offline` = local only) |
| `run [limit] [--fresh] [--sources atlas,mlab,scamper] [--pin SOURCE=PATH …] [--offline] …` | flywheel run on an existing DB: stored dialects apply, locks extend the ledger. Without `--sources` it reads one Atlas dump; with it, the same preload as `indrun`, each source pinned to its input (e.g. `--pin scamper=campaign/run/chunks`). The graph is rebuilt from THIS trace set, so keep an earlier run's parts in it to keep its disks and edges |
| `find <ip\|host>` | instruments, candidates, fused verdict, lock decision, operator dialects, and the stored decision row |
| `explain <host> [--ip A.B.C.D]` | read a hostname label by label (the rDNS microscope) |
| `traceroute <target> [--json] [--no-store]` | live trace from the house vantage → per-hop locks → destination facility ranking |
| `operator <domain>` | one operator's naming: templates, dialect rules, hint types, samples |
| `dialects [--mine] [--top N]` | list (and re-derive) the dialect table |
| `stats [--json]` | corpus, references, lock ledger, dialects, decision tables, runs |
| `decisions [--run ID] [--json] [--export [path]] [--columns] [--doc]` | the decision table: funnel group-bys, re-export, column reference |
| `datacenters [--run ID] [--csv path] [--json]` | replay the datacenter step over a stored run (no re-run): bucket report + `<run>.datacenters.csv` |
| `serve` | HTTP API (`/find`, `/explain`, `/health`) |

## What the state DB holds (`store/schema.sql`)

```
observation   every IP seen, its PTR + resolver status (the corpus)
ixp_prefix · facility · netfac · network · ixfac    PeeringDB references
gazetteer     token → place (facility cities, airports, GeoNames, LOCODE)
prefix_origin BGP prefix → origin ASN (RIS bview majority)
token_block   the frozen poison list (hostname/poison_frozen.py)
node · edge   the adjacency store: appearances, probe disks, delta distributions
lock          the lock ledger: (run, ip) → pass, generation, class, city
dialect_rule  the mined lexicon: (operator, token) → city, with holdout accuracy
decision      the per-IP decision table, one block per run
run_log       run history with the manifest
naming_template   operator hostname grammars (the `operator` card)
```

The comparator (IPinfo epochs) lives in a sibling file, `<db>.truth.db`
(`compare/truth.py`), opened only by the compare stage.

## Inputs

Two kinds, and the split is deliberate.

**Dated snapshots** — observations of a living system. Nothing is downloaded
unless you run `fetch`, which files each source under `dcgeo/input/dumps/`
(gitignored) in its own subfolder. A run takes the newest by the date IN THE
FILENAME, searched one level deep in the dump dirs (`DCGEO_DUMP_DIRS`,
default `~/Downloads` and `dcgeo/input/dumps`):

| subfolder | file | what it is |
|---|---|---|
| `input/dumps/atlas/` | `traceroute-<date>T<hh>.bz2` | RIPE Atlas dump (+ its cached context / graph / disk files in `dcgeo/output/context/`) |
| `dumps/mlab/` | `<date>/<stamp>Z-scamper1-<machine>-<site>-ndt.tgz` + `window_<start>_<end>.csv` | M-Lab scamper1 traceroutes from the public GCS bucket (no credentials): `fetch mlab` takes the newest `DCGEO_MLAB_HOURS` that exist (anchored on the newest archive, since uploads trail real time by hours) by the timestamp in the file name, and writes the window manifest |
| `dumps/peeringdb/` | `peeringdb_2_dump_<date>.json` | PeeringDB, via CAIDA's daily mirror |
| `dumps/probes/` | `probes.<date>.json.bz2` | RIPE probe coordinates (**required** — no disk, no lock) |
| `dumps/scamper/` (or `--pin scamper=<dir>`) | `*.warts` | our own scamper campaign (campaign/trace_campaign.py), read through the scamper-bp image; the machine is one vantage at `DCGEO_SCAMPER_VANTAGE` (default the house, Kassel) |
| `dumps/bgp/` | `bgp_prefix_origin.<date>.csv.gz` | origins extracted from a RIS `bview.<rrc>.<date>.gz` (kept beside it) |
| `dumps/ipinfo/` | `ipinfo_location.<date>.json.gz` | the comparator — compare stage only, never scores |
| `dumps/caida/` | `caida-cycle-<date>/*.warts.gz` | Ark team-probing traces |

No dated filename is ever hardcoded in `config.py`: one would silently pin
the engine to a stale epoch. Override a single source with `DCGEO_PEERINGDB`
/ `DCGEO_PROBES` / `DCGEO_BGP_ORIGINS`, or pass a path. `fetch peeringdb` is
free on a repeat run — CAIDA publishes once a day, so if today's dump is
already local it never touches the network.

**Static reference** — published, small, tracked in git under repo `data/`:
`airports.dat`, `cities15000.txt` (GeoNames), `unlocode.csv` (UN/LOCODE) and
`reference/*.csv` with its `MANIFEST.json`. These carry no epoch; a rebuild
is a new release, not a new day. Plus zdns via Docker for reverse-DNS.

## Environment variables

Every knob in `core/config.py` is env-overridable. The engine's:
`DCGEO_T_SCHEDULE` (default `0.55,0.50,0.50`), `DCGEO_MAX_PASSES`,
`DCGEO_STOP_FRAC`, `DCGEO_LOCK_CLASSES`, `DCGEO_DISK_LOCK_KM`,
`DCGEO_DISK_SLACK_KM`, `DCGEO_NEIGHBOR_DELTA`, `DCGEO_NEIGHBOR_DST_DELTA`,
`DCGEO_NEIGHBOR_LOCK_P`, `DCGEO_LOCK_UPGRADE`, `DCGEO_DIALECT_MIN_N` /
`_PURITY` / `_MIN_ACC` / `_MIN_HOLDOUT` / `_PLACE_KM` / `_STRUCT_SHARE` /
`_STRUCT_MIN_HOSTS`, `DCGEO_DISK_METRO_KM`, `DCGEO_VANTAGE_LAT` / `_LON`,
`DCGEO_PROBE_METRO_MS`; paths: `DCGEO_INPUT`, `DCGEO_OUTPUT`, `DCGEO_DB`,
`DCGEO_TRUTH`, `DCGEO_DUMPS`, `DCGEO_DUMP_DIRS`, `DCGEO_GEONAMES`,
`DCGEO_LOCODE`, `DCGEO_AIRPORTS`; snapshot pins (all unset by default —
newest local wins): `DCGEO_PEERINGDB`, `DCGEO_PROBES`, `DCGEO_BGP_ORIGINS`;
M-Lab fetch: `DCGEO_MLAB_HOURS` (default 24), `DCGEO_MLAB_WORKERS` (16);
comparison: `DCGEO_METRO_KM`,
`DCGEO_BULK_SHARE`, `DCGEO_BULK_MIN_N`.

## Layout

One folder per stage of the pipeline above, plus the three layers every
stage shares.

```
prerun/     STAGE 1 — the static truths, before any traceroute
            build_place_tables · read_place_tables · load_peeringdb
            (buildings, exchange LANs) · load_bgp_origins (prefix ->
            origin) · build_probe_disks (where the probes stand)
collect/    STAGE 2 — the measurements come in
            preload (the run's trace set, one context part per source) ·
            sources/ (atlas, mlab, scamper) · dumps (find them) · fetch (download
            them) · atlas (parse to context files) · ptr (zdns + status
            cache) · remote/ (the standalone vantage-point script)
run/        STAGE 3 — the engine
            pass0 (instruments) · signals · scoring (fusion) · lock (the
            gates, the pass loop) · dialect (+ dialect_frozen) · facility
            (the ranked building) · datacenter (city -> buildings, the
            plain cascade) · geometry (disks, city coords) · stages (the
            sequence) · indrun (a fresh world) · decision (the per-IP table)
compare/    the comparator, opened after the run has predicted
            ipinfo (load it) · truth (its SEPARATE DB) · grade (score a
            claim against it)
ask/        STAGE 4 — questions and reports
            cli · api · lookup (one IP -> a verdict) · live (find,
            traceroute) · explain · trace · info · stats · operator

hostname/   the naming vocabulary the run applies
            tokenize · gazetteer · decode · places · domains · parts ·
            templates · poison_frozen
core/       what everything shares: config · candidate · text
store/      what dcgeo remembers: db · schema.sql · graph · ledger
```

Two runtime folders sit beside them, both gitignored:

```
input/      what the world gave us, re-downloadable
            dumps/<source>/ (dated snapshots) · reference_raw/
output/     what dcgeo made, re-derivable from input/
            dcgeo.db (the flywheel) · runs/<run>/ (one folder per run,
            <run> = 15-09-2026-indrun-16-42-07, every file prefixed with
            it: .db + -wal/-shm, .truth.db, .report.txt/.json,
            .decisions.csv/.decisions.manifest.json, .preload.csv,
            .vantages.csv) · context/ + cache/ (shared caches)
```

Nothing that DECIDES can reach `compare/`: `run/`'s signals, scoring,
lock, dialect, facility, datacenter, geometry and pass0 have no import path into it,
not even a transitive one. Only `run/stages.py` (which sequences the
compare stage) and `run/decision.py` (which records its outcome) import
it, and both after the claim is already made.

Tests: `python -m unittest tests.test_engine tests.test_core tests.test_deep_fixes`.

## Versions

| version | what |
|---|---|
| 2.2.0 | the 2026-10-10 deep-analysis fixes (experiment/md/DEEP_ANALYSIS_2026-10-10.md §3), each with a knob back to stock: a G=1 lock that passed every gate locks at p ≥ 0.75 (`DCGEO_NEIGHBOR_LOCK_P`; the 0.45 candidate could never clear T 0.50); 2 ms budget on the edge into a traced destination (`DCGEO_NEIGHBOR_DST_DELTA`); dialect purity/holdout by place, 40 km (`DCGEO_DIALECT_PLACE_KM`); no rule for a token on ≥ 70 % of the operator's hostnames (`DCGEO_DIALECT_STRUCT_SHARE`); physics-only locks name the metro (`DCGEO_DISK_METRO_KM`); dns_locode corroboration-only (0.45, out of the lock classes); a lock that a rule mined later in the run hits keeps the higher p for the same place (`DCGEO_LOCK_UPGRADE`, `passes` result `raised:<class>`); zdns `"data": null` no longer crashes PTR reading |
| 2.1.0 | raw output for reports: decision-table group J — each IP's `role` in the trace set (hop / destination / both, from the traces' own targets) and what the DB knew at run start (`prior_*`: seen, locked, the old lock and its distance to this run's claim); `<run>.run.json` (identity, trace totals incl. reached, prior knowledge or null); `run --from <base run>` copies a base run's DB into the new run's own folder (warm start). No change to what locks |
| 2.0.2 | the package laid out by PIPELINE STAGE instead of by kind of code: `prerun/` (static truths) -> `collect/` (measurements in) -> `run/` (the engine) -> `ask/` (questions), with `compare/` holding the comparator and `core` / `store` / `hostname` as the shared layers. The runtime folders split the same way: `input/` is what the world gave us, `output/` is what dcgeo made. v1 and its studies removed. No behaviour change |
| 2.0.1 | every place constant moved out of code into `data/reference/`, derived from GeoNames, UN/LOCODE and OpenTravelData with a source manifest; the reading policy made explicit and measured |
| 2.0.0 | one engine: the lock loop + dialects (the 2026-08 bootstrap rewrite) becomes `dcgeo`; the decision table (one row per hop IP, 89 columns); IPinfo demoted to a comparator adjudicated by physics; v1 removed (tag `v1.0-final`) |
| 1.0.0 | the signal-frozen rewrite: context files, adjacency store, probe disks, from_neighbor, harness v2 (tag `v1.0-final`) |
