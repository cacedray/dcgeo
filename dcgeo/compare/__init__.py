"""compare/ — THE COMPARATOR, OPENED AFTER THE SYSTEM HAS PREDICTED.

IPinfo never scores. That is scope rule 2 of the rewrite, and it is
enforced by architecture rather than discipline: the comparator lives in a
physically separate SQLite file, and nothing that DECIDES can reach it.
run/signals, scoring, lock, dialect, facility, geometry and pass0 have no
import path into this package — not even a transitive one. The only
importers are run/stages.py, which sequences the compare stage, and
run/decision.py, which records its outcome; both run after the claim has
already been made.

    ipinfo.py   stream an IPinfo dump into the SEPARATE comparator DB
    truth.py    that DB — a different file on disk, opened late
    grade.py    one claim vs one comparator row at the claim's own
                granularity (exact + <=40 km), the bulk-default cell
                detector, and the per-tier tables the run report prints
"""
