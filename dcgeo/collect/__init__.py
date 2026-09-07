"""collect/ — STAGE 2: GETTING THE MEASUREMENTS IN.

Traceroutes and the names attached to them. Everything here reads an
external file or talks to the network; nothing interprets a hostname or
scores anything.

    dumps.py    find dump files on disk (newest by name-date) + the picker
    fetch.py    download the newest inputs (Atlas, PeeringDB, RIS bview,
                probes, gazetteer files, IPinfo with a token, snapshot mirror)
    atlas.py    RIPE Atlas traceroute dumps -> CONTEXT files (one row per
                hop occurrence) + graph TSVs, via the dcgeo-parse helper
    ptr.py      bulk reverse-DNS (zdns in Docker; gethostbyaddr fallback)
                with the status-carrying cache (resolve_cached)
    remote/     the standalone vantage-point script, copied to a server

A second traceroute arm (CAIDA, M-Lab) lands here as a sibling of
atlas.py: parse to the same context-file shape and the rest is unchanged.
"""
