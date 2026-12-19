"""Paths and tunable numbers of dcgeo2.

Each value can be overridden with the environment variable named next to it,
so the same code runs on Windows, on a Linux cluster and inside Docker
without edits. Settings of the external tools live with the code that calls
them: ZDNS_* in ingest/reverse_dns.py, DCGEO_*_CMD in ingest/parser_tool.py,
download URLs and tokens in ingest/download.py.
"""
from __future__ import annotations

import os
from pathlib import Path


def _env_path(name: str, default: Path) -> Path:
    return Path(os.environ.get(name, default))


def _env_float(name: str, default: str) -> float:
    return float(os.environ.get(name, default))


def _env_int(name: str, default: str) -> int:
    return int(os.environ.get(name, default))


def _env_asns(name: str, default: str) -> frozenset:
    return frozenset(int(a) for a in os.environ.get(name, default).split(",")
                     if a.strip())


PACKAGE_DIR = Path(__file__).resolve().parent
REPO_DIR = PACKAGE_DIR.parent

# ---------------------------------------------------------------------------
# Folders
#
# input/   what we downloaded (dated dumps, raw reference files)
# output/  what dcgeo2 produced (databases, run folders, caches)
# Both are gitignored. data/ at the repo root holds the small static
# reference tables that are tracked in git.
# ---------------------------------------------------------------------------
INPUT = _env_path("DCGEO_INPUT", PACKAGE_DIR / "input")
OUTPUT = _env_path("DCGEO_OUTPUT", PACKAGE_DIR / "output")
REFERENCE_DATA = REPO_DIR / "data"

DUMPS = _env_path("DCGEO_DUMPS", INPUT / "dumps")
REFERENCE_RAW = _env_path("DCGEO_REFERENCE_RAW", INPUT / "reference_raw")
REFERENCE_TABLES = _env_path("DCGEO_REFERENCE", REFERENCE_DATA / "reference")

DB_PATH = _env_path("DCGEO_DB", OUTPUT / "dcgeo.db")    # the flywheel database
RUNS = _env_path("DCGEO_RUNS", OUTPUT / "runs")         # one folder per run
CONTEXT = _env_path("DCGEO_CONTEXT", OUTPUT / "context")  # parsed trace files
CACHE = _env_path("DCGEO_CACHE", OUTPUT / "cache")       # reverse-DNS caches
BUILDINGS = _env_path("DCGEO_BUILDINGS", OUTPUT / "buildings")  # merged building list

# Folders searched for dump files (one level deep). Several folders are
# separated with the OS path separator (";" on Windows, ":" on Linux).
_DOWNLOADS = Path.home() / "Downloads"
DUMP_DIRS = [Path(p) for p in os.environ.get(
    "DCGEO_DUMP_DIRS", os.pathsep.join(str(p) for p in (_DOWNLOADS, DUMPS))
).split(os.pathsep) if p]

# Pin one snapshot instead of taking the newest local file of its kind
# (a command-line flag still wins over these).
PEERINGDB = Path(os.environ["DCGEO_PEERINGDB"]) if os.environ.get("DCGEO_PEERINGDB") else None
PROBES = Path(os.environ["DCGEO_PROBES"]) if os.environ.get("DCGEO_PROBES") else None
BGP_ORIGINS = Path(os.environ["DCGEO_BGP_ORIGINS"]) if os.environ.get("DCGEO_BGP_ORIGINS") else None

# Static place vocabularies (tracked in data/).
AIRPORTS = _env_path("DCGEO_AIRPORTS", REFERENCE_DATA / "airports.dat")
GEONAMES = _env_path("DCGEO_GEONAMES", REFERENCE_DATA / "cities15000.txt")
LOCODE = _env_path("DCGEO_LOCODE", REFERENCE_DATA / "unlocode.csv")
GEONAMES_MIN_POP = _env_int("DCGEO_GEONAMES_MIN_POP", "50000")
INCLUDE_ALL_AIRPORTS = os.environ.get("DCGEO_ALL_AIRPORTS", "0") == "1"


# M-Lab download window (hours before the newest archive) and parallelism.
MLAB_HOURS = _env_int("DCGEO_MLAB_HOURS", "24")
MLAB_WORKERS = _env_int("DCGEO_MLAB_WORKERS", "16")

# ---------------------------------------------------------------------------
# Physics and probe disks
# ---------------------------------------------------------------------------
KM_PER_MS = _env_float("DCGEO_KM_PER_MS", "100")      # light in fibre, round trip
DISK_SLACK_KM = _env_float("DCGEO_DISK_SLACK_KM", "30")
DISK_STANDALONE_KM = _env_float("DCGEO_DISK_STANDALONE_KM", "100")
DISK_LOCK_KM = _env_float("DCGEO_DISK_LOCK_KM", str(DISK_STANDALONE_KM))
# A physics-only lock names the city with the most PeeringDB buildings
# within this radius of the nearest city (0 = the nearest city itself).
DISK_METRO_KM = _env_float("DCGEO_DISK_METRO_KM", "40")
# Candidates closer than this are treated as the same place during fusion.
GEOMETRY_MERGE_KM = _env_float("DCGEO_GEOMETRY_MERGE_KM", "25")

# Where our own scamper machine stands. DCGEO_SCAMPER_VANTAGE="lat,lon" sets it
# directly; DCGEO_VANTAGE_LAT/LON (default: Kassel) only give its default.
VANTAGE_LAT = _env_float("DCGEO_VANTAGE_LAT", "51.3127")
VANTAGE_LON = _env_float("DCGEO_VANTAGE_LON", "9.4797")
SCAMPER_VANTAGE_LAT, SCAMPER_VANTAGE_LON = (
    float(x) for x in os.environ.get(
        "DCGEO_SCAMPER_VANTAGE", f"{VANTAGE_LAT},{VANTAGE_LON}").split(","))

# ---------------------------------------------------------------------------
# The lock loop
# ---------------------------------------------------------------------------
# Evidence classes that may lock a hop on their own.
LOCK_CLASSES = frozenset(os.environ.get(
    "DCGEO_LOCK_CLASSES",
    "ixp,dns_airport,dns_clli,dns_city,dialect_rule").split(","))
# Minimum fused probability per pass (pass k uses entry k-1; the last repeats).
T_SCHEDULE = [float(x) for x in os.environ.get(
    "DCGEO_T_SCHEDULE", "0.55,0.50,0.50").split(",") if x]
MAX_PASSES = _env_int("DCGEO_MAX_PASSES", "4")
# Stop when a pass adds fewer new locks than this share of all locks.
STOP_FRAC = _env_float("DCGEO_STOP_FRAC", "0.005")

# Inheriting a city from an adjacent locked hop (generation 1).
NEIGHBOR_DELTA_MS = _env_float("DCGEO_NEIGHBOR_DELTA", "1.0")
NEIGHBOR_DST_DELTA_MS = _env_float("DCGEO_NEIGHBOR_DST_DELTA", "2.0")
NEIGHBOR_LOCK_P = _env_float("DCGEO_NEIGHBOR_LOCK_P", "0.75")
# Re-score a lock when a rule mined later in the run names the same place.
LOCK_UPGRADE = _env_int("DCGEO_LOCK_UPGRADE", "1")

# ---------------------------------------------------------------------------
# Dialect rules: "on this operator, this token means this city"
# ---------------------------------------------------------------------------
DIALECT_WEIGHT = _env_float("DCGEO_DIALECT_WEIGHT", "0.85")
DIALECT_MIN_N = _env_int("DCGEO_DIALECT_MIN_N", "5")
DIALECT_PURITY = _env_float("DCGEO_DIALECT_PURITY", "0.8")
DIALECT_MIN_ACC = _env_float("DCGEO_DIALECT_MIN_ACC", "0.7")
DIALECT_MIN_HOLDOUT = _env_int("DCGEO_DIALECT_MIN_HOLDOUT", "2")
DIALECT_TOKEN_MIN_LEN = _env_int("DCGEO_DIALECT_TOKEN_LEN", "3")
# Supporters agree when their locks lie within this many km (0 = by name).
DIALECT_PLACE_KM = _env_float("DCGEO_DIALECT_PLACE_KM", "40")
# A token on this share of an operator's hostnames is naming structure.
DIALECT_STRUCT_SHARE = _env_float("DCGEO_DIALECT_STRUCT_SHARE", "0.7")
DIALECT_STRUCT_MIN_HOSTS = _env_int("DCGEO_DIALECT_STRUCT_MIN_HOSTS", "20")

# ---------------------------------------------------------------------------
# Reading codes out of hostnames
# ---------------------------------------------------------------------------
REGION_MIN_LEN = _env_int("DCGEO_REGION_MIN_LEN", "3")
METRO_MIN_RANK = _env_float("DCGEO_METRO_MIN_RANK", "0.05")
ALPHA3_COUNTRY = os.environ.get("DCGEO_ALPHA3_COUNTRY", "0") == "1"

# ---------------------------------------------------------------------------
# Buildings
# ---------------------------------------------------------------------------
# Origin ASNs whose PeeringDB presence must not vote for a building.
BGP_EXCLUDE_ASNS = _env_asns("DCGEO_BGP_EXCLUDE",
                             "13194,13649,16509,14618,8075,15169,396982")
# The datacenter step: buildings within this radius of a city claim.
DC_RADIUS_KM = _env_float("DCGEO_DC_RADIUS_KM", "40")
# The OSM widening pull searches for the operators of PeeringDB orgs that
# own at least this many facilities (python -m dcgeo2 buildings fetch --widen).
WIDEN_MIN_FAC = _env_int("DCGEO_WIDEN_MIN_FAC", "5")
# Building placement over a stored run (python -m dcgeo2 buildings place):
# which sources join the PeeringDB replay, whether the low-precision OSM
# operator-name-match rows count, the document-frequency cap of building
# name words, the rDNS token gate (tokens agreeing with the AS set on less
# than MIN_AGREE of at least MIN_N calibration-half hits are switched off),
# the smallest sample a confidence value is quoted from, and the filters of
# city_tokens.csv. DCGEO_IXP_PORTS: route-server port table for the check.
PLACE_OSM = _env_int("DCGEO_PLACE_OSM", "1") == 1
PLACE_RDNS = _env_int("DCGEO_PLACE_RDNS", "1") == 1
PLACE_OPNAME = _env_int("DCGEO_PLACE_OPNAME", "0") == 1
# rDNS site codes whose letters are an IATA metro/airport code ("fra1") and
# that come without an operator token: measured, but used only when 1.
PLACE_METRO_CODES = _env_int("DCGEO_PLACE_METRO_CODES", "0") == 1
PLACE_NAME_MAX_DF = _env_int("DCGEO_PLACE_NAME_MAX_DF", "3")
PLACE_GATE = _env_int("DCGEO_PLACE_GATE", "1") == 1
PLACE_GATE_MIN_N = _env_int("DCGEO_PLACE_GATE_MIN_N", "10")
PLACE_GATE_MIN_AGREE = _env_float("DCGEO_PLACE_GATE_MIN_AGREE", "0.5")
PLACE_CONF_MIN_N = _env_int("DCGEO_PLACE_CONF_MIN_N", "20")
PLACE_TOKEN_MIN_N = _env_int("DCGEO_PLACE_TOKEN_MIN_N", "5")
PLACE_TOKEN_MIN_LIFT = _env_float("DCGEO_PLACE_TOKEN_MIN_LIFT", "5")
IXP_PORTS = os.environ.get("DCGEO_IXP_PORTS", "")
# rDNS AS for IPs without a BGP origin: explicit as<N>.<tld> domains, else
# the origin that >= MIN_SHARE of >= MIN_N of the run's hop IPs under the
# registered domain have (learned per run, written to domain_as.csv).
PLACE_RDNS_AS = _env_int("DCGEO_PLACE_RDNS_AS", "1") == 1
PLACE_DOMAIN_AS_MIN_N = _env_int("DCGEO_PLACE_DOMAIN_AS_MIN_N", "20")
PLACE_DOMAIN_AS_MIN_SHARE = _env_float("DCGEO_PLACE_DOMAIN_AS_MIN_SHARE", "0.8")
# Owner-domain hits are not applied when the operator's hostnames in the city
# carry 2+ distinct PoP codes (its routers are in several sites).
PLACE_OWNER_POP_GUARD = _env_int("DCGEO_PLACE_OWNER_POP_GUARD", "1") == 1
# A hostname token counts as a PoP code when its letters are a metro /
# airport / CLLI code of a place within this many km of the city claim.
PLACE_POP_KM = _env_float("DCGEO_PLACE_POP_KM", "150")
# OSM sites owned by the AS's org: 0 = they only place IPs the PeeringDB step
# could not place (listed apart otherwise); 1 = old behaviour, they join the
# AS set.
PLACE_OSM_OWNER_EXTEND = _env_int("DCGEO_PLACE_OSM_OWNER_EXTEND", "0") == 1
# PoP-code sibling experiment (off): propagate a building within a (domain,
# city, PoP code) group whose >= MIN_LABELS labelled members agree.
PLACE_SIBLINGS = _env_int("DCGEO_PLACE_SIBLINGS", "0") == 1
PLACE_SIB_MIN_LABELS = _env_int("DCGEO_PLACE_SIB_MIN_LABELS", "2")
# Origin ASNs the datacenter step flags (never drops).
DC_WATCH_ASNS = _env_asns("DCGEO_DC_WATCH",
                          ",".join(str(a) for a in sorted(BGP_EXCLUDE_ASNS)))

# ---------------------------------------------------------------------------
# Comparison with IPinfo
# ---------------------------------------------------------------------------
METRO_KM = _env_float("DCGEO_METRO_KM", "40")
BULK_SHARE = _env_float("DCGEO_BULK_SHARE", "0.5")
BULK_MIN_N = _env_int("DCGEO_BULK_MIN_N", "50")

# ---------------------------------------------------------------------------
# Evidence weights: how often each kind of evidence is right on its own.
# Fusion combines them with noisy-OR, so agreeing evidence adds up.
# ---------------------------------------------------------------------------
PRIORS = {
    "ixp": 0.90,              # IP inside an exchange peering LAN
    "dialect_rule": 0.85,     # a mined per-operator rule fired
    "dns_clli": 0.80,         # CLLI code (bstnma = Boston, MA)
    "dns_locode": 0.45,       # UN/LOCODE (usnyc); corroboration only
    "dns_airport": 0.62,      # IATA code of a datacenter city (fra)
    "dns_city": 0.55,         # a city name written out (frankfurt)
    "dns_metro": 0.48,        # IATA city code (lon, par)
    "dns_region": 0.45,       # region / state code (nsw, tas)
    "dns_airport_other": 0.30,  # any other airport (DCGEO_ALL_AIRPORTS=1)
    "dns_country": 0.25,      # bare country code (de)
    "asn_facility": 0.55,     # origin ASN present in exactly one building
    "neighbor": 0.45,         # adjacent hop with a locked city
    "disk": 0.50,             # nearest city inside a small probe disk
    "fac_brand": 0.75,        # hostname names the building's operator
    "fac_code": 0.80,         # ... and its facility code (fr5)
    "fac_ixp": 0.45,          # the exchange is housed in this building
    "fac_netfac": 0.35,       # the operator lists presence here
    "fac_org": 0.70,          # the operator's org owns this building
    "fac_org_sib": 0.30,      # a sibling ASN of the org is present here
    "fac_lone": 0.30,         # the only building in the city
}
