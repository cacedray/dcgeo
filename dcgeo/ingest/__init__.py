"""ingest/ — GETTING DATA IN.

Everything that reads an external file or talks to the network to grow the
corpus lives here. Nothing in this package interprets hostnames or scores
anything — it only fills tables.

    dumps.py      find dump files on disk + the interactive picker, so you
                  never have to copy-paste a path
    atlas.py      read RIPE Atlas traceroute dumps (.bz2 of JSON lines)
    ptr.py        bulk reverse-DNS (zdns in Docker; gethostbyaddr fallback)
    peeringdb.py  build the reference tables from a PeeringDB dump
    ipinfo.py     stream an IPinfo location dump into ip_location
    corpus.py     the `learn` command bodies: CSV seeding + traceroute ingest
"""
