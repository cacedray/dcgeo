# dcgeo — learning datacenter-geolocation engine (v1.0)

Answers **"where is this IP / hostname?"** — a city/metro verdict with a
calibrated probability and an evidence trail, then a ranked guess at the
**building** (PeeringDB facility). One Python package, one SQLite state file
(`dcgeo/data/dcgeo.db`): you **learn** data in, then **ask** questions.

v1.0 is the signal-frozen rewrite (`archive/experiment/md/REWRITE_PLAN.md`).
The unit of data is the **hop-in-a-trace**, not the unique IP: a dump is
parsed once into a CONTEXT file, and everything else — the unique-IP view,
the adjacency store, the neighbor signal, destinations — is a view over it.
Physics is probe-anchored (Phase R disks), unlocated hops inherit from single
adjacent anchors (`from_neighbor`), destinations get entry-edge + penultimate
transfer (M7), and **IPinfo never scores** — it lives in a separate truth DB,
enters only after prediction, and grades per epoch tier.

## Quick start

```powershell
# from dcgeo/
python -m dcgeo info                  # what's configured, what's reachable
python -m dcgeo init                  # build references (PeeringDB + gazetteer)
python -m dcgeo fetch                 # newest dumps + probe coords + gazetteer files
python -m dcgeo find 80.81.192.1      # scored verdict (+ "IPinfo says" comparison)
python -m dcgeo traceroute 1.1.1.1    # live trace -> hop cities -> datacenter
python -m dcgeo indrun                # fresh-world end-to-end eval -> report
```

Run `info` first and fix what it flags before running anything big. Global
flag (before the command): `--db PATH` points at a different state file, e.g.
`python -m dcgeo --db test.db bench`.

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
| `indrun` | independent run: **fresh DB + newest of every dump**, zero prior state → report |
| `bench [--legacy]` | DNS signal alone vs held-out truth, by confidence threshold |
| `stats [--json]` | corpus statistics |
| `serve` | HTTP API (`/find`, `/explain`, `/health`) |

## Pipeline

```
 traceroute dump ──▶ dcgeo-parse context ──▶ context file (tsv.gz, one per dump)
        │              per hop occurrence: trace_id, msm, prb, dst, reached,
        │                                  hop, ip, min_rtt, n_replies, mpls
        │                       │
        │                       ▼ dcgeo-parse edges (deterministic TSVs)
        │              adjacency store: edge (SIGNED delta p10/med/p90 per
        │              directed pair, probes, hop gaps, MPLS) + node
        │              (appearances, probes, PTR, disks, skeleton flag)
        ▼
 zdns reverse-DNS (rcode kept + one retry pass) ──▶ PTR hostnames
        │
        ▼
 ┌──────────────── STATE DB (SQLite, store/schema.sql) ─────────────────────┐
 │ observation  every (ip,hostname,rcode)     facility     PeeringDB bldgs  │
 │ ixp_prefix   exchange peering LANs         gazetteer    token → place    │
 │ edge / node  the derived adjacency store   operator_rule learned naming  │
 │ prefix_origin BGP prefix → origin ASN      rule_anchor  leakage control  │
 │ city_rtt     measured RTT pairs            token_block  measured poison  │
 └───────────────────────────────────────────────────────────────────────────┘
        │                                  ┌──────────────────────────────┐
        ▼   locate/signals.py              │ TRUTH DB (separate file!)    │
   ┌─────────┐ ┌───────────┐ ┌──────────┐  │ truth_ip per EPOCH (IPinfo   │
   │   IXP   │ │    DNS    │ │ PHYSICS  │  │ 2026-05-20, 2026-07-23, …)   │
   │ LAN LPM │ │ tokens +  │ │ disk +   │  │ loaded AFTER scoring; grades │
   │         │ │ rules     │ │ neighbor │  │ + display-only comparisons;  │
   └────┬────┘ └─────┬─────┘ └────┬─────┘  │ locate/ cannot import it     │
        └────────────┴─────┬──────┘        └──────────────────────────────┘
                           ▼   locate/scoring.py (fusion v2)
          group by PLACE GEOMETRY (≤25 km merge) · one vote per TOKEN ·
          noisy-OR · disk veto · granularity (city|metro|region|country)
                           ▼
     {city, country, probability, p_cal, granularity, radius_km, evidence}
                           ▼   locate/facility.py
          rank the city's facilities (brand · code · ixp · netfac ·
          bgp · org) → building list or [CERTAIN]
```

Design rules:

- **Every signal emits `Candidate(city, country, lat, lon, source, weight,
  detail, token, granularity)`** — adding a signal is one `from_*` function.
  The `token` says WHICH hostname token produced the reading, so fusion can
  refuse to double-count one token read two ways; `token="physics"` makes
  the two RTT-derived signals (disk, neighbor) one evidence unit.
- **IPinfo never scores.** It lives in a physically separate truth DB
  (`store/truth.py`), keyed by epoch, opened only by the grading stage and
  by `find`/`serve` for a display-only "IPinfo says" line. No production
  verdict contains an `ipinfo` source.
- **First-generation rule**: anchors are always rDNS/IXP-grade. Inherited
  verdicts (neighbor, penultimate) are output, never input — per-generation
  accuracy decays ×~0.83 and must not self-confirm.

## City signals

| signal | how it places a hop | weight |
|---|---|---|
| `ixp` | IP longest-prefix-matched into a PeeringDB exchange LAN → exchange metro; works without any rDNS | 0.90 |
| `dns` | tokenize the PTR name → gazetteer + decoders + learned rules (below) | 0.25–0.85 |
| `neighbor` | M3: the hop is adjacent (in-trace) to anchors of exactly ONE distinct city, with the edge table's \|delta median\| ≤ 1 ms → inherit that metro. ≥2 distinct adjacent anchor cities = the **ambiguity/backbone flag**, and nothing is inherited (triangulation is falsified — accuracy FALLS with more anchors). Measured 60.4% within 40 km at the operating point | 0.45 |
| `disk` | Phase R: every RTT is measured from a PROBE with known coordinates; light in fiber ≈ 100 km/ms, so the hop lies inside a disk around the probe (93.9% raw validity, ~98–99% net of anycast). The tightest sound disk vetoes impossible candidates, names the nearest city when ≤100 km, and mutually-inconsistent disks flag anycast | 0.50 |
| `penultimate` | M7, destinations only: the heaviest entry edge with \|delta median\| ≤ 10 ms transfers its (signal-grade) city to the destination | 0.60 |
| `rtt` | inside a live trace: a candidate whose measured city-pair delta fits gains corroboration. The old \|ΔRTT\| **distance-veto is deleted** — measured firing against the TRUE city 25.4% of the time (54% beyond 5000 km) | 0.60 |

DNS token sources, strongest first (digits stay attached — `fra1` is seen
as both `fra1` and `fra`; 4–6-char windows at every offset go only to the
CLLI decoder; 2-letter country codes only from whole labels):

| source | example | weight |
|---|---|---|
| `operator_rule` — learned per-operator rule | Telstra: `tas` = Tasmania | 0.85 |
| `dns_clli` — 6-char CLLI code | `bstnma` → Boston MA | 0.80 |
| `dns_locode` — UN/LOCODE (with coordinates) | `usnyc` | 0.80 |
| `dns_airport` — IATA of a facility city | `fra` | 0.62 |
| `dns_city` — city name (facility cities + GeoNames cities15000) | `frankfurt` | 0.55 |
| `dns_metro` — IATA metro code | `lon`, `par` | 0.48 |
| `dns_region` — region/state code | `nsw` | 0.45 |
| `dns_country` — bare country code, whole label only | `de` | 0.25 |

Weights < 0.5 can never place a hop alone — they only corroborate. Token
collisions are handled by MEASURED policy: the most populous reading keeps
its weight, others are scaled ×0.6; tokens whose verdicts contradict
co-hostname anchors >80% of the time land in `token_block` (the `fab` →
Farnborough class) — a measured list, not a hand-curated one.

**Operator rules** (`learn/rules.py`): group hosts by registered domain,
find the label + hint type that reproduces the anchors, store a regex.
v1.0 accounting: anchors come from the truth DB **epoch-tagged**; with two
epochs the stored accuracy is a real **holdout** number (mine on T, validate
on T+Δ), every anchor IP lands in `rule_anchor`, and grading excludes those
IPs from rule-bearing combos (the leakage rule, in code).

## Facility signals (city → building)

Once a city verdict stands, `locate/facility.py` ranks that city's PeeringDB
facilities with the same noisy-OR pattern:

| signal | evidence | weight |
|---|---|---|
| `fac_code` | hostname carries the operator's facility code (`fr5`, `ny6`) — gated by brand or org presence. **Scores but no longer certifies** (M5: shipped with certainty power on zero validated cases) | 0.80 |
| `fac_brand` | hostname names the building operator (`eqx` → Equinix) | 0.75 |
| `fac_org` | the hop operator's org OWNS the only org-owned facility in the city | 0.70 |
| `fac_bgp` | the IP's BGP origin ASN has exactly one `netfac` presence in the city. The vote is UNTRUNCATED over all peers of two collectors; `BGP_EXCLUDE_ASNS` = the holdout-validated {13194, 13649} + hyperscaler prior | 0.55 |
| `fac_ixp` | the IP's exchange is housed in this building (`ixfac`) | 0.45 |
| `fac_netfac` | hostname's operator lists presence here | 0.35 |
| `fac_org_sib` / `fac_bgp_set` / `fac_org_set` | weaker variants | 0.25–0.35 |
| `fac_lone` | only listed facility in the city | 0.30 |

`[CERTAIN]` needs `fac_brand` or `fac_ixp` plus score + margin; `fac_code`
regains certainty power only after a measured precision on ≥100
independently-anchored cases exists.

## Fusion v2 (`locate/scoring.py`)

1. **Group by place GEOMETRY** — candidates within 25 km are one place
   ("Frankfurt" + "Frankfurt am Main" reinforce, never compete); coordless
   candidates attach by name subset; country-only per country.
2. **One vote per TOKEN** — `fra` read as an airport code AND matched by a
   rule is ONE observation (the measured triple-count is dead). Token-less
   evidence votes per source; disk+neighbor share the `physics` unit.
3. **Noisy-OR**: `p = 1 − ∏(1 − wᵢ)`, capped at 0.99 each.
4. **Country boost** — up to two +0.10 boosters from agreeing sources.
5. **Disk veto** — candidates outside the tightest sound probe disk are
   zeroed (kept visible in the trail).
6. **Winner + conflicts + granularity** — best group wins; the verdict says
   what KIND of claim it makes (city/metro/region/country) so grading can
   grade it at that level. `p_cal` = isotonic calibration fitted on the
   mining epoch's graded outcomes.

The pre-rewrite scorer survives verbatim as `DCGEO_FUSION=v1` — it exists so
harness v2 could prove it reproduces the audited numbers exactly (76.0/77.5
on the Jan artifacts) before behavior changed.

## Grading (harness v2, `report/grade.py` + `report/run.py`)

Score everything blind → open the truth DB → grade:

- **funnel first**: slots → replied → public → PTR → signal → placed →
  graded → correct; per-IP and per-occurrence side by side;
- every verdict graded **at its own granularity** (region vs region,
  country-only included — 40k verdicts stopped being dropped);
- **exact AND ≤40 km metro credit** side by side; PR curve over thresholds;
- **truth tiers, never blended**: epoch T+Δ (primary), epoch T, and the
  IPinfo-independent IXP-LAN tier (the DNS side re-scored alone);
- the **bulk-default detector**: a truth cell is an artifact only with all
  three signatures — mass + the operator names ≥5 cities + ≥60% of
  confident verdicts contradict the cell (catches tfbnw→Ashburn exactly,
  spares honest single-metro operators — both measured);
- per-combo calibration table (claimed vs delivered), leakage-controlled
  numbers, manifest (dump ids, truth epochs, resolver stats, cache ages)
  in `run_log`.

## Command detail

**`fetch`** — all outgoing data-collection calls live in **one file**,
`ingest/fetch.py`. Downloads land in `dcgeo/data/dumps/`; files already
present anywhere in the dump dirs are never re-downloaded. `bgp` downloads
the RIS `latest-bview.gz` and extracts the prefix→origin table UNTRUNCATED
(all peers vote, sanity-checked against known prefixes) — `DCGEO_RIS_RRC=rrc01`
fetches a second collector under its own name, and `learn bgp "a.csv.gz;b.csv.gz"`
merges the two (cross-collector origin mismatch ⇒ contested, the unanimity
gate skips it). `probes` fetches the RIPE probe-coordinates archive (Phase R
disks stay off without it). **ipinfo is manual for now** unless `IPINFO_TOKEN`
(or a full `DCGEO_IPINFO_URL`) is set.

**`learn`** — `--limit N` (0 = whole dump), `--no-resolve` (store bare hop
IPs), `--reresolve` (re-resolve every IP, default is only those without a
hostname). `rtt`/`bgp` default to the checked-in reference tables in
`data/`. Reverse-DNS runs through **zdns** (Docker image `zdns-bp`, see
`zdns/README.md`); *"zdns returned 0 hostnames"* = Docker down or image
missing — bare IPs are stored, re-run `learn` later to fill them in.

**`learn-rules`** — stores per operator the geo **rule** (validated on ≥5
anchored hosts, accuracy ≥ `--min-acc 0.7`) and the naming **templates**
(≥50 hostnames). `--min-hosts 20` sets the anchored hosts needed to mine an
operator. `--llm claude` needs `pip install anthropic` + `ANTHROPIC_API_KEY`;
`--llm ollama` needs Ollama + `ollama pull qwen3:8b`. Proposals are validated
against anchors **before** storing — a weak proposer costs recall, never
correctness.

**`find`** returns JSON: `city/country/probability/radius_km`, `sources`,
per-source `evidence`, runner-up `conflicts`, and `fusion.formula` (the exact
noisy-OR arithmetic). `probability` is the number to threshold on.

**`explain`** reads a hostname per label: geo readings, interface type
(`ae` = aggregated bundle), router role (`ear` = edge aggregation),
access/assignment (`dsl`, `static`), services, AS references, embedded IPs —
then the fused verdict. `--ip A.B.C.D` adds IXP and embedded-own-IP checks;
`--llm` adds a local-model gloss; `--json` for machine output.

**`run`** — context-parse → resolve (rcode + retry) → load truth EPOCHS into
the separate truth DB → mine rules on the older epoch + measured poison kill
→ Phase R probe screen + disks → **score blind** → grade per truth tier →
report in `dcgeo/out/reports/run_<dump>_<timestamp>.txt` (+ numeric `.json`,
+ verdicts file in `out/verdicts/`, + full manifest in `run_log`). Flags:
`--ipinfo-t` (the OLDER truth epoch — without it mining is same-epoch and
flagged), `--sweep`, `--anchor-min-prob`, `--no-neighbors`, `--no-disks`,
`--probes`, `--no-context`, `--fresh`, `--ipinfo-limit N` (stamped PARTIAL),
`--allow-empty`, `--min-hosts`, `--min-acc`.

**`indrun`** = `run` with **nothing carried over**: a fresh state DB
(`data/indrun_<stamp>.db`, refused if it already holds state), the **newest
discovered dump of each kind** (`--dump/--peeringdb/--ipinfo/--bgp` to
override), references + BGP origins built into it, rules mined from this dump
only, and **reverse-DNS always resolved live**. Measured RTT pairs are prior
knowledge and stay out unless `--rtt`. The DB is kept, so the run's world
stays queryable: `python -m dcgeo --db data\indrun_<stamp>.db stats`.

**`bench`** is deterministic (same numbers every run); truth lives in the
separate truth DB and is never fed to the scorer. `--legacy` A/Bs against the
first-generation tokenizer.

## Environment variables

| Var | What |
|---|---|
| `DCGEO_DB` / `DCGEO_DATA` / `DCGEO_OUT` | state DB / data dir / reports+cache dir |
| `DCGEO_PEERINGDB` / `DCGEO_AIRPORTS` / `DCGEO_ATLAS` / `DCGEO_IPINFO` | input dump paths |
| `DCGEO_DUMP_DIRS` | extra dirs for the dump picker (`;`-separated) |
| `DCGEO_RTT_PAIRS` / `DCGEO_RTT_CALIB` | inputs for `learn rtt` |
| `DCGEO_BGP_ORIGINS` / `DCGEO_BGP_EXCLUDE` | input for `learn bgp` / ASNs barred from fac_bgp |
| `DCGEO_RIS_RRC` | RIS collector for `fetch bgp` (default `rrc00`) |
| `DCGEO_PARSE_CMD` / `DCGEO_IPINFO_CMD` / `DCGEO_CONTEXT_CMD` / `DCGEO_EDGES_CMD` | override how the compiled helpers are invoked (see `dcgeo-parse/`) |
| `IPINFO_TOKEN` / `DCGEO_IPINFO_URL` | enable `fetch ipinfo` |
| `DCGEO_GEONAMES` / `DCGEO_LOCODE` / `DCGEO_ALL_AIRPORTS` | gazetteer vocabularies |
| `DCGEO_TRUTH` / `DCGEO_CONTEXT` | truth-DB path / context-file dir |
| `DCGEO_PROBES` | RIPE probe-coordinates archive (Phase R) |
| `DCGEO_FUSION` | `v2` (default) or `v1` — the frozen pre-rewrite scorer, for reproduction only |
| `DCGEO_NEIGHBOR_DELTA` / `DCGEO_PENULT_DELTA` / `DCGEO_DISK_SLACK_KM` / `DCGEO_METRO_KM` … | the measured v1.0 gates (see `core/config.py`) |
| `DCGEO_LLM_MODEL` / `ANTHROPIC_API_KEY` | Claude proposer |
| `DCGEO_OLLAMA_URL` / `DCGEO_OLLAMA_MODEL` | local LLM (defaults `localhost:11434` / `qwen3:8b`) |
| `ZDNS_CMD` / `ZDNS_NAMESERVERS` / `ZDNS_THREADS` / `ZDNS_RETRIES` | reverse-DNS resolver |

## The package — where does X happen?

```
dcgeo/
  core/       config.py     every path + tunable + the PRIORS weights + v1.0 gates
              candidate.py  the one data shape all signals emit
  interface/  cli.py        command parsing + dispatch (no logic)
              api.py        HTTP wrapper (FastAPI)
  store/ ingest/ hostname/ learn/ locate/ report/
```

| file | responsibility |
|---|---|
| `store/db.py`, `schema.sql` | SQLite connect (per-connection caches), v4/v6 LPM |
| `store/graph.py` | context TSVs → edge/node tables + skeleton flag + checksums |
| `store/truth.py` | the separate truth DB (epochs; grades, never scores) |
| `ingest/dumps.py` | dump discovery (newest **by name-date**) + picker |
| `ingest/fetch.py` | the ONE outgoing file: atlas / peeringdb / bgp / probes / gazetteer / ipinfo |
| `ingest/atlas.py` | context files (build/read), adjacency TSVs, unique-IP views |
| `ingest/ptr.py` | zdns bulk reverse-DNS with rcode + retry pass |
| `ingest/peeringdb.py` | facilities, networks, netfac, orgs, exchange LANs |
| `ingest/ipinfo.py` | IPinfo stream → truth DB epochs |
| `ingest/probes.py` | Phase R: probe coords, Trust-But-Verify screen, per-node disks, anycast suspects |
| `ingest/corpus.py` / `rtt.py` / `bgp.py` | `learn csv/traceroutes` / `learn rtt` / `learn bgp` |
| `hostname/tokenize.py` | hostname → tokens (digits kept, whole-label set, offset windows) |
| `hostname/gazetteer.py` | token → place tables (facility cities + GeoNames + LOCODE, collision policy) |
| `hostname/decode.py` | CLLI / region / metro / country decoders (whole-label gate) |
| `hostname/places.py` | token → located Candidates + the measured `token_block` |
| `learn/rules.py` / `templates.py` / `llm.py` | epoch-tagged rule mining + holdout validation / templates / LLM proposers |
| `learn/poison.py` / `calibrate.py` | measured poison-token kill / isotonic calibration (PAV) |
| `locate/signals.py` | `from_ixp` / `from_dns` / `from_disk` / neighbor candidates |
| `locate/scoring.py` | fusion v2 (+ the frozen v1) |
| `locate/verdict.py` | `locate()`, live `locate_trace()`, city coords, disks |
| `locate/trace_batch.py` | the whole-dump batch scorer: pass-1 anchors + neighbor pass + verdicts file |
| `locate/facility.py` | city → building ranking + certainty gate (M5) |
| `report/run.py` / `grade.py` | harness v2 orchestration / grading primitives |
| `report/destinations.py` | M7: entry edges, penultimate transfer, building handoff |
| `report/indrun.py` / `bench.py` | independent fresh-world run / DNS-only benchmark |
| `report/trace.py` / `info.py` / `stats.py` / `operator.py` / `text.py` | live traceroute, panels, stats, operator cards, text helpers |

Tests are stdlib-only: `python tests/test_v1.py` (or
`python -m unittest discover -s tests`).

## Measured (v1.0 harness, Jul-23 dump — see `out/reports/` for full runs)

On the 20k-trace smoke slice (cached resolution, truth epochs 05-20 → 07-23
held out, fusion v2): p≥0.7 **83.9% exact / 88.7% ≤40 km** (bulk-controlled
84.7%), median error 4 km, 58.5% of unique IPs placed (48.6% city-granular),
neighbor-only tier 71.5% name-ok / 77.0% ≤40 km, destinations 33.6% placed
(vs 0.4% before). Full-dump numbers live in the run report generated by
`report/run.py` — every number reproducible from the manifest.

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

## Status

| version | shipped |
|---|---|
| 0.1–0.2 | corpus DB + references, IXP/DNS/IPinfo signals, noisy-OR fusion, CLI/API; two-tier tokenizer + decoders; learned operator rules, templates, `explain`, `bench` |
| 0.3.0 | RTT: `learn rtt`, veto/corroborate in `locate_trace`; facility ranker; live `traceroute` |
| 0.4.0 | BGP: `learn bgp` → `prefix_origin`, `fac_bgp` + exclusion list |
| 0.5.0 | org chain: `fac_org`/`fac_org_sib`, org-gated `fac_code` |
| 0.6.0 | `indrun` + `fetch` |
| **1.0.0** | the signal-frozen rewrite (`archive/experiment/md/REWRITE_PLAN.md`): context files + adjacency store (M1) · truth DB + harness v2 (M2) · `from_neighbor` + ambiguity flag (M3) · vocabulary/fusion/calibration (M4) · facility repairs (M5) · plumbing (M6) · destinations (M7) · probe disks (Phase R). Delta-veto deleted, `from_ipinfo` deleted, hop-in-a-trace everywhere. |

The data sources themselves: [../docs/INTERNET_MEASUREMENT.md](../docs/INTERNET_MEASUREMENT.md).
