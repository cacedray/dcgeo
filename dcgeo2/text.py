"""Small text helpers for the console output and the run report."""
from __future__ import annotations

import sys

WIDTH = 72


def log(message: str) -> None:
    """Progress messages go to stderr, so stdout stays clean for the report."""
    print(message, file=sys.stderr, flush=True)


def use_utf8_console() -> None:
    """Windows consoles default to cp1252; hostnames and city names do not."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def pct(n: int, d: int) -> str:
    return f"{100 * n / d:.1f}%" if d else "n/a"


def duration(seconds: float) -> str:
    """3.2s / 4m07s / 1h12m"""
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, sec = divmod(int(seconds), 60)
    if minutes < 60:
        return f"{minutes}m{sec:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m"


def rule(char: str = "=") -> str:
    return char * WIDTH


def title(text: str) -> str:
    return f"{rule()}\n {text}\n{rule()}"


def section(text: str) -> str:
    return f"\n {text}\n {rule('-')[:WIDTH - 2]}"


def kv(label: str, value, indent: int = 3, width: int = 22) -> str:
    """One aligned 'label : value' line."""
    return f"{' ' * indent}{label:<{width}}: {value}"


def table(rows, headers=None, indent: int = 3) -> str:
    """A plain monospace table; cells are printed with str()."""
    rows = [[str(c) for c in r] for r in rows]
    all_rows = ([list(headers)] + rows) if headers else rows
    if not all_rows:
        return ""
    widths = [max(len(r[i]) for r in all_rows if i < len(r))
              for i in range(max(len(r) for r in all_rows))]
    pad = " " * indent
    out = []
    if headers:
        out.append(pad + "  ".join(h.ljust(w) for h, w in zip(headers, widths)))
        out.append(pad + "  ".join("-" * w for w in widths))
    for r in rows:
        out.append(pad + "  ".join(c.ljust(w) for c, w in zip(r, widths)))
    return "\n".join(out)
