"""run/ — STAGE 3: THE RUN. Evidence -> locks -> the decision table.

    pass0.py     instruments on every hop, NO cities: the path-union graph,
                 probe PATH DISKS, reverse-DNS with status, IXP LAN and BGP
                 origin per IP
    signals.py   each kind of evidence -> located Candidates
                 (ixp / dns / disk / neighbor — IPinfo cannot score)
    scoring.py   many Candidates -> one scored verdict (noisy-OR fusion,
                 geometry groups + per-token dedup + granularity)
    lock.py      the lock loop: class + probe disk + T gates, refusal codes,
                 G=1 inheritance, the pass schedule
    dialect.py   what the engine teaches itself: "on THIS operator, THIS
                 token means THIS city" — mined from generation-0 locks
                 only, never from the comparator, gated by support, purity
                 and holdout-on-locks accuracy
    dialect_frozen.py   the seed rules that ride above the mined table
    facility.py  a city lock -> ranked PeeringDB buildings
    datacenter.py  every city claim -> PeeringDB buildings, the plain
                 cascade (exchange LAN, then origin AS): one / multiple /
                 not-in-peeringdb / no-asn / none
    geometry.py  probe disks and city coordinates, used by every stage
    stages.py    `run`    — the stage sequence over an existing world
    indrun.py    `indrun` — the same sequence in a fresh, independent world
    decision.py  ONE ROW PER HOP IP with every input and every intermediate
                 decision (see DECISION_TABLE.md)
"""
