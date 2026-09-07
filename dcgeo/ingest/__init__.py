"""ingest/ — GETTING DATA IN.

Everything that reads an external file or talks to the network lives here.
Nothing in this package interprets hostnames or scores anything — it only
fills tables.

    dumps.py      find dump files on disk (newest by name-date) + the picker
    fetch.py      download the newest inputs (Atlas, PeeringDB, RIS bview,
                  probes, gazetteer files, IPinfo with a token, snapshot mirror)
    atlas.py      RIPE Atlas traceroute dumps -> CONTEXT files (one row per
                  hop occurrence) + graph TSVs, via the dcgeo-parse helper
    ptr.py        bulk reverse-DNS (zdns in Docker; gethostbyaddr fallback)
                  with the status-carrying cache (resolve_cached)
    probes.py     RIPE probe coordinates -> per-IP path disks + anycast flags
    peeringdb.py  the reference tables from a PeeringDB dump
    bgp.py        prefix -> origin ASN from a RIS bview
    ipinfo.py     stream an IPinfo dump into the SEPARATE comparator DB
"""
