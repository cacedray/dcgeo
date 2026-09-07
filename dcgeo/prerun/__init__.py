"""prerun/ — STAGE 1: THE STATIC TRUTHS, before any traceroute.

What the world publishes about itself: places, buildings, exchanges,
address ownership, where the probes stand. Built once from published
dumps, then reused by every run — nothing here depends on a measurement.

    build.py      `dcgeo reference` — the ONLY place place-data enters the
                  system: GeoNames, UN/LOCODE and OpenTravelData -> the four
                  small tables + MANIFEST.json (source URL, sha256, date)
    places.py     reads those tables: countries, ISO 3166-2 subdivisions,
                  IATA city codes, CLLI. Invents nothing.
    peeringdb.py  facilities (the buildings), exchange peering LANs, orgs
    bgp.py        prefix -> origin ASN, from a RIS latest-bview
    probes.py     RIPE probe coordinates -> per-IP path disks, anycast flags
"""
