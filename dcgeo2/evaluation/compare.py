"""The evaluation step of a run: open IPinfo and grade the claims.

Runs after every claim is made. Three tiers are graded separately:
IPinfo against all verdicts, IPinfo against locks only, and an IPinfo-free
tier where the exchange LAN's city grades the hostname evidence alone.
"""
from __future__ import annotations

from pathlib import Path

from ..hostname.readings import hostname_candidates
from ..ingest import dump_files
from ..pipeline import dialects
from ..pipeline.fusion import Verdict, fuse
from ..text import log
from . import grading, truth_db
from .ipinfo import store_ipinfo_epoch


def load_truth(db_path: Path, ips, ipinfo_dump=None, ipinfo_limit: int = 0,
               truth_db_path=None, epoch=None) -> tuple[dict, str, str]:
    """IPinfo for the run's IPs: (ip -> row, epoch, note).

    `truth_db_path` reuses an existing truth database instead of scanning a
    dump (a shortcut, noted as such in the report). Otherwise the dump is
    scanned into the run's sibling <run>.truth.db.
    """
    if truth_db_path:
        conn = truth_db.connect(Path(truth_db_path))
        available = truth_db.epochs(conn)
        if not available:
            raise SystemExit(f"--truth-db {truth_db_path}: no epochs inside")
        epoch = epoch or available[-1]
        if epoch not in available:
            raise SystemExit(f"--truth-db has epochs {available}, not {epoch}")
        truth = truth_db.load_epoch(conn, epoch)
        note = (f"REUSED {Path(truth_db_path).name} epoch {epoch} "
                f"(engineering shortcut — NOT a paper run)")
        log(f"    truth: {note} ({len(truth):,} IPs)")
        return truth, epoch, note

    if not ipinfo_dump:
        found = dump_files.discover("ipinfo")
        if not found:
            raise SystemExit("no IPinfo dump found — pass --ipinfo or --truth-db")
        ipinfo_dump = found[0].path
        log(f"    ipinfo      {Path(ipinfo_dump).name}  (newest of {len(found)})")
    conn = truth_db.connect(truth_db.truth_path_for(db_path))
    epoch, n = store_ipinfo_epoch(conn, ips, ipinfo_dump, ipinfo_limit)
    note = Path(ipinfo_dump).name + (f" PARTIAL:{ipinfo_limit}" if ipinfo_limit else "")
    log(f"    truth: epoch {epoch}, {n:,} of {len(ips):,} IPs")
    return truth_db.load_epoch(conn, epoch), epoch, note


def exchange_lan_tier(conn, verdicts: dict, host_by_ip: dict, rules: dict):
    """For IPs on an exchange LAN: fuse the hostname evidence alone (no
    exchange candidate) and pair it with the LAN's city as truth.
    Returns (hostname-only verdicts, LAN truth) or None."""
    lan_truth = grading.exchange_lan_truth(conn, verdicts)
    if not lan_truth:
        return None
    hostname_only = {}
    for ip in lan_truth:
        host = host_by_ip.get(ip)
        cands = hostname_candidates(conn, host) + dialects.rule_candidates(rules, host)
        if not cands:
            continue
        fusion = fuse(cands)
        if fusion.located:
            hostname_only[ip] = Verdict.from_fusion(fusion)
    if not hostname_only:
        return None
    return hostname_only, lan_truth


def compare_with_ipinfo(conn, db_path: Path, ips, verdicts: dict, locks: dict,
                        host_by_ip: dict, table, ipinfo_dump=None,
                        ipinfo_limit: int = 0, truth_db_path=None,
                        epoch=None) -> dict:
    """Grade the run and fill the cmp_* columns of `table`. Returns
    {tiers, epoch, note, adjudication, appearances}; appearances (ip ->
    measurements) is reused by the run report."""
    truth, epoch, note = load_truth(db_path, ips, ipinfo_dump, ipinfo_limit,
                                    truth_db_path, epoch)
    appearances = {r["ip"]: r["appearances"]
                   for r in conn.execute("SELECT ip, appearances FROM node")}
    tiers = {}
    tiers[f"ipinfo {epoch} — all verdicts"] = grading.grade_tier(
        conn, verdicts, truth, host_by_ip, appearances=appearances)
    locked_verdicts = {ip: verdicts[ip] for ip in locks if ip in verdicts}
    tiers[f"ipinfo {epoch} — LOCKS only"] = grading.grade_tier(
        conn, locked_verdicts, truth, host_by_ip, appearances=appearances)
    exchange_tier = exchange_lan_tier(conn, verdicts, host_by_ip,
                                      dialects.load_rules(conn))
    if exchange_tier:
        hostname_only, lan_truth = exchange_tier
        tiers["ixp-LAN (ipinfo-independent, dns side)"] = grading.grade_tier(
            conn, hostname_only, lan_truth, host_by_ip, appearances=appearances)

    bulk_flagged, _cells = grading.bulk_default_ips(truth, host_by_ip, verdicts)
    adjudication = table.record_comparison(conn, epoch, truth, verdicts,
                                           bulk_flagged)
    log("    adjudication: " + " · ".join(f"{k} {v:,}" for k, v in
                                          adjudication.most_common()))
    return {"tiers": tiers, "epoch": epoch, "note": note,
            "adjudication": adjudication, "appearances": appearances}
