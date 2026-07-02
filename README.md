# dcgeo — internet measurement: where does a traceroute hop live?

Research project around one question: take an internet router seen in a
traceroute — an **IP** and its **reverse-DNS name** — and say **where it is**
(city/metro, eventually the datacenter), with evidence and a calibrated
confidence.

## What's in this repo

```
dcgeo/
├─ dcgeo/                THE SYSTEM — a learning geolocation engine.
│                        Start here: dcgeo/README.md
│                        (python -m dcgeo info | find | explain | run ...)
│
├─ docs/
│  └─ INTERNET_MEASUREMENT.md   field guide: how internet traffic is analyzed,
│                               every vantage point, and what rDNS can tell you
│
├─ analyze.py            LEGACY PIPELINE (kept as the baseline dcgeo is
│                        measured against): one-shot dump → signals → report
├─ atlas_tokenize.py       … parse Atlas dumps, zdns reverse-DNS, tokenizer
├─ geomatch.py             … facility-city + IATA vocabulary
├─ ixp_scan.py / ixp_coverage.py / ixp/     … IXP peering-LAN matching
├─ ipinfo_validate.py / ipinfo/             … IPinfo cross-checks
├─ peeringDB_tokenize.py / atlas_tokenize.py… early tokenizer experiments
│
├─ zdns/                 Dockerfile for the zdns-bp image (bulk reverse-DNS);
│                        build once: docker build -t zdns-bp zdns/
├─ data/                 small reference data (OpenFlights airports.dat)
└─ out/                  legacy pipeline outputs (reports + CSVs)
```

The **legacy scripts** are frozen on purpose — `dcgeo run` and `analyze.py`
can be pointed at the same dump for an apples-to-apples comparison (identical
parsing and resolution; only the geolocation logic differs).

## Input dumps (not in the repo — put them anywhere, e.g. Downloads)

| dump | source | role |
|---|---|---|
| `traceroute-*.bz2` | [RIPE Atlas daily dumps](https://data-store.ripe.net/datasets/atlas-daily-dumps/) | the hops to locate |
| `peeringdb_*.json.bz2` | [PeeringDB](https://publicdata.caida.org/datasets/peeringdb/) | facilities, exchanges, ASNs |
| `ipinfo_location.*.json.gz` | IPinfo | independent locations: signal + ground truth |
| `airports.dat` | [OpenFlights](https://openflights.org/data.php) | IATA codes + coordinates |

`python -m dcgeo dumps` lists what it can find; `learn`/`run` let you pick
from a menu instead of typing paths.

## Quick start

```powershell
cd dcgeo
python -m dcgeo info        # what's configured, what's reachable
python -m dcgeo init        # build references from PeeringDB
python -m dcgeo find 80.81.192.1
python -m dcgeo explain ae-1-3502.ear2.amsterdam1.level3.net
```
