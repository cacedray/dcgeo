"""One token -> every located Candidate it could mean.

This is the glue between the two geo sources: the gazetteer (lookup tables)
and the decoders (pattern codes). The DNS signal, the rule validator and the
explain command all go through this one function, so they are guaranteed to
interpret a token identically.
"""
from __future__ import annotations

from ..candidate import Candidate
from . import decode, gazetteer


def token_candidates(conn, tok: str, use_gazetteer: bool = True) -> list[Candidate]:
    """All located candidates one token yields.

    use_gazetteer=False restricts to the pattern decoders — used for the
    window fragments from tokenize.geo_tokens(), which must not hit the
    city/airport tables (they would match garbage).
    """
    out: list[Candidate] = []
    if use_gazetteer:
        for g in gazetteer.lookup(conn, tok):
            out.append(Candidate(g["city"] or "", (g["country"] or "").upper(),
                                 g["lat"], g["lon"], g["type"], g["weight"], tok))
    out.extend(decode.decode_token(tok))
    return out
