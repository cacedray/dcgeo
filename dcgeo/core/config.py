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
# The two runtime folders. INPUT is what the world gave us; OUTPUT is what
# dcgeo made. Nothing is filed by how big it is or when it was written --
# only by which side of that line it falls on, so a folder never lies about
# what it holds. Both are gitignored; INPUT is re-downloadable, OUTPUT is
# re-derivable from INPUT.
# ---------------------------------------------------------------------------
INPUT = Path(os.environ.get("DCGEO_INPUT", PKG / "input"))
OUTPUT = Path(os.environ.get("DCGEO_OUTPUT", PKG / "output"))
OUTPUT.mkdir(parents=True, exist_ok=True)

# --- OUTPUT: everything dcgeo produced -------------------------------------
DB_PATH = Path(os.environ.get("DCGEO_DB", OUTPUT / "dcgeo.db"))

# One folder per RUN, named after the run (store/ledger.new_run_id:
# 15-09-2026-indrun-16-42-07), holding EVERYTHING the run wrote, every file
# prefixed with that name: <run>.db (+ -wal/-shm), <run>.truth.db,
# <run>.report.txt/.json, <run>.decisions.csv/.decisions.manifest.json,
# <run>.preload.csv/.vantages.csv. A run is then one thing to keep, copy or
# delete — runs used to scatter over runs/, reports/ and decisions/ under
# three different timestamps. The flywheel DB (DB_PATH) is deliberately NOT
# in here: it is the one piece of state that outlives every run. context/ and
# cache/ stay shared too — several runs read the same parts and resolutions.
RUNS = Path(os.environ.get("DCGEO_RUNS", OUTPUT / "runs"))

CONTEXT = Path(os.environ.get("DCGEO_CONTEXT", OUTPUT / "context"))
                                            # per-dump context files:
                                            # one row per hop occurrence
CACHE = OUTPUT / "cache"                    # reverse-DNS resolution caches

# The COMPARATOR database (IPinfo epochs) lives in its OWN file so no scoring
# code can even accidentally join against it — it is opened only by the
# compare stage, after prediction. Runs with a custom --db get a sibling
# `<db>.truth.db` (see compare/truth.py).
TRUTH_DB = Path(os.environ.get("DCGEO_TRUTH", OUTPUT / "truth.db"))

# --- INPUT: the raw downloads, never modified ------------------------------
REFERENCE_RAW = Path(os.environ.get("DCGEO_REFERENCE_RAW",
                                    INPUT / "reference_raw"))

# ---------------------------------------------------------------------------
# Where dcgeo READS: the input dumps (never modified)
#
# Two kinds of input, and the difference is the whole point of this section:
#
#   REFERENCE  static, published, small, TRACKED in git under repo data/ —
#              airports.dat, cities15000.txt, unlocode.csv, reference/*.csv
#              with its MANIFEST (url + sha256 + date per source). These do
#              not carry an epoch: a rebuild is a new release, not a new day.
#   SNAPSHOTS  dated observations of a living system — PeeringDB, RIS bview,
#              Atlas traceroutes, probe archives, IPinfo. Big, gitignored,
#              one subfolder per source under DUMPS, and the DATE IN THE NAME
#              is what "newest" means (collect/dumps.py). NEVER hardcode one:
#              a dated literal here silently pins the whole engine to an old
#              epoch. Pass a path, or let discovery pick.
# ---------------------------------------------------------------------------
_DL = Path.home() / "Downloads"

# Repo-level data/ — checked-in REFERENCE tables dcgeo reads, tracked in git
# and shared by every checkout. Distinct from INPUT above (dcgeo/input/),
# which holds the big DATED snapshots and is gitignored.
REFDATA = ROOT / "data"

# The snapshot root: one subfolder per source, so 20 GB of dumps stays
# readable and a source can be pruned on its own.
#     dumps/atlas/      traceroute-<date>T<hh>.bz2      (RIPE Atlas)
#     dumps/peeringdb/  peeringdb_2_dump_<date>.json    (CAIDA mirror)
#     dumps/bgp/        bgp_prefix_origin.<date>.csv.gz + bview.<rrc>.<date>.gz
#     dumps/probes/     probes.<date>.json.bz2          (Atlas probe archive)
#     dumps/ipinfo/     ipinfo_location.<date>.json.gz  (comparator only)
#     dumps/caida/      caida-cycle-<date>/*.warts.gz   (Ark team-probing)
DUMPS = Path(os.environ.get("DCGEO_DUMPS", INPUT / "dumps"))

AIRPORTS = Path(os.environ.get("DCGEO_AIRPORTS", REFDATA / "airports.dat"))

# Snapshot OVERRIDES. Unset by default ON PURPOSE — see the note above; with
# no override every caller takes the newest local dump of that kind.
PEERINGDB = (Path(os.environ["DCGEO_PEERINGDB"])
             if os.environ.get("DCGEO_PEERINGDB") else None)

# the IPinfo snapshot mirror (ipinfo-full daily snapshots, ripe-atlas
# HOURLY traceroute dumps, peeringdb back to 2010). Credentials are the
# console's "Access Keys" export; the account is read-only by policy.
MIRROR_CREDS = Path(os.environ.get(
    "DCGEO_MIRROR_CREDS", _DL / "credentials.json"))
MIRROR_IPINFO_BUCKET = os.environ.get("DCGEO_MIRROR_IPINFO", "ipinfo-full")
MIRROR_ATLAS_BUCKET = os.environ.get("DCGEO_MIRROR_ATLAS", "ripe-atlas")

# M-Lab scamper1 traceroutes (public GCS bucket — no credentials). A fetch
# takes the MLAB_HOURS before the window end, by the timestamp in each file
# name. 24 because one M-Lab day was 3.1x the unique hop IPs of one Atlas
# hour (retro runs, 2026-08-06); an hour of it would barely register.
MLAB_HOURS = int(os.environ.get("DCGEO_MLAB_HOURS", "24"))
MLAB_WORKERS = int(os.environ.get("DCGEO_MLAB_WORKERS", "16"))

# Directories scanned when you don't pass a dump path (the picker in
# collect/dumps.py). Each is searched RECURSIVELY, so DUMPS' per-source
# subfolders are found and a flat folder (Downloads) still works. Separate
# several dirs with the OS path separator (";" on Windows, ":" on Linux).
DUMP_DIRS = [Path(p) for p in os.environ.get(
    "DCGEO_DUMP_DIRS", os.pathsep.join(str(p) for p in (_DL, DUMPS))
).split(os.pathsep) if p]

# BGP prefix -> origin-ASN table, extracted from a RIS latest-bview.gz by
# `fetch bgp` (collect/fetch.py); a run imports it into prefix_origin.
BGP_ORIGINS = Path(os.environ.get(
    "DCGEO_BGP_ORIGINS", REFDATA / "bgp_prefix_origin.csv.gz"))

# ASNs whose netfac presence must NOT vote for a building (fac_bgp signal).
# First group: measured wrong on a 50/50 HOLDOUT split of the eval CSV
# (archive/experiment/scripts/bgp_exclude_holdout.py, 2026-07-26): only
# 13194 + 13649 survive both split mirrors (precision 80->89% and 86->92% on the
# respective holdouts). Second group: hyperscalers, whose serving buildings
# are own-builds absent from PeeringDB — their netfac rows are peering
# points only (a prior, not a measurement).
BGP_EXCLUDE_ASNS = frozenset(
    int(a) for a in os.environ.get(
        "DCGEO_BGP_EXCLUDE",
        "13194,13649,"                           # holdout-validated wrong
        "16509,14618,8075,15169,396982"          # AWS, AWS, Azure, Google, GCP
    ).split(",") if a.strip())

# The datacenter step (run/datacenter.py). A city claim reaches every
# PeeringDB building within this radius: PeeringDB files buildings under
# suburbs (Ashburn, Slough, Secaucus), and on the 15-09-2026 run exact
# city names found a building for 74.4% of city claims vs 96.3% at 40 km.
DC_RADIUS_KM = float(os.environ.get("DCGEO_DC_RADIUS_KM", "40"))
# origin ASNs the datacenter step FLAGS, never drops (dc_watch_asn): by
# default the fac_bgp exclusion list above, so a report can show the
# numbers with and without clouds and the measured-wrong ASNs.
DC_WATCH_ASNS = frozenset(
    int(a) for a in os.environ.get(
        "DCGEO_DC_WATCH", ",".join(str(a) for a in sorted(BGP_EXCLUDE_ASNS))
    ).split(",") if a.strip())

# RIPE Atlas probe coordinates: a DATED archive like the rest (`fetch probes`
# downloads dumps/probes/probes.<date>.json.bz2). Probes are REQUIRED — no
# path disk, no lock — but the file is discovered, not named here.
PROBES = (Path(os.environ["DCGEO_PROBES"])
          if os.environ.get("DCGEO_PROBES") else None)

# ---------------------------------------------------------------------------
# Physics + gating constants — every one measured, see the cited doc.
# ---------------------------------------------------------------------------
KM_PER_MS = float(os.environ.get("DCGEO_KM_PER_MS", "100"))  # light in fiber, round trip
# from_neighbor operating point (PATH_STRUCTURE_FINDINGS.md: <=1 ms ->
# 60.4% within 40 km, median 7 km; accuracy FALLS with looser budgets)
NEIGHBOR_DELTA_MS = float(os.environ.get("DCGEO_NEIGHBOR_DELTA", "1.0"))
# the edge INTO a traced destination carries the host's echo-reply time, not
# a router's: measured 2026-10-10 (experiment/md/DEEP_ANALYSIS_2026-10-10.md
# §3.1) destination edges at 1-2 ms match IPinfo 80.8 %, hops only 75.7 %
NEIGHBOR_DST_DELTA_MS = float(os.environ.get("DCGEO_NEIGHBOR_DST_DELTA", "2.0"))
# probability of a G=1 lock that passed EVERY inheritance gate (one anchor
# city, delta budget, agreeing verdict, inside the hop's own disk). The 0.45
# candidate prior alone can never clear the 0.50 pass floor; the gate set
# measures 86-92 % on hops (DEEP_ANALYSIS §3.1). 0 = stock behaviour.
NEIGHBOR_LOCK_P = float(os.environ.get("DCGEO_NEIGHBOR_LOCK_P", "0.75"))
# a lock made before a dialect rule existed is re-scored when a rule mined
# later in the run hits its hostname, and takes the new lock when it is
# stronger and names the same place (within METRO_KM). Without it NTT
# frnkge13 stays a 0.55 disk lock beside its own 0.865 rule (DEEP_ANALYSIS
# §3.8: 4.2 % of Kassel hop slots). 0 = locks are final, as before.
LOCK_UPGRADE = int(os.environ.get("DCGEO_LOCK_UPGRADE", "1"))
# probe-disk soundness slack (PIPELINE_AUDIT §1: raw validity 93.9%,
# violations concentrated in anycast; slack absorbs coordinate fuzz)
DISK_SLACK_KM = float(os.environ.get("DCGEO_DISK_SLACK_KM", "30"))
DISK_STANDALONE_KM = float(os.environ.get("DCGEO_DISK_STANDALONE_KM", "100"))
# probe sanitization (Trust-But-Verify screen) — OFF in the engine (no
# comparator byte before the compare stage); the thresholds stay for the
# post-run audit in collect/probes.sanitize
PROBE_BAD_SHARE = float(os.environ.get("DCGEO_PROBE_BAD_SHARE", "0.05"))
PROBE_MIN_N = int(os.environ.get("DCGEO_PROBE_MIN_N", "50"))
# comparison: the field-standard metro credit radius, and the bulk-default
# cell detector (Ashburn/tfbnw class artifacts in the comparator)
METRO_KM = float(os.environ.get("DCGEO_METRO_KM", "40"))
BULK_SHARE = float(os.environ.get("DCGEO_BULK_SHARE", "0.5"))
BULK_MIN_N = int(os.environ.get("DCGEO_BULK_MIN_N", "50"))
# fusion: candidates whose places lie within this radius are ONE place
# ("Frankfurt" vs "Frankfurt am Main" reinforce instead of competing)
GEOMETRY_MERGE_KM = float(os.environ.get("DCGEO_GEOMETRY_MERGE_KM", "25"))

# ---------------------------------------------------------------------------
# The lock loop (run/lock.py)
# ---------------------------------------------------------------------------
# Source classes eligible to LOCK (plus per-class extra gates enforced in
# lock.py: dns_city only as the FULL city word, dns_airport only with a
# country corroboration among the hostname's tokens). dns_metro/dns_region/
# dns_country can corroborate but never lock alone.
LOCK_CLASSES = frozenset(os.environ.get(
    "DCGEO_LOCK_CLASSES",
    "ixp,dns_airport,dns_clli,dns_city,dialect_rule").split(","))
# dns_locode left the lock classes 2026-10-10: in router names it is 72 %
# right, in server names 2-6 % ("front", "delta", "dedic" read as
# FR-ONT, ...). It corroborates; real router LOCODEs come back as dialects.
# T = how strong THIS hop's fused evidence must be, per pass (pass k uses
# entry k-1, the last entry repeats). The class+disk gate is the primary
# filter, T is a floor under it. 0.55 admits a lone full city word in
# pass 1 (its measured prior), later passes drop slightly.
T_SCHEDULE = [float(x) for x in os.environ.get(
    "DCGEO_T_SCHEDULE", "0.55,0.50,0.50").split(",") if x]
MAX_PASSES = int(os.environ.get("DCGEO_MAX_PASSES", "4"))
# stop when a pass adds fewer new locks than this share of the total
STOP_FRAC = float(os.environ.get("DCGEO_STOP_FRAC", "0.005"))
# physics-only (gen-0 "disk") locks: a sound disk this tight names the
# nearest known city without any hostname (IPmap single-radius style)
DISK_LOCK_KM = float(os.environ.get("DCGEO_DISK_LOCK_KM", str(DISK_STANDALONE_KM)))

# ---------------------------------------------------------------------------
# The live vantage (ask/live.py): the house is a probe (G=1 geometry).
# Coordinates are required for live path disks; the default is the Kassel
# city center — at 100 km/ms physics a few km of fuzz is noise.
# ---------------------------------------------------------------------------
VANTAGE_LAT = float(os.environ.get("DCGEO_VANTAGE_LAT", "51.3127"))
VANTAGE_LON = float(os.environ.get("DCGEO_VANTAGE_LON", "9.4797"))
# where our own scamper campaign machine stands (collect/sources/scamper.py):
# DCGEO_SCAMPER_VANTAGE="lat,lon"; default the house vantage above (Kassel)
SCAMPER_VANTAGE_LAT, SCAMPER_VANTAGE_LON = (
    float(x) for x in os.environ.get(
        "DCGEO_SCAMPER_VANTAGE", f"{VANTAGE_LAT},{VANTAGE_LON}").split(","))
# shared-prefix prior (live traces): the first hops of the house's ISP stay
# in the house metro until disk or names disagree. Applied as a WEAK
# candidate (never a lock class) for hops within this RTT of the vantage.
PROBE_METRO_MS = float(os.environ.get("DCGEO_PROBE_METRO_MS", "2.0"))
PROBE_METRO_WEIGHT = float(os.environ.get("DCGEO_PROBE_METRO_WEIGHT", "0.45"))

# ---------------------------------------------------------------------------
# Dialect mining (run/dialect.py) — from gen-0 locks only, never from the
# comparator, never from inherited cities.
# ---------------------------------------------------------------------------
DIALECT_WEIGHT = float(os.environ.get("DCGEO_DIALECT_WEIGHT", "0.85"))
DIALECT_MIN_N = int(os.environ.get("DCGEO_DIALECT_MIN_N", "5"))        # gen-0 lock IPs
DIALECT_PURITY = float(os.environ.get("DCGEO_DIALECT_PURITY", "0.8"))  # top-city share
DIALECT_MIN_ACC = float(os.environ.get("DCGEO_DIALECT_MIN_ACC", "0.7"))  # holdout-on-locks
DIALECT_MIN_HOLDOUT = int(os.environ.get("DCGEO_DIALECT_MIN_HOLDOUT", "2"))
DIALECT_TOKEN_MIN_LEN = int(os.environ.get("DCGEO_DIALECT_TOKEN_LEN", "3"))
# purity and holdout judge supporters by PLACE: a supporter agrees when its
# lock lies within this many km of the rule's place. Physics locks name the
# nearest known city, so one metro's locks carry suburb names (offenbach /
# frankfurt am main / kelsterbach) and a NAME purity never reaches 80 % for
# the busiest backbone codes (NTT frnkge, londen). 0 = by name, as before.
DIALECT_PLACE_KM = float(os.environ.get("DCGEO_DIALECT_PLACE_KM", "40"))
# a token on at least this share of the operator's corpus hostnames is the
# naming skeleton, not a place (virginm "cable", telus "ipv", cogent
# "atlas"): measured share > 0.9 -> 23 % right, <= 0.1 -> 91 %. 0 = off.
DIALECT_STRUCT_SHARE = float(os.environ.get("DCGEO_DIALECT_STRUCT_SHARE", "0.7"))
DIALECT_STRUCT_MIN_HOSTS = int(os.environ.get("DCGEO_DIALECT_STRUCT_MIN_HOSTS", "20"))
# a physics-only lock names the METRO (the known city with the most
# PeeringDB buildings within this many km of the nearest one), not the
# airport suburb next to the probe. 0 = nearest city, as before.
DISK_METRO_KM = float(os.environ.get("DCGEO_DISK_METRO_KM", "40"))

# ---------------------------------------------------------------------------
# Reference tables (prerun/read_place_tables.py, built by
# prerun/build_place_tables.py).
# Derived from published sources — GeoNames, UN/LOCODE, OpenTravelData —
# and tracked under data/reference/ with a MANIFEST recording each source's
# URL, sha256 and download date. No place data is written in code.
# ---------------------------------------------------------------------------
# How long a subdivision code must be to be readable out of a hostname.
# Two-letter ISO 3166-2 codes (AU "sa"/"wa", US "in"/"or") collide with
# interface names and English words far too often; three-letter codes still
# collide with IATA codes (AF-FRA is Farah province) but ride at the
# corroboration-only dns_region weight and must survive the probe disk.
REGION_MIN_LEN = int(os.environ.get("DCGEO_REGION_MIN_LEN", "3"))
# An IATA CITY code is read only when OpenTravelData's travel page
# rank clears this. The data separates cleanly at 0.05: every metro
# the old hand-written table listed scores >= 0.157 (Frankfurt 0.71,
# Atlanta 0.76), while the three-letter codes that are really network
# vocabulary in router names score exactly 0.0 — NTT (Niuatoputapu,
# Tonga), GTT (Georgetown), MSW (Massawa), RCR, FAB (Farnborough).
METRO_MIN_RANK = float(os.environ.get("DCGEO_METRO_MIN_RANK", "0.05"))
# Emit a country candidate for ISO 3166-1 ALPHA-3 codes ("sgp", "deu").
# OFF, and measured: on the 2026-08-24 corpus the reading fires on 9,058
# hostnames and the top hits are network vocabulary, not places — "nic"
# (network interface card) read as Nicaragua 731x, "sdn" (software-defined
# network) as Sudan 448x, "gin" as Guinea 4,143x, "col" as Colombia,
# "mar" as Morocco. The 2-letter whole-label hint already covers the
# honest cases, and a per-operator dialect relearns the rest. Turning this
# on also silently drops the 18 alpha-3 codes that ARE readable city codes
# (fra, can, ind, mex, per, phl ...), which is why it can never be the
# fix for one of them.
ALPHA3_COUNTRY = os.environ.get("DCGEO_ALPHA3_COUNTRY", "0") == "1"

# Optional extra gazetteer sources — STATIC reference, so they live in repo
# data/ beside airports.dat and reference/, not in the scratch dir. Absent,
# dns_city loses its long tail and dns_locode goes silent; `fetch gazetteer`
# downloads both. Sources:
#   GeoNames  : https://download.geonames.org/export/dump/cities15000.zip (unzip the .txt)
#   UN/LOCODE : https://unece.org/trade/cefact/unlocode-code-list-country-and-territory
GEONAMES = Path(os.environ.get("DCGEO_GEONAMES", REFDATA / "cities15000.txt"))
LOCODE = Path(os.environ.get("DCGEO_LOCODE", REFDATA / "unlocode.csv"))
GEONAMES_MIN_POP = int(os.environ.get("DCGEO_GEONAMES_MIN_POP", "50000"))
# Index every airport code (not only the ones whose city hosts a datacenter).
# More matches, but 3-letter codes collide a lot, so it's off by default.
INCLUDE_ALL_AIRPORTS = os.environ.get("DCGEO_ALL_AIRPORTS", "0") == "1"

# ---------------------------------------------------------------------------
# Signal reliability priors — the heart of the scoring.
#
# Each number answers: "if ONLY this kind of evidence fired, how often is the
# suggested place actually right?" They were measured on this repo's own
# data (IXP: 96% country / 89% city; airport: 64% city; plain city word:
# 50%), then rounded to stable values. The fusion scorer (run/scoring.py)
# combines several of these with noisy-OR, so two medium signals that AGREE
# beat one strong signal. The lock gates (run/lock.py) sit ON TOP of the
# fused probability: a class + the probe disk + the pass floor.
#
# Values below 0.5 mean: "never enough on its own" — a metro/region/country
# hint only contributes when some other evidence corroborates the same place.
# ---------------------------------------------------------------------------
PRIORS = {
    "ixp": 0.90,             # IP inside a PeeringDB exchange peering LAN
    "dialect_rule": 0.85,    # a stored per-operator dialect fired (run/dialect.py)
    "dns_clli": 0.80,        # 6-char CLLI code (bstnma = Boston, MA) — rare collisions
    "dns_locode": 0.45,      # 5-char UN/LOCODE (usnyc) — corroboration only
                             # since 2026-10-10 (words: front, delta, dedic)
    "dns_airport": 0.62,     # IATA code of a city that hosts a datacenter (fra)
    "dns_city": 0.55,        # a city name written out in the hostname (frankfurt)
    "dns_metro": 0.48,       # IATA metro code (lon, par) — needs corroboration
    "dns_region": 0.45,      # region/state code (nsw, tas) — coarse, needs corroboration
    "dns_airport_other": 0.30,  # any other airport code (only with DCGEO_ALL_AIRPORTS)
    "dns_country": 0.25,     # bare country code (de) — consistency check only
    "asn_facility": 0.55,    # BGP origin ASN lists exactly ONE facility in the
                             # city (measured 2026-07-22 on hostname-proven
                             # hops: 55% raw — ASN_FACILITY_FINDINGS.md)
    "neighbor": 0.45,        # from_neighbor: adjacent single-city anchor,
                             # <=1 ms — measured 60.4% within 40 km
                             # (PATH_STRUCTURE_FINDINGS); never certainty
    "disk": 0.50,            # standalone locator: nearest city inside a
                             # <=100 km probe disk (IPmap single-radius
                             # reports 80.3% city; ours is in the run report)
    "probe_metro": PROBE_METRO_WEIGHT,  # live shared-prefix prior (see above)
    # facility-level signals (run/facility.py), measured in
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
