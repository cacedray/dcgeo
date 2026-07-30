"""locate/ — FROM EVIDENCE TO A VERDICT.

    signals.py     each kind of evidence -> located Candidates
                   (ixp / dns / disk / neighbor — IPinfo cannot score)
    scoring.py     many Candidates -> one scored verdict (noisy-OR fusion,
                   v2: geometry groups + per-token dedup + granularity)
    verdict.py     the front doors: locate() for one IP/hostname,
                   locate_trace() for a LIVE traceroute (M3 neighbor +
                   city_rtt corroboration — the delta-veto is deleted)
    trace_batch.py the whole-dump batch scorer over context files
    facility.py    city verdict -> ranked PeeringDB facilities (the building)
"""
from .verdict import city_coords, locate, locate_trace, nearest_city

__all__ = ["locate", "locate_trace", "city_coords", "nearest_city"]
