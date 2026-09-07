"""ask/ — STAGE 4: QUESTIONS, ANSWERS AND REPORTS.

Everything a person points at the system once the runs have happened.
Nothing here decides anything; it queries, formats and prints.

    cli.py       every command (argparse); api.py: the optional HTTP wrapper
    lookup.py    one IP or hostname -> a scored verdict
    live.py      `find` and the live `traceroute` (the house as a probe)
    explain.py   the whole story for one hostname, label by label
    trace.py     live-traceroute plumbing for live.py
    info.py      `info`     — configuration, state, inputs, reachable tools
    stats.py     `stats`    — corpus, references, ledger, dialects, runs
    operator.py  `operator` — one operator's naming card
"""
