"""Shared text formatting — every report speaks the same language.

Small, boring, and used everywhere: percentages, durations, byte sizes,
aligned key/value lines, monospace tables, section rules. Keeping them here
means `info`, `stats`, `run` and `explain` all look like one program.
"""
from __future__ import annotations

import math

WIDTH = 72


def pct(n: int, d: int) -> str:
    """'62.9%' — or 'n/a' when the denominator is zero."""
    return f"{100 * n / d:.1f}%" if d else "n/a"


def fmt_dur(s: float) -> str:
    """3.2s / 4m07s / 1h12m."""
    if s < 60:
        return f"{s:.1f}s"
    m, sec = divmod(int(s), 60)
    if m < 60:
        return f"{m}m{sec:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h{m:02d}m"


def fmt_size(n: float) -> str:
    """1.4 GB style byte sizes."""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:,.0f} B" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1024
    return f"{n:,.1f} TB"


def rule(char: str = "=") -> str:
    return char * WIDTH


def title(text: str) -> str:
    return f"{rule()}\n {text}\n{rule()}"


def section(text: str) -> str:
    return f"\n {text}\n {rule('-')[:WIDTH - 2]}"


def kv(label: str, value, indent: int = 3, width: int = 22) -> str:
    """'   label............ : value' — one aligned fact per line."""
    return f"{' ' * indent}{label:<{width}}: {value}"


def table(rows, headers=None, indent: int = 3) -> str:
    """A plain monospace table. Column widths fit the data; numbers keep
    their str() form (format them before passing in)."""
    rows = [[str(c) for c in r] for r in rows]
    if headers:
        all_rows = [list(headers)] + rows
    else:
        all_rows = rows
    if not all_rows:
        return ""
    widths = [max(len(r[i]) for r in all_rows if i < len(r))
              for i in range(max(len(r) for r in all_rows))]
    out = []
    pad = " " * indent
    if headers:
        out.append(pad + "  ".join(h.ljust(w) for h, w in zip(headers, widths)))
        out.append(pad + "  ".join("-" * w for w in widths))
    for r in rows:
        out.append(pad + "  ".join(c.ljust(w) for c, w in zip(r, widths)))
    return "\n".join(out)


def haversine_km(a, b) -> float:
    """Great-circle distance between two (lat, lon) points, in km."""
    (la1, lo1), (la2, lo2) = a, b
    r = 6371.0
    p1, p2 = math.radians(la1), math.radians(la2)
    dp, dl = math.radians(la2 - la1), math.radians(lo2 - lo1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))
