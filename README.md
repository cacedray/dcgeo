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
│                  MANIFEST). Dated SNAPSHOTS live in dcgeo/data/dumps/
│                  <source>/ instead — gitignored, newest-by-name wins.
│
├─ docs/           INTERNET_MEASUREMENT.md — field guide: vantage points,
│                  what rDNS can tell you
│
├─ archive/        retired work, kept for provenance — nothing here is live.
│                  experiment/{md,scripts,out} mirrors experiment/;
│                  legacy/{scripts,out} is the frozen week-1/2 pipeline
│                  (analyze.py & co). Index: archive/README.md
│
├─ dcgeo-parse/    Rust helper: Atlas dump -> hop IPs in minutes, not half
│                  hours (parallel bzip2 + JSON). Python parser stays the
│                  fallback. Build once: docker build -t dcgeo-parse dcgeo-parse/
│
├─ scamper/        Dockerfile for the scamper-bp image (warts -> JSON, used
│                  by the CAIDA/M-Lab arms); build: docker build -t scamper-bp scamper/
├─ zdns/           Dockerfile for the zdns-bp image (bulk reverse-DNS);
│                  build once: docker build -t zdns-bp zdns/
└─ tests/          test_v1.py — run directly: python tests/test_v1.py
```

## Input dumps (not in the repo — put them anywhere, e.g. Downloads)

| dump | source | role |
|---|---|---|
| `traceroute-*.bz2` | [RIPE Atlas daily dumps](https://data-store.ripe.net/datasets/atlas-daily-dumps/) | the hops to locate |
| `peeringdb_*.json.bz2` | [PeeringDB](https://publicdata.caida.org/datasets/peeringdb/) | facilities, exchanges, ASNs, orgs |
| `ipinfo_location.*.json.gz` | IPinfo | independent locations: signal + ground truth |
| `latest-bview.gz` | [RIPE RIS](https://data.ris.ripe.net/) | BGP prefix → origin ASN (via archive/experiment/scripts/bgp_origin.py → data/) |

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
