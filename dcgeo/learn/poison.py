"""Measured poison-token kill (M4): block by evidence, not by hand-list.

The audit found gazetteer collisions manufacturing ~1,900 systematic wrongs
and a fake top-10 metro: "fab" (Akamai's word for *fabric*) reads as
Farnborough, "chi" beat Chicago via Ho Chi Minh, "nic" from accent-split
"Lužnicí" matched every ccTLD nameserver. The rewrite plan's rule: kill
tokens BY MEASUREMENT — any token whose verdicts disagree with anchors
more than a threshold — not by curating a list.

Method: for every anchored host (truth city known), read each candidate
token the tokenizer emits; a token VOTES for the cities the gazetteer
gives it. Over the whole corpus, a token whose top gazetteer reading
contradicts the anchor city in > POISON_WRONG of its appearances (with
n >= POISON_MIN_N) lands in `token_block`, which hostname/places.py
consults on every lookup. The block list is epoch-tagged and rebuilt per
mine run — measurement in, measurement out.
"""
from __future__ import annotations

import sys
import time

from ..core import config
from ..hostname import gazetteer as gaz
from ..hostname import tokenize
from ..hostname.gazetteer import city_match
from ..store import db as dbm


def measure(conn, anchored_hosts) -> dict:
    """{token: (n, wrong)} over anchored hosts [(ip, host, city, cc)].
    Only gazetteer-backed tokens are measured (decoders are pattern-gated
    and rule-disambiguated; the measured poison lived in the tables)."""
    stats: dict[str, list] = {}
    for _ip, host, city, _cc in anchored_hosts:
        if not city:
            continue
        full, _windows, _labels = tokenize.geo_tokens(host)
        for tok in full:
            rows = gaz.lookup(conn, tok)
            if not rows:
                continue
            best = max(rows, key=lambda g: (g["weight"], g["city"] or ""))
            s = stats.setdefault(tok, [0, 0])
            s[0] += 1
            if not city_match(best["city"] or "", city):
                s[1] += 1
    return stats


def rebuild(conn, anchored_by_domain: dict, epoch: str = "") -> dict:
    """Measure every token against the anchors and rewrite token_block.
    anchored_by_domain: learn/rules.anchored_by_domain() output (reused so
    poison and rules see the same exam)."""
    hosts = [t for lst in anchored_by_domain.values() for t in lst]
    stats = measure(conn, hosts)
    blocked = []
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    for tok, (n, wrong) in sorted(stats.items()):
        if n >= config.POISON_MIN_N and wrong / n >= config.POISON_WRONG:
            blocked.append((tok, round(wrong / n, 4), n, epoch or None, now))
    conn.execute("DELETE FROM token_block")
    conn.executemany(
        "INSERT INTO token_block(token, wrong_rate, n, epoch, created) "
        "VALUES (?,?,?,?,?)", blocked)
    conn.commit()
    dbm.cache(conn, "token_block").clear()
    if blocked:
        sample = ", ".join(t for t, *_ in blocked[:8])
        print(f"    poison kill: {len(blocked)} tokens blocked by "
              f"measurement ({sample}...)", file=sys.stderr)
    return {"measured": len(stats), "blocked": len(blocked)}
