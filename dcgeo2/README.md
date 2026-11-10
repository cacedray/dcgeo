# dcgeo2

dcgeo2 takes the routers seen in traceroutes (an IP address and its
reverse-DNS name) and says where they are: the city or metro, and where
possible the datacenter building. Every claim comes with the evidence
behind it and a probability. IPinfo is used only to grade the result
after the run has made its claims; it is never used to place a hop.

It is a plain Python package (standard library only) plus three small
Docker images for the heavy lifting.

```
python -m dcgeo2 fetch          # download the inputs
python -m dcgeo2 indrun         # one complete run on a fresh database
```

---

## 1. Setup

### Requirements

* Python 3.10 or newer. No `pip install` is needed.
* Docker (Docker Desktop on Windows). See section 2 for what each image
  is for and what happens without it.
* About 40 GB of disk for a full set of dumps.

### Build the Docker images (once)

Run these from the repository root:

```powershell
docker build -t dcgeo-parse dcgeo2/docker/dcgeo-parse/
docker build -t zdns-bp     dcgeo2/docker/zdns/
docker build -t scamper-bp  dcgeo2/docker/scamper/
```

The code refers to the images by name (`dcgeo-parse`, `zdns-bp`,
`scamper-bp`), not by folder, so the images can be built anywhere.

### Get the inputs

```powershell
python -m dcgeo2 fetch              # everything that can be downloaded
python -m dcgeo2 fetch peeringdb    # or one kind at a time
python -m dcgeo2 fetch --dry        # only show what would be downloaded
python -m dcgeo2 dumps              # list what dcgeo2 can find on disk
```

Downloads go to `dcgeo2/input/dumps/<source>/`. If you already have dumps
somewhere else (for example `dcgeo/input/dumps/` of the earlier version),
either move that folder to `dcgeo2/input/dumps/` or point dcgeo2 at it:

```powershell
$env:DCGEO_DUMPS = "C:\path\to\dumps"          # where downloads go and M-Lab/scamper are read from
$env:DCGEO_DUMP_DIRS = "C:\path\to\dumps"      # where dumps are searched (default: ~/Downloads and DCGEO_DUMPS)
```

With `DCGEO_DUMPS` set, `fetch` also downloads into that folder. The parsed
traceroutes and reverse-DNS results are cached under `dcgeo2/output/`
(`DCGEO_CONTEXT`, `DCGEO_CACHE`), so a first run re-parses and re-resolves
even when the dumps are already there. The environment variables have the
same names as in the earlier `dcgeo` package, so a shell set up for one is
set up for the other.

IPinfo cannot be downloaded without access. Set `DCGEO_IPINFO_URL` (a full
download link) or `IPINFO_TOKEN`, or put the snapshot mirror credentials
file at `~/Downloads/credentials.json` (`DCGEO_MIRROR_CREDS`). Otherwise
download `ipinfo_location.<date>.json.gz` by hand into
`dcgeo2/input/dumps/ipinfo/`.

---

## 2. Where Docker is needed

| image | used for | without it |
|---|---|---|
| `dcgeo-parse` | parsing Atlas dumps into context files, deriving the path graph, scanning the IPinfo dump | Python does the same work, much slower (fine for a run with a small `limit`, hours for full dumps). The context files and the IPinfo result are the same; the path graph can differ in rare ties (see `docker/dcgeo-parse/src/edges.rs`) |
| `zdns-bp` | reverse DNS for all hop IPs | only when the `docker` command itself is missing does it fall back to Python's `gethostbyaddr` (slow, failures recorded as `ERROR`). If Docker is installed but not running, or the image is not built, zdns answers nothing and the run stops with "0 hostnames" |
| `scamper-bp` | reading the `.warts` files of our own scamper campaign (`--sources ...,scamper`) | **required**, there is no Python reader for warts |

RIPE Atlas and M-Lab need no image beyond `dcgeo-parse` (M-Lab archives
are read with Python's `tarfile` and `json`).

On a Linux machine without Docker, every tool can be replaced by a native
command through environment variables:

```sh
export ZDNS_CMD="zdns"                    # native zdns on PATH
export DCGEO_CONTEXT_CMD="/opt/dcgeo-parse context {dir}/{name} --out {out_dir}/{out_name} --limit {limit}"
# {out_*} and {inputs} are file names inside {dir}, so run the edges mode there:
export DCGEO_EDGES_CMD='sh -c "cd {dir} && /opt/dcgeo-parse edges --out-edges {out_edges} --out-nodes {out_nodes} --out-disks {out_disks} {inputs}"'
export DCGEO_IPINFO_CMD="/opt/dcgeo-parse ipinfo {path} --limit {limit}"
```

A native `dcgeo-parse` is built with `cargo build --release --locked`
inside `dcgeo2/docker/dcgeo-parse/`.

---

## 3. Running

### An independent run (`indrun`)

```powershell
python -m dcgeo2 indrun                 # newest Atlas hour + newest M-Lab day, all of it
python -m dcgeo2 indrun 20000           # at most 20,000 traceroutes per source (quick test)
python -m dcgeo2 indrun --offline       # only local files, never download
```

`indrun` creates a new database in its own run folder, fills the reference
tables from the newest PeeringDB / BGP dumps, and starts with no learned
rules. It is the number to report: what one trace set teaches from nothing.

Choosing inputs:

```powershell
python -m dcgeo2 indrun --sources atlas,mlab,scamper `
    --pin atlas=dcgeo2/input/dumps/atlas/traceroute-2026-10-07T2300.bz2 `
    --pin mlab=dcgeo2/input/dumps/mlab/window_20261007T14_20261008T14.csv `
    --pin scamper=dcgeo2/input/dumps/scamper/kassel-tranco-crux `
    --peeringdb <file> --bgp <file> --probes <file> --ipinfo <file>
```

Traceroutes: without `--offline`, indrun downloads the newest Atlas hour
and M-Lab day if they are not on disk yet; with `--offline` it takes the
newest local ones. PeeringDB, BGP, probes and IPinfo: a flag wins, then
the environment pin (`DCGEO_PEERINGDB`, `DCGEO_BGP_ORIGINS`,
`DCGEO_PROBES`), then the newest local file of that kind (newest by the
date in the file name). A flag or pin that names a missing file stops the
run.

### A run on an existing database (`run`)

```powershell
python -m dcgeo2 run --from 07-11-2026-indrun-14-38-05 --sources atlas,mlab
python -m dcgeo2 --db dcgeo2/output/dcgeo.db run --dump <atlas dump>
```

`run --from <run>` copies a finished run's database into a new run folder
and continues there: the rules the earlier run learned apply from the
first pass, its locks help mine the next rules, and the decision table
records what was already known about each IP (columns `prior_*`). The
earlier run is not changed. `--from` takes a run name, a run folder or a
`.db` file.

Without `--from`, `run` works on the database given by `--db` (default
`dcgeo2/output/dcgeo.db`, the "flywheel" that collects all runs). Without
`--sources` it reads a single local Atlas dump (`--dump`, else the newest);
`--pin` then is refused, because it only applies to `--sources`.

### All commands

| command | what it does |
|---|---|
| `fetch [kind] [--dry]` | download inputs: `atlas`, `mlab`, `peeringdb`, `bgp`, `probes`, `ipinfo`, `gazetteer`, or `all` |
| `dumps [kind]` | list the dump files dcgeo2 finds |
| `reference [--refresh] [--force] [--dry] [--json]` | show the place reference tables in `data/reference/`; `--refresh` downloads the sources and builds them again |
| `init [--peeringdb F] [--bgp F]` | fill the reference tables of the flywheel database (`run` also does this by itself on an empty database) |
| `indrun [limit] ...` | independent run, see above |
| `run [limit] ...` | run on an existing database, see above |
| `export [--run ID] [--out F]` | write a stored run's decision table as CSV again; reads `--db` (default the flywheel), so for a run folder use `python -m dcgeo2 --db dcgeo2/output/runs/<run>/<run>.db export` |
| `export --doc` | regenerate `DECISION_TABLE.md` from the column list in the code |

`python -m dcgeo2 <command> -h` lists every flag. Useful run flags:
`--dump F` (the Atlas dump), `--use-cache` (indrun: reuse a cached
reverse-DNS result), `--fresh` (run: resolve again), `--truth-db F --epoch E`
(reuse an existing IPinfo truth database instead of scanning a dump),
`--ipinfo-limit N` (scan only the first N IPinfo lines), `--fac-min-p P`
(minimum lock p for the building ranking, default 0.7), `--no-facilities`,
`--no-datacenters`, `--allow-empty`.

---

## 4. What a run writes

Everything of a run lands in one folder, `dcgeo2/output/runs/<run>/`,
named like `07-11-2026-indrun-14-38-05`, with every file prefixed by it:

| file | content |
|---|---|
| `<run>.decisions.csv` | **the main result**: one row per hop IP, 110 columns (see `DECISION_TABLE.md`) |
| `<run>.decisions.manifest.json` | the inputs behind the table |
| `<run>.report.txt` / `.report.json` | the run report: funnel, passes, rules, buildings, grades against IPinfo |
| `<run>.run.json` | run identity, trace totals, what the database knew at the start |
| `<run>.preload.csv` / `.vantages.csv` | one row per traceroute source / the non-Atlas vantage points |
| `<run>.db` | the run's database (also holds the decision table as table `decision`) |
| `<run>.truth.db` | the IPinfo rows of this run's IPs, kept apart from the run database |

The scripts in `report/` (e.g. `python report/create_report.py <report.json>`,
they need `pandas` and `great_tables`) read `decisions.csv`, `preload.csv`
and `run.json` from run folders. They look up bare run names under
`dcgeo/output/runs/`, so give them dcgeo2 runs as folder paths.

Caches shared by runs live next to the run folders: `output/context/`
(parsed traceroutes and path-graph files) and `output/cache/`
(reverse-DNS results).

---

## 5. How it works

```
0. trace set     each source (Atlas, M-Lab, scamper) -> a context file:
                 one row per hop occurrence
1. pass 0        the path graph (which IPs follow each other, with RTT
                 deltas) and a probe disk per IP: it lies within
                 100 km per ms of RTT around the probe that measured it
2. reverse DNS   zdns, every IP with its resolver status
3. lock loop     pass 1: fuse the evidence of every hop and lock the hops
                 that pass the gates; mine dialect rules from those locks;
                 passes 2+: apply the new rules, raise locks they confirm,
                 inherit cities from adjacent locked hops
4. buildings     rank PeeringDB buildings for confident locks, and map
                 every city claim to the buildings near it
5. evaluation    only now open IPinfo and grade the claims
6. export        decision table, report, run.json
```

**Evidence** for a hop: the exchange LAN it is on (PeeringDB), place names
and codes in its hostname (city names, IATA airport and city codes, CLLI,
UN/LOCODE, ISO subdivisions), learned dialect rules, and the nearest city
inside a small probe disk. Each kind has a prior weight
(`settings.PRIORS`); fusion groups candidates into places and combines the
votes of a place with noisy-OR.

**A lock** needs a strong evidence class (exchange, airport code with a
country hint, CLLI, full city name, dialect rule), the place inside the
probe disk, and a fused probability above the pass floor. A hop with no
usable name can still lock when its disk is small enough to name a metro.

**Dialect rules** ("on this operator, `kas` means Kassel") are mined from
generation-0 locks only (never from IPinfo or inherited locks): this run's
plus all earlier runs' in the same database. A rule must pass a support,
purity and holdout test.

**Inheritance**: a hop whose graph neighbors are locked in exactly one
city, with that neighbor within 1 ms (2 ms on the edge into a traced
destination), is offered the city as weak evidence. It locks (generation 1)
when the fused verdict, the offered city included, names that city and
lies inside the hop's disk. Hops next to two or more locked cities inherit
nothing. Inherited locks never pass a city on.

---

## 6. Code map

```
dcgeo2/
├─ cli.py               the commands
├─ settings.py          every path and tunable number (env-overridable)
├─ text.py              console and report formatting
├─ ingest/              bringing data in
│   ├─ download.py        all downloads (Atlas, M-Lab, PeeringDB, RIS, probes, IPinfo)
│   ├─ dump_files.py      finding dated dump files on disk
│   ├─ sources/           one module per traceroute source -> context file
│   │   atlas.py · mlab.py · scamper.py
│   ├─ context_files.py   the context format, path-graph and role derivation
│   ├─ trace_set.py       all sources of a run together
│   ├─ reverse_dns.py     zdns and the resolution cache
│   ├─ peeringdb.py · bgp.py · references.py    reference tables
│   ├─ probe_disks.py     probe coordinates -> disk per IP, anycast flags
│   ├─ place_tables.py    reading data/reference/*.csv
│   ├─ place_tables_build.py   building them from GeoNames, UN/LOCODE, OpenTravelData
│   └─ parser_tool.py     calling dcgeo-parse
├─ hostname/            reading place hints from hostnames
│   tokens.py · gazetteer.py · codes.py · readings.py · operator.py · blocklist.py
├─ pipeline/            the engine
│   ├─ candidate.py       one piece of evidence
│   ├─ evidence.py        all candidates of one hop
│   ├─ fusion.py          candidates -> verdict
│   ├─ locking.py         the lock gates and the pass loop
│   ├─ dialects.py        mining and applying dialect rules
│   ├─ geometry.py        distances, disks, city coordinates
│   ├─ facilities.py      ranking the buildings of a locked city
│   ├─ datacenters.py     city claim -> nearby buildings
│   └─ run.py             indrun / run, the stage order
├─ evaluation/          IPinfo, opened after the claims
│   truth_db.py · ipinfo.py · grading.py · compare.py
├─ export/              what a run writes
│   decision_table.py · run_report.py
├─ storage/             the SQLite database
│   database.py · schema.sql · graph.py · ledger.py
└─ docker/              dcgeo-parse (Rust) · zdns · scamper
```

Folders created at run time (both gitignored): `dcgeo2/input/` (downloads)
and `dcgeo2/output/` (databases, run folders, caches). The small static
reference files (`airports.dat`, `cities15000.txt`, `unlocode.csv`,
`reference/*.csv`) are tracked in the repository's `data/` folder.

Nothing under `pipeline/` except `run.py` imports `evaluation/`, so IPinfo
cannot influence a claim.

---

## 7. Settings

All of these are environment variables. The defaults are in `settings.py`,
except for the tool and download variables, which sit in the module that uses them.

| group | variables |
|---|---|
| folders | `DCGEO_INPUT`, `DCGEO_OUTPUT`, `DCGEO_DUMPS`, `DCGEO_DUMP_DIRS`, `DCGEO_DB`, `DCGEO_RUNS`, `DCGEO_CONTEXT`, `DCGEO_CACHE`, `DCGEO_REFERENCE`, `DCGEO_REFERENCE_RAW` |
| pinned inputs | `DCGEO_PEERINGDB`, `DCGEO_PROBES`, `DCGEO_BGP_ORIGINS` (used when no flag is given) |
| static data | `DCGEO_AIRPORTS`, `DCGEO_GEONAMES`, `DCGEO_LOCODE`, `DCGEO_GEONAMES_MIN_POP`, `DCGEO_ALL_AIRPORTS` |
| lock loop | `DCGEO_T_SCHEDULE` (0.55,0.50,0.50), `DCGEO_MAX_PASSES`, `DCGEO_STOP_FRAC`, `DCGEO_LOCK_CLASSES`, `DCGEO_LOCK_UPGRADE` |
| physics | `DCGEO_KM_PER_MS`, `DCGEO_DISK_SLACK_KM`, `DCGEO_DISK_STANDALONE_KM`, `DCGEO_DISK_LOCK_KM`, `DCGEO_DISK_METRO_KM`, `DCGEO_GEOMETRY_MERGE_KM` |
| inheritance | `DCGEO_NEIGHBOR_DELTA`, `DCGEO_NEIGHBOR_DST_DELTA`, `DCGEO_NEIGHBOR_LOCK_P` |
| dialect rules | `DCGEO_DIALECT_WEIGHT`, `_MIN_N`, `_PURITY`, `_MIN_ACC`, `_MIN_HOLDOUT`, `_TOKEN_LEN`, `_PLACE_KM`, `_STRUCT_SHARE`, `_STRUCT_MIN_HOSTS` (all prefixed `DCGEO_DIALECT`) |
| hostname codes | `DCGEO_REGION_MIN_LEN`, `DCGEO_METRO_MIN_RANK`, `DCGEO_ALPHA3_COUNTRY` |
| buildings | `DCGEO_BGP_EXCLUDE`, `DCGEO_DC_RADIUS_KM`, `DCGEO_DC_WATCH` |
| evaluation | `DCGEO_METRO_KM`, `DCGEO_BULK_SHARE`, `DCGEO_BULK_MIN_N` |
| sources | `DCGEO_MLAB_HOURS`, `DCGEO_MLAB_WORKERS`, `DCGEO_SCAMPER_VANTAGE` ("lat,lon"), `DCGEO_VANTAGE_LAT` / `_LON`, `DCGEO_RIS_RRC` |
| tools | `ZDNS_CMD`, `ZDNS_NAMESERVERS`, `ZDNS_THREADS`, `ZDNS_RETRIES`, `ZDNS_RETRY_PASSES`, `DCGEO_CONTEXT_CMD`, `DCGEO_EDGES_CMD`, `DCGEO_IPINFO_CMD` |
| downloads | `DCGEO_IPINFO_URL`, `IPINFO_TOKEN`, `DCGEO_MIRROR_CREDS`, `DCGEO_MIRROR_IPINFO`, `DCGEO_MIRROR_REGION`, `DCGEO_GEONAMES_URL`, `DCGEO_LOCODE_URL` |

---

## 8. Changing the code

* For the same inputs and the same reverse-DNS answers a run writes the
  same decision table. The simplest check after a change: run `indrun`
  with a fixed `limit` and pinned inputs before and after the change, the
  second time with `--use-cache` so it reuses the first run's reverse-DNS
  result, and compare the two `decisions.csv` files.
* A new decision column: add it to `COLUMNS` in
  `export/decision_table.py`, fill it in `DecisionTable._row`, run
  `python -m dcgeo2 export --doc`. Never rename a column; the report
  scripts read them by name.
* A new traceroute source: one module in `ingest/sources/` with a
  `prepare()` that writes a context file, plus one entry in
  `ingest/sources/__init__.py:SOURCES`.
* The dcgeo-parse output must stay identical (after decompression) to the
  Python fallbacks in `ingest/sources/atlas.py` and `evaluation/ipinfo.py`;
  the edges fallback in `ingest/context_files.py` matches except in rare
  rounding ties. To run with the Python fallbacks, point the tool commands
  at something that does not exist:

  ```powershell
  $env:DCGEO_CONTEXT_CMD = "none"; $env:DCGEO_EDGES_CMD = "none"; $env:DCGEO_IPINFO_CMD = "none"
  ```
