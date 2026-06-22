"""Registered-domain extraction (a small public-suffix heuristic).

Per-operator naming rules are keyed by the registered domain (the operator),
because naming conventions are consistent *within* a domain. A full PSL is
overkill here; this covers the common multi-level suffixes that show up in
traceroute rDNS.
"""
from __future__ import annotations

TWO_LEVEL = {
    "co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk", "net.uk",
    "com.au", "net.au", "org.au", "id.au", "co.nz", "net.nz", "org.nz",
    "co.jp", "ne.jp", "or.jp", "ad.jp", "com.br", "net.br", "com.cn",
    "net.cn", "com.tr", "co.za", "co.in", "co.kr", "com.mx", "com.ar",
    "com.sg", "com.hk", "com.tw", "com.ua", "com.pl",
}


def registered_domain(hostname: str) -> str:
    parts = hostname.lower().rstrip(".").split(".")
    if len(parts) < 2:
        return hostname.lower()
    last2 = ".".join(parts[-2:])
    if last2 in TWO_LEVEL and len(parts) >= 3:
        return ".".join(parts[-3:])
    return last2
