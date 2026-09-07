"""v1.0's MEASURED poison-token list, frozen into code.

v1 re-measured token poison per run against IPinfo-anchored co-hostnames
(dcgeo/learn/poison.py). v2 drops IPinfo from every pre-grading stage, so
the measurement cannot be repeated in-run — but the measurement itself is
still knowledge this repo earned, and throwing it away would re-admit the
"fab" -> Farnborough class of systematic wrongs. So the list ships frozen.

Provenance: extracted 2026-08-23 from the frozen v1 brain
dcgeo/output/runs/indrun_20260817-122946/ (mined by learn/poison.py against
epoch 2026-07-23; gate: wrong-rate >= 0.8 on n >= 30 anchored
co-hostnames). 97 tokens. Loaded into each v2 state DB's token_block table,
which the shared microscope (dcgeo/hostname/places.py) already enforces.
"""
from __future__ import annotations

import time

MINED_EPOCH = "2026-07-23"

# (token, measured wrong_rate, n anchored co-hostnames)
TOKENS = (
    ("alta", 1.0, 37), ("apple", 1.0, 111), ("arcor", 1.0, 60),
    ("arnes", 1.0, 34), ("asahi", 1.0, 74), ("asw", 1.0, 249),
    ("atlas", 1.0, 810), ("atman", 1.0, 63), ("ban", 1.0, 39),
    ("bgw", 0.9588, 97), ("blr", 1.0, 51), ("blue", 1.0, 88),
    ("bor", 1.0, 45), ("bra", 1.0, 45), ("bras", 1.0, 226),
    ("business", 1.0, 118), ("cable", 1.0, 412), ("cache", 1.0, 42),
    ("cbb", 0.975, 40), ("cbr", 0.9764, 127), ("cgn", 1.0, 74),
    ("chi", 1.0, 336), ("clara", 1.0, 112), ("claro", 1.0, 50),
    ("cloud", 1.0, 474), ("col", 1.0, 99), ("cor", 0.9971, 347),
    ("cox", 1.0, 184), ("delhi", 1.0, 32), ("denic", 1.0, 44),
    ("dia", 1.0, 62), ("dis", 1.0, 41), ("elisa", 1.0, 49),
    ("ens", 0.9038, 52), ("ewr", 0.8151, 119), ("ext", 1.0, 61),
    ("fab", 1.0, 192), ("fibra", 1.0, 37), ("gate", 1.0, 100),
    ("gateway", 1.0, 316), ("gayrettepe", 1.0, 66), ("gdc", 1.0, 49),
    ("gia", 1.0, 122), ("green", 1.0, 53), ("iad", 0.9461, 204),
    ("iar", 1.0, 82), ("ias", 0.976, 125), ("ibr", 1.0, 162),
    ("jhb", 1.0, 106), ("jun", 1.0, 33), ("kar", 1.0, 33),
    ("lan", 0.9912, 114), ("link", 0.9988, 800), ("lnd", 1.0, 36),
    ("lnk", 0.9439, 214), ("mag", 1.0, 55), ("mar", 1.0, 65),
    ("media", 1.0, 85), ("mobile", 1.0, 67), ("msn", 0.9853, 409),
    ("nap", 0.9896, 96), ("nat", 1.0, 66), ("nbg", 1.0, 162),
    ("ncs", 1.0, 82), ("new", 1.0, 50), ("nik", 1.0, 36),
    ("noris", 1.0, 54), ("off", 1.0, 33), ("orange", 1.0, 405),
    ("paix", 1.0, 33), ("pie", 1.0, 43), ("rcs", 1.0, 47),
    ("registro", 1.0, 65), ("ren", 1.0, 60), ("res", 1.0, 116),
    ("rhe", 0.9608, 51), ("ric", 0.8387, 31), ("rnd", 1.0, 33),
    ("rogers", 1.0, 214), ("ros", 0.9565, 69), ("sakura", 1.0, 219),
    ("sfo", 0.8667, 60), ("shv", 0.9969, 648), ("slough", 0.9661, 59),
    ("stk", 1.0, 52), ("sub", 1.0, 287), ("sunrise", 1.0, 46),
    ("the", 1.0, 73), ("unn", 1.0, 188), ("users", 1.0, 32),
    ("vel", 1.0, 57), ("vix", 1.0, 97), ("vln", 0.9143, 35),
    ("vps", 1.0, 88), ("war", 1.0, 54), ("washington", 0.8478, 46),
    ("zone", 1.0, 44),
)


def load_into(conn) -> int:
    """Write the frozen list into this DB's token_block table (the shared
    microscope enforces it from there). Idempotent."""
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    conn.executemany(
        "INSERT OR REPLACE INTO token_block(token,wrong_rate,n,epoch,created) "
        "VALUES (?,?,?,?,?)",
        [(t, w, n, f"{MINED_EPOCH} (frozen v1)", now) for t, w, n in TOKENS])
    conn.commit()
    from dcgeo.store import db as dbm
    dbm.cache(conn, "token_block").clear()      # places.py reloads on next use
    return len(TOKENS)
