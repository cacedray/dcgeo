# dcgeo — learning datacenter-geolocation engine

The question it answers: **"where is this IP / hostname?"** — as a city/metro
verdict with a **calibrated probability** and a full **evidence trail**, built
by fusing every available signal. It is a **system you feed and query**, not a
batch of scripts:

- **learn** — pour data in (PeeringDB, raw traceroute dumps, IPinfo). It
  accumulates in one SQLite file; every later answer gets better.
- **find / explain** — ask where something is, and *why* the system thinks so.

```powershell
# from dcgeo/
python -m dcgeo info                  # will this machine work? what's configured?
python -m dcgeo init                  # build references (PeeringDB) + gazetteer
python -m dcgeo learn traceroutes     # ingest a dump (picks one from Downloads!)
python -m dcgeo learn-rules           # learn per-operator naming conventions
python -m dcgeo find 80.81.192.1      # scored verdict for an IP or hostname
python -m dcgeo explain ae-1.ear2.amsterdam1.level3.net    # the rDNS microscope
python -m dcgeo stats                 # what the corpus holds, in depth
```

## The commands

| command | what it does |
|---|---|
| `info` | system panel: DB state, configured paths, live tool checks (zdns/Ollama/Claude), signal priors |
| `init` | build reference tables + gazetteer from the PeeringDB dump |
| `dumps` | list every dump file dcgeo can find (Downloads, `data/dumps`, `DCGEO_DUMP_DIRS`) |
| `learn csv\|traceroutes [path]` | grow the corpus; **omit the path to pick from a menu** |
| `learn-rules [--llm [claude\|ollama]]` | mine + validate per-operator naming rules, and naming templates |
| `find <ip\|host>` | one scored verdict (JSON, with evidence + fusion math) |
| `explain <host> [--ip A.B.C.D] [--llm]` | read one hostname label by label — geo hints, router role, interface type, ASN, embedded IPs |
| `operator <domain>` | everything known about one operator's naming: templates, learned rule, hint types, samples |
| `run [--dump path]` | end-to-end evaluation of a raw dump vs held-out IPinfo → long report in `out/reports/` |
| `bench [--legacy]` | DNS signal alone vs IPinfo truth, at confidence thresholds (deterministic) |
| `stats [--json]` | corpus statistics: coverage, top operators, rules, templates, run history |
| `serve` | HTTP API (`/find`, `/explain`, `/health`) |

## How a verdict is produced

```
IP/host ─▶ signals ─▶ fusion scorer ─▶ {city, country, probability, radius, evidence}
            │
            ├─ ixp      IP ∈ PeeringDB exchange peering-LAN   (metro, 0.90)
            ├─ ipinfo   known location for this IP/prefix      (0.85)
            └─ dns      hostname tokens via gazetteer+decoders (0.25–0.80)
                        + learned per-operator rules            (0.85)
```

Candidates are grouped by city and combined with **noisy-OR**, so independent
agreement compounds (rule 0.85 + airport 0.62 → 0.943) and disagreement is
reported as `conflicts`, never hidden. `find`/`explain` show the exact
arithmetic (`fusion.formula`). Weights come from `config.PRIORS`, measured
against IPinfo on this repo's data.

## Where things happen (the package map)

```
dcgeo/
  cli.py         every command (parsing + dispatch only)
  config.py      every path and tunable, env-overridable
  candidate.py   the one data shape all signals emit
  store/         WHAT IT REMEMBERS   SQLite schema + helpers (one .db file)
  ingest/        GETTING DATA IN     dump picker, Atlas parser, zdns PTR,
                                     PeeringDB, IPinfo streaming
  hostname/      READING A HOSTNAME  tokenizer, gazetteer, code decoders,
                                     operator, structural parts, explain
  learn/         LEARNED KNOWLEDGE   operator rules (miner + LLM proposers),
                                     naming templates
  locate/        EVIDENCE → VERDICT  the three signals + the fusion scorer
  report/        HUMAN OUTPUT        info, stats, bench, run reports, operator cards
```

Deeper docs: [USAGE.md](USAGE.md) (command reference) ·
[HOW_IT_WORKS.md](HOW_IT_WORKS.md) (architecture + status) ·
[OVERVIEW.md](OVERVIEW.md) (scoring walk-through) ·
[../docs/INTERNET_MEASUREMENT.md](../docs/INTERNET_MEASUREMENT.md) (the field guide:
what rDNS and the other vantage points can tell you).

## The rDNS microscope (`explain`)

A PTR name is a machine-readable sentence about a router. `explain` reads all
of it, not just the geography:

```
 cpe-1-120-255-254.tb03.tas.asp.telstra.net
   telstra             operator name (telstra.net)
   tas                 geo: "tas" -> Tashkent, UZ  (dns_airport 0.62)
                       geo: "tas" -> Tasmania, AU  (dns_region 0.45)
   cpe-1-120-255-254   role: "cpe" = customer-premises equipment
 embedded ip : 1-120-255-254 -> the device's own IP written into the name
 geo verdict : Tashkent, UZ  p=0.62      ← the classic ambiguity a learned
   conflict  : Tasmania, AU  p=0.45        Telstra rule exists to fix
```

It decodes interface names (`ae`=aggregated bundle, `xe`=10G, `hu`=100G),
router roles (`cr` core, `ear` edge-aggregation, `bras` broadband gateway),
access technology (`dsl`, `ftth`, `cable`), address assignment
(`static`/`pool`/`dhcp`), services (`dns`, `mail`), AS references
(`as5511` → looked up in PeeringDB), and IPs embedded in their own PTR.
`--llm` adds a local-model gloss per label (Ollama). Unknown labels are
labelled honestly — they are the raw material for new rules.

## Learned operator naming (rules + templates)

Operators name routers consistently *within their domain*. `learn-rules`
mines, per operator: **(a)** the geo rule — which label carries the hint and
of which type, **validated against IPinfo/IXP-anchored hosts** before it is
stored (the model proposes, the data decides); **(b)** the **naming
templates** — hostname shapes with digits collapsed (`bundle-ether#.ken-edge#.sydney`),
which need no ground truth and expose each operator's grammar (see them with
`operator <domain>`).

Rule proposers, interchangeable and identically validated:

| proposer | needs | cost |
|---|---|---|
| algorithmic miner (default) | nothing | free |
| `--llm claude` | `pip install anthropic` + `ANTHROPIC_API_KEY` (model: `claude-opus-4-8`) | per call |
| `--llm ollama` | local [Ollama](https://ollama.com) + `ollama pull qwen3:8b` | free, offline |

A weaker proposer can only cost recall, never correctness — validation gates
what gets stored either way.

## Measured quality (this corpus: 703k IPs / 291k hostnames, 30k-host bench)

DNS signal alone vs held-out IPinfo, deterministic benchmark:

| threshold | coverage | city ok | country ok |
|---|---|---|---|
| p ≥ 0.0 (everything) | 42.3% | 66.0% | 77.5% |
| **p ≥ 0.7 (trusted tier)** | **9.4%** | **83.5%** | **91.7%** |

The score is honest: raising the threshold trades coverage for precision.
(`bench` is now deterministic — same numbers on every run; ties in the scorer
used to depend on the process hash seed and wobbled a few points.)

## Storage: why SQLite (the ClickHouse question)

The state is a few hundred MB, queried by point lookups (`ip = ?`), short
range scans (longest-prefix match) and token lookups — and it must open
instantly after a restart. That is embedded-database territory: **SQLite
opens in milliseconds, needs zero processes, and does single-row upserts
natively.** ClickHouse is built for the opposite shape — a server scanning
billions of rows per analytical query, weak at point lookups and single-row
writes. We tuned SQLite instead (WAL, 256 MB mmap, 64 MB page cache); reads
that matter are already in-memory cached. If the corpus ever becomes
billions of rows of per-hop RTT samples, the answer changes — that analysis
lives in [docs/INTERNET_MEASUREMENT.md](../docs/INTERNET_MEASUREMENT.md).

## Container

```bash
cd dcgeo/dcgeo
docker build -t dcgeo .
docker compose run --rm dcgeo init
docker compose up dcgeo                 # HTTP API on :8080
```

The package is self-contained (Atlas parsing + zdns calling live inside), so
everything works in the container; for `learn traceroutes` inside Docker set
`ZDNS_CMD` to a reachable zdns (the default shells out to `docker run`, which
does not exist inside the container).

## Configuration

Every input path is env-overridable (see `config.py`): `DCGEO_DB`,
`DCGEO_DATA`, `DCGEO_OUT`, `DCGEO_PEERINGDB`, `DCGEO_AIRPORTS`, `DCGEO_ATLAS`,
`DCGEO_IPINFO`, `DCGEO_DUMP_DIRS`, `DCGEO_GEONAMES`, `DCGEO_LOCODE`,
`DCGEO_LLM_MODEL`, `DCGEO_OLLAMA_URL`, `DCGEO_OLLAMA_MODEL`,
`ZDNS_CMD`/`ZDNS_NAMESERVERS`/`ZDNS_THREADS`/`ZDNS_RETRIES`.

## Roadmap

1. **foundation** ✅ — corpus DB, references, IXP+DNS+IPinfo signals, fusion, CLI/API
2. **dns upgrade** ✅ — two-tier tokenizer, CLLI/region/metro/country decoders,
   joined-city gazetteer, calibrated fusion, deterministic `bench`
3. **learning** ✅ — per-operator rules (miner + Claude/Ollama proposers,
   anchor-validated), naming templates, `operator` cards, `explain`
4. **ip-side** — BGP-origin→facility, neighbour /24 borrow, RTT bounds; full
   IPinfo CIDR import; datacenter-level (`fac`) resolution; held-out rule eval
