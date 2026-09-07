# v2dcgeo — the bootstrap rewrite (lock loop + dialects)

`dcgeo/` (v1.0) stays the frozen, running system. This package **imports** it
and never edits it. What changes is the **order**, not the signals: lock what
physics + strong naming make undeniable, mine per-operator dialects from those
locks, then let weaker names attach — instead of v1's one-shot noisy-OR after
rules mined from IPinfo.

Origin: the 2026-08-17 home campaign
(`experiment/md/VANTAGE_CAMPAIGN_FINDINGS.md`) — the v1 brain read
`de-kas01a-….kas.unity-media.net` as **Kas, Sudan** at 16 ms from Kassel,
because tokens were scored in isolation against a closed lexicon, physics
had no veto for IPs outside the Atlas census, and a contradiction never
became a rule. Design notes: `experiment/md/BOOTSTRAP_PIPELINE_THINKING.md`.

## The pipeline

```
parse (dcgeo-parse context)          v1 machinery, unchanged
  └─ Pass 0   instruments, no cities: path-union graph (nodes/edges +
              appearance counts), probe PATH DISKS (100 km/ms × min RTT
              around the probe — even for IPs no census knew), PTR with
              status, IXP LPM candidate, BGP origin (parked for facility)
  └─ Pass 1   LOCK = class + disk + T floor  (generation 0)
              classes: ixp · dns_airport (needs a country token, fra+de)
              · dns_clli · dns_locode · FULL dns_city word · dialect_rule
              plus physics-only locks: sound disk ≤ 100 km names the
              nearest city. IXP keeps its measured 0.90 — evidence, not a
              place fact: it must sit inside the disk like everything else.
  └─ dialect  mine (operator, token) → city from GEN-0 LOCKS ONLY.
              Never from IPinfo. Never from inherited cities. Never from
              locks that a dialect itself taught (no self-confirmation).
              Gates: n ≥ 5 supporters, purity ≥ 0.8, holdout-ON-LOCKS ≥ 0.7.
  └─ Pass 2+  T drops per V2_T_SCHEDULE; dialects now fire; G=1 inheritance
              from gen-0 locks at v1's measured from_neighbor point
              (single adjacent anchor city, |Δmedian| ≤ 1 ms, disk-checked).
              Gen-1 never anchors, never teaches. Stop on flatten.
  └─ facility v1 ranker on confident gen-0 city locks (brand/IXP certainty
              gate unchanged)
  └─ grade    truth DB opened NOW: IPinfo tiers (all verdicts + LOCKS
              only) and the IPinfo-independent IXP-LAN dns-side tier
  └─ decision one row per unique hop IP with everything the run did to
              it — table `decision` in the run DB + dcgeo/out/decisions/
              <run_id>.csv (see DECISION_TABLE.md)
```

## The decision table

Every stage records what it did with every IP into one recorder
(`decision.py`); at the end the run writes it once, as table `decision`
(keyed `run_id, ip`) and as plain CSV, one row per unique public hop IP,
sorted by IP: `dcgeo/out/decisions/<run_id>.csv` (+ `<run_id>.manifest.json`
naming the inputs). Column groups: **A** identity + instruments (PTR
status, tokens, IXP LAN, BGP origin, probe disk, anycast) · **B** the
candidates and the fusion (every candidate with its in-disk flag, evidence
units, top-3) · **C** the lock decision with the refusal codes of every
pass · **D** dialect hits / taught tokens · **E** the G=1 inheritance
attempt · **F** the verdict (status, city, p, granularity) · **G** the
facility rank · **H** the IPinfo comparison, written last (`cmp_*`:
agreement at the claim's level, distance, who lies inside the disk,
adjudication). The full column reference with codes is
`DECISION_TABLE.md`, generated from `decision.COLUMNS`
(`python -m v2dcgeo decisions --doc`; a test fails when it is stale).

```
python -m v2dcgeo --db <run.db> decisions            # funnel as group-bys over the table
python -m v2dcgeo --db <run.db> decisions --json     # same, machine-readable
python -m v2dcgeo --db <run.db> decisions --export   # re-export the CSV
python -m v2dcgeo --db <run.db> find 80.81.192.10    # includes the stored row ("decision")
python -m v2dcgeo decisions --columns                # the column reference
```

The deleted v1 |ΔRTT| distance veto stays deleted (25.4 % false-fire on true
cities). Edge delta distributions are stored, and gate only the neighbor
budget. Probe-centered disks are the physics.

## Protocols

| mode | DB | dialects | meaning |
|---|---|---|---|
| `indrun` | fresh file, refuses prior state | start **empty** | "what does one dump teach from nothing?" — the fair paper number |
| `run` | existing v2 DB | **load + apply** in pass 1; gen-0 locks extend the ledger, table re-derived from the pooled ledger | the flywheel across dumps |
| `traceroute` / `find` | same DB | stored dialects apply | the house is a **G=1 probe** at `V2_VANTAGE_LAT/LON` (default: Kassel); every live hop gets a house disk; locks land in the ledger |

IPinfo **never scores** — unchanged, and now with no pre-grading exception at
all: v1's truth-based probe screen is off (probes are trusted net of the
anycast physics check; the report says so). v1's measured poison list ships
frozen (`poison_frozen.py`, 97 tokens from `indrun_20260817-122946.db`)
instead of being re-taught from IPinfo each run.

## CLI

```
python -m v2dcgeo indrun [limit] [--dump …] [--probes …] [--ipinfo …]
                         [--truth-db … --epoch …] [--use-cache]
python -m v2dcgeo run    [limit] [--fresh] …       # flywheel DB (v2dcgeo.db)
python -m v2dcgeo traceroute example.com [--json] [--no-store]
python -m v2dcgeo find 80.81.192.10
python -m v2dcgeo dialects [--mine] · stats · info · init
```

`--use-cache` (indrun) and `--truth-db` reuse existing resolution / truth —
engineering shortcuts, stamped loudly in the manifest; a paper run uses
neither. Anything else (`fetch`, `dumps`, `explain`, `operator`, `bench`,
`serve`, `learn`) forwards verbatim to the frozen v1 CLI.

Probes are **required**: no path disk → no lock, ever (anycast suspects and
un-RTT'd IPs stay verdicts, not locks).

## Layout

```
config.py         V2_* knobs (T schedule, lock classes, dialect gates,
                  house coords) + re-exports of v1's measured constants
poison_frozen.py  the frozen v1 poison list + loader
store.py          v1 schema + dialect_rule + the lock ledger
pass0.py          instruments (graph build, disks, PTR, per-IP view)
graph.py          path-union graph: v1 derive + live merge (house disks,
                  cross-vantage anycast flags)
lock.py           the gates: class+disk+T, physics locks, G=1 inheritance,
                  the pass loop
dialect.py        mine / apply / persist, holdout-on-locks
run.py            pipeline + report; `run` protocol
indrun.py         fresh-world wrapper
locate.py         find + live traceroute (house as probe)
cli.py            dispatch; v1 passthrough
```

Tests: `python -m unittest tests.test_v2` — hermetic gate tests plus the
slice-3 acceptance on saved campaign hops (`kas` must not lock Sudan,
`fra`+`de` must lock Frankfurt, IXP dies outside the disk, a dialect
relocks `kas` → Kassel), run read-only against the frozen v1 reference DB.

## Open (tracked, not blocking)

* exact T schedule (`V2_T_SCHEDULE`) — flat-ish default; sweep later
* whether a locked entry-edge may teach the destination before facility
  rank (destinations stay v1's known hole: unnamed endpoints stay unnamed)
* per-pass snapshot **file** format for the paper (counts are in the report
  JSON already; per-IP per-pass dumps when a paper run needs them)
* live edge delta distributions are first-sample only (monitor-era work)
