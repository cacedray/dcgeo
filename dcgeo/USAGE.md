# dcgeo — How to Use It

A practical command reference. dcgeo is one Python package you drive from the
command line (`python -m dcgeo <command>`) or over HTTP (`serve`). All state lives
in a single SQLite file, so you build it up once and then query it instantly.

Run everything from the **`dcgeo/` directory** (the package is `dcgeo/dcgeo`).

---

## 0. The mental model

There are two halves:

- **learn** — pour data in (PeeringDB references, traceroute dumps, analyzed CSVs).
  It accumulates in the DB. More data ⇒ better answers.
- **find** — ask *"where is this IP / hostname?"* and get a **scored verdict** with
  an evidence trail.

The DB (`dcgeo/data/dcgeo.db`) is also the **resolution cache**: re-feeding a dump
only resolves IPs that don't already have a hostname, so repeated ingests are cheap.

---

## 1. First-time setup

```powershell
# from dcgeo/
python -m dcgeo init
```

`init` builds the **reference tables** (PeeringDB facilities + IXP peering-LAN
prefixes) and the **gazetteer** (facility-city names + their IATA codes). It needs
the PeeringDB dump; the path is in `config.py` or override with `DCGEO_PEERINGDB`.

Check it worked:

```powershell
python -m dcgeo stats        # row counts per table
```

---

## 2. Growing the corpus (`learn`)

```powershell
# seed from the already-analyzed CSVs (out/analyze_hops.csv, out/hop_tokens.csv)
python -m dcgeo learn csv
python -m dcgeo learn csv path\to\some_hops.csv      # or a specific file

# ingest a raw Atlas traceroute dump: parse hops + reverse-DNS them via zdns
python -m dcgeo learn traceroutes C:\path\traceroute.bz2 --limit 100000
```

`learn traceroutes` flags:
- `--limit N` — stop after N traceroutes (0 = whole dump).
- `--no-resolve` — store bare hop IPs only, skip the zdns reverse-DNS step.
- `--reresolve` — re-resolve every hop IP even if it already has a hostname
  (PTRs change over time). Default only resolves IPs still missing a hostname.

> Reverse-DNS uses the **same zdns Docker resolver** the old pipeline uses
> (`atlas_tokenize.resolve_ptr_zdns`, image `zdns-bp`). If you see
> *"zdns returned 0 hostnames"*, Docker isn't running or the `zdns-bp` image isn't
> built — bare IPs get stored and you can re-run `learn` later to fill hostnames.
> Override the resolver with `ZDNS_CMD` / `ZDNS_NAMESERVERS` (see §6).

---

## 3. Mining per-operator naming rules (`learn-rules`)

Operators name their routers consistently *within their own domain*. This step
learns one rule per operator ("the geo hint lives in label N and is of type X"),
**validates** it against the IPinfo/IXP anchors, and stores the survivors.

```powershell
python -m dcgeo learn-rules                  # algorithmic miner, no API key needed
python -m dcgeo learn-rules --llm            # Claude proposes; the data still validates
```

Flags: `--min-hosts 20` (min anchored hosts per operator to bother mining),
`--min-acc 0.7` (min validated accuracy to keep a rule). `--llm` needs
`pip install anthropic` and `ANTHROPIC_API_KEY`; without it the algorithmic miner
runs (always available). Either way, **the model only proposes — the data decides.**

---

## 4. Asking questions (`find`)

```powershell
python -m dcgeo find 80.81.192.1                  # by IP
python -m dcgeo find te0.fra03.example.net        # by hostname
```

Prints a JSON verdict:

```json
{
  "located": true, "city": "Frankfurt", "country": "DE",
  "probability": 0.985, "radius_km": 25,
  "sources": ["dns_airport", "ipinfo", "ixp"],
  "conflicts": [],
  "evidence": [{"source": "ixp", "city": "Frankfurt", "detail": "DE-CIX Frankfurt"}]
}
```

- `probability` — calibrated confidence (0–1). This is the number to threshold on.
- `sources` — which signals fired.
- `conflicts` — runner-up cities, so an Amsterdam-vs-Moscow split is *visible*, not
  silently resolved.
- `evidence` — per-token detail of what produced the verdict.

---

## 5. Measuring quality

### `bench` — the DNS signal in isolation
Scores the DNS signal alone against seeded IPinfo truth (IPinfo is excluded from
the verdict, so it's honest), reporting accuracy at confidence thresholds.

```powershell
python -m dcgeo bench --sample 30000           # current (phase-2) behaviour
python -m dcgeo bench --sample 30000 --legacy  # phase-1 behaviour, same DB (before/after)
```

Flags: `--sample N` (rows to test), `--legacy` (old conservative tokenizer, city/
airport only — for A/B), `--min-p` (lowest threshold to report).

### `run` — the whole system, end-to-end (the head-to-head with the old pipeline)
Ingests a raw dump, resolves PTRs, mines rules, and scores the **combined**
(IXP + DNS + rules) system against the **held-out** IPinfo dump as ground truth.
This is the standalone analogue of the old `analyze.py`.

```powershell
python -m dcgeo run --dump C:\path\traceroute.bz2          # whole dump
python -m dcgeo run 100000 --dump C:\path\traceroute.bz2   # first 100k traceroutes
```

Writes `dcgeo/out/run_report.txt` — the accuracy-by-confidence table
(coverage / city ok / country ok / median km at p≥0.0, 0.5, 0.7). Useful flags:
`--fresh` (re-resolve, ignore cache), `--ipinfo-limit N` (smoke-test the IPinfo
pass), `--allow-empty` (don't abort if rDNS yields nothing).

---

## 6. Configuration (env vars)

Every input path is environment-overridable so the same package runs locally and
in the container with no code change (see `config.py`):

| Var | What |
|---|---|
| `DCGEO_DB` / `DCGEO_DATA` | state DB path / writable data dir |
| `DCGEO_PEERINGDB` | PeeringDB dump (`.json.bz2`) |
| `DCGEO_AIRPORTS` | OpenFlights `airports.dat` |
| `DCGEO_ATLAS` | default traceroute dump |
| `DCGEO_IPINFO` | IPinfo location dump (ground truth) |
| `DCGEO_GEONAMES` / `DCGEO_LOCODE` | optional phase-2 gazetteer sources (loaded only if present) |
| `DCGEO_ALL_AIRPORTS=1` | index every airport (higher recall, lower precision) |
| `DCGEO_LLM_MODEL` | LLM model for `--llm` (default `claude-opus-4-8`) |
| `ANTHROPIC_API_KEY` | required for `learn-rules --llm` |
| `ZDNS_CMD` / `ZDNS_NAMESERVERS` / `ZDNS_THREADS` / `ZDNS_RETRIES` | reverse-DNS resolver control |

The CLI also takes a global `--db PATH` to point at a different DB file.

---

## 7. HTTP API (`serve`)

```powershell
python -m dcgeo serve --port 8080      # needs: pip install fastapi uvicorn
# then:
curl localhost:8080/find/80.81.192.1
curl localhost:8080/health
```

The API is purely additive — the CLI works without FastAPI installed.

---

## 8. Container

```bash
cd dcgeo/dcgeo
docker build -t dcgeo .
# put peeringdb.json.bz2, airports.dat, traceroute.bz2, ipinfo.json.gz in ./dumps
docker compose run --rm dcgeo init
docker compose run --rm dcgeo learn csv /dumps/analyze_hops.csv
docker compose up dcgeo                 # HTTP API on :8080
```

---

## Typical end-to-end session

```powershell
python -m dcgeo init                                   # references + gazetteer
python -m dcgeo learn traceroutes DUMP.bz2 --limit 1e6 # corpus + rDNS
python -m dcgeo learn-rules                             # per-operator rules
python -m dcgeo bench --sample 30000                   # how good is DNS alone?
python -m dcgeo run --dump DUMP.bz2                    # full system vs IPinfo
python -m dcgeo find te0.fra03.example.net             # ask it something
```
