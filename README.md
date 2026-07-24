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
├─ experiment/     the studies that feed dcgeo: one script + one
│                  *_FINDINGS.md each; out/ holds derived tables, two of
│                  which dcgeo imports (BGP origins, RTT pairs).
│                  Index: experiment/README.md
│
├─ docs/           INTERNET_MEASUREMENT.md — field guide: vantage points,
│                  what rDNS can tell you
│
├─ analyze.py      LEGACY BASELINE (frozen on purpose): the original
│                  one-shot pipeline. dcgeo `run` and analyze.py accept the
│                  same dump → apples-to-apples comparison.
│                  Its helpers, equally frozen: atlas_tokenize.py,
│                  geomatch.py, ixp_scan.py, ixp_coverage.py,
│                  ipinfo_validate.py, peeringDB_tokenize.py, ixp/, ipinfo/
├─ out/            legacy pipeline outputs (frozen with the scripts)
│
├─ dcgeo-parse/    Rust helper: Atlas dump -> hop IPs in minutes, not half
│                  hours (parallel bzip2 + JSON). Python parser stays the
│                  fallback. Build once: docker build -t dcgeo-parse dcgeo-parse/
│
├─ zdns/           Dockerfile for the zdns-bp image (bulk reverse-DNS);
│                  build once: docker build -t zdns-bp zdns/
└─ data/           small reference data (OpenFlights airports.dat)
```

## Input dumps (not in the repo — put them anywhere, e.g. Downloads)

| dump | source | role |
|---|---|---|
| `traceroute-*.bz2` | [RIPE Atlas daily dumps](https://data-store.ripe.net/datasets/atlas-daily-dumps/) | the hops to locate |
| `peeringdb_*.json.bz2` | [PeeringDB](https://publicdata.caida.org/datasets/peeringdb/) | facilities, exchanges, ASNs, orgs |
| `ipinfo_location.*.json.gz` | IPinfo | independent locations: signal + ground truth |
| `latest-bview.gz` | [RIPE RIS](https://data.ris.ripe.net/) | BGP prefix → origin ASN (via experiment/bgp_origin.py) |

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
