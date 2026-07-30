"""Isotonic calibration: make p=0.7 MEAN 70% (M4).

The fusion score is ordinal — higher is better — but the audit measured
per-combo gaps from +43 pp overconfident to −20 pp underconfident. This
module fits an isotonic (monotone non-decreasing) map from raw fused
probability to delivered accuracy, using pool-adjacent-violators over
graded (p_raw, correct) pairs from a HOLDOUT truth epoch — never the
epoch the rules were mined on.

The fitted map is stored in the state DB's meta table (JSON breakpoints)
and applied at scoring time by the batch scorer: verdicts carry both
`probability` (raw, reproducible) and `p_cal` (calibrated). Thresholds in
reports use p_cal when a calibration exists.

Stdlib only — PAV is 30 lines, sklearn is not a dependency this needs.
"""
from __future__ import annotations

import json
from bisect import bisect_right

from ..store import db as dbm

META_KEY = "calibration_v1"


def pav(pairs) -> list[tuple[float, float]]:
    """Pool-adjacent-violators. pairs: iterable of (p_raw, correct 0/1).
    Returns the isotonic step function as [(x_mean, y_mean), ...] sorted by
    x — apply with interpolation via apply_map()."""
    pts = sorted((float(p), float(ok)) for p, ok in pairs)
    if not pts:
        return []
    # blocks: [sum_y, n, x_last]
    blocks: list[list[float]] = []
    for x, y in pts:
        blocks.append([y, 1.0, x])
        while len(blocks) >= 2 and \
                blocks[-2][0] / blocks[-2][1] >= blocks[-1][0] / blocks[-1][1]:
            b = blocks.pop()
            blocks[-1][0] += b[0]
            blocks[-1][1] += b[1]
            blocks[-1][2] = b[2]
    out = []
    for s, n, x in blocks:
        out.append((round(x, 6), round(s / n, 6)))
    return out


def fit(conn, graded_pairs, note: str = "") -> dict:
    """Fit + store the calibration map. graded_pairs: (p_raw, ok) pairs from
    the holdout epoch. Returns a summary dict."""
    pairs = list(graded_pairs)
    curve = pav(pairs)
    dbm.set_meta(conn, META_KEY, json.dumps(
        {"curve": curve, "n": len(pairs), "note": note}))
    conn.commit()
    return {"points": len(curve), "fitted_on": len(pairs), "note": note}


def load(conn):
    """The stored calibration curve, or None."""
    raw = dbm.get_meta(conn, META_KEY)
    if not raw:
        return None
    try:
        return json.loads(raw)["curve"] or None
    except (json.JSONDecodeError, KeyError):
        return None


def apply_map(curve, p: float) -> float:
    """Calibrated probability for a raw one: step lookup with linear
    interpolation between block means (clamped at the ends)."""
    if not curve:
        return p
    xs = [x for x, _ in curve]
    i = bisect_right(xs, p)
    if i == 0:
        return curve[0][1]
    if i == len(curve):
        return curve[-1][1]
    x0, y0 = curve[i - 1]
    x1, y1 = curve[i]
    if x1 <= x0:
        return y1
    t = (p - x0) / (x1 - x0)
    return y0 + t * (y1 - y0)
