"""Central configuration. Every path is env-overridable so the identical package
runs on Windows locally and inside the container with no code changes."""
from __future__ import annotations

import os
from pathlib import Path

PKG = Path(__file__).resolve().parent       # .../dcgeo/dcgeo
ROOT = PKG.parent                           # .../dcgeo  (existing project, reused read-only)

# Writable data dir holding the state DB -- the key to "quick restarts".
DATA = Path(os.environ.get("DCGEO_DATA", PKG / "data"))
DATA.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("DCGEO_DB", DATA / "dcgeo.db"))

# Reference inputs (reused from the existing project; override per environment).
PEERINGDB = Path(os.environ.get(
    "DCGEO_PEERINGDB", r"C:\data\peeringdb_2_dump_2026_06_08.json.bz2"))
AIRPORTS = Path(os.environ.get("DCGEO_AIRPORTS", ROOT / "data" / "airports.dat"))
ATLAS_DUMP = Path(os.environ.get(
    "DCGEO_ATLAS", r"C:\data\traceroute-2026-06-07T2300.bz2"))
IPINFO_DUMP = Path(os.environ.get(
    "DCGEO_IPINFO", r"C:\data\ipinfo_location.2026-05-20.json.gz"))

# Already-analyzed CSVs we can seed the corpus from on first run.
SEED_CSVS = [ROOT / "out" / "analyze_hops.csv", ROOT / "out" / "hop_tokens.csv"]

# Optional phase-2 gazetteer sources (loaded only if the file exists). Get them:
#   GeoNames  : https://download.geonames.org/export/dump/cities15000.zip (unzip the .txt)
#   UN/LOCODE : https://unece.org/trade/cefact/unlocode-code-list-country-and-territory
GEONAMES = Path(os.environ.get("DCGEO_GEONAMES", DATA / "cities15000.txt"))
LOCODE = Path(os.environ.get("DCGEO_LOCODE", DATA / "unlocode.csv"))
GEONAMES_MIN_POP = int(os.environ.get("DCGEO_GEONAMES_MIN_POP", "50000"))
# Index every airport (not just facility-city ones). High recall but 3-letter
# collisions hurt precision -- off by default; the curated metro codes stay on.
INCLUDE_ALL_AIRPORTS = os.environ.get("DCGEO_ALL_AIRPORTS", "0") == "1"

# Signal reliability priors -- calibrated from the IPinfo cross-check
# (IXP country 96% / city 89%, airport city 64%, peering city 50%). These are the
# weights the fusion scorer uses; the learner recalibrates them as data grows.
PRIORS = {
    "ixp": 0.90,
    "ipinfo": 0.85,
    "dns_clli": 0.80,       # CLLI city/state code (6-char -> very low collision)
    "dns_locode": 0.80,     # UN/LOCODE (phase 2, if dataset present)
    "dns_airport": 0.62,    # IATA airport code of a facility city
    "dns_city": 0.55,       # city-name word
    "dns_metro": 0.48,      # IATA metro 3-letter code -- below 0.5: needs corroboration
    "dns_region": 0.45,     # distinctive region/state code (tas/nsw) -- coarse
    "dns_airport_other": 0.30,  # any other airport code (noisy: 3-letter collisions)
    "dns_country": 0.25,    # bare country code -- consistency only, never alone
    "operator_rule": 0.85,  # validated per-operator naming rule (phase 3)
    "asn_facility": 0.55,
    "neighbor": 0.45,
}
