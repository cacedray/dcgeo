"""Every path and tunable in one place.

Everything here can be overridden with an environment variable, so the same
package runs on this Windows machine, on a Linux HPC, and inside the Docker
container without touching code. Rule of thumb: if a module needs a path or a
magic number, it lives here with a comment, not buried in the module.
"""
from __future__ import annotations

import os
from pathlib import Path

# This module lives at dcgeo/core/config.py, so the package dir is TWO levels
# up from the file and the repo root is three. Keep these in step if config.py
# ever moves again — every path below hangs off them.
PKG = Path(__file__).resolve().parents[1]   # .../dcgeo/dcgeo  (this package)
ROOT = PKG.parent                           # .../dcgeo        (the whole repo)

# ---------------------------------------------------------------------------
# Where dcgeo WRITES: state database + report/cache output
# ---------------------------------------------------------------------------
DATA = Path(os.environ.get("DCGEO_DATA", PKG / "data"))
DATA.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("DCGEO_DB", DATA / "dcgeo.db"))

OUT = Path(os.environ.get("DCGEO_OUT", PKG / "out"))
REPORTS = OUT / "reports"                   # human-readable run reports
CACHE = OUT / "cache"                       # reverse-DNS resolution caches
CONTEXT = Path(os.environ.get("DCGEO_CONTEXT", DATA / "context"))
                                            # per-dump context files (M1):
                                            # one row per hop occurrence
VERDICTS = OUT / "verdicts"                 # per-run scored-verdict files

# The TRUTH database (IPinfo epochs) lives in its OWN file so no scoring
# code can even accidentally join against it — it is opened only by the
# grading stage and by `find`'s display-only comparison line. Runs with a
# custom --db get a sibling `<db>.truth.db` (see store/truth.py).
TRUTH_DB = Path(os.environ.get("DCGEO_TRUTH", DATA / "truth.db"))

# ---------------------------------------------------------------------------
# Where dcgeo READS: the input dumps (never modified)
# ---------------------------------------------------------------------------
_DL = Path.home() / "Downloads"

# Repo-level data/ — checked-in REFERENCE tables dcgeo reads. Distinct from
# DATA above (dcgeo/data/), which is scratch state dcgeo WRITES.
REFDATA = ROOT / "data"

PEERINGDB = Path(os.environ.get(
    "DCGEO_PEERINGDB", _DL / "peeringdb_2_dump_2026_06_08.json.bz2"))
AIRPORTS = Path(os.environ.get("DCGEO_AIRPORTS", REFDATA / "airports.dat"))
ATLAS_DUMP = Path(os.environ.get(
    "DCGEO_ATLAS", _DL / "traceroute-2026-06-07T2300.bz2"))
IPINFO_DUMP = Path(os.environ.get(
    "DCGEO_IPINFO", _DL / "ipinfo_location.2026-05-20.json.gz"))

# the IPinfo snapshot mirror (ipinfo-full daily snapshots, ripe-atlas
# HOURLY traceroute dumps, peeringdb back to 2010). Credentials are the
# console's "Access Keys" export; the account is read-only by policy.
MIRROR_CREDS = Path(os.environ.get(
    "DCGEO_MIRROR_CREDS", _DL / "credentials.json"))
MIRROR_IPINFO_BUCKET = os.environ.get("DCGEO_MIRROR_IPINFO", "ipinfo-full")
MIRROR_ATLAS_BUCKET = os.environ.get("DCGEO_MIRROR_ATLAS", "ripe-atlas")

# Directories scanned when you don't pass a dump path (the interactive picker
# in ingest/dumps.py). Separate several dirs with the OS path separator (";"
# on Windows, ":" on Linux).
DUMP_DIRS = [Path(p) for p in os.environ.get(
    "DCGEO_DUMP_DIRS", os.pathsep.join(str(p) for p in (_DL, DATA / "dumps"))
).split(os.pathsep) if p]

# Already-analyzed CSVs from the legacy pipeline, used to seed a fresh corpus.
# (Produced by the week-1/2 scripts now in archive/legacy/scripts/.)
SEED_CSVS = [REFDATA / "seed" / "analyze_hops.csv",
             REFDATA / "seed" / "hop_tokens.csv"]

# BGP prefix -> origin-ASN table, extracted from a RIS latest-bview.gz by
# archive/experiment/scripts/bgp_origin.py. `learn bgp` imports it into
# prefix_origin.
BGP_ORIGINS = Path(os.environ.get(
    "DCGEO_BGP_ORIGINS", REFDATA / "bgp_prefix_origin.csv.gz"))

# ASNs whose netfac presence must NOT vote for a building (fac_bgp signal).
# First group: measured wrong on a 50/50 HOLDOUT split of the eval CSV
# (archive/experiment/scripts/bgp_exclude_holdout.py, 2026-07-26): only
# 13194 + 13649 survive both split mirrors (precision 80->89% and 86->92% on the
# respective holdouts). The old list's 45430/2856/1930 were in-sample
# fits — 2856 and 1930 never produced a single pin at all — and are gone.
# Second group: hyperscalers, whose serving buildings are own-builds
# absent from PeeringDB — their netfac rows are peering points only
# (a prior, not a measurement).
BGP_EXCLUDE_ASNS = frozenset(
    int(a) for a in os.environ.get(
        "DCGEO_BGP_EXCLUDE",
        "13194,13649,"                           # holdout-validated wrong
        "16509,14618,8075,15169,396982"          # AWS, AWS, Azure, Google, GCP
    ).split(",") if a.strip())

# Measured city-pair RTT statistics (produced by
# archive/experiment/scripts/rtt_cities.py). `learn rtt` imports them into the
# city_rtt table + meta; the RTT consistency signal and `traceroute` read them
# from there.
RTT_PAIRS = Path(os.environ.get(
    "DCGEO_RTT_PAIRS", REFDATA / "rtt_city_pairs.csv"))
RTT_CALIB = Path(os.environ.get(
    "DCGEO_RTT_CALIB", REFDATA / "rtt_calibration.json"))

# RIPE Atlas probe coordinates (Phase R). One static file from the same
# ecosystem as the dumps (`fetch probes` downloads the daily archive);
# probe-disk physics is OFF until it exists.
PROBES = Path(os.environ.get("DCGEO_PROBES", DATA / "dumps" / "probes.json.bz2"))

# ---------------------------------------------------------------------------
# v1.0 physics + gating constants — every one measured, see the cited doc.
# ---------------------------------------------------------------------------
KM_PER_MS = float(os.environ.get("DCGEO_KM_PER_MS", "100"))  # light in fiber, round trip
# from_neighbor operating point (PATH_STRUCTURE_FINDINGS.md: <=1 ms ->
# 60.4% within 40 km, median 7 km; accuracy FALLS with looser budgets)
NEIGHBOR_DELTA_MS = float(os.environ.get("DCGEO_NEIGHBOR_DELTA", "1.0"))
# pairs seen >= this often gate on the edge table's delta MEDIAN instead of
# a single-trace delta (REWRITE_PLAN §2b rule 2: min-deltas fluke small)
NEIGHBOR_EDGE_MIN_N = int(os.environ.get("DCGEO_NEIGHBOR_EDGE_N", "5"))
# probe-disk soundness slack (PIPELINE_AUDIT §1: raw validity 93.9%,
# violations concentrated in anycast; slack absorbs coordinate fuzz)
DISK_SLACK_KM = float(os.environ.get("DCGEO_DISK_SLACK_KM", "30"))
DISK_STANDALONE_KM = float(os.environ.get("DCGEO_DISK_STANDALONE_KM", "100"))
# probe sanitization (Trust-But-Verify screen): a probe whose disks
# contradict truth more often than this share, on at least this many
# truth-bearing observations, is dropped entirely
PROBE_BAD_SHARE = float(os.environ.get("DCGEO_PROBE_BAD_SHARE", "0.05"))
PROBE_MIN_N = int(os.environ.get("DCGEO_PROBE_MIN_N", "50"))
# penultimate-hop -> destination transfer gate (PIPELINE_AUDIT §1:
# ~62% city / ~74% <=100 km on 52-64% of traces at <=10 ms)
PENULT_DELTA_MS = float(os.environ.get("DCGEO_PENULT_DELTA", "10.0"))
# grading (harness v2): the field-standard metro credit radius, and the
# bulk-default truth detector (Ashburn/tfbnw class artifacts)
METRO_KM = float(os.environ.get("DCGEO_METRO_KM", "40"))
BULK_SHARE = float(os.environ.get("DCGEO_BULK_SHARE", "0.5"))
BULK_MIN_N = int(os.environ.get("DCGEO_BULK_MIN_N", "50"))
# fusion v2: candidates whose places lie within this radius are ONE place
# ("Frankfurt" vs "Frankfurt am Main" reinforce instead of competing)
GEOMETRY_MERGE_KM = float(os.environ.get("DCGEO_GEOMETRY_MERGE_KM", "25"))
# measured poison-token kill (M4): a gazetteer token whose verdicts
# disagree with co-hostname anchors more often than this is blocked
POISON_WRONG = float(os.environ.get("DCGEO_POISON_WRONG", "0.8"))
POISON_MIN_N = int(os.environ.get("DCGEO_POISON_MIN_N", "30"))
# fusion generation: "v2" = place-geometry grouping + per-token dedup +
# granularity (the shipped default); "v1" = the exact pre-rewrite fusion,
# kept ONLY so harness v2 could prove it reproduces the audited numbers
FUSION = os.environ.get("DCGEO_FUSION", "v2")

# Optional extra gazetteer sources (only loaded if the file exists). Get them:
#   GeoNames  : https://download.geonames.org/export/dump/cities15000.zip (unzip the .txt)
#   UN/LOCODE : https://unece.org/trade/cefact/unlocode-code-list-country-and-territory
GEONAMES = Path(os.environ.get("DCGEO_GEONAMES", DATA / "cities15000.txt"))
LOCODE = Path(os.environ.get("DCGEO_LOCODE", DATA / "unlocode.csv"))
GEONAMES_MIN_POP = int(os.environ.get("DCGEO_GEONAMES_MIN_POP", "50000"))
# Index every airport code (not only the ones whose city hosts a datacenter).
# More matches, but 3-letter codes collide a lot, so it's off by default.
INCLUDE_ALL_AIRPORTS = os.environ.get("DCGEO_ALL_AIRPORTS", "0") == "1"

# ---------------------------------------------------------------------------
# LLM rule proposers (learn-rules --llm). Both are OPTIONAL: the algorithmic
# miner needs neither. "claude" = Anthropic API (needs `pip install anthropic`
# + ANTHROPIC_API_KEY). "ollama" = a local model served by Ollama, free and
# fully offline.
# ---------------------------------------------------------------------------
LLM_MODEL = os.environ.get("DCGEO_LLM_MODEL", "claude-opus-4-8")
OLLAMA_URL = os.environ.get("DCGEO_OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("DCGEO_OLLAMA_MODEL", "qwen3:8b")

# ---------------------------------------------------------------------------
# Signal reliability priors — the heart of the scoring.
#
# Each number answers: "if ONLY this kind of evidence fired, how often is the
# suggested place actually right?" They were measured against IPinfo on this
# repo's own data (IXP: 96% country / 89% city; airport: 64% city; plain city
# word: 50%), then rounded to stable values. The fusion scorer (locate/
# scoring.py) combines several of these with noisy-OR, so two medium signals
# that AGREE beat one strong signal.
#
# Values below 0.5 mean: "never enough on its own" — a metro/region/country
# hint only contributes when some other evidence corroborates the same place.
# ---------------------------------------------------------------------------
PRIORS = {
    "ixp": 0.90,             # IP inside a PeeringDB exchange peering LAN
    "ipinfo": 0.85,          # location straight from an IPinfo dump entry
    "operator_rule": 0.85,   # a learned+validated per-operator naming rule fired
    "dns_clli": 0.80,        # 6-char CLLI code (bstnma = Boston, MA) — rare collisions
    "dns_locode": 0.80,      # 5-char UN/LOCODE (usnyc) — rare collisions
    "dns_airport": 0.62,     # IATA code of a city that hosts a datacenter (fra)
    "dns_city": 0.55,        # a city name written out in the hostname (frankfurt)
    "dns_metro": 0.48,       # IATA metro code (lon, par) — needs corroboration
    "dns_region": 0.45,      # region/state code (nsw, tas) — coarse, needs corroboration
    "dns_airport_other": 0.30,  # any other airport code (only with DCGEO_ALL_AIRPORTS)
    "dns_country": 0.25,     # bare country code (de) — consistency check only
    "asn_facility": 0.55,    # BGP origin ASN lists exactly ONE facility in the
                             # city (measured 2026-07-22 on hostname-proven
                             # hops: 55% raw, all misses from a few ASNs now
                             # in BGP_EXCLUDE_ASNS — ASN_FACILITY_FINDINGS.md)
    "neighbor": 0.45,        # M3 from_neighbor: adjacent single-city anchor,
                             # <=1 ms — measured 60.4% within 40 km
                             # (PATH_STRUCTURE_FINDINGS); never certainty
    "penultimate": 0.60,     # M7 entry-edge transfer to a destination:
                             # measured ~62% city / ~74% <=100 km at
                             # <=10 ms (PIPELINE_AUDIT §1)
    "disk": 0.50,            # Phase R standalone locator: nearest city
                             # inside a <=100 km probe disk (IPmap
                             # single-radius reports 80.3% city; ours is
                             # graded per run — see the harness report)
    # RTT consistency (city level): a neighbouring located hop whose RTT
    # delta physically FITS this city corroborates it; it can never create
    # a verdict alone (calibrated from archive/experiment/md/RTT_CITY_FINDINGS.md).
    "rtt": 0.60,
    # facility-level signals (locate/facility.py), measured in
    # archive/experiment/md/DC_TOKEN_FINDINGS.md: anchored brand hits are 79-84%
    # city-consistent; brand-gated facility codes are near-certain.
    "fac_brand": 0.75,       # hostname names the building's operator (eqx)
    "fac_code": 0.80,        # + the operator's facility code (fr5, ld8)
    "fac_ixp": 0.45,         # exchange housed in this building (ixfac)
    "fac_netfac": 0.35,      # hostname's ASN lists presence here (netfac)
    # org chain (measured 2026-07-22, archive/experiment/md/ORG_FACILITY_FINDINGS.md):
    "fac_org": 0.70,         # operator's org OWNS the only org-owned facility
                             # in the city (78.0% single-pin on certain truth)
    "fac_org_sib": 0.30,     # a sibling ASN of the same org has a netfac row
                             # here (measured at/below netfac strength)
    "fac_lone": 0.30,        # the only listed facility in the city
}
