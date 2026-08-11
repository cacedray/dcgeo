# dcgeo — learning datacenter-geolocation engine (v1.0)

Answers **"where is this IP / hostname?"** — a city/metro verdict with a
calibrated probability and an evidence trail, then a ranked guess at the
**building** (PeeringDB facility). One Python package, one SQLite state file
(`dcgeo/data/dcgeo.db`): you **learn** data in, then **ask** questions.

v1.0 is the signal-frozen rewrite (`archive/experiment/md/REWRITE_PLAN.md`): the unit
of data is the **hop-in-a-trace** (per-dump context files + a derived
adjacency store), physics is probe-anchored (Phase R disks), unlocated hops
inherit from single adjacent anchors (`from_neighbor`), destinations get
entry-edge + penultimate transfer (M7), and **IPinfo never scores** — it
lives in a separate truth DB, enters only after prediction, and grades per
epoch tier.

## Quick start

```powershell
# from dcgeo/
python -m dcgeo info                  # what's configured, what's reachable
python -m dcgeo init                  # build references (PeeringDB + gazetteer)
python -m dcgeo fetch                 # newest dumps + probe coords + gazetteer files
python -m dcgeo find 80.81.192.1     # scored verdict (+ "IPinfo says" comparison)
python -m dcgeo traceroute 1.1.1.1    # live trace -> hop cities -> datacenter
python -m dcgeo indrun                # fresh-world end-to-end eval -> report
```

## Commands

| command | what it does |
|---|---|
| `info` | system panel: DB state, paths, live tool checks, signal priors |
| `init` | build reference tables + gazetteer from PeeringDB |
| `dumps` | list every dump file dcgeo can find (newest **by name-date**) |
| `fetch [kind] [--dry]` | **download** the newest inputs (atlas, peeringdb, bgp+extract untruncated, RIPE **probes**, GeoNames/LOCODE **gazetteer** files; ipinfo once a token is set) |
| `learn csv\|traceroutes\|rtt\|bgp [path]` | grow the corpus (`learn bgp a.csv.gz;b.csv.gz` merges two collectors) |
| `learn-rules [--llm claude\|ollama]` | mine + validate per-operator naming rules |
| `find <ip\|host>` | one scored verdict (JSON) — with a display-only `ipinfo_says` line, never fused |
| `explain <host> [--ip A.B.C.D]` | read a hostname label by label (the rDNS microscope) |
| `traceroute <target>` | live traceroute → hop cities (neighbor + rtt corroboration) → destination facility ranking |
| `operator <domain>` | one operator's naming: templates, learned rule, samples |
| `run [--dump path] [--ipinfo-t older] [--sweep]` | harness v2: context parse → blind score → grade per truth tier → funnel-first report |
| `indrun` | independent run: **fresh DB + newest of every dump** (both truth epochs auto-picked), zero prior state → report |
| `bench [--legacy]` | DNS signal alone vs held-out truth, by confidence threshold |
| `stats [--json]` | corpus statistics |
| `serve` | HTTP API (`/find`, `/explain`, `/health`) |

## How a verdict happens

```
 dump ─▶ context file ─▶ adjacency store (edge/node) ─▶ per-trace signals
          (per hop:        SIGNED delta distributions     from_neighbor,
           msm/prb/dst/     per pair, probe disks          ambiguity flag,
           hop/ip/rtt)      [Phase R]                      entry edges [M7]

IP/host ──▶ signals ─────────────▶ fusion v2 ─────▶ {city, country, p,  ─▶ facility
             ├ ixp        0.90     noisy-OR over     p_cal, granularity,    ranking
             ├ dns     0.25–0.85   place-geometry    evidence, conflicts}   (which
             ├ rules      0.85     groups; one vote                         building)
             ├ neighbor   0.45     per TOKEN; disk
             ├ disk       0.50     veto; calibrated
             └ penultimate 0.60    by isotonic map
```

Grading happens **after** scoring, from the separate truth DB, per epoch
tier, funnel first — coverage and accuracy are never conflated
(see `report/grade.py`).

Signal weights, fusion math, module map, measured accuracy:
[HOW_IT_WORKS.md](HOW_IT_WORKS.md). Every command with its flags:
[USAGE.md](USAGE.md). The data sources themselves:
[../docs/INTERNET_MEASUREMENT.md](../docs/INTERNET_MEASUREMENT.md).

## The package

```
dcgeo/
  cli.py         command parsing + dispatch (no logic)
  config.py      every path + tunable, env-overridable; the PRIORS weights
  candidate.py   the one data shape all signals emit (now with token +
                 granularity provenance)
  api.py         HTTP wrapper (FastAPI)
  store/         SQLite schema + helpers; graph.py = the derived adjacency
                 store; truth.py = the SEPARATE truth DB (grades, never scores)
  ingest/        dump picker (newest-by-name), Atlas context files, zdns
                 with status+retry, PeeringDB, IPinfo→truth, RIPE probes,
                 RTT pairs, BGP origins (multi-collector), fetchers
  hostname/      tokenizer (digits kept, ISO-aware stoplist), gazetteer
                 (GeoNames + UN/LOCODE, measured collision policy),
                 decoders, structural parts, explain
  learn/         operator rules (epoch-tagged, holdout-validated, anchors
                 recorded), measured poison-token kill, isotonic
                 calibration, naming templates
  locate/        signals → fusion → verdict; trace_batch.py = the
                 whole-dump batch scorer (from_neighbor off the edge
                 table); facility.py: city → building
  report/        harness v2 (run + grade), destinations (M7), indrun,
                 bench, info, stats, operator cards, live traceroute
tests/           stdlib unit tests: python -m unittest discover -s tests
```

## Container

```bash
cd dcgeo/dcgeo
docker build -t dcgeo .
docker compose run --rm dcgeo init
docker compose up dcgeo                 # HTTP API on :8080
```

Inside the container set `ZDNS_CMD` to a reachable zdns for
`learn traceroutes` (the default shells out to `docker run`). The compiled
dump helper (`dcgeo-parse`, five modes: atlas/dsts/ipinfo/context/edges)
builds with `docker build -t dcgeo-parse dcgeo-parse/`.
