"""The house ISP's `kas`, frozen into code — the one seed dialect.

The 17 Aug live campaign showed the bootstrap's cold-start hole from the
house vantage: Vodafone/Unity Media names every Kassel hop `kas`, the
gazetteer reads that as Kas, SD, the house disk kills the Sudan reading —
and the hop ends UNNAMED (the campaign's ~70% bucket). A dialect rule is
exactly the fix, but v2 mines dialects from its own gen-0 locks, and from
this vantage those locks sit BEHIND the very hops that need the rule. The
mapping is knowledge this repo earned (the campaign traces; the vantage
itself is Kassel), so it ships frozen, the way poison_frozen ships v1's
measured poison list.

Scope: a real dialect_rule, operator-scoped — `kas` on any OTHER operator
still means whatever gazetteer + disk argue (a Sudanese probe's
kas-r1.example.net may still lock Kas, SD). The class stays
'dialect_rule', so locks this seed teaches never feed dialect mining
(no self-confirmation).

Why an overlay and not a DB row: dialect.mine() re-derives the table with
DELETE + INSERT on every run, so a seeded ROW would be wiped by the first
mine. dialect.load() re-applies this overlay instead — frozen wins over a
mined rule for the same (operator, token) — and run reports name the seed
so no indrun silently claims an all-mined lexicon.
"""
from __future__ import annotations

# (operator, token, city, country, lat, lon) — coords are the Kassel city
# center, the live vantage default (Hessen, DE).
RULES = (
    ("unity-media.net", "kas", "Kassel", "DE", 51.3127, 9.4797),
)


def overlay(dialects: dict) -> dict:
    """Merge the frozen rules into a load()ed {operator: {token: rule}}
    map, frozen winning any (operator, token) collision. Mutates and
    returns `dialects`."""
    for op, tok, city, cc, lat, lon in RULES:
        dialects.setdefault(op, {})[tok] = {
            "operator": op, "token": tok, "city": city, "country": cc,
            "lat": lat, "lon": lon, "n": 0, "holdout_accuracy": None,
            "frozen": True,
            "detail": f"{op}:{tok} (frozen seed, 17 Aug campaign)"}
    return dialects
