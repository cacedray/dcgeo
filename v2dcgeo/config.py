"""v2 knobs, in one place — everything env-overridable, like dcgeo's config.

Shared paths and measured priors come straight from the frozen v1 config
(dcgeo/core/config.py): DATA, CACHE, REPORTS, the truth-DB rule, PRIORS,
KM_PER_MS, DISK_SLACK_KM. Only what the bootstrap rewrite ADDS lives here.
"""
from __future__ import annotations

import os

from dcgeo.core import config as v1

# ---------------------------------------------------------------------------
# where v2 state lives (v1's dcgeo/data/ directory, separate DB files)
# ---------------------------------------------------------------------------
DB_PATH = v1.DATA / os.environ.get("V2_DB_NAME", "v2dcgeo.db")

# ---------------------------------------------------------------------------
# the live vantage: the house is a probe (G=1 geometry, not a smaller
# product). Coordinates are required for live path disks; the default is
# the Kassel city center — at 100 km/ms physics a few km of fuzz is noise.
# ---------------------------------------------------------------------------
VANTAGE_LAT = float(os.environ.get("V2_VANTAGE_LAT", "51.3127"))
VANTAGE_LON = float(os.environ.get("V2_VANTAGE_LON", "9.4797"))

# ---------------------------------------------------------------------------
# Pass 1..N lock gates
# ---------------------------------------------------------------------------
# Source classes eligible to LOCK (plus per-class extra gates enforced in
# lock.py: dns_city only as the FULL city word, dns_airport only with a
# country corroboration among the hostname's tokens). dns_metro/dns_region/
# dns_country can corroborate but never lock alone. A raw p >= 0.85 gate
# would block dns_airport (prior 0.62) until a dialect exists — the
# chicken-and-egg the class gate solves.
LOCK_CLASSES = frozenset(os.environ.get(
    "V2_LOCK_CLASSES",
    "ixp,dns_airport,dns_clli,dns_locode,dns_city,dialect_rule").split(","))

# T = how strong THIS hop's fused evidence must be, per pass (pass k uses
# entry k-1, the last entry repeats). The exact schedule is an open tunable
# (plan: "0.70 -> 0.50 vs stop-on-flatten"); the class+disk gate is the
# primary filter, T is a floor under it. 0.55 admits a lone full city word
# in pass 1 (its measured prior), later passes drop slightly.
T_SCHEDULE = [float(x) for x in os.environ.get(
    "V2_T_SCHEDULE", "0.55,0.50,0.50").split(",") if x]
MAX_PASSES = int(os.environ.get("V2_MAX_PASSES", "4"))
# stop when a pass adds fewer new locks than this share of the total
STOP_FRAC = float(os.environ.get("V2_STOP_FRAC", "0.005"))

# physics-only (gen-0 "probe") locks: a sound disk this tight names the
# nearest known city without any hostname — v1's Phase R standalone rule
# (IPmap single-radius style, DISK_STANDALONE_KM), same 100 km bound.
DISK_LOCK_KM = float(os.environ.get("V2_DISK_LOCK_KM", str(v1.DISK_STANDALONE_KM)))

# shared-prefix prior (live traces): the first hops of the house's ISP stay
# in the house metro until disk or names disagree. Applied as a WEAK
# candidate (never a lock class) for hops within this RTT of the vantage.
PROBE_METRO_MS = float(os.environ.get("V2_PROBE_METRO_MS", "2.0"))
PROBE_METRO_WEIGHT = float(os.environ.get("V2_PROBE_METRO_WEIGHT", "0.45"))

# G=1 inheritance (pass 2+): reuse v1's measured from_neighbor operating
# point — adjacent gen-0 anchor, |delta_median| <= 1 ms, SINGLE distinct
# anchor city (>= 2 = ambiguity flag, produces nothing).
NEIGHBOR_DELTA_MS = v1.NEIGHBOR_DELTA_MS

# ---------------------------------------------------------------------------
# dialect mining (gen-0 locks only — never IPinfo, never inherited cities)
# ---------------------------------------------------------------------------
DIALECT_WEIGHT = float(os.environ.get("V2_DIALECT_WEIGHT", "0.85"))
DIALECT_MIN_N = int(os.environ.get("V2_DIALECT_MIN_N", "5"))        # gen-0 lock IPs
DIALECT_PURITY = float(os.environ.get("V2_DIALECT_PURITY", "0.8"))  # top-city share
DIALECT_MIN_ACC = float(os.environ.get("V2_DIALECT_MIN_ACC", "0.7"))  # holdout-on-locks
DIALECT_MIN_HOLDOUT = int(os.environ.get("V2_DIALECT_MIN_HOLDOUT", "2"))
DIALECT_TOKEN_MIN_LEN = int(os.environ.get("V2_DIALECT_TOKEN_LEN", "3"))

# convenient re-exports so v2 modules import ONE config
PRIORS = v1.PRIORS
KM_PER_MS = v1.KM_PER_MS
DISK_SLACK_KM = v1.DISK_SLACK_KM
GEOMETRY_MERGE_KM = v1.GEOMETRY_MERGE_KM
DATA = v1.DATA
REPORTS = v1.REPORTS
CACHE = v1.CACHE
