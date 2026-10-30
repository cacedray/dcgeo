# dcgeo — where does a traceroute hop live?

One research question: take an internet router seen in a traceroute — an
**IP** and its **reverse-DNS name** — and say **where it is**: the
city/metro, and increasingly the exact **datacenter building**, with
evidence and a calibrated confidence.

## Map of the repo

```
dcgeo/
├─ dcgeo/          THE SYSTEM — learning geolocation engine, laid out by
│                  pipeline stage: prerun → collect → run → ask (+ compare).
│                  Start: dcgeo/README.md · commands: python -m dcgeo …
│
├─ data/           STATIC reference tables dcgeo reads, tracked in git:
│                  airports.dat, cities15000.txt (GeoNames), unlocode.csv
│                  (UN/LOCODE), bgp_prefix_origin.csv.gz, reference/
│                  (published place tables + MANIFEST). Dated SNAPSHOTS
│                  live in dcgeo/input/dumps/<source>/ instead.
│
├─ utils/          the compiled helpers dcgeo shells out to, one folder per
│                  Docker image: dcgeo-parse/ (Rust: Atlas dump -> context
│                  rows in minutes), zdns/ (bulk reverse-DNS), scamper/
│                  (warts -> JSON). Index: utils/README.md
│
├─ campaign/       our own traceroutes: make_targets.py (Tranco -> IPv4
│                  target list, at home) and trace_campaign.py (scamper on
│                  the probing machine). Their warts are the scamper source.
│
├─ report/         the run report from run folders: create_report.py
│                  (one run per vantage), compare_runs.py (runs side by
│                  side), hop_response.py (which TTLs answer, with rDNS).
│                  Counting and formatting only; needs pandas + great_tables.
│
└─ tests/          python -m unittest discover -s tests
```

## Input dumps (not in the repo)

`python -m dcgeo fetch` files each source under `dcgeo/input/dumps/<source>/`
(gitignored); a run takes the newest by the date in the file name.
`dcgeo/README.md` § Inputs has the full table.

| dump | source | role |
|---|---|---|
| `traceroute-*.bz2` | [RIPE Atlas daily dumps](https://data-store.ripe.net/datasets/atlas-daily-dumps/) | traces: the hops to locate |
| `*-scamper1-*-ndt.tgz` | [M-Lab](https://www.measurementlab.net/) public GCS bucket | traces, second source |
| `*.warts` | our campaign (`campaign/`) | traces, own vantage |
| `probes.*.json.bz2` | RIPE Atlas probe archive | probe coordinates (required) |
| `peeringdb_*.json` | [PeeringDB](https://publicdata.caida.org/datasets/peeringdb/) | facilities, exchanges, ASNs, orgs |
| `bview.*.gz` | [RIPE RIS](https://data.ris.ripe.net/) | BGP prefix → origin ASN |
| `ipinfo_location.*.json.gz` | IPinfo | the comparator — graded after prediction, never scores |

IPinfo is a manual download until a token is set; `python -m dcgeo dumps`
lists what dcgeo can find.

## Quick start

```powershell
cd dcgeo
docker build -t dcgeo-parse utils/dcgeo-parse/
docker build -t zdns-bp     utils/zdns/
docker build -t scamper-bp  utils/scamper/

python -m dcgeo info        # what's configured, what's reachable
python -m dcgeo fetch       # download the newest dumps
python -m dcgeo init        # build references from PeeringDB (+BGP)
python -m dcgeo indrun      # independent run: fresh DB, empty dialects
python -m dcgeo find 80.81.192.1
```

## All start commands

```powershell
python -m dcgeo info                     # knobs, paths, tools, DB counts
python -m dcgeo init                     # build reference tables from PeeringDB (+BGP)
python -m dcgeo dumps [kind]             # list the dump files dcgeo can find
python -m dcgeo fetch [kind] [--dry]     # download the newest dumps
python -m dcgeo reference [--refresh]    # reference place tables: sources, hashes, rows
python -m dcgeo indrun [limit]           # independent run: fresh DB, empty dialects
python -m dcgeo run [limit]              # flywheel run on the existing DB
python -m dcgeo run --from <base>        # warm run: copy a frozen base run and run there
python -m dcgeo find <ip|hostname>       # one target: instruments, verdict, decision row
python -m dcgeo explain <hostname>       # read a hostname label by label
python -m dcgeo traceroute <target>      # live trace from the house vantage
python -m dcgeo operator <domain>        # everything known about one operator's naming
python -m dcgeo dialects [--mine]        # list (or re-mine) the dialect table
python -m dcgeo stats                    # corpus + lock ledger statistics
python -m dcgeo decisions [--export]     # per-IP decision table of a run
python -m dcgeo datacenters              # replay city -> PeeringDB buildings on a run
python -m dcgeo serve [--port 8080]      # HTTP API

python campaign/make_targets.py          # Tranco -> IPv4 target list (see its docstring)
python campaign/trace_campaign.py run    # scamper campaign on the probing machine

python report/create_report.py <report.json>    # run report, written next to report.json
python report/compare_runs.py <compare.json>    # runs side by side

python -m unittest discover -s tests     # tests
```

`python -m dcgeo <command> -h` lists every flag.
