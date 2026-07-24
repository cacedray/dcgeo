"""locate/ — FROM EVIDENCE TO A VERDICT.

    signals.py   each kind of evidence -> located Candidates
    scoring.py   many Candidates -> one scored verdict (noisy-OR fusion)
    verdict.py   the front doors: locate() for one IP/hostname,
                 locate_trace() for a whole traceroute (+ RTT physics check)
    facility.py  city verdict -> ranked PeeringDB facilities (the building)
"""
from .verdict import (KM_PER_MS, SLACK_MS, VETO_FACTOR, city_coords, locate,
                      locate_trace)

__all__ = ["locate", "locate_trace", "city_coords",
           "KM_PER_MS", "SLACK_MS", "VETO_FACTOR"]
