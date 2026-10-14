"""`info` — what this system is, what it is configured with, and what is
actually reachable RIGHT NOW.

The first command to run on any machine: it answers "will this work here?"
before you burn an hour on a dump. Checks are best-effort with short
timeouts — a dead Docker daemon makes a line say 'NO', never a hang.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from .. import __version__
from ..core import config
from ..collect import dumps as dumpmod
from ..store import db as dbm
from ..core import text as t


def _check_image(image: str) -> tuple[bool, str]:
    if not shutil.which("docker"):
        return False, "docker binary not on PATH"
    try:
        r = subprocess.run(["docker", "image", "inspect", image],
                           capture_output=True, timeout=6)
        if r.returncode == 0:
            return True, f"daemon up, {image} image built"
        return False, f"daemon up but {image} image missing"
    except (subprocess.TimeoutExpired, OSError):
        return False, "docker not responding (daemon down?)"


def _yn(ok: bool) -> str:
    return "yes" if ok else "NO "


def run(args) -> None:
    L: list[str] = []
    w = L.append

    w(t.title(f"dcgeo {__version__} — system info"))
    w(t.kv("package", config.PKG))
    w(t.kv("python", sys.version.split()[0]))

    # ---- engine --------------------------------------------------------
    from ..run import dialect_frozen
    from ..hostname import poison_frozen
    w(t.section("ENGINE (env-overridable knobs, see core/config.py)"))
    w(t.kv("T schedule", ", ".join(f"{x:.2f}" for x in config.T_SCHEDULE)
           + f"  · max {config.MAX_PASSES} passes, stop at "
             f"<{config.STOP_FRAC:.1%} new"))
    w(t.kv("lock classes", ", ".join(sorted(config.LOCK_CLASSES))))
    w(t.kv("physics", f"disk lock <= {config.DISK_LOCK_KM:.0f} km · slack "
                      f"{config.DISK_SLACK_KM:.0f} km · {config.KM_PER_MS:.0f} "
                      f"km/ms · neighbor budget {config.NEIGHBOR_DELTA_MS:.1f} ms"))
    w(t.kv("dialect gates", f"n>={config.DIALECT_MIN_N} · purity>="
                            f"{config.DIALECT_PURITY:.0%} · holdout-on-locks>="
                            f"{config.DIALECT_MIN_ACC:.0%}"))
    w(t.kv("frozen poison", f"{len(poison_frozen.TOKENS)} tokens (measured "
                            f"{poison_frozen.MINED_EPOCH})"))
    from ..prerun import read_place_tables
    man = read_place_tables.manifest()
    if man:
        pol = man.get("policy", {})
        tab = man.get("tables", {})
        w(t.kv("reference tables", f"built {man.get('built', '?')} from "
                                   f"{len(man.get('sources', {}))} published "
                                   f"sources (dcgeo reference)"))
        w(t.kv("  readable codes", f"{pol.get('metro_readable', 0):,} IATA city "
                                   f"(page rank >= {pol.get('metro_min_page_rank')}) · "
                                   f"{pol.get('region_readable', 0):,} ISO 3166-2 "
                                   f"subdivision · "
                                   f"{tab.get('countries', {}).get('rows', 0):,} "
                                   f"countries · "
                                   f"{tab.get('clli_cities', {}).get('rows', 0)} "
                                   f"CLLI (curated)"))
    else:
        w(t.kv("reference tables", "MISSING — run `dcgeo reference --refresh`"))
    w(t.kv("frozen dialects", " · ".join(
        f"{op}:{tok} -> {city}, {cc}" for op, tok, city, cc, _a, _b
        in dialect_frozen.RULES)))
    w(t.kv("house vantage", f"{config.VANTAGE_LAT:.4f}, {config.VANTAGE_LON:.4f}"
                            f"  (DCGEO_VANTAGE_LAT/LON)"))
    w(t.kv("comparator", "IPinfo, opened AFTER prediction only (compare "
                         "stage); never scores"))

    # ---- state -------------------------------------------------------
    db_path = Path(args.db) if getattr(args, "db", None) else config.DB_PATH
    w(t.section("STATE (the database)"))
    exists = db_path.exists()
    w(t.kv("db file", db_path))
    w(t.kv("db size", t.fmt_size(db_path.stat().st_size) if exists
           else "not created yet (indrun creates its own; init/run create "
                "this one)"))
    if exists:
        conn = dbm.connect(db_path)
        c = dbm.counts(conn)
        with_host = conn.execute("SELECT COUNT(*) c FROM observation "
                                 "WHERE hostname IS NOT NULL").fetchone()["c"]
        w(t.kv("corpus", f"{c['observation']:,} IPs observed · "
                         f"{with_host:,} with hostname "
                         f"({t.pct(with_host, c['observation'])})"))
        w(t.kv("references", f"{c['ixp_prefix']:,} IXP prefixes · "
                             f"{c['facility']:,} facilities · "
                             f"{c['gazetteer']:,} gazetteer rows · "
                             f"{c['prefix_origin']:,} BGP prefixes"))
        w(t.kv("adjacency store", f"{c['edge']:,} edges · {c['node']:,} nodes"))
        w(t.kv("lock ledger", f"{c['lock']:,} locks · {c['dialect_rule']:,} "
                              f"dialect rules · {c['token_block']:,} blocked "
                              f"tokens"))
        from ..run import decision
        runs = decision.runs(conn)
        w(t.kv("decision tables", ", ".join(runs) if runs else "none"))
        from ..compare import truth as truthmod
        tpath = truthmod.path_for(db_path)
        if tpath.exists():
            tconn = truthmod.connect(tpath)
            eps = truthmod.epochs(tconn)
            w(t.kv("comparator db", f"{tpath.name} — epochs: "
                   + (", ".join(eps) if eps else "none")))
        else:
            w(t.kv("comparator db", "not created yet (a run fills it)"))
        last_run = conn.execute("SELECT finished, dump FROM run_log "
                                "ORDER BY id DESC LIMIT 1").fetchone()
        if last_run:
            w(t.kv("last run", f"{last_run['finished']}  ({last_run['dump']})"))

    # ---- inputs ------------------------------------------------------
    w(t.section("INPUTS (newest by name-date in the dump dirs)"))
    w(t.kv("dump search dirs", " ; ".join(str(d) for d in config.DUMP_DIRS)))
    rows = []
    for kind in ("traceroute", "peeringdb", "probes", "bgp", "ipinfo"):
        found = dumpmod.discover(kind)
        rows.append([kind, str(len(found)),
                     found[0].path.name if found else "-",
                     t.fmt_size(found[0].size) if found else "-"])
    w(t.table(rows, headers=("kind", "found", "newest", "size")))
    w("")
    rows = []
    for name, p in (("airports", config.AIRPORTS),
                    ("geonames (opt)", config.GEONAMES),
                    ("locode (opt)", config.LOCODE)):
        ok = p.exists()
        rows.append([name, "yes" if ok else "NO",
                     t.fmt_size(p.stat().st_size) if ok else "-", str(p)])
    w(t.table(rows, headers=("gazetteer file", "found", "size", "path")))

    # ---- tools -------------------------------------------------------
    w(t.section("EXTERNAL TOOLS (checked live)"))
    ok, note = _check_image("zdns-bp")
    w(t.kv("zdns (reverse-DNS)", f"{_yn(ok)} — {note}"))
    ok, note = _check_image("dcgeo-parse")
    w(t.kv("dcgeo-parse (dumps)", f"{_yn(ok)} — {note}"))
    try:
        import fastapi  # noqa: F401
        w(t.kv("http api (serve)", "yes — fastapi installed"))
    except ImportError:
        w(t.kv("http api (serve)", "NO  — pip install fastapi uvicorn"))

    # ---- priors ------------------------------------------------------
    w(t.section("SIGNAL PRIORS (how much each evidence kind counts alone)"))
    meaning = {
        "ixp": "IP inside an exchange peering LAN",
        "dialect_rule": "a stored per-operator dialect fired",
        "dns_clli": "CLLI code in the hostname (bstnma)",
        "dns_locode": "UN/LOCODE in the hostname (usnyc)",
        "dns_airport": "IATA code of a datacenter city (fra)",
        "dns_city": "city name written in the hostname",
        "dns_metro": "IATA metro code (lon, par)",
        "dns_region": "region/state code (nsw, tas)",
        "dns_airport_other": "any other airport code (optional mode)",
        "dns_country": "bare country code — corroboration only",
        "asn_facility": "BGP origin lists ONE facility in the city",
        "neighbor": "single adjacent anchor city, <=1 ms (G=1)",
        "disk": "nearest city in a <=100 km probe disk",
        "probe_metro": "live: shared-prefix prior near the house",
    }
    w(t.table([[k, f"{v:.2f}", meaning.get(k, "")]
               for k, v in sorted(config.PRIORS.items(), key=lambda kv: -kv[1])
               if not k.startswith("fac_")],
              headers=("signal", "weight", "meaning")))
    w("")
    w(t.rule())
    print("\n".join(L))
