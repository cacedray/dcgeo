# dcgeo — learning datacenter-geolocation engine

Answers **"where is this IP / hostname?"** — a city/metro verdict with a
calibrated probability and an evidence trail, then a ranked guess at the
**building** (PeeringDB facility). One Python package, one SQLite state file
(`dcgeo/data/dcgeo.db`): you **learn** data in, then **ask** questions.

## Quick start

```powershell
# from dcgeo/
python -m dcgeo info                  # what's configured, what's reachable
python -m dcgeo init                  # build references (PeeringDB + gazetteer)
python -m dcgeo learn traceroutes     # ingest a dump (menu picks from Downloads)
python -m dcgeo find 80.81.192.1      # scored verdict for an IP or hostname
python -m dcgeo traceroute 1.1.1.1    # live trace -> hop cities -> datacenter
```

## Commands

| command | what it does |
|---|---|
| `info` | system panel: DB state, paths, live tool checks, signal priors |
| `init` | build reference tables + gazetteer from PeeringDB |
| `dumps` | list every dump file dcgeo can find |
| `fetch [kind] [--dry]` | **download** the newest dumps (atlas, peeringdb, bgp+extract; ipinfo once a token is set) |
| `learn csv\|traceroutes\|rtt\|bgp [path]` | grow the corpus (no path = pick from a menu) |
| `learn-rules [--llm claude\|ollama]` | mine + validate per-operator naming rules |
| `find <ip\|host>` | one scored verdict (JSON: city, probability, evidence) |
| `explain <host> [--ip A.B.C.D]` | read a hostname label by label (the rDNS microscope) |
| `traceroute <target>` | live traceroute → hop cities (RTT-checked) → destination facility ranking |
| `operator <domain>` | one operator's naming: templates, learned rule, samples |
| `run [--dump path]` | end-to-end eval of a raw dump vs held-out IPinfo → report |
| `indrun` | independent run: **fresh DB + newest of every dump**, zero prior state → report |
| `bench [--legacy]` | DNS signal alone vs IPinfo truth, by confidence threshold |
| `stats [--json]` | corpus statistics |
| `serve` | HTTP API (`/find`, `/explain`, `/health`) |

## How a verdict happens

```
IP/host ──▶ signals ──────────▶ fusion ─────▶ {city, country, ──▶ facility
             ├ ixp     0.90     noisy-OR:      probability,       ranking
             ├ ipinfo  0.85     agreement      evidence,          (which
             ├ dns  0.25–0.85   compounds,     conflicts}         building)
             └ rtt     0.60     conflicts kept
```

Signal weights, fusion math, module map, measured accuracy:
[HOW_IT_WORKS.md](HOW_IT_WORKS.md). Every command with its flags:
[USAGE.md](USAGE.md). The data sources themselves:
[../docs/INTERNET_MEASUREMENT.md](../docs/INTERNET_MEASUREMENT.md).

## The package

```
dcgeo/
  cli.py         command parsing + dispatch (no logic)
  config.py      every path + tunable, env-overridable; the PRIORS weights
  candidate.py   the one data shape all signals emit
  api.py         HTTP wrapper (FastAPI)
  store/         SQLite schema + helpers                (what it remembers)
  ingest/        dump picker, Atlas, zdns, PeeringDB,   (getting data in)
                 IPinfo, RTT pairs, BGP origins
  hostname/      tokenizer, gazetteer, decoders,        (reading a hostname)
                 structural parts, explain
  learn/         operator rules + naming templates      (learned knowledge)
  locate/        signals → fusion → verdict;            (evidence → verdict)
                 facility.py: city → building
  report/        info, stats, bench, run, traceroute    (human output)
```

## Container

```bash
cd dcgeo/dcgeo
docker build -t dcgeo .
docker compose run --rm dcgeo init
docker compose up dcgeo                 # HTTP API on :8080
```

Inside the container set `ZDNS_CMD` to a reachable zdns for
`learn traceroutes` (the default shells out to `docker run`).
