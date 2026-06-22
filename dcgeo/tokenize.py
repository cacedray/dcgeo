"""Hostname tokenizer.

`tokenize()` is the proven conservative tokenizer from the original pipeline, so
the foundation reproduces today's matches exactly. `candidates()` is the phase-2
*over-generating* version: it keeps 2-letter codes and slides a window over long
alpha runs so an embedded fixed-width code (e.g. CLLI "bltmmd" inside "bltmmdch")
can still be decoded. It does NO hard filtering -- the gazetteer/scorer decide
what is real. Switching the DNS signal to it is a one-line change in signals.py.
"""
from __future__ import annotations

import re

INTERFACE_PREFIXES = {
    "ae", "xe", "et", "ge", "te", "gi", "fa", "be", "po", "lag", "bundle",
    "vlan", "hu", "so", "pos", "irb", "lo", "tun", "eth", "gig",
}
NOISE = {"net", "com", "org", "io", "co", "ip", "ip4", "ip6", "as", "www"}


def tokenize(hostname: str) -> list[str]:
    """Conservative: alpha runs, >=2 chars, minus interface/noise words."""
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
    """Phase-2 candidate generator, split into two precision tiers:

      full    -- whole alpha labels (>=2 chars), minus interface/noise words.
                 These are looked up in the gazetteer AND the decoders.
      windows -- 4..6-char heads of longer runs, fed ONLY to the CLLI decoder
                 (e.g. 'bltmmd' from 'bltmmdch'). They are deliberately NOT sent
                 to the airport/city gazetteer, which would collide wildly
                 ('aka' from 'akamaitechnologies').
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
