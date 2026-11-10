"""The run's summary files: <run>.report.txt, <run>.report.json and
<run>.run.json (identity, trace totals and prior knowledge; read by the
report scripts in report/)."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from .. import __version__, settings, text
from ..evaluation.grading import without_rows
from ..pipeline import datacenters, dialects
from ..text import log


def write_run_json(path: Path, run_id: str, mode: str, epoch, trace_set,
                   prior: dict | None, base_run: str | None) -> Path:
    meta = trace_set.meta
    prior_meta = (prior or {}).get("meta")
    doc = {
        "run_id": run_id, "mode": mode, "dcgeo": __version__,
        "ipinfo_epoch": epoch,
        "traces": {"traces": int(meta.get("traces") or 0),
                   "reached": int(meta.get("reached_traces") or 0),
                   "hop_slots": int(meta.get("hop_slots") or 0),
                   "no_reply": int(meta.get("no_reply") or 0),
                   "sources": meta.get("sources") or []},
        "prior": None if not prior_meta else {
            "base_run": base_run or (list(prior_meta["ledger_runs"])[-1]
                                     if prior_meta["ledger_runs"] else None),
            "naming_rules_at_start": prior_meta["naming_rules_at_start"],
            "ledger_locks_at_start": prior_meta["ledger_locks_at_start"],
            "ledger_runs": prior_meta["ledger_runs"],
            "corpus_ips_at_start": prior_meta["observations"]},
    }
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return path


def _joined_counts(counts: dict) -> str:
    """'a 3 · b 1', largest first."""
    return " · ".join(f"{k} {v:,}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1]))


def _header(run, manifest: dict) -> list[str]:
    lines = [text.title("dcgeo RUN REPORT — lock loop + dialects"),
             text.kv("run", f"{run.run_id} · started {run.started}"),
             text.kv("engine", f"dcgeo {manifest['version']}"),
             text.kv("mode", manifest["mode"] + (
                 " — fresh world, mined dialects start EMPTY"
                 if manifest["mode"] == "indrun" else " — flywheel DB")),
             text.kv("traceroutes", manifest["dump"])]
    for part in manifest.get("traces") or []:
        lines.append(text.kv(
            f"  {part['source']}",
            f"{part['window']} · {part['obtained']} · {part['traces']:,} traces"
            + (f" · {part['vantages']:,} vantages" if part["vantages"] else "")))
    lines.append(text.kv("truth", f"epoch {manifest['truth']['epoch']} — "
                         f"{manifest['truth']['note']} — AFTER prediction only"))
    for key, value in (manifest.get("indrun_inputs") or {}).items():
        lines.append(text.kv(f"  {key}", value))
    lines.append(text.kv("T schedule",
                         ", ".join(f"{x:.2f}" for x in settings.T_SCHEDULE)
                         + f" · lock classes: {', '.join(manifest['lock_classes'])}"))
    lines.append(text.kv("probe screen", "OFF by design — no IPinfo before grading; "
                         "probes trusted net of anycast physics"))
    lines.append(text.kv("timings", " · ".join(
        f"{k} {text.duration(v)}" for k, v in manifest["timings"].items())))
    return lines


def _funnel(run, manifest: dict, appearances: dict) -> list[str]:
    locks, ips = run.locks, run.ips
    context = manifest.get("context") or {}
    gen0 = sum(1 for lock in locks.values() if lock.generation == 0)
    by_class = Counter(lock.lock_class for lock in locks.values())
    occurrences_total = sum(appearances.values()) or None
    occurrences_locked = sum(appearances.get(ip, 0) for ip in locks)
    lines = [text.section("1. THE FUNNEL")]
    if context:
        lines.append(text.kv("traceroutes", f"{context.get('traces', 0):,}  (hop slots "
                             f"{context.get('hop_slots', 0):,}, no-reply "
                             f"{context.get('no_reply', 0):,})"))
    lines += [
        text.kv("unique hop IPs (public)", f"{len(ips):,}"),
        text.kv("has PTR", f"{run.resolved:,}  ({text.pct(run.resolved, len(ips))})"),
        text.kv("signal fired (verdicts)",
                f"{len(run.verdicts):,}  ({text.pct(len(run.verdicts), len(ips))})"),
        text.kv("LOCKED", f"{len(locks):,}  ({text.pct(len(locks), len(ips))} of IPs"
                + (f" · {text.pct(occurrences_locked, occurrences_total)} of "
                   f"occurrences)" if occurrences_total else ")")),
        text.kv("  generation 0 / 1", f"{gen0:,} / {len(locks) - gen0:,}"),
        text.kv("  by class", " · ".join(f"{c} {n:,}" for c, n in by_class.most_common())),
    ]
    return lines


def _passes(run) -> list[str]:
    return [text.section("2. PASSES (per-pass lock snapshot)"),
            text.table([[s["pass"], f"{s['T']:.2f}", f"{s['new_gen0']:,}",
                         f"{s['new_gen1']:,}", f"{s['locked_total']:,}"]
                        for s in run.snapshots],
                       headers=("pass", "T", "new gen-0", "new gen-1", "locked"))]


def _dialects(conn, mined: dict) -> list[str]:
    lines = [
        text.section("3. DIALECTS (mined from gen-0 locks — never IPinfo)"),
        text.kv("teach-eligible locks", f"{mined['teach_locks']:,} "
                f"(gen-0, class != dialect_rule, pooled across runs)"),
        text.kv("rules stored", f"{mined['stored']:,} of {mined['candidates']:,} "
                f"candidates (n>={settings.DIALECT_MIN_N}, purity>="
                f"{settings.DIALECT_PURITY:.0%}, holdout-on-locks>="
                f"{settings.DIALECT_MIN_ACC:.0%})"),
        text.kv("frozen seed", " · ".join(dialects.seed_rule_labels())
                + " — code overlay at load(), never mined, never teaches"),
    ]
    top = dialects.top_rules(conn)
    if top:
        lines.append("")
        lines.append(text.table(
            [[r["operator"][:26], r["token"], r["city"][:18], r["country"] or "",
              f"{r['n']:,}", f"{r['purity']:.0%}",
              (f"{r['holdout_accuracy']:.0%}/{r['holdout_n']}"
               if r["holdout_accuracy"] is not None else "—")]
             for r in top],
            headers=("operator", "token", "city", "cc", "n", "purity", "holdout")))
    return lines


def _buildings(fac_stats: dict, dc_stats: dict) -> list[str]:
    lines = []
    if fac_stats:
        lines.append(text.section("4. FACILITIES (gen-0 city locks, p>=0.7)"))
        lines.append(text.kv("ranked", f"{fac_stats.get('eligible', 0):,} locks -> "
                             f"certain {fac_stats.get('certain', 0):,} · guess "
                             f"{fac_stats.get('guess', 0):,} · no PeeringDB listing "
                             f"{fac_stats.get('no_listing', 0):,}"))
        for name, n in fac_stats.get("top_buildings", [])[:5]:
            lines.append(text.kv("  top", f"{name}  ×{n:,}"))
    if dc_stats:
        lines.append(text.section(
            "4b. DATACENTERS (every city claim, pipeline/datacenters.py)"))
        lines += datacenters.report_lines(dc_stats)
    return lines


def _tiers(tiers: dict) -> list[str]:
    lines = [text.section("5. RESULTS BY TRUTH TIER (never blended)")]
    for name, tier in tiers.items():
        lines.append("")
        lines.append(f"   ── {name} " + "─" * max(0, 54 - len(name)))
        lines.append(text.kv("graded", f"{tier['graded']:,} of {tier['n_truth']:,} "
                             f"truth-covered — by level: "
                             + ", ".join(f"{k} {v:,}" for k, v in
                                         sorted(tier["graded_by_level"].items()))))
        at_p70 = tier["headline_p70"]
        if at_p70.get("n"):
            line = (f"exact {at_p70['exact']:.1%} · metro {at_p70['metro']:.1%} "
                    f"(n={at_p70['n']:,})")
            if "exact_bulk_controlled" in at_p70:
                line += f" · bulk-controlled {at_p70['exact_bulk_controlled']:.1%}"
            lines.append(text.kv("p>=0.7", line))
        if tier["median_err_km"] is not None:
            lines.append(text.kv("median error", f"{tier['median_err_km']:,.0f} km"))
        curve = [r for r in tier["pr_curve"] if r["thr"] in (0.0, 0.5, 0.7, 0.9)]
        lines.append("")
        lines.append(text.table(
            [[f"p>={r['thr']:.2f}", f"{r['n']:,}",
              f"{r['exact']:.1%}" if r["exact"] is not None else "-",
              f"{r['metro']:.1%}" if r["metro"] is not None else "-"]
             for r in curve],
            headers=("threshold", "graded", "exact", "metro")))
        combos = tier["combos"][:6]
        if combos:
            lines.append("")
            lines.append(text.table(
                [[c["combo"][:40], f"{c['n']:,}", f"{c['mean_p']:.2f}",
                  f"{c['exact']:.1%}", f"{c['gap_pp']:+.1f} pp"] for c in combos],
                headers=("evidence combo", "n", "claimed", "exact", "gap")))
    return lines


def _decisions_and_files(run, manifest: dict, report_path: Path) -> list[str]:
    lines = []
    decisions = manifest.get("decisions") or {}
    if decisions:
        lines += [text.section("6. DECISION TABLE (one row per hop IP)"),
                  text.kv("rows × columns", f"{decisions['rows']:,} × {decisions['columns']}"),
                  text.kv("status", _joined_counts(manifest.get("decision_status") or {})),
                  text.kv("vs IPinfo", _joined_counts(manifest.get("adjudication") or {}))]
    lines += [text.section("7. FILES"),
              text.kv("this report", report_path),
              text.kv("state db", run.db_path)]
    if decisions:
        lines += [text.kv("decisions", decisions["csv"]),
                  text.kv("  manifest", decisions["manifest"])]
    lines += ["", text.rule()]
    return lines


def write_report(conn, run, manifest: dict, comparison: dict, fac_stats: dict,
                 dc_stats: dict) -> dict:
    """Print the report and save it as text and JSON. `run` is the
    pipeline's RunState. Returns {report_path, headline}."""
    report_path = run.folder / f"{run.run_id}.report.txt"
    lines = (_header(run, manifest)
             + _funnel(run, manifest, comparison["appearances"])
             + _passes(run)
             + _dialects(conn, manifest["dialects"])
             + _buildings(fac_stats, dc_stats)
             + _tiers(comparison["tiers"])
             + _decisions_and_files(run, manifest, report_path))
    for line in lines:
        print(line)
    report_path.write_text("\n".join(str(line) for line in lines), encoding="utf-8")

    locks = run.locks
    gen0 = sum(1 for lock in locks.values() if lock.generation == 0)
    headline = {
        "run_id": run.run_id, "mode": manifest["mode"],
        "hop_ips": len(run.ips), "resolved": run.resolved,
        "verdicts": len(run.verdicts), "locked": len(locks),
        "gen0": gen0, "gen1": len(locks) - gen0,
        "by_class": dict(Counter(lock.lock_class for lock in locks.values())),
        "passes": run.snapshots, "dialect_rules": manifest["dialects"]["stored"],
        "facilities": {k: v for k, v in (fac_stats or {}).items()
                       if k != "certain_examples"},
        "datacenters": dc_stats or {},
        "tiers": {name: without_rows(tier) for name, tier in comparison["tiers"].items()},
        "decisions": manifest.get("decisions"),
        "decision_status": manifest.get("decision_status"),
        "adjudication": manifest.get("adjudication"),
    }
    report_path.with_suffix(".json").write_text(
        json.dumps({"manifest": manifest, "summary": headline}, indent=2, default=str),
        encoding="utf-8")
    log(f"\nsaved {report_path}")
    return {"report_path": str(report_path), "headline": headline}
