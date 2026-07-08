"""Every path and tunable in one place.

Everything here can be overridden with an environment variable, so the same
package runs on this Windows machine, on a Linux HPC, and inside the Docker
container without touching code. Rule of thumb: if a module needs a path or a
magic number, it lives here with a comment, not buried in the module.
"""
from __future__ import annotations

import os
from pathlib import Path

PKG = Path(__file__).resolve().parent       # .../dcgeo/dcgeo  (this package)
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

# ---------------------------------------------------------------------------
# Where dcgeo READS: the input dumps (never modified)
# ---------------------------------------------------------------------------
_DL = Path.home() / "Downloads"
PEERINGDB = Path(os.environ.get(
    "DCGEO_PEERINGDB", _DL / "peeringdb_2_dump_2026_06_08.json.bz2"))
AIRPORTS = Path(os.environ.get("DCGEO_AIRPORTS", ROOT / "data" / "airports.dat"))
ATLAS_DUMP = Path(os.environ.get(
    "DCGEO_ATLAS", _DL / "traceroute-2026-06-07T2300.bz2"))
IPINFO_DUMP = Path(os.environ.get(
    "DCGEO_IPINFO", _DL / "ipinfo_location.2026-05-20.json.gz"))

# Directories scanned when you don't pass a dump path (the interactive picker
# in ingest/dumps.py). Separate several dirs with the OS path separator (";"
# on Windows, ":" on Linux).
DUMP_DIRS = [Path(p) for p in os.environ.get(
    "DCGEO_DUMP_DIRS", os.pathsep.join(str(p) for p in (_DL, DATA / "dumps"))
).split(os.pathsep) if p]

# Already-analyzed CSVs from the legacy pipeline, used to seed a fresh corpus.
SEED_CSVS = [ROOT / "out" / "analyze_hops.csv", ROOT / "out" / "hop_tokens.csv"]

# Measured city-pair RTT statistics (experiment/rtt_cities.py output).
# `learn rtt` imports them into the city_rtt table + meta; the RTT
# consistency signal and `traceroute` read them from there.
RTT_PAIRS = Path(os.environ.get(
    "DCGEO_RTT_PAIRS", ROOT / "experiment" / "out" / "rtt_city_pairs.csv"))
RTT_CALIB = Path(os.environ.get(
    "DCGEO_RTT_CALIB", ROOT / "experiment" / "out" / "rtt_calibration.json"))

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
    "asn_facility": 0.55,    # reserved for phase 4 (BGP origin -> facility)
    "neighbor": 0.45,        # reserved for phase 4 (neighbouring /24 borrow)
    # RTT consistency (city level): a neighbouring located hop whose RTT
    # delta physically FITS this city corroborates it; it can never create
    # a verdict alone (calibrated from experiment/RTT_CITY_FINDINGS.md).
    "rtt": 0.60,
    # facility-level signals (locate/facility.py), measured in
    # experiment/DC_TOKEN_FINDINGS.md: anchored brand hits are 79-84%
    # city-consistent; brand-gated facility codes are near-certain.
    "fac_brand": 0.75,       # hostname names the building's operator (eqx)
    "fac_code": 0.80,        # + the operator's facility code (fr5, ld8)
    "fac_ixp": 0.45,         # exchange housed in this building (ixfac)
    "fac_netfac": 0.35,      # hostname's ASN lists presence here (netfac)
    "fac_lone": 0.30,        # the only listed facility in the city
}
