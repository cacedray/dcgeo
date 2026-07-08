# dcgeo — How It Works & What's Implemented

This document explains the **architecture** (how a verdict is produced) and the
**current implementation status** (what's built, what's reserved, what's next). If
you need to explain "where the project is right now," this is the page.

---

## 1. The problem, in one sentence

Take a traceroute hop — an **IP** and its **reverse-DNS name** — and place it at a
**city/metro with a calibrated confidence**. That city is the precondition for
naming the **datacenter** the hop sits in. Almost every datacenter is already known
(PeeringDB); the hard part is deciding *which one a given hop ends in*, from
scattered, noisy hints.

---

## 2. Data flow (the pipeline)

```
 traceroute dump ─▶ unique hop IPs ─▶ zDNS reverse-DNS ─▶ PTR hostnames
        │                                                       │
        ▼                                                       ▼
 ┌──────────────────────── STATE DB (SQLite, schema.sql) ───────────────────┐
 │  observation      every (ip, hostname) seen — the learning corpus + cache │
 │  ixp_prefix       PeeringDB peering-LAN ranges (BLOB keys → v4/v6 LPM)    │
 │  gazetteer        token → city/airport (facility cities + IATA + opt.)    │
 │  operator_rule    learned per-operator naming regex                       │
 │  ip_location      exact-IP IPinfo points (O(1) truth / anchor)            │
 │  prefix_location  IPinfo CIDR ranges (LPM)                                │
 │  facility         PeeringDB datacenters (the answer set)                  │
 └───────────────────────────────────────────────────────────────────────────┘
        │
        ▼          three independent signal extractors (signals.py)
   ┌─────────┐   ┌──────────────────────────────┐   ┌──────────┐
   │  IXP    │   │            DNS               │   │  IPinfo  │
   │ peering │   │ tokenize → gazetteer+decoders │   │ exact-IP │
   │ LAN LPM │   │ + learned operator rules      │   │ then CIDR│
   └────┬────┘   └───────────────┬──────────────┘   └────┬─────┘
        └──────────────┬─────────┴───────────────────────┘
                       ▼
              ┌──────────────────┐
              │  FUSION SCORER   │  group by city · noisy-OR · keep conflicts
              │   (scoring.py)   │
              └────────┬─────────┘
                       ▼
        { city, country, lat/lon, probability, radius_km,
          sources, conflicts, evidence }
```

**Key idea — every signal emits the same thing.** A `Candidate`
`(city, country, lat, lon, source, weight, detail)`. The scorer doesn't care which
signal produced it, so adding a new signal is just "write one `from_*` function."

> **IPinfo plays two roles.** In production (`find`/`serve`) it's a signal like any
> other. In the benchmark (`bench`/`run`) it is **held out as ground truth** and is
> *not* fed to the scorer — that's how accuracy is measured honestly.

---

## 3. The signals (`locate/signals.py`, `locate/__init__.py`)

| Signal | How it places a hop | Prior weight |
|---|---|---|
| **IXP** (`from_ixp`) | longest-prefix match of the IP against PeeringDB peering-LAN ranges → exchange metro. Works on hops **with no rDNS at all**. | `0.90` |
| **DNS** (`from_dns`) | tokenize the PTR name, resolve tokens via the gazetteer + pattern decoders + learned operator rules (see §4) | `0.25–0.85` per type |
| **IPinfo** (`from_ipinfo`) | exact-IP point lookup, else CIDR range LPM | `0.85` |
| **RTT** (`locate_trace`) | *contextual* — only exists inside a whole traceroute: light in fiber covers ~100 km per RTT-ms, so the delta to a confidently-located neighbour hop bounds where this hop can be. Impossible candidate cities are **vetoed** (weight ×0.25); cities that fit a measured pair (`city_rtt`, 14.7k pairs from 56M deltas) or sit within a tiny delta are **corroborated**. | veto ×0.25 / corroborate `0.60` |

The RTT check runs across anchors too — an anycast IP whose database
location says Brisbane while it answers 1 ms after a Frankfurt hop gets
vetoed by physics (measured: 39% of ≥200 km city pairs in the corpus have
physically impossible median deltas, i.e. one side is mislocated —
`experiment/RTT_CITY_FINDINGS.md`).

**From city to building** (`locate/facility.py`): once a city verdict
stands, its PeeringDB facilities are ranked with the same noisy-OR pattern —
hostname brand tokens (`eqx`→Equinix, weight 0.75, measured 79–84%
city-consistent in `experiment/DC_TOKEN_FINDINGS.md`), brand-gated facility
codes (`ny6`, 0.80; metro codes may cross city lines: Equinix NY6 is in
Secaucus), exchange↔building links (`ixfac`, 0.45), operator presence
(`netfac` via the network's website domain, 0.35), tenant-count prior
(≤0.25). Next week's BGP origin→facility data becomes one more signal
function here — nothing else changes.

---

## 4. The DNS signal in detail

### 4a. Tokenizer (`hostname/tokenize.py`) — over-generate, let the scorer decide
The hostname is lowercased, split on `.` then `-`, and `[a-z]+` runs are pulled into
**two tiers**:

- **`full`** — whole alpha labels (≥2 chars, minus interface/noise words like `ae`,
  `xe`, `net`, `com`). Looked up in the gazetteer **and** the decoders.
- **`windows`** — 4/5/6-char *heads* of runs longer than 6 chars (e.g. `bltmmd` out
  of `bltmmdch`). Fed **only** to the CLLI decoder — deliberately *not* the city/
  airport gazetteer, which would collide wildly (`aka` from `akamaitechnologies`).

The old conservative `tokenize()` is kept verbatim as the `legacy` benchmark
baseline. The `full` tier reproduces it; `windows` is the new, additive capability.

### 4b. Where a token resolves (the 8 DNS sources)

| Source | Meaning | Weight | Produced by |
|---|---|---|---|
| `operator_rule` | learned per-operator naming rule | 0.85 | `learn/rules.py` |
| `dns_clli` | 6-char CLLI code (`bstnma`→Boston, MA) | 0.80 | `hostname/decode.py` |
| `dns_locode` | UN/LOCODE 5-char (if dataset present) | 0.80 | `hostname/gazetteer.py` |
| `dns_airport` | IATA code of a facility city | 0.62 | `hostname/gazetteer.py` |
| `dns_city` | city-name word | 0.55 | `hostname/gazetteer.py` |
| `dns_metro` | IATA metro code (`lon`, `par`, `nyc`) | 0.48 | `hostname/decode.py` |
| `dns_region` | region/state code (`nsw`, `tas`) | 0.45 | `hostname/decode.py` |
| `dns_country` | bare 2-letter country code — consistency only | 0.25 | `hostname/decode.py` |

(`dns_airport_other` at 0.30 exists for the optional "all airports" mode.) Weights
under 0.5 (metro/region/country) **cannot place a hop on their own** — they only
matter when something else corroborates them.

### 4c. Operator rules (`learn/rules.py`) — the learned part
Group hosts by registered domain (`domains.py`), find the label + hint-type whose
decoding most often reproduces a confident anchor (IPinfo/IXP), store a regex, apply
it at high weight. A rule also **disambiguates** — e.g. a Telstra rule that knows
`tas` is the *state* Tasmania suppresses the spurious "Tashkent airport" reading.
Proposals come from the algorithmic miner **or** an LLM (`learn/llm.py` — Claude or local Ollama,
`claude-opus-4-8`); **both are validated against the anchors before storing.**

---

## 5. The fusion scorer (`locate/scoring.py`)

Combine agreeing evidence so confidence **compounds**, and surface disagreement
instead of hiding it.

1. **Group by place** — bucket candidates by normalized city (accent/punctuation-
   folded), or by country if they carry no city.
2. **One weight per source** — within a group, duplicate sources collapse to their
   max (two Frankfurt airport tokens count once).
3. **Noisy-OR within the group** — `p = 1 − ∏(1 − wᵢ)`, each `wᵢ` capped at 0.99.
   Independent agreement pushes toward 1.0.
   *Example:* operator rule (0.85) + airport token (0.62) →
   `1 − 0.15·0.38 = 0.943`.
4. **Country-consistency boost** — up to two `0.10` boosters from sources that agree
   on the *country* but aren't already in the winning city group (e.g. a bare `de`
   backing Frankfurt).
5. **Pick winner, keep conflicts** — highest-probability group wins; the next few
   are returned as `conflicts`. `radius_km` = 25 if an IXP/IPinfo anchor backs the
   verdict, else 50.

---

## 6. Module map (one folder per responsibility)

| Where | Responsibility | Status |
|---|---|---|
| `config.py` | every path + tunable, env-overridable | ✅ |
| `candidate.py` | the one data shape all signals emit | ✅ |
| `store/` (`db.py`, `schema.sql`) | SQLite state, v4/v6 longest-prefix match | ✅ |
| `ingest/dumps.py` | dump discovery + interactive picker | ✅ |
| `ingest/atlas.py` + `ingest/ptr.py` | Atlas parsing + zdns bulk reverse-DNS (in-package) | ✅ |
| `ingest/peeringdb.py` | build `facility`/`network`/`netfac`/`ixp_prefix` | ✅ |
| `ingest/ipinfo.py` | stream the IPinfo dump → `ip_location` | ✅ |
| `ingest/corpus.py` | `learn` bodies: CSV seeding + traceroute ingest | ✅ |
| `hostname/tokenize.py` | hostname → token tiers (full / windows) | ✅ |
| `hostname/gazetteer.py` | token → city/airport lookup (+ joined cities, opt. GeoNames/LOCODE) | ✅ |
| `hostname/decode.py` | pattern decoders (CLLI, region, metro, country) | ✅ |
| `hostname/places.py` | token → located Candidate (shared by signal + rules) | ✅ |
| `hostname/parts.py` | structural label meanings (interface/role/access/ASN/embedded IP) | ✅ |
| `hostname/explain.py` | the `explain` microscope (label-by-label reading) | ✅ |
| `learn/rules.py` | mine → validate → store → apply per-operator rules | ✅ |
| `learn/templates.py` | per-operator naming templates (hostname grammar) | ✅ |
| `learn/llm.py` | LLM proposers: Claude API + local Ollama, validated downstream | ✅ |
| `locate/signals.py` | the signal extractors (`from_ixp/from_dns/from_ipinfo`) | ✅ (3 of N) |
| `locate/scoring.py` | fusion scorer (noisy-OR, conflicts, deterministic ties) | ✅ |
| `report/run.py` | end-to-end `run` → long report + run_log | ✅ |
| `report/info.py` / `stats.py` / `bench.py` / `operator.py` | the reporting commands | ✅ |
| `cli.py` / `api.py` | command-line + FastAPI surface | ✅ |

---

## 7. Implementation status — what's done, what's next

### ✅ Phase 1 — foundation
Corpus DB, PeeringDB references, gazetteer, the IXP + DNS + IPinfo-seed signals, the
fusion scorer, and the CLI/API. The skeleton that everything plugs into.

### ✅ Phase 2 — DNS upgrade
The over-generating two-tier tokenizer + pattern decoders (CLLI, region/state, IATA
metro, country-code consistency), confidence-calibrated fusion weights, and the
`bench` command for honest A/B vs the old behaviour.

### ✅ Phase 3 — learning
AI-learned per-operator naming conventions: `learn-rules` with the algorithmic
miner and TWO `--llm` proposers (Claude API and a free local model via Ollama,
default `qwen3:8b`), all validated against the IXP/IPinfo anchors, stored in
`operator_rule`, applied at high weight in the DNS signal. Plus the structural
side: per-operator **naming templates** (`learn/templates.py`, shown by
`operator <domain>`) and the **`explain`** command that reads one hostname
label by label (geo + interface + role + ASN + embedded IP).

### ✅ 0.2.0 overhaul (2026-07)
One folder per responsibility (`store/ ingest/ hostname/ learn/ locate/
report/`), the package made self-contained (Atlas parsing + zdns calling moved
in — the Docker image can now learn), reports under `out/reports/` with
timestamped names + a `run_log` table, `info` and a deep `stats`, dump
discovery + picker (`dumps`, path-less `learn`/`run`), and a determinism fix:
scoring ties no longer depend on the process hash seed, so `bench` numbers
are reproducible run-to-run.

### ⛔ Phase 4 — IP-side signals & rigor (NOT yet implemented — the current frontier)
- **New signals:** BGP-origin → facility, neighbour /24 "borrow", RTT-based bounds.
  *(Priors `asn_facility=0.55` and `neighbor=0.45` are already reserved in
  `config.py`, but there are no `from_asn_facility` / `from_neighbor` extractors in
  `locate/signals.py` yet — they're placeholders.)*
- **Full IPinfo CIDR import** into `prefix_location` (today IPinfo truth is mainly
  exact-IP points seeded during ingest/run).
- **Destination / last-hop datacenter resolution** — going from city all the way to
  the specific PeeringDB `fac` (the original end goal).
- **Held-out train/test split** for rule evaluation (today rules are validated on
  the same anchors the bench draws from — low-capacity per-domain rules generalize,
  but a host-level split is the next rigor step).
- **Fuller CLLI / region gazetteers** — currently the main limiter on how many
  operators the rule miner can cover.

---

## 8. Where the project stands (the "current situation")

**Phases 1–3 are built and measured.** On the ~11.6M-traceroute dump, scored against
held-out IPinfo, the combined system locates **128,436 hops** (≈ +44% over the old
boolean pipeline's 89,354) **and** attaches a calibrated confidence to each:

| Confidence | Coverage | City ok | Country ok | Median error |
|---|---|---|---|---|
| `p ≥ 0.0` (all) | 20.0% | 70.1% | 80.6% | 8 km |
| `p ≥ 0.5` | 18.9% | 70.3% | 80.8% | 8 km |
| **`p ≥ 0.7`** | **8.1%** | **85.9%** | **93.2%** | **7 km** |

The probability is **honest**: raising the threshold trades coverage for precision
exactly as it should — that high-confidence tier is what would feed datacenter
selection. **Phase 4 (IP-side signals + evaluation rigor + datacenter-level
resolution) is the active work.**
