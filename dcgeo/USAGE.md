# dcgeo — command reference

Run from `dcgeo/`: `python -m dcgeo <command>`. All state is one SQLite
file (`dcgeo/data/dcgeo.db`) — the corpus, references, learned rules and the
resolution cache. Global flag (before the command): `--db PATH` points at a
different state file, e.g. `python -m dcgeo --db test.db bench`.

## Setup

```powershell
python -m dcgeo info      # DB contents, input paths, zdns/Ollama/Claude checks, priors
python -m dcgeo init      # build PeeringDB references + gazetteer (run once per dump)
python -m dcgeo dumps     # every dump file found (Downloads, data/dumps, DCGEO_DUMP_DIRS)
```

`info` first — fix what it flags before running anything big.

## Getting data — `fetch`

```powershell
python -m dcgeo fetch --dry           # what would be downloaded, no download
python -m dcgeo fetch                 # newest atlas + peeringdb + bgp
python -m dcgeo fetch bgp             # one kind (atlas|peeringdb|ipinfo|bgp)
```

All outgoing data-collection calls live in **one file**, `ingest/fetch.py`.
Downloads land in `dcgeo/data/dumps/` (already in the picker's path); files
already present anywhere in the dump dirs are never re-downloaded. `bgp`
downloads the RIS `latest-bview.gz` and extracts the prefix→origin table
(sanity-checked against known prefixes). **ipinfo is manual for now**: no
token yet — keep dropping `ipinfo_location.*.json.gz` into Downloads; set
`IPINFO_TOKEN` (or a full `DCGEO_IPINFO_URL`) later to automate it.

## Growing the corpus — `learn`

```powershell
python -m dcgeo learn traceroutes                   # pick a dump from the menu
python -m dcgeo learn traceroutes D:\dump.bz2 --limit 100000
python -m dcgeo learn csv                           # seed from legacy CSVs
python -m dcgeo learn rtt                           # measured city-pair RTTs -> city_rtt
python -m dcgeo learn bgp                           # prefix -> origin ASN -> prefix_origin
```

- `--limit N` — stop after N traceroutes (0 = whole dump).
- `--no-resolve` — store bare hop IPs, skip reverse-DNS.
- `--reresolve` — re-resolve every hop IP (default: only IPs without a hostname).
- `rtt` / `bgp` default to the experiment outputs
  (`experiment/out/rtt_city_pairs.csv`, `experiment/out/bgp_prefix_origin.csv.gz`).

Reverse-DNS runs through **zdns** (Docker image `zdns-bp`, see
`zdns/README.md`). *"zdns returned 0 hostnames"* = Docker down or image
missing; bare IPs are stored, re-run `learn` later to fill them in.

## Learning operator naming — `learn-rules`, `operator`

```powershell
python -m dcgeo learn-rules                  # algorithmic miner, no LLM
python -m dcgeo learn-rules --llm ollama     # local model (free, ~10-30 s/operator)
python -m dcgeo learn-rules --llm claude     # Anthropic API
python -m dcgeo operator telstra.net         # inspect what was learned
```

- Stores per operator: the geo **rule** (validated on ≥5 anchored hosts,
  accuracy ≥ `--min-acc 0.7`) and the naming **templates** (≥50 hostnames).
- `--min-hosts 20` — anchored hosts needed to mine an operator.
- `--llm claude` needs `pip install anthropic` + `ANTHROPIC_API_KEY`;
  `--llm ollama` needs Ollama + `ollama pull qwen3:8b`.
- Proposals are validated against anchors **before** storing — a weak
  proposer costs recall, never correctness.

## Asking — `find`, `explain`, `traceroute`

```powershell
python -m dcgeo find 80.81.192.1             # or a hostname
```

Returns JSON: `city/country/probability/radius_km`, `sources`, per-source
`evidence`, runner-up `conflicts`, and `fusion.formula` (the exact noisy-OR
arithmetic). `probability` is the number to threshold on.

```powershell
python -m dcgeo explain ae-1-3502.ear2.amsterdam1.level3.net
python -m dcgeo explain <host> --ip 1.2.3.4   # + IXP and embedded-own-IP checks
python -m dcgeo explain <host> --llm          # + local-model gloss (Ollama)
python -m dcgeo explain <host> --json
```

Per label: geo readings, interface type (`ae` = aggregated bundle), router
role (`ear` = edge aggregation), access/assignment (`dsl`, `static`),
services, AS references, embedded IPs — then the fused verdict.

```powershell
python -m dcgeo traceroute example.com [--max-hops 30] [--wait 1500] [--json]
```

Live system traceroute → resolve hops (corpus first, live PTR for the rest)
→ locate every hop with RTT consistency (impossible cities vetoed `✂rtt`,
fitting ones corroborated `+rtt`) → rank the destination city's PeeringDB
facilities → scored building list or a single `[CERTAIN]` statement.

## Evaluating — `bench`, `run`

```powershell
python -m dcgeo bench --sample 30000            # DNS signal alone vs IPinfo truth
python -m dcgeo bench --sample 30000 --legacy   # A/B vs first-generation tokenizer
```

Deterministic (same numbers every run); IPinfo is held out as the answer
key, never fed to the scorer.

```powershell
python -m dcgeo run                        # whole system end-to-end; dump from menu
python -m dcgeo run 100000 --dump D:\dump.bz2
```

Ingest → resolve → mine rules → score ixp+dns+rules vs held-out IPinfo →
long report in `dcgeo/out/reports/run_<dump>_<timestamp>.txt` (+ `.json`,
+ `latest.txt`). Flags: `--fresh` (ignore resolution cache), `--ipinfo-limit N`
(smoke-test the IPinfo pass), `--allow-empty`, `--min-hosts`, `--min-acc`.

```powershell
python -m dcgeo indrun                     # independent run: zero prior state
python -m dcgeo indrun --fetch             # download newest dumps first
python -m dcgeo indrun 100000             # smaller (N traceroutes)
```

`indrun` = `run` with **nothing carried over**: it creates a fresh state DB
(`data/indrun_<stamp>.db`, or the global `--db` path — refused if it already
holds state), picks the **newest discovered dump of each kind**
(`--dump/--peeringdb/--ipinfo/--bgp` to override), builds references + BGP
origins into it, then runs the normal pipeline — rules mined from this dump
only, and **reverse-DNS always resolved live** (never from a cache).
Measured RTT pairs are prior knowledge and stay out unless `--rtt`.
The DB is kept, so the run's world stays queryable:
`python -m dcgeo --db data\indrun_<stamp>.db stats`. Same flags as `run`
otherwise.

## Corpus insight — `stats`

```powershell
python -m dcgeo stats [--json] [--top 30]
```

Corpus size, rDNS coverage, v4/v6 split, top operators, gazetteer, anchors,
rules, templates, run history.

## HTTP API — `serve`

```powershell
python -m dcgeo serve --port 8080          # needs: pip install fastapi uvicorn
curl localhost:8080/find/80.81.192.1
curl localhost:8080/explain/ae-1.ear2.amsterdam1.level3.net
```

## Environment variables

| Var | What |
|---|---|
| `DCGEO_DB` / `DCGEO_DATA` / `DCGEO_OUT` | state DB / data dir / reports+cache dir |
| `DCGEO_PEERINGDB` / `DCGEO_AIRPORTS` / `DCGEO_ATLAS` / `DCGEO_IPINFO` | input dump paths |
| `DCGEO_DUMP_DIRS` | extra dirs for the dump picker (`;`-separated) |
| `DCGEO_RTT_PAIRS` / `DCGEO_RTT_CALIB` | inputs for `learn rtt` |
| `DCGEO_BGP_ORIGINS` / `DCGEO_BGP_EXCLUDE` | input for `learn bgp` / ASNs barred from fac_bgp |
| `DCGEO_RIS_RRC` | RIS collector for `fetch bgp` (default `rrc00`) |
| `DCGEO_PARSE_CMD` / `DCGEO_IPINFO_CMD` | override how the fast parsers are invoked (see `dcgeo-parse/`) |
| `IPINFO_TOKEN` / `DCGEO_IPINFO_URL` | enable `fetch ipinfo` (token, or a full download URL) |
| `DCGEO_GEONAMES` / `DCGEO_LOCODE` / `DCGEO_ALL_AIRPORTS` | optional gazetteer extras |
| `DCGEO_LLM_MODEL` / `ANTHROPIC_API_KEY` | Claude proposer (default `claude-opus-4-8`) |
| `DCGEO_OLLAMA_URL` / `DCGEO_OLLAMA_MODEL` | local LLM (defaults `localhost:11434` / `qwen3:8b`) |
| `ZDNS_CMD` / `ZDNS_NAMESERVERS` / `ZDNS_THREADS` / `ZDNS_RETRIES` | reverse-DNS resolver |

## Typical session

```powershell
python -m dcgeo info                       # will this machine work?
python -m dcgeo init                       # references + gazetteer
python -m dcgeo learn traceroutes          # ingest + resolve a dump
python -m dcgeo learn rtt ; python -m dcgeo learn bgp
python -m dcgeo learn-rules --llm ollama   # operator naming, locally
python -m dcgeo run                        # full eval -> report
python -m dcgeo traceroute example.com     # where does my traffic end?
```
