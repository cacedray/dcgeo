"""Split a hostname into the tokens that might name a place.

The tokenizer over-generates on purpose; the gazetteer, the code readers and
the probe disk decide which readings are real.
"""
from __future__ import annotations

import re
from typing import NamedTuple

# Interface names (ae0, xe-1-0-2, ...) are ports, never places.
INTERFACE_PREFIXES = {
    "ae", "xe", "et", "ge", "te", "gi", "fa", "be", "po", "lag", "bundle",
    "vlan", "hu", "so", "pos", "irb", "lo", "tun", "eth", "gig",
}
# Words found in almost every hostname.
NOISE = {"net", "com", "org", "io", "co", "ip", "ip4", "ip6", "as", "www"}

# ISO 3166-1 alpha-2 codes. An interface prefix that is also a country code
# ("be", "ge", "hu") is kept when it forms a whole dot-label on its own.
ISO_COUNTRY_CODES = frozenset("""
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

PIECE = re.compile(r"([a-z]+)([0-9]*)")


class HostnameTokens(NamedTuple):
    tokens: set        # letter runs (>= 2 chars), plus "fra1" next to "fra"
    windows: set       # 4/5/6-char slices of long runs, for CLLI codes only
    whole_labels: set  # tokens that were an entire dot-label


def geo_tokens(hostname: str) -> HostnameTokens:
    """The place-candidate tokens of a hostname.

    "ae-1.fra1.de.example.net" gives tokens {fra, fra1, de, example} and
    whole labels {de, example}. Long runs such as "xbltmmdch" also give
    every 4-6 character window, so a CLLI code hidden inside is found.
    """
    tokens: set[str] = set()
    windows: set[str] = set()
    whole_labels: set[str] = set()
    for label in hostname.lower().split("."):
        parts = label.split("-")
        for part in parts:
            for m in PIECE.finditer(part):
                letters, digits = m.group(1), m.group(2)
                if len(letters) < 2 or letters in NOISE:
                    continue
                if letters in INTERFACE_PREFIXES:
                    if digits or letters not in ISO_COUNTRY_CODES:
                        continue
                    if len(parts) == 1 and part == letters and label == letters:
                        tokens.add(letters)
                        whole_labels.add(letters)
                    continue
                tokens.add(letters)
                if digits:
                    tokens.add(letters + digits)
                if label == letters:
                    whole_labels.add(letters)
                if len(letters) > 6:
                    for width in (6, 5, 4):
                        for i in range(len(letters) - width + 1):
                            windows.add(letters[i:i + width])
    return HostnameTokens(tokens, windows, whole_labels)
