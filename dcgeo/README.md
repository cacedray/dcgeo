# dcgeo — learning datacenter-geolocation engine

A fresh, self-contained rebuild of the dcgeo pipeline as a **system** you run and
talk to, not a batch of scripts. It does two things:

- **learn** — dump millions of traceroutes (or the already-analyzed CSVs) into a
  persistent corpus + reference tables. More data ⇒ better answers.
- **find** — ask *"where is this IP / hostname?"* and get a **scored verdict**
  with an evidence trail, by fusing every available signal.

All state lives in one SQLite file (`data/dcgeo.db`), so the container restarts
instantly. Nothing in the parent project is modified; this folder is standalone.

## Quick start (local, no dependencies)

```bash
cd dcgeo
python -m dcgeo init                 # build references (PeeringDB) + gazetteer
python -m dcgeo learn csv            # seed from out/analyze_hops.csv etc.
python -m dcgeo learn traceroutes DUMP.bz2   # raw dump: parse + zdns rDNS, accumulate
python -m dcgeo find 80.81.192.1     # scored location for an IP
python -m dcgeo find te0.fra03.example.net   # ... or a hostname
python -m dcgeo stats                # what the corpus holds
```

`learn traceroutes` reverse-resolves new hop IPs with the **same zdns Docker
resolver** the old pipeline uses (`atlas_tokenize.resolve_ptr_zdns`, image
`zdns-bp`, override with `ZDNS_CMD` / `ZDNS_NAMESERVERS`). The corpus DB is the
resolution cache: re-feeding a dump only resolves IPs that still lack a hostname,
so repeated ingests stay cheap. Flags: `--no-resolve` (store bare IPs only),
`--reresolve` (re-resolve every hop IP even if already known — PTRs change).

`find` prints JSON like:

```json
{
  "located": true, "city": "Frankfurt", "country": "DE",
  "probability": 0.985, "radius_km": 25,
  "sources": ["dns_airport", "ipinfo", "ixp"],
  "conflicts": [],
  "evidence": [{"source": "ixp", "city": "Frankfurt", "detail": "DE-CIX Frankfurt"}, ...]
}
```

## Head-to-head vs the old pipeline (one command each)

`dcgeo run` is the standalone analogue of `analyze.py`: it ingests a raw Atlas
dump, resolves PTRs with the **same zdns resolver** the old system uses, looks up
the **same IPinfo dump** as held-out ground truth, mines per-operator rules, and
prints accuracy-by-confidence. Run both on the same dump, in two terminals:

```powershell
# OLD system (PeeringDB + IPinfo unchanged → just point it at the new dump)
python analyze.py 0 --dump C:\path\traceroute_NEW.bz2

# NEW system (auto-builds references on a fresh DB; same IPinfo as ground truth)
python -m dcgeo run --dump C:\path\traceroute_NEW.bz2
```

Compare `out/analyze_report.txt` (old) with `dcgeo/out/run_report.txt` (new). The
new report adds the dimension the old one can't: **accuracy at each confidence
threshold** (p≥0.0 / 0.5 / 0.7) — coverage, city %, country %, median km.

Notes:
- IPinfo is **held out** in the new eval (used as truth, never as a signal), so
  the comparison is apples-to-apples on geolocation logic.
- Both resolve via zdns independently (~2× DNS load if truly simultaneous). To
  avoid that, start one first; the other reuses no shared cache, so staggering by
  a few minutes lets DNS caches warm. Each system caches its own resolution
  (`dcgeo/out/run_resolved.<limit>.csv`), so re-runs are fast.
- A fresh DB isn't required (the IPinfo truth is refreshed each run), but
  `Remove-Item dcgeo\data\dcgeo.db*` gives the cleanest slate.

## Container

```bash
cd dcgeo/dcgeo
docker build -t dcgeo .
# put peeringdb.json.bz2, airports.dat, traceroute.bz2, ipinfo.json.gz in ./dumps
docker compose run --rm dcgeo init
docker compose run --rm dcgeo learn csv /dumps/analyze_hops.csv
docker compose up dcgeo                 # HTTP API on :8080
curl localhost:8080/find/80.81.192.1
```

## Configuration

Every input path is environment-overridable (see `config.py`):
`DCGEO_DB`, `DCGEO_DATA`, `DCGEO_PEERINGDB`, `DCGEO_AIRPORTS`, `DCGEO_ATLAS`,
`DCGEO_IPINFO`.

## How a verdict is produced

```
IP/host ─▶ signals ─▶ fusion scorer ─▶ {city, country, probability, radius, evidence}
            │
            ├─ ixp         IP ∈ PeeringDB IXP peering-LAN  (metro, ~0.90)
            ├─ ipinfo      IP ∈ known prefix / seeded /32   (~0.85)
            └─ dns         hostname tokens ∈ gazetteer       (city ~0.50, airport ~0.60)
```

Signals are grouped by city and combined with noisy-OR, so **agreement compounds
confidence** and disagreements surface as `conflicts`. Per-signal weights
(`config.PRIORS`) are calibrated from the IPinfo cross-check measured on the
existing data (IXP country 96 % / city 89 %, airport city 64 %, peering city 50 %).

## Measuring quality

`bench` evaluates the DNS signal *in isolation* against the seeded IPinfo
locations (IPinfo is excluded from the verdict, so it's honest), reporting
accuracy at confidence thresholds:

```bash
python -m dcgeo bench --sample 30000            # phase-2
python -m dcgeo bench --sample 30000 --legacy   # phase-1 behaviour, same DB
```

Measured on the 11.7M-traceroute corpus (DNS only, vs IPinfo, 30k sample):

| metric (p≥0.0) | phase-1 | phase-2 |
| --- | --- | --- |
| coverage | 42.3% | **47.1%** |
| city accuracy | 61.8% | **64.1%** |
| country accuracy | 73.1% | **75.2%** |
| high-confidence tier (p≥0.7) | ~none | **94.2% country / 74.6% city** |

On hosts both phases locate, phase-2 ties/beats phase-1 with ~0% regressions;
the new hosts phase-2 adds (CLLI codes, corroborated metro/region) are ~73% city
/ 86% country. Coarse hints (metro/region/country) score below 0.5 on their own,
so they only count when corroborated.

Optional, off by default (set the env var / drop the file in `data/`):
`DCGEO_ALL_AIRPORTS=1` (every airport, higher recall / lower precision),
`DCGEO_GEONAMES` (population-ranked cities), `DCGEO_LOCODE` (UN/LOCODE).

## Per-operator naming rules (phase 3)

Operators name interfaces consistently *within* their domain. `learn-rules` mines
one rule per operator (which label holds the geo hint + its type), **validates it
against the IPinfo/IXP anchors**, and stores the survivors in `operator_rule`. A
learned rule fires at high weight in the DNS signal and *disambiguates* (a Telstra
rule that knows `tas` is a state suppresses the spurious IATA "Tashkent" reading).

```bash
python -m dcgeo learn-rules                 # algorithmic miner (no API needed)
python -m dcgeo learn-rules --llm           # Claude proposes; the data validates
```

The `--llm` proposer (`llm.py`, Aleph-style) groups a sample of each operator's
PTRs, asks `claude-opus-4-8` for the naming taxonomy + a regex + the hint type,
then validates every proposal against the anchors before storing it. It needs
`pip install anthropic` and `ANTHROPIC_API_KEY`; the algorithmic miner is the
always-available fallback. **The model proposes, the data decides.**

Measured effect (DNS-only bench, 30k): rules don't add raw coverage — they
promote operator-validated answers into the high-confidence band. The p≥0.7 tier
grew from 1.3% → **10.3%** coverage at **83% city / 91% country**. (In-sample:
rules are validated on the same anchors the bench draws from; a per-domain rule is
low-capacity so it generalizes, but a held-out host split is the next rigor step.)

## Roadmap (additive)

1. **foundation** ✅ — corpus DB, references, IXP + DNS + IPinfo-seed signals, fusion, CLI/API
2. **dns upgrade** ✅ — over-generating tokenizer + decoders (CLLI, region/state,
   IATA metro, country-code consistency), confidence-calibrated fusion, `bench`
3. **learning** ✅ — AI-learned per-operator naming conventions (`learn-rules`,
   `--llm` proposer + algorithmic miner), validated against the IXP/IPinfo anchors,
   stored in `operator_rule` and applied at high weight
4. **ip-side** — BGP-origin→facility, neighbour /24 borrow, RTT; full IPinfo CIDR
   import; destination/last-hop datacenter (`fac`) resolution. Also: held-out
   train/test split for rule eval, and a fuller CLLI/region gazetteer (the main
   limiter on how many operators the miner can cover today)
