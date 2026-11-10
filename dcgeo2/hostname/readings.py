"""Turn a hostname into located candidates.

Every whole token is looked up in the gazetteer and read by the code
readers; the 4-6 character windows only go to the code readers (CLLI).
Tokens on the block list are never read as places.
"""
from __future__ import annotations

from .. import settings
from ..ingest.place_tables import country_codes
from ..pipeline.candidate import Candidate
from ..storage.database import memo
from . import codes, gazetteer
from .tokens import geo_tokens


def blocked_tokens(conn) -> dict:
    """token -> measured wrong-rate, from the token_block table."""
    table = memo(conn, "token_block")
    if "by_token" not in table:
        table["by_token"] = {r["token"]: r["wrong_rate"] for r in conn.execute(
            "SELECT token, wrong_rate FROM token_block")}
    return table["by_token"]


def token_candidates(conn, token: str, use_gazetteer: bool = True,
                     whole_label: bool = True) -> list[Candidate]:
    """Every place one token could mean."""
    if token in blocked_tokens(conn):
        return []
    out: list[Candidate] = []
    if use_gazetteer:
        for row in gazetteer.lookup(conn, token):
            # LOCODE rows always use the current prior, even in older databases
            weight = (settings.PRIORS["dns_locode"]
                      if row["type"] == "dns_locode" else row["weight"])
            out.append(Candidate(row["city"] or "",
                                 (row["country"] or "").upper(),
                                 row["lat"], row["lon"], row["type"], weight,
                                 token, token=token))
    out.extend(codes.code_readings(token, whole_label=whole_label))
    return out


def hostname_candidates(conn, hostname: str | None) -> list[Candidate]:
    """All place candidates read from a hostname, one per (source, place,
    token) with the highest weight. Dialect rules are added separately."""
    if not hostname:
        return []
    best: dict[tuple, Candidate] = {}

    def keep(c: Candidate) -> None:
        key = (c.source, c.city, c.country, c.token)
        if key not in best or c.weight > best[key].weight:
            best[key] = c

    parsed = geo_tokens(hostname)
    for token in sorted(parsed.tokens):
        for c in token_candidates(conn, token, use_gazetteer=True,
                                  whole_label=token in parsed.whole_labels):
            keep(c)
    for window in sorted(parsed.windows - parsed.tokens):
        for c in token_candidates(conn, window, use_gazetteer=False,
                                  whole_label=False):
            keep(c)
    return list(best.values())


def country_hints(hostname: str | None) -> set[str]:
    """Upper-case country codes among the hostname's tokens. Used only to
    back up an airport code ("fra" + "de"), never to place a hop."""
    if not hostname:
        return set()
    known = country_codes()
    return {t.upper() for t in geo_tokens(hostname).tokens
            if len(t) == 2 and t in known and t not in codes.NETWORK_WORDS}
