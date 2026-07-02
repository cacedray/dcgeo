"""Naming TEMPLATES: the shape of each operator's hostnames.

Strip the operator's domain off a hostname and replace every digit run with
'#', and what remains is the operator's naming grammar:

    ae-1-3502.ear2.amsterdam1.level3.net  ->  ae-#-#.ear#.amsterdam#
    62-113-153-4.static.example.net       ->  #-#-#-#.static

Counting those shapes per operator tells you, without any ground truth:
  * how many DISTINCT conventions the operator uses (usually 1-5 per class
    of equipment — core routers vs consumer pools look different),
  * which convention dominates (the one worth mining a rule for),
  * when a convention CHANGES between dumps (template counts shift).

`learn-rules` mines these automatically for every operator with enough
hostnames; the `operator` command shows them; llm.py includes them in the
proposer prompt so the model sees the grammar, not just raw examples.
"""
from __future__ import annotations

import re
import sys
import time
from collections import Counter, defaultdict

from ..hostname.domains import registered_domain

# generalize digits; keep letters/dots/dashes — the structure IS the message
_DIGITS = re.compile(r"\d+")


def template_of(hostname: str, domain: str | None = None) -> str:
    """One hostname -> its shape. The domain part is dropped (it is the same
    for every host of the operator and would only add noise)."""
    h = hostname.lower().rstrip(".")
    d = domain or registered_domain(h)
    if h.endswith("." + d):
        h = h[: -(len(d) + 1)]
    return _DIGITS.sub("#", h)


def mine(conn, min_hosts: int = 50, top_per_domain: int = 8,
         verbose: bool = False) -> dict:
    """Scan every hostname in the corpus and store the top templates per
    operator in naming_template. Cheap (one pass, no anchors needed)."""
    by_dom: dict[str, Counter] = defaultdict(Counter)
    example: dict[tuple, str] = {}
    n = 0
    for r in conn.execute("SELECT hostname FROM observation "
                          "WHERE hostname IS NOT NULL"):
        h = r["hostname"]
        d = registered_domain(h)
        t = template_of(h, d)
        by_dom[d][t] += 1
        example.setdefault((d, t), h)
        n += 1

    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    conn.execute("DELETE FROM naming_template")
    rows = []
    domains = 0
    for d, counter in by_dom.items():
        if sum(counter.values()) < min_hosts:
            continue
        domains += 1
        for t, c in counter.most_common(top_per_domain):
            rows.append((d, t, c, example[(d, t)], now))
    conn.executemany(
        "INSERT OR REPLACE INTO naming_template(domain,template,count,example,"
        "created) VALUES (?,?,?,?,?)", rows)
    conn.commit()
    if verbose:
        print(f"  naming templates: {len(rows):,} templates across "
              f"{domains:,} operators (from {n:,} hostnames)", file=sys.stderr)
    return {"hostnames_scanned": n, "operators": domains, "templates": len(rows)}


def for_domain(conn, domain: str) -> list:
    """The stored templates of one operator, most common first."""
    return conn.execute(
        "SELECT template, count, example FROM naming_template "
        "WHERE domain=? ORDER BY count DESC", (domain.lower(),)).fetchall()
