"""hostname -> the OPERATOR who named it (the registered domain).

"ae-1-3502.ear2.amsterdam1.level3.net" was named by whoever owns "level3.net".
Naming conventions are consistent within one operator, so both the rule miner
(learn/rules.py) and the template miner (hostname/templates.py) group hostnames
by this registered domain.

A full Public Suffix List would be the textbook answer; this small table of
the multi-level suffixes that actually occur in traceroute reverse-DNS covers
the same ground without a dependency ("bt.example.co.uk" -> "example.co.uk").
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
    """The last two labels — or three when the last two are a public suffix."""
    parts = hostname.lower().rstrip(".").split(".")
    if len(parts) < 2:
        return hostname.lower()
    last2 = ".".join(parts[-2:])
    if last2 in TWO_LEVEL and len(parts) >= 3:
        return ".".join(parts[-3:])
    return last2
