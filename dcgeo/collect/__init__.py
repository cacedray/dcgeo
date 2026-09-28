"""collect/ — STAGE 2: GETTING THE MEASUREMENTS IN.

Traceroutes and the names attached to them. Everything here reads an
external file or talks to the network; nothing interprets a hostname or
scores anything.

    preload.py  the run's TRACE SET, gathered before pass 0: one context
                part per source, one graph derived from all of them, a
                <label>.preload.csv funnel per source
    sources/    one module per traceroute source (atlas, mlab, scamper =
                our own campaign's warts): find or fetch the raw input ->
                its context part + vantages
    dumps.py    find dump files on disk (newest by name-date) + the picker
    fetch.py    download the newest inputs (Atlas, M-Lab, PeeringDB, RIS
                bview, probes, gazetteer files, IPinfo with a token, mirror)
    atlas.py    RIPE Atlas traceroute dumps -> CONTEXT files (one row per
                hop occurrence) + graph TSVs, via the dcgeo-parse helper
    ptr.py      bulk reverse-DNS (zdns in Docker; gethostbyaddr fallback)
                with the status-carrying cache (resolve_cached)
    remote/     the standalone vantage-point script, copied to a server

A further traceroute source (CAIDA next) is one module in sources/: parse
to the same context-file shape, register it, and the rest is unchanged.
"""
