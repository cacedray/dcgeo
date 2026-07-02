# dcgeo — System & Scoring Overview

**Goal:** take a traceroute hop (an IP, and its reverse-DNS name) and place it at a
**city/metro with a calibrated confidence**, as the precondition for naming the
**datacenter** it sits in. Almost every datacenter is already known (PeeringDB);
the hard part is deciding *which one a hop ends in*. dcgeo turns scattered, noisy
hints into one scored verdict with evidence.

---

## 1. What the system looks like

```
 traceroute dump ──▶ unique hop IPs ──▶ zDNS reverse-DNS ──▶ PTR hostnames
        │                                                          │
        ▼                                                          ▼
 ┌──────────────────────────── STATE DB (SQLite) ───────────────────────────┐
 │  observation     every (ip, hostname) seen — the learning corpus         │
 │  ixp_prefix      PeeringDB peering-LAN ranges  (BLOB keys → IPv6 LPM)     │
 │  gazetteer       token → city/airport  (facility cities + IATA + opt.)    │
 │  operator_rule   learned per-operator naming regex                        │
 │  ip_location     exact-IP IPinfo points (O(1) truth/anchor)               │
 │  prefix_location IPinfo CIDR ranges (LPM)                                 │
 │  facility        PeeringDB datacenters (the answer set)                   │
 └──────────────────────────────────────────────────────────────────────────┘
        │
        ▼            three independent signal extractors
   ┌─────────┐   ┌──────────────────────────────┐   ┌──────────┐
   │  IXP    │   │            DNS               │   │  IPinfo  │
   │ peering │   │ tokenize → gazetteer+decoders │   │ exact-IP │
   │ LAN LPM │   │ + learned operator rules      │   │ then CIDR│
   └────┬────┘   └───────────────┬──────────────┘   └────┬─────┘
        └──────────────┬─────────┴───────────────────────┘
                       ▼
              ┌──────────────────┐
              │  FUSION SCORER   │  group by city · noisy-OR · conflicts
              └────────┬─────────┘
                       ▼
        { city, country, lat/lon, probability, radius_km,
          sources, conflicts, evidence }
```

> **IPinfo plays two roles.** In production (`find`/`serve`) it is a signal like
> any other. In the benchmark it is **held out as ground truth** and is *not* fed
> to the scorer — that's how we measure the DNS+IXP system honestly.

The whole thing is one Python package, run via
`python -m dcgeo {init, learn, learn-rules, find, run, bench, stats, serve}`,
with a Dockerfile/compose for the containerized service.

---

## 2. The three signals

| Signal | How it places a hop | Prior weight | Measured (vs IPinfo) |
|---|---|---|---|
| **IXP** | longest-prefix match of the IP against PeeringDB peering-LAN ranges → exchange metro. Reaches hops **with no rDNS at all**. | `0.90` | 96% country · 89% city · 14 km |
| **DNS** | tokenize the PTR name, resolve tokens via the gazetteer + pattern decoders + learned operator rules (see §3) | `0.25–0.85` per type | airport 66% city · peering 51% city |
| **IPinfo** | exact-IP point lookup, else CIDR range | `0.85` (or per-row) | (used as truth in eval) |

Each signal emits zero or more **Candidates** — `(city, country, lat, lon,
source, weight)`. New signals (BGP-origin→facility, neighbour /24 borrow, RTT)
plug in by emitting Candidates the same way; the scorer treats them uniformly.

---

## 3. What the DNS signal extracts (9 token sources)

The hostname is lowercased, split on `.` then `-`, and `[a-z]+` runs are pulled
out into two tiers: **full labels** (→ gazetteer + all decoders) and **4–6 char
window heads** of long runs (→ CLLI decoder only). Each surviving token can
resolve to one of:

| Source | Meaning | Weight |
|---|---|---|
| `operator_rule` | learned per-operator naming rule | 0.85 |
| `dns_clli` | 6-char CLLI code (`bstnma`→Boston, MA) | 0.80 |
| `dns_locode` | UN/LOCODE 5-char | 0.80 |
| `dns_airport` | IATA code of a facility city | 0.62 |
| `dns_city` | city-name word | 0.55 |
| `dns_metro` | IATA metro code (`lon`,`par`) | 0.48 |
| `dns_region` | region/state code (`nsw`,`tas`) | 0.45 |
| `dns_country` | bare country code — consistency only | 0.25 |

**Operator rules** are the smart part: group hosts by registered domain, find the
label + hint-type whose decoding most often reproduces a confident anchor
(IPinfo/IXP), store a regex, and apply it at high weight. *The miner (or an LLM)
proposes; the data validates.* A rule can also **disambiguate** — e.g. tell the
decoder that Telstra's `tas` is Tasmania, not Tashkent airport.

---

## 4. How the scoring works (fusion)

Goal: combine agreeing evidence so confidence **compounds**, while surfacing
disagreement instead of hiding it.

**Step 1 — group by place.** Candidates are bucketed by normalized city
(accent/punctuation-folded), or by country if they carry no city.

**Step 2 — one weight per source.** Within a group, duplicate sources collapse to
their max weight (two airport tokens for Frankfurt count once, not twice).

**Step 3 — noisy-OR within the group.** Independent sources combine so agreement
pushes toward 1.0:

```
p = 1 − ∏ (1 − wᵢ)        (each wᵢ capped at 0.99)
```

*Example — a Frankfurt hop with a learned operator rule (0.85) and an airport
token (0.62):*
```
p = 1 − (1−0.85)(1−0.62) = 1 − 0.15·0.38 = 0.943
```
Neither hint alone is conclusive; together they're 94% confident.

**Step 4 — country-consistency boost.** Sources that agree on the *country* but
aren't already in the winning city group (e.g. a bare `de` backing Frankfurt) add
up to **two** boosters of `0.10` into the noisy-OR. Coarse hints
(`metro`/`region`/`country`, all < 0.5) therefore only matter when something
corroborates them — they can't place a hop on their own.

**Step 5 — pick winner, keep conflicts.** Highest-probability group wins. The next
few groups are returned as `conflicts` so a Amsterdam-vs-Moscow split is visible,
not silently resolved. `radius_km` = 25 if an IXP/IPinfo anchor backs the verdict,
else 50.

**Output:**
```json
{
  "located": true,
  "city": "Frankfurt", "country": "DE",
  "probability": 0.943, "radius_km": 25,
  "sources": ["dns_airport", "operator_rule"],
  "conflicts": [{"city": "Amsterdam", "country": "NL", "probability": 0.55}],
  "evidence": [ ... per-token detail ... ]
}
```

---

## 5. Why calibration matters — measured accuracy by confidence

Same 11.6M-traceroute dump, scored against IPinfo as truth:

| Confidence | Coverage | City ok | Country ok | Median error |
|---|---|---|---|---|
| `p ≥ 0.0` (all) | 20.0% | 70.1% | 80.6% | 8 km |
| `p ≥ 0.5` | 18.9% | 70.3% | 80.8% | 8 km |
| **`p ≥ 0.7`** | **8.1%** | **85.9%** | **93.2%** | **7 km** |

The probability is **honest**: turning the threshold up trades coverage for
precision exactly as you'd want. That high-confidence tier is what feeds
datacenter selection. The new system locates **128,436** hops total
(≈ +44% over the old boolean pipeline's 89,354) *and* tells you how much to
trust each one.

---

## 6. Module map (one folder per responsibility)

| Where | Responsibility |
|---|---|
| `hostname/tokenize.py` | split hostname → token tiers (full / windows) |
| `hostname/decode.py` | pattern decoders (CLLI, region, metro, country) |
| `hostname/gazetteer.py` | lookup tables: facility cities (+ joined forms), IATA, optional GeoNames/LOCODE |
| `hostname/places.py` | token → located Candidate (shared by signal + rules) |
| `hostname/parts.py` + `explain.py` | structural meanings (interface/role/ASN/…) + the `explain` command |
| `learn/rules.py` | mine → validate → store → apply per-operator rules |
| `learn/templates.py` | per-operator naming templates (hostname grammar) |
| `learn/llm.py` | Aleph-style LLM proposers: Claude (`claude-opus-4-8`) + local Ollama (`qwen3:8b`) |
| `locate/signals.py` | the three signal extractors (`from_ixp/from_dns/from_ipinfo`) |
| `locate/scoring.py` | **fusion scorer** (noisy-OR, conflicts, deterministic ties) |
| `ingest/` | dump picker, Atlas parser, zdns PTR, PeeringDB, IPinfo, corpus |
| `store/` | SQLite schema + connection + LPM helpers |
| `report/` | `info` / `stats` / `bench` / `run` reports / `operator` cards |
| `cli.py` / `api.py` | command-line + FastAPI surface |
