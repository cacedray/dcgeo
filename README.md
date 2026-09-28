# dcgeo — where does a traceroute hop live?

One research question: take an internet router seen in a traceroute — an
**IP** and its **reverse-DNS name** — and say **where it is**: the
city/metro, and increasingly the exact **datacenter building**, with
evidence and a calibrated confidence.

## Map of the repo

```
dcgeo/
├─ dcgeo/          THE SYSTEM — learning geolocation engine.
│                  Start: dcgeo/README.md · commands: python -m dcgeo …
│
├─ experiment/     CURRENT studies only — what you'd open to show results.
│                  md/ findings · scripts/ the drivers · out/ their evidence.
│                  Index: experiment/README.md
│
├─ data/           STATIC reference tables dcgeo reads, tracked in git:
│                  airports.dat, cities15000.txt (GeoNames), unlocode.csv
│                  (UN/LOCODE), reference/ (published place tables +
│                  MANIFEST). Dated SNAPSHOTS live in dcgeo/input/dumps/
│                  <source>/ instead — gitignored, newest-by-name wins.
│
├─ utils/          the compiled helpers dcgeo shells out to, one folder per
│                  Docker image: dcgeo-parse/ (Rust: Atlas dump -> hop IPs
│                  in minutes, not half hours), zdns/ (bulk reverse-DNS),
│                  scamper/ (warts -> JSON, CAIDA/M-Lab arms).
│                  Index: utils/README.md
│
└─ tests/          test_core.py + test_engine.py — python -m unittest
                   discover -s tests
```

## Input dumps (not in the repo — put them anywhere, e.g. Downloads)

| dump | source | role |
|---|---|---|
| `traceroute-*.bz2` | [RIPE Atlas daily dumps](https://data-store.ripe.net/datasets/atlas-daily-dumps/) | the hops to locate |
| `peeringdb_*.json.bz2` | [PeeringDB](https://publicdata.caida.org/datasets/peeringdb/) | facilities, exchanges, ASNs, orgs |
| `ipinfo_location.*.json.gz` | IPinfo | independent locations: signal + ground truth |
| `latest-bview.gz` | [RIPE RIS](https://data.ris.ripe.net/) | BGP prefix → origin ASN (`python -m dcgeo fetch bgp` extracts the table) |

`python -m dcgeo fetch` downloads the newest of the first, second and
fourth automatically (IPinfo is a manual download until a token is set);
`python -m dcgeo dumps` lists what it can find; `learn`/`run` offer a menu
instead of demanding paths.

## Quick start

```powershell
cd dcgeo
python -m dcgeo info        # what's configured, what's reachable
python -m dcgeo init        # build references from PeeringDB
python -m dcgeo find 80.81.192.1
python -m dcgeo traceroute example.com
```

## All start commands

```powershell
python canvas.py                         # the repo canvas (../repo-canvas) on localhost:5178

python -m dcgeo info                     # knobs, paths, tools, DB counts
python -m dcgeo init                     # build reference tables from PeeringDB (+BGP)
python -m dcgeo dumps [kind]             # list the dump files dcgeo can find
python -m dcgeo fetch [kind] [--dry]     # download the newest dumps
python -m dcgeo reference [--refresh]    # reference place tables: sources, hashes, rows
python -m dcgeo indrun [limit]           # independent run: fresh DB, empty dialects
python -m dcgeo run [limit]              # flywheel run on the existing DB
python -m dcgeo find <ip|hostname>       # one target: instruments, verdict, decision row
python -m dcgeo explain <hostname>       # read a hostname label by label
python -m dcgeo traceroute <target>      # live trace from the house vantage
python -m dcgeo operator <domain>        # everything known about one operator's naming
python -m dcgeo dialects [--mine]        # list (or re-mine) the dialect table
python -m dcgeo stats                    # corpus + lock ledger statistics
python -m dcgeo decisions [--export]     # per-IP decision table of a run
python -m dcgeo datacenters              # replay city -> PeeringDB buildings on a run
python -m dcgeo serve [--port 8080]      # HTTP API

python -m unittest discover -s tests     # tests
python campaign/make_targets.py          # Tranco -> IPv4 target list (see its docstring)
python campaign/trace_campaign.py run    # scamper campaign on the probing VM
```

`python -m dcgeo <command> -h` lists every flag.
