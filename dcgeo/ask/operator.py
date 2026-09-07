"""`operator` — everything dcgeo knows about ONE operator's naming.

    python -m dcgeo operator level3.net

The card shows: how many of the operator's hosts we hold, the naming
templates (the grammar of their hostnames), the dialect rules the engine
mined for this operator from its own gen-0 locks (with their holdout-on-
locks accuracy), some real sample hostnames, and which geo-hint types fire
across their names. This is the "learning provider naming" view — run it
before and after a run to see what was learned.
"""
from __future__ import annotations

import re
from collections import Counter

from ..hostname import places
from ..hostname.domains import registered_domain
from ..hostname import templates
from ..core import text as t


def run(conn, args) -> None:
    domain = args.domain.lower().strip()
    hosts = [r["hostname"] for r in conn.execute(
        "SELECT DISTINCT hostname FROM observation WHERE hostname IS NOT NULL "
        "AND (hostname = ? OR hostname LIKE ?) LIMIT 100000",
        (domain, "%." + domain))]
    # LIKE '%.domain' can overmatch (x.notlevel3.net) — filter precisely
    hosts = [h for h in hosts if registered_domain(h) == domain]

    L: list[str] = []
    w = L.append
    w(t.title(f"operator card — {domain}"))
    w(t.kv("hosts in corpus", f"{len(hosts):,}"))
    if not hosts:
        w("")
        w("   no hostnames stored for this domain. Run a dump first")
        w("   (`indrun` / `run`), or check the spelling.")
        print("\n".join(L))
        return

    # naming templates (mined on the fly when none are stored)
    rows = templates.for_domain(conn, domain)
    if not rows:
        counter = Counter(templates.template_of(h, domain) for h in hosts)
        rows = [{"template": tpl, "count": n, "example": ""}
                for tpl, n in counter.most_common(8)]
    w(t.section("NAMING TEMPLATES (digits -> #; their hostname grammar)"))
    w(t.table([[r["template"] or "(bare domain)", f"{r['count']:,}",
                t.pct(r["count"], len(hosts))] for r in rows[:8]],
              headers=("template", "hosts", "share")))

    w(t.section("DIALECT RULES (mined from this operator's gen-0 locks)"))
    rules = conn.execute(
        "SELECT token, city, country, n, purity, holdout_accuracy, "
        "holdout_n, mined_run FROM dialect_rule WHERE operator=? "
        "ORDER BY n DESC", (domain,)).fetchall()
    if rules:
        w(t.table([[r["token"], r["city"], r["country"] or "", f"{r['n']:,}",
                    f"{r['purity']:.0%}" if r["purity"] is not None else "-",
                    (f"{r['holdout_accuracy']:.0%}/{r['holdout_n']}"
                     if r["holdout_accuracy"] is not None else "-"),
                    r["mined_run"] or ""] for r in rules],
                  headers=("token", "city", "cc", "n", "purity", "holdout",
                           "mined in")))
    else:
        w("   none stored — a run mines dialects from gen-0 locks; this")
        w("   operator has none yet (or its names carry no abbreviation).")

    # which geo-hint types fire across a sample of their names
    hint_counter = Counter()
    sample = hosts[:500]
    for h in sample:
        toks = set(re.findall(r"[a-z]+", h.split(".", 1)[0])) | \
               set(re.findall(r"[a-z]+", h))
        for tok in toks:
            if len(tok) < 2:
                continue
            for c in places.token_candidates(conn, tok):
                hint_counter[c.source] += 1
                break                      # count each token once
    w(t.section(f"GEO HINTS FIRING (across {len(sample)} sampled hosts)"))
    if hint_counter:
        w(t.table([[src, f"{n:,}"] for src, n in hint_counter.most_common()],
                  headers=("hint type", "token hits")))
    else:
        w("   none — their names carry no place hints we can read (yet).")

    w(t.section("SAMPLE HOSTNAMES"))
    for h in hosts[:8]:
        w(f"   {h}")
    w("")
    w(t.rule())
    print("\n".join(L))
