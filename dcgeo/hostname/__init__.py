"""hostname/ — READING A HOSTNAME (the rDNS brain).

A reverse-DNS name like `ae-1-3502.ear2.amsterdam1.level3.net` is written for
humans, not parsers. This package turns it back into data, step by step:

    tokenize.py   chop the hostname into candidate tokens (two precision tiers)
    gazetteer.py  token -> known place, via lookup tables (cities, airports, ...)
    decode.py     token -> coded place, via the code systems (CLLI, ISO
                  3166-2 subdivision, IATA city, ISO 3166-1 country).
                  Carries NO place data: every code, name and coordinate
                  comes from prerun/read_place_tables.py
    places.py     one token -> ALL the located candidates it could mean (glue)
    domains.py    hostname -> the operator who named it (registered domain)
    parts.py      label -> structural meaning (interface, router role, ASN, ...)
    templates.py  the SHAPE of an operator's names (digits -> '#'), e.g.
                  "ae-#-#.ear#.amsterdam#" — feeds the `operator` card
    poison_frozen.py  the measured poison-token list (gazetteer readings
                  that are systematically wrong), loaded per DB

The geo path (tokenize -> gazetteer/decode -> places) feeds the run/
signals; parts.py extracts everything ELSE a hostname says (what kind of
port, what role the router plays, which AS it belongs to). The story for
one name, label by label, is `ask/explain.py`.
"""
