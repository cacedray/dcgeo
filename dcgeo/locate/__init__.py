"""locate/ — FROM EVIDENCE TO A VERDICT, AND FROM A VERDICT TO A LOCK.

    signals.py   each kind of evidence -> located Candidates
                 (ixp / dns / disk / neighbor — IPinfo cannot score)
    scoring.py   many Candidates -> one scored verdict (noisy-OR fusion,
                 geometry groups + per-token dedup + granularity)
    lock.py      the lock loop: class + probe disk + T gates, refusal
                 codes, G=1 inheritance, the pass schedule
    live.py      `find` and the live `traceroute` (the house as a probe)
    verdict.py   locate() for one target + the shared geometry helpers
                 (node_disk, city_coords, nearest_city)
    facility.py  city lock -> ranked PeeringDB facilities (the building)
"""
from .verdict import city_coords, locate, nearest_city, node_disk

__all__ = ["locate", "city_coords", "nearest_city", "node_disk"]
