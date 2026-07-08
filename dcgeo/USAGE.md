# dcgeo — How to Use It

A practical command reference. dcgeo is one Python package you drive from the
command line (`python -m dcgeo <command>`, run from the **`dcgeo/`**
directory) or over HTTP (`serve`). All state lives in a single SQLite file
(`dcgeo/data/dcgeo.db`), so you build it up once and then query it instantly.

Global flag: `--db PATH` (before the command) points every command at a
different state file — handy for experiments that must not touch the corpus:
`python -m dcgeo --db test.db learn-rules --llm ollama`.

---

## 0. The mental model

- **learn** — pour data in (PeeringDB references, traceroute dumps, analyzed
  CSVs). Everything accumulates in the DB; more data ⇒ better answers.
- **find** — ask *"where is this IP / hostname?"* → a scored verdict with an
  evidence trail. **explain** shows the full reading behind it.

The DB is also the **resolution cache**: re-feeding a dump only resolves IPs
that don't have a hostname yet, so repeated ingests are cheap.

---

## 1. First contact on a machine

```powershell
python -m dcgeo info
```

`info` tells you what is configured and what actually works right now: DB
size and contents, whether the PeeringDB/IPinfo/traceroute inputs exist,
whether Docker+zdns can resolve, whether Ollama/Claude are available for
`--llm`, and the signal priors. Fix what it flags before running anything big.

Then build the references:

```powershell
python -m dcgeo init          # PeeringDB facilities/exchanges/ASNs + gazetteer
python -m dcgeo stats         # confirm what the corpus holds
```

---

## 2. Finding and choosing dumps (`dumps`, and pickers everywhere)

```powershell
python -m dcgeo dumps               # every dump file dcgeo can see, newest first
python -m dcgeo dumps traceroute    # just one kind
```

Search locations: your **Downloads** folder and `dcgeo/data/dumps` by default;
add more with `DCGEO_DUMP_DIRS` (`;`-separated). **You rarely need to type a
path**: `learn traceroutes` and `run` without a path open a numbered menu
(Enter = newest). In scripts/pipes they take the newest automatically and say
so.

---

## 3. Growing the corpus (`learn`)

```powershell
python -m dcgeo learn traceroutes                     # pick dump from the menu
python -m dcgeo learn traceroutes D:\dump.bz2 --limit 100000
python -m dcgeo learn csv                             # seed from legacy CSVs
python -m dcgeo learn rtt                             # measured city-pair RTTs
```

`learn rtt` imports the city-pair RTT statistics measured by
`experiment/rtt_cities.py` (default path, override `DCGEO_RTT_PAIRS`) into
the `city_rtt` table + the distance calibration into `meta`. Pairs whose
median delta is physically impossible for their distance are skipped —
they mark mislocations, not links. The RTT consistency check in
`traceroute` works without this import (pure physics); the import adds the
measured-pair corroboration.

Flags for `traceroutes`:
- `--limit N` — stop after N traceroutes (0 = whole dump).
- `--no-resolve` — store bare hop IPs, skip reverse-DNS entirely.
- `--reresolve` — re-resolve every hop IP in the dump (PTRs change over time);
  default resolves only IPs that still lack a hostname.

> Reverse-DNS runs through **zdns** (Docker image `zdns-bp`, see
> `zdns/README.md`; override with `ZDNS_CMD` / `ZDNS_NAMESERVERS`). If you see
> *"zdns returned 0 hostnames"*, Docker is down or the image missing — bare
> IPs are stored, re-run `learn` later to fill hostnames in.

---

## 4. Learning operator naming (`learn-rules`, `operator`)

```powershell
python -m dcgeo learn-rules                  # algorithmic miner (no LLM)
python -m dcgeo learn-rules --llm            # LLM proposer (auto: claude, else ollama)
python -m dcgeo learn-rules --llm ollama     # force the free local model
python -m dcgeo learn-rules --llm claude     # force the Anthropic API
```

Per qualifying operator this stores: the **geo rule** (validated ≥ `--min-acc`
on ≥5 anchored hosts — hosts whose true location IPinfo knows) and refreshes
the **naming templates** for every operator with ≥50 hostnames. Flags:
`--min-hosts 20` (anchored hosts needed to mine an operator), `--min-acc 0.7`.

- `--llm claude` needs `pip install anthropic` + `ANTHROPIC_API_KEY`
  (model: `DCGEO_LLM_MODEL`, default `claude-opus-4-8`).
- `--llm ollama` needs a running [Ollama](https://ollama.com) and
  `ollama pull qwen3:8b` (model: `DCGEO_OLLAMA_MODEL`). Free and offline.
  Expect ~10–30 s per operator on a consumer GPU — scope a first pass with
  `--min-hosts 200` and let a full sweep run in the background. Two known
  local-model quirks (template `#` copied into regexes, missing `(?P<geo>)`
  group) are repaired automatically before validation.
- Proposals from either are **validated against the anchors before storing** —
  the model proposes, the data decides. A weaker model can only cost recall,
  never correctness.

Inspect what was learned about one operator:

```powershell
python -m dcgeo operator telstra.net
```

→ hosts held, naming templates (their hostname grammar), the stored rule and
its validated accuracy, which hint types fire, sample hostnames.

---

## 5. Asking questions (`find`, `explain`, `traceroute`)

```powershell
python -m dcgeo find 80.81.192.1
python -m dcgeo find te0.fra03.example.net
```

```json
{
  "located": true, "city": "Frankfurt", "country": "DE",
  "probability": 0.9, "radius_km": 25,
  "sources": ["ixp"],
  "fusion": {"weights": {"ixp": 0.9}, "country_boosters": 0,
             "formula": "p = 1 - (1-0.90) = 0.900"},
  "conflicts": [],
  "evidence": [{"source": "ixp", "city": "Frankfurt", "detail": "DE-CIX Frankfurt"}]
}
```

- `probability` — the number to threshold on (calibrated: see `bench`).
- `conflicts` — runner-up places, so disagreement is visible.
- `fusion` — the exact noisy-OR arithmetic that produced the number.

The **rDNS microscope** — read a hostname label by label:

```powershell
python -m dcgeo explain ae-1-3502.ear2.amsterdam1.level3.net
python -m dcgeo explain cpe-1-120-255-254.tb03.tas.asp.telstra.net --ip 1.120.255.254
python -m dcgeo explain <host> --llm      # + local-model gloss per label
python -m dcgeo explain <host> --json     # machine-readable
```

Shows per label: geo readings (same lookups the real signal uses), interface
type (`ae` = aggregated bundle), router role (`ear` = edge aggregation
router), access/assignment (`dsl`, `static`, `pool`), services, AS references
(named via PeeringDB), embedded IPs, and the fused verdict with its formula.
`--ip` enables the IXP signal and the embedded-own-IP check.

---

### `traceroute` — which datacenter does my traffic end in?

```powershell
python -m dcgeo traceroute example.com
python -m dcgeo traceroute 1.1.1.1 --json
```

Runs a LIVE system traceroute (`tracert`/`traceroute`), reverse-resolves the
hops (corpus first, live PTR for the rest — every trace grows the corpus),
locates every hop with the full stack **plus RTT consistency across the
trace** (`locate_trace`): a hop 1 ms after a Frankfurt hop cannot be in
Brisbane — physically impossible candidate cities are vetoed (`✂rtt`),
tightly fitting ones corroborated (`+rtt`). For the destination (or the last
hop whose city survived) it ranks that city's PeeringDB facilities — brand
tokens (`eqx`), facility codes (`ny6`), exchange↔building links, operator
presence, tenant count — and prints either a scored candidate list or a
single `[CERTAIN]` statement. Flags: `--max-hops 30`, `--wait 1500` (ms per
probe), `--json`.

---

## 6. Measuring quality (`bench`, `run`)

### `bench` — the DNS signal in isolation
IPinfo is **excluded from the verdict** and used only as the answer key, so
the score is honest. Deterministic: identical numbers on every run.

```powershell
python -m dcgeo bench --sample 30000
python -m dcgeo bench --sample 30000 --legacy   # first-generation tokenizer (A/B)
```

### `run` — the whole system, end-to-end
Ingest a raw dump → resolve → mine rules+templates → score **ixp+dns+rules**
against held-out IPinfo → write the long report.

```powershell
python -m dcgeo run                       # dump picked from the menu
python -m dcgeo run 100000 --dump D:\dump.bz2
```

Output: `dcgeo/out/reports/run_<dump>_<timestamp>.txt` (+ `.json` summary,
+ `latest.txt` copy, + a `run_log` row shown by `stats`). Sections: input,
reverse-DNS + top operators, ground truth, learned rules, accuracy by
confidence, evidence-combination table, top predicted metros, confident-but-
wrong samples. Flags: `--fresh` (ignore the resolution cache),
`--ipinfo-limit N` (smoke-test the 800 MB IPinfo pass), `--allow-empty`,
`--min-hosts`, `--min-acc`. Resolution caches live in `out/cache/` keyed by
**dump name + limit**.

---

## 7. Corpus insight (`stats`)

```powershell
python -m dcgeo stats             # human-readable
python -m dcgeo stats --json      # machine-readable
python -m dcgeo stats --top 30    # bigger top-N tables
```

Covers: corpus size + rDNS coverage + v4/v6 split, top operators, gazetteer
composition, truth anchors, learned rules (count/avg accuracy/top), naming
templates, recent runs with report paths.

---

## 8. HTTP API (`serve`)

```powershell
python -m dcgeo serve --port 8080      # needs: pip install fastapi uvicorn
curl localhost:8080/find/80.81.192.1
curl localhost:8080/explain/ae-1.ear2.amsterdam1.level3.net
curl localhost:8080/health
```

---

## 9. Environment variables

| Var | What |
|---|---|
| `DCGEO_DB` / `DCGEO_DATA` / `DCGEO_OUT` | state DB / data dir / reports+cache dir |
| `DCGEO_PEERINGDB` / `DCGEO_AIRPORTS` / `DCGEO_ATLAS` / `DCGEO_IPINFO` | input dump paths |
| `DCGEO_DUMP_DIRS` | extra dirs for the dump picker (`;`-separated) |
| `DCGEO_GEONAMES` / `DCGEO_LOCODE` | optional gazetteer sources (auto-loaded if present) |
| `DCGEO_ALL_AIRPORTS=1` | index every airport (recall↑ precision↓) |
| `DCGEO_RTT_PAIRS` / `DCGEO_RTT_CALIB` | measured city-pair RTT stats for `learn rtt` |
| `DCGEO_LLM_MODEL` | Claude model for `--llm claude` (default `claude-opus-4-8`) |
| `DCGEO_OLLAMA_URL` / `DCGEO_OLLAMA_MODEL` | local LLM (defaults `localhost:11434` / `qwen3:8b`) |
| `ANTHROPIC_API_KEY` | required for `--llm claude` |
| `ZDNS_CMD` / `ZDNS_NAMESERVERS` / `ZDNS_THREADS` / `ZDNS_RETRIES` | reverse-DNS resolver control |

---

## Typical end-to-end session

```powershell
python -m dcgeo info                       # will this machine work?
python -m dcgeo init                       # references + gazetteer
python -m dcgeo learn traceroutes          # pick a dump, ingest + resolve
python -m dcgeo learn-rules --llm ollama   # learn operator naming, locally
python -m dcgeo bench --sample 30000       # how good is DNS alone?
python -m dcgeo run                        # full system vs IPinfo → report
python -m dcgeo explain <some hostname>    # read one name end to end
```
