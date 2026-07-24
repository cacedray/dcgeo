# dcgeo — how it works

The problem: take a traceroute hop — an **IP** and its **reverse-DNS name** —
and say where it is: the **city** first, then the **building** (PeeringDB
facility), with a calibrated confidence and the evidence that produced it.

## Pipeline

```
 traceroute dump ──▶ unique hop IPs ──▶ zdns reverse-DNS ──▶ PTR hostnames
        │                                                        │
        ▼                                                        ▼
 ┌──────────────── STATE DB (SQLite, store/schema.sql) ─────────────────────┐
 │ observation  every (ip,hostname) seen     facility     PeeringDB buildings│
 │ ixp_prefix   exchange peering LANs        gazetteer    token → place      │
 │ ip_location / prefix_location  IPinfo     operator_rule  learned naming   │
 │ prefix_origin  BGP prefix → origin ASN    city_rtt     measured RTT pairs │
 └───────────────────────────────────────────────────────────────────────────┘
        │
        ▼   locate/signals.py — every signal emits the same Candidate shape
   ┌─────────┐  ┌──────────────────┐  ┌──────────┐  ┌──────────────────┐
   │   IXP   │  │       DNS        │  │  IPinfo  │  │  RTT (in traces) │
   │ LAN LPM │  │ tokens + rules   │  │ IP, CIDR │  │ physics veto /   │
   │         │  │ via gazetteer    │  │          │  │ corroborate      │
   └────┬────┘  └────────┬─────────┘  └────┬─────┘  └────────┬─────────┘
        └────────────────┴─────────┬───────┴─────────────────┘
                                   ▼   locate/scoring.py
                  fusion: group by city · noisy-OR · keep conflicts
                                   ▼
              {city, country, probability, radius_km, evidence}
                                   ▼   locate/facility.py
              rank the city's facilities (brand · code · ixp ·
              netfac · bgp · org) → building list or [CERTAIN]
```

Two design rules keep it extensible:

- **Every signal emits `Candidate(city, country, lat, lon, source, weight,
  detail)`** — adding a signal is one `from_*` function, the scorer never
  changes.
- **IPinfo plays two roles**: a signal in production (`find`/`serve`), the
  held-out answer key in evaluation (`bench`/`run`) — accuracy is measured
  honestly.

## City signals

| signal | how it places a hop | weight |
|---|---|---|
| `ixp` | IP longest-prefix-matched into a PeeringDB exchange LAN → exchange metro; works without any rDNS | 0.90 |
| `ipinfo` | exact-IP point, else CIDR match | 0.85 |
| `dns` | tokenize the PTR name → gazetteer + decoders + learned rules (below) | 0.25–0.85 |
| `rtt` | only inside a whole trace (`locate_trace`): light in fiber ≈ 100 km per RTT-ms, so the delta to a confident neighbour hop bounds where this hop can be — impossible cities vetoed (weight ×0.25), fitting ones corroborated | 0.60 |

DNS token sources, strongest first (a token can be a whole label or a 4–6
char window; windows go only to the CLLI decoder):

| source | example | weight |
|---|---|---|
| `operator_rule` — learned per-operator rule | Telstra: `tas` = Tasmania | 0.85 |
| `dns_clli` — 6-char CLLI code | `bstnma` → Boston MA | 0.80 |
| `dns_locode` — UN/LOCODE | `usnyc` | 0.80 |
| `dns_airport` — IATA of a facility city | `fra` | 0.62 |
| `dns_city` — city name written out | `frankfurt` | 0.55 |
| `dns_metro` — IATA metro code | `lon`, `par` | 0.48 |
| `dns_region` — region/state code | `nsw` | 0.45 |
| `dns_country` — bare country code | `de` | 0.25 |

Weights < 0.5 can never place a hop alone — they only count as corroboration.

**Operator rules** (`learn/rules.py`): group hosts by registered domain, find
the label + hint type that most often reproduces a confident anchor
(IPinfo/IXP), store a regex, apply at 0.85. Proposers — the algorithmic
miner or an LLM (`learn/llm.py`, Claude / local Ollama) — are all validated
against the anchors before anything is stored.

## Facility signals (city → building)

Once a city verdict stands, `locate/facility.py` ranks that city's PeeringDB
facilities with the same noisy-OR pattern:

| signal | evidence | weight |
|---|---|---|
| `fac_code` | hostname carries the operator's facility code (`fr5`, `ny6`) — gated by brand or org presence | 0.80 |
| `fac_brand` | hostname names the building operator (`eqx` → Equinix) | 0.75 |
| `fac_org` | the hop operator's org OWNS the only org-owned facility in the city (sibling-ASN chain via PeeringDB org) | 0.70 |
| `fac_bgp` | the IP's BGP origin ASN (`prefix_origin`) has exactly one `netfac` presence in the city; `BGP_EXCLUDE_ASNS` bars hyperscalers + measured-wrong ASNs | 0.55 |
| `fac_ixp` | the IP's exchange is housed in this building (`ixfac`) | 0.45 |
| `fac_netfac` | hostname's operator lists presence here (`netfac`) | 0.35 |
| `fac_org_sib` / `fac_bgp_set` / `fac_org_set` | weaker variants: sibling presence, 2–3-way candidate sets | 0.25–0.35 |
| `fac_lone` | only listed facility in the city | 0.30 |

`[CERTAIN]` needs hard evidence — `fac_brand`/`fac_code`/`fac_ixp`;
presence-derived signals (`fac_bgp`, `fac_org`, …) rank but never certify.

## Fusion (`locate/scoring.py`)

1. **Group by place** — candidates bucketed by normalized city (country if
   no city).
2. **One weight per source** — duplicates within a group collapse to their max.
3. **Noisy-OR**: `p = 1 − ∏(1 − wᵢ)`, capped at 0.99 each. Agreement
   compounds: rule 0.85 + airport 0.62 → `1 − 0.15·0.38 = 0.943`.
4. **Country boost** — up to two +0.10 boosters from sources agreeing on the
   country only.
5. **Winner + conflicts** — best group wins, runners-up returned as
   `conflicts`, never hidden. `radius_km` 25 with an IXP/IPinfo anchor, else 50.

## Module map — where does X happen?

| file | responsibility |
|---|---|
| `cli.py` / `api.py` | argument parsing + dispatch / FastAPI wrapper |
| `config.py` | every path + tunable + the `PRIORS` weights |
| `candidate.py` | the `Candidate` dataclass all signals emit |
| `store/db.py`, `schema.sql` | SQLite connect, upserts, v4/v6 longest-prefix match |
| `ingest/dumps.py` | dump discovery + interactive picker |
| `ingest/fetch.py` | the ONE outgoing file: download atlas / peeringdb / bgp (+ ipinfo with a token) |
| `ingest/atlas.py` / `ptr.py` | Atlas dump parsing / zdns bulk reverse-DNS |
| `ingest/peeringdb.py` | facilities, networks, netfac, orgs, exchange LANs |
| `ingest/ipinfo.py` | IPinfo stream → `ip_location` |
| `ingest/corpus.py` | `learn csv` / `learn traceroutes` bodies |
| `ingest/rtt.py` / `bgp.py` | `learn rtt` → `city_rtt` / `learn bgp` → `prefix_origin` |
| `hostname/tokenize.py` | hostname → token tiers (full labels / windows) |
| `hostname/gazetteer.py` | token → city/airport tables (+ GeoNames/LOCODE) |
| `hostname/decode.py` | CLLI / region / metro / country decoders |
| `hostname/places.py` | token → located Candidate (shared by signal + rules) |
| `hostname/domains.py` / `parts.py` | registered domain / structural label meanings |
| `hostname/explain.py` | the `explain` microscope |
| `learn/rules.py` / `templates.py` / `llm.py` | rule mining + validation / naming templates / LLM proposers |
| `locate/signals.py` | `from_ixp` / `from_dns` / `from_ipinfo` |
| `locate/scoring.py` | the noisy-OR fusion |
| `locate/verdict.py` | `locate()` and RTT-checked `locate_trace()` |
| `locate/facility.py` | city → building ranking + certainty gate |
| `report/run.py` / `bench.py` | end-to-end evaluation / DNS-only benchmark |
| `report/indrun.py` | independent run: fresh DB + newest dumps → `run` pipeline |
| `report/trace.py` | the live `traceroute` command |
| `report/info.py` / `stats.py` / `operator.py` / `text.py` | panels, stats, operator cards, shared text helpers |

## Measured

City level, 11.6M-traceroute dump vs held-out IPinfo (`run`):

| threshold | coverage | city ok | country ok | median err |
|---|---|---|---|---|
| p ≥ 0.0 | 20.0% | 70.1% | 80.6% | 8 km |
| **p ≥ 0.7** | **8.1%** | **85.9%** | **93.2%** | **7 km** |

The probability is honest: raising the threshold trades coverage for
precision. IXP alone cross-checked against IPinfo: 96% country, 89% city,
14 km median. Building level (2026-07 dump): BGP origin + org chain give
**18,918 destinations** building-level evidence (was 84 with hostname
evidence alone) and **2,277 hops** a `[CERTAIN]` building — details in
`experiment/ASN_FACILITY_FINDINGS.md` and `experiment/ORG_FACILITY_FINDINGS.md`.

## Status

| version | shipped |
|---|---|
| 0.1–0.2 | corpus DB + references, IXP/DNS/IPinfo signals, noisy-OR fusion, CLI/API; two-tier tokenizer + CLLI/region/metro decoders; learned operator rules (miner + Claude/Ollama proposers, anchor-validated), templates, `explain`, deterministic `bench` |
| 0.3.0 | RTT: `learn rtt` (56M deltas → 14.7k city pairs), veto/corroborate in `locate_trace`; facility ranker (brand/code/ixp/netfac); live `traceroute` command |
| 0.4.0 | BGP: `learn bgp` → `prefix_origin` (RIS bview), `fac_bgp` signal + exclusion list |
| 0.5.0 | org chain: `fac_org`/`fac_org_sib`, org-gated `fac_code` |
| 0.6.0 | `indrun` (independent end-to-end run — fresh DB, newest of every dump, zero prior state) + `fetch` (all outgoing data collection in `ingest/fetch.py`, incl. bview→prefix_origin extraction ported into `ingest/bgp.py`) |

Open next (ranked in the BGP week plan):

- per-ASN / per-org **learned accuracies** instead of the flat 0.55 / 0.70 priors
- **cloud prefix → region feeds** (AWS/GCP/Azure publish their ranges) for the excluded hyperscalers
- **penultimate-hop transfer** — the last located hop vouches for the destination
- held-out train/test split for rule evaluation; fuller CLLI/region gazetteers
