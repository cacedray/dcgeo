"""One token -> every located Candidate it could mean.

This is the glue between the two geo sources: the gazetteer (lookup tables)
and the decoders (pattern codes). The DNS signal, the rule validator and the
explain command all go through this one function, so they are guaranteed to
interpret a token identically.

M4 additions: the MEASURED poison-token block list (token_block table,
written by learn/poison.py — tokens whose verdicts systematically
contradict co-hostname anchors, the "fab" -> Farnborough class) is
enforced here, and the whole-label flag gates the 2-letter country
reading in the decoders.
"""
from __future__ import annotations

from ..core import config
from ..core.candidate import Candidate
from ..store import db as dbm
from . import decode, gazetteer


def blocked_tokens(conn) -> dict:
    """{token: wrong_rate} from the measured poison list (cached per
    connection; learn/poison.py clears the cache after rewriting)."""
    c = dbm.cache(conn, "token_block")
    if "map" not in c:
        c["map"] = {r["token"]: r["wrong_rate"] for r in conn.execute(
            "SELECT token, wrong_rate FROM token_block")}
    return c["map"]


def token_candidates(conn, tok: str, use_gazetteer: bool = True,
                     whole_label: bool = True,
                     ignore_block: bool = False) -> list[Candidate]:
    """All located candidates one token yields.

    use_gazetteer=False restricts to the pattern decoders — used for the
    window fragments from tokenize.geo_tokens(), which must not hit the
    city/airport tables (they would match garbage).
    ignore_block=True bypasses the measured poison list — ONLY for the
    measurement code itself (learn/poison.py needs to see what a blocked
    token would have said).
    """
    if not ignore_block and tok in blocked_tokens(conn):
        return []
    out: list[Candidate] = []
    if use_gazetteer:
        for g in gazetteer.lookup(conn, tok):
            # the gazetteer stores each row's prior at build time; a LOCODE
            # row reads the CURRENT prior so older DBs follow the policy
            w = (config.PRIORS["dns_locode"] if g["type"] == "dns_locode"
                 else g["weight"])
            out.append(Candidate(g["city"] or "", (g["country"] or "").upper(),
                                 g["lat"], g["lon"], g["type"], w,
                                 tok, token=tok))
    out.extend(decode.decode_token(tok, whole_label=whole_label))
    return out
