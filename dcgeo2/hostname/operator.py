"""The operator behind a hostname: its registered domain.

"ae-1-3502.ear2.amsterdam1.level3.net" belongs to "level3.net". The short
list below covers the two-level public suffixes seen in router names.
"""
from __future__ import annotations

TWO_LEVEL_SUFFIXES = {
    "co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk", "net.uk",
    "com.au", "net.au", "org.au", "id.au", "co.nz", "net.nz", "org.nz",
    "co.jp", "ne.jp", "or.jp", "ad.jp", "com.br", "net.br", "com.cn",
    "net.cn", "com.tr", "co.za", "co.in", "co.kr", "com.mx", "com.ar",
    "com.sg", "com.hk", "com.tw", "com.ua", "com.pl",
}


def registered_domain(hostname: str) -> str:
    """The last two labels, or three when the last two are a public suffix."""
    labels = hostname.lower().rstrip(".").split(".")
    if len(labels) < 2:
        return hostname.lower()
    last_two = ".".join(labels[-2:])
    if last_two in TWO_LEVEL_SUFFIXES and len(labels) >= 3:
        return ".".join(labels[-3:])
    return last_two
