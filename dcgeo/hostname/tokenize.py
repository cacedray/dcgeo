"""Chop a hostname into candidate tokens for the geo lookup.

Two generations of tokenizer live here on purpose:

    tokenize()    the original, conservative one — kept byte-for-byte identical
                  to the legacy pipeline so old results stay reproducible, and
                  used as the `--legacy` baseline in benchmarks.
    geo_tokens()  the current one — it OVER-generates and lets the gazetteer,
                  the decoders and the scorer decide what is real. Finding
                  more candidates is fine; trusting them too much would not
                  be. The trust lives in the weights, not here.

M4 repairs to geo_tokens (each a measured loss in the audit):

  * digits stay attached: "fra1" is emitted BOTH as "fra1" and as "fra",
    so facility-code style tokens survive while the gazetteer still sees
    the alpha stem. Pieces whose alpha stem is an interface prefix WITH
    digits attached ("ae0", "be2000", "hu0") stay dropped — that shape is
    port naming, never geography.
  * the interface stoplist no longer eats ISO-3166 country codes outright:
    "be"/"ge"/"hu"/"lo"/"po" survive — but ONLY when the token is a whole
    dot-label ("r1.be.example.net"). Interface fragments live inside
    hyphenated labels; ccTLD-style hints are their own label. The caller
    learns which tokens were whole labels via the third returned set.
  * CLLI windows slide over the WHOLE run, not only its prefix: "bltmmd"
    is found inside "xbltmmdch" too, at every offset.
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

# ISO 3166-1 alpha-2 codes that collide with the interface stoplist. These
# may pass as COUNTRY hints when they are a whole label (see module doc).
_ISO2 = frozenset("""
ad ae af ag ai al am ao aq ar as at au aw ax az ba bb bd be bf bg bh bi bj bl bm
bn bo bq br bs bt bv bw by bz ca cc cd cf cg ch ci ck cl cm cn co cr cu cv cw cx
cy cz de dj dk dm do dz ec ee eg eh er es et fi fj fk fm fo fr ga gb gd ge gf gg
gh gi gl gm gn gp gq gr gs gt gu gw gy hk hm hn hr ht hu id ie il im in io iq ir
is it je jm jo jp ke kg kh ki km kn kp kr kw ky kz la lb lc li lk lr ls lt lu lv
ly ma mc md me mf mg mh mk ml mm mn mo mp mq mr ms mt mu mv mw mx my mz na nc ne
nf ng ni nl no np nr nu nz om pa pe pf pg ph pk pl pm pn pr ps pt pw py qa re ro
rs ru rw sa sb sc sd se sg sh si sj sk sl sm sn so sr ss st sv sx sy sz tc td tf
tg th tj tk tl tm tn to tr tt tv tw tz ua ug um us uy uz va vc ve vg vi vn vu wf
ws ye yt za zm zw
""".split())

_PIECE_RE = re.compile(r"([a-z]+)([0-9]*)")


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


def geo_tokens_v1(hostname: str):
    """The pre-M4 candidate generator, byte-for-byte (digits stripped,
    prefix-only windows, interface stoplist eats country codes). Kept ONLY
    so the DCGEO_FUSION=v1 reproduction path re-creates the audited
    verdicts exactly; no v2 code path calls this."""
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


def geo_tokens(hostname: str):
    """Current candidate generator. Returns three sets:

    full         candidate tokens: alpha runs (>=2 chars) plus their
                 digit-attached forms ("fra1" AND "fra"). Go to the
                 gazetteer and the pattern decoders.
    windows      every 4/5/6-char window of runs LONGER than 6 chars, at
                 every offset. Only the CLLI decoder sees these — a
                 fixed-width code can hide inside a longer word, but
                 letting fragments hit the city/airport tables would
                 match garbage everywhere.
    whole_labels the subset of `full` that was an ENTIRE dot-label —
                 the only position where a 2-letter country reading is
                 allowed (decode.py checks this via the caller).
    """
    full: set[str] = set()
    windows: set[str] = set()
    whole_labels: set[str] = set()
    for label in hostname.lower().split("."):
        parts = label.split("-")
        for part in parts:
            for m in _PIECE_RE.finditer(part):
                alpha, digits = m.group(1), m.group(2)
                if len(alpha) < 2 or alpha in NOISE:
                    continue
                if alpha in INTERFACE_PREFIXES:
                    # interface shape (digits attached, or a non-country
                    # fragment): drop. A bare ISO code may still pass as a
                    # whole label below.
                    if digits or alpha not in _ISO2:
                        continue
                    if len(parts) == 1 and part == alpha and label == alpha:
                        full.add(alpha)
                        whole_labels.add(alpha)
                    continue
                full.add(alpha)
                if digits:
                    full.add(alpha + digits)
                if label == alpha:
                    whole_labels.add(alpha)
                if len(alpha) > 6:
                    for w in (6, 5, 4):
                        for i in range(len(alpha) - w + 1):
                            windows.add(alpha[i:i + w])
    return full, windows, whole_labels
