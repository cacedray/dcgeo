"""Paths and tunable numbers of dcgeo2.

Each value can be overridden with the environment variable named next to it,
so the same code runs on Windows, on a Linux cluster and inside Docker
without edits. Settings of the external tools live with the code that calls
them: ZDNS_* in ingest/reverse_dns.py, DCGEO_*_CMD in ingest/parser_tool.py,
download URLs and credentials in ingest/download.py and ingest/mirror.py.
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

# the IPinfo snapshot mirror that carries the IPinfo snapshots.
MIRROR_CREDS = _env_path("DCGEO_MIRROR_CREDS", _DOWNLOADS / "credentials.json")
MIRROR_IPINFO_BUCKET = os.environ.get("DCGEO_MIRROR_IPINFO", "ipinfo-full")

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
