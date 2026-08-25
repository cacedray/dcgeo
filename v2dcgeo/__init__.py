"""v2dcgeo — the bootstrap rewrite of the locate engine (lock loop + dialects).

v1.0 (`dcgeo/`) stays the frozen, running system; this package IMPORTS it
and never edits it. What changes is the ORDER, not the signals
(experiment/md/BOOTSTRAP_PIPELINE_THINKING.md):

    Pass 0   instruments, no city: probe path disks (even for IPs the Atlas
             census never saw), PTR tokens, IXP LPM candidate, BGP origin,
             and the path-union graph (nodes/edges with appearance counts).
    Pass 1   LOCK what physics + strong naming make undeniable: a source-
             class gate (ixp / airport / clli / locode / full city word /
             dialect) AND the probe disk. IXP keeps its measured 0.90 —
             high-grade evidence, no longer a place FACT.
    dialect  mine per-operator abbreviations (`kas` -> Kassel on Unity
             Media) from GENERATION-0 locks only — never from IPinfo,
             never from inherited cities. Persisted, so later runs and the
             house campaign start with a grown lexicon.
    Pass 2+  lower T slightly; inherit one hop (G=1) from gen-0 locks only.
    then     facility rank on locked cities, grade vs IPinfo (never fused).

Two protocols share the engine:

    indrun   fresh DB, zero prior state, dialect table starts EMPTY —
             "what does one dump teach from nothing?" (the fair paper number)
    run      an existing v2 DB — stored dialects apply as Pass-1 evidence,
             new gen-0 locks may append. The flywheel across dumps and the
             live house vantage (a G=1 probe at configured coordinates).

Kept from v1.0 by import: the Rust context parse, PeeringDB/gazetteer/BGP
references, the DNS microscope (tokenize/decode/places), fusion v2, the
facility ranker with its brand/IXP certainty gate, harness-v2 grading, and
the architectural rule that IPinfo lives in a separate truth DB opened only
after prediction.

Entry point:  python -m v2dcgeo indrun|run|find|traceroute|...
"""
from __future__ import annotations

import sys
from pathlib import Path

# the frozen v1 package lives next to this one at the repo root; make sure
# `import dcgeo` works no matter where the caller started python from
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

__version__ = "2.0.0a2"
