"""Chop a hostname into candidate tokens for the geo lookup.

Two generations of tokenizer live here on purpose:

    tokenize()    the original, conservative one — kept byte-for-byte identical
                  to the legacy pipeline so old results stay reproducible, and
                  used as the `--legacy` baseline in benchmarks.
    geo_tokens()  the current one — it OVER-generates (keeps 2-letter codes,
                  slides a window over long words) and lets the gazetteer and
                  scorer decide what is real. Finding more candidates is fine;
                  trusting them too much would not be. The trust lives in the
                  weights, not here.
"""
from __future__ import annotations

import re

# Interface-name prefixes (ae0, xe-1-0-2, ...) — port names, never places.
INTERFACE_PREFIXES = {
    "ae", "xe", "et", "ge", "te", "gi", "fa", "be", "po", "lag", "bundle",
    "vlan", "hu", "so", "pos", "irb", "lo", "tun", "eth", "gig",
}
# Generic internet words that appear in almost every hostname — never places.
NOISE = {"net", "com", "org", "io", "co", "ip", "ip4", "ip6", "as", "www"}


def tokenize(hostname: str) -> list[str]:
    """Legacy tokenizer: letter runs of 2+ chars, minus interface/noise words.

    Split on '.', then '-', then take each run of letters. "ae-1-3502.ear2.
    amsterdam1.level3.net" -> ["ear", "amsterdam", "level"].
    """
    tokens = []
    for label in hostname.lower().split("."):
        for part in label.split("-"):
            for piece in re.findall(r"[a-z]+|[0-9]+", part):
                if (piece.isalpha() and len(piece) > 1
                        and piece not in INTERFACE_PREFIXES
                        and piece not in NOISE):
                    tokens.append(piece)
    return tokens


def geo_tokens(hostname: str):
    """Current candidate generator. Returns two sets with different rules:

    full     whole letter-runs (>= 2 chars, minus interface/noise words).
             These go to the gazetteer AND the pattern decoders.
    windows  the first 4, 5 and 6 characters of runs LONGER than 6 chars,
             e.g. "bltmmd" cut out of "bltmmdch". Only the CLLI decoder sees
             these — a fixed-width code can hide inside a longer word, but
             letting such fragments hit the city/airport tables would match
             garbage everywhere ("aka" out of "akamaitechnologies").
    """
    full, windows = set(), set()
    drop = INTERFACE_PREFIXES | NOISE
    for label in hostname.lower().split("."):
        for part in label.split("-"):
            for piece in re.findall(r"[a-z]+", part):
                if len(piece) < 2 or piece in drop:
                    continue
                full.add(piece)
                if len(piece) > 6:
                    for w in (6, 5, 4):
                        windows.add(piece[:w])
    return full, windows
