"""prerun/ — STAGE 1: THE STATIC TRUTHS, before any traceroute.

What the world publishes about itself: places, buildings, exchanges,
address ownership, where the probes stand. Built once from published
dumps, then reused by every run — nothing here depends on a measurement.

    build_place_tables.py  downloads GeoNames, UN/LOCODE and OpenTravelData
                           and builds the four place CSVs plus
                           MANIFEST.json (`dcgeo reference --refresh`)
    read_place_tables.py   reads those CSVs: countries, subdivisions, metro
                           codes, CLLI
    load_peeringdb.py      PeeringDB dump → DB tables (facilities, netfac,
                           network, ixfac, IXP prefixes)
    load_bgp_origins.py    parses a RIS bview snapshot into a prefix →
                           origin-AS table, then loads it into the DB
    build_probe_disks.py   probe locations + per-IP RTTs → a distance
                           circle around the probe for each IP, plus
                           anycast flags
"""
