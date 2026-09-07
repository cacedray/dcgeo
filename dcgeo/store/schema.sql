-- dcgeo state schema (SQLite). Applied on every connect; every statement is
-- CREATE IF NOT EXISTS, so re-applying is always safe (no migration step).
--
-- IP-range tables store the range as two fixed-width big-endian BLOBs
-- (4 bytes for IPv4, 16 for IPv6). Byte-wise BLOB comparison then equals
-- numeric comparison, so longest-prefix match works for IPv6 too (a 64-bit
-- INTEGER column could not hold an IPv6 address).

-- Small key/value bookkeeping ('initialized', 'last_learn', ...).
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- THE CORPUS: every IP ever seen, with its most recent reverse-DNS hostname.
-- Doubles as the resolution cache: an IP that already has a hostname is not
-- sent to the resolver again.
CREATE TABLE IF NOT EXISTS observation (
    ip         TEXT PRIMARY KEY,
    version    INTEGER NOT NULL,       -- 4 or 6
    hostname   TEXT,                   -- PTR name, NULL if none / not resolved yet
    seen_count INTEGER NOT NULL DEFAULT 1,
    sources    TEXT,                   -- where the sighting came from (atlas/csv/run)
    first_seen TEXT,
    last_seen  TEXT
);
CREATE INDEX IF NOT EXISTS idx_obs_host ON observation(hostname);

-- REFERENCE: IXP peering-LAN prefixes from PeeringDB. An IP inside one of
-- these ranges is almost certainly at that exchange's metro (weight 0.90).
CREATE TABLE IF NOT EXISTS ixp_prefix (
    start     BLOB NOT NULL,
    end       BLOB NOT NULL,
    version   INTEGER NOT NULL,
    prefixlen INTEGER NOT NULL,
    ix_id     INTEGER,
    ix_name   TEXT,
    city      TEXT,
    country   TEXT
);
CREATE INDEX IF NOT EXISTS idx_ixp ON ixp_prefix(version, start);

-- REFERENCE: PeeringDB datacenters (building-level coordinates) — the answer
-- set for the eventual "which facility?" goal — and which ASN is present in
-- which facility (netfac), plus the ASN -> operator-name map (network).
CREATE TABLE IF NOT EXISTS facility (
    fac_id   INTEGER PRIMARY KEY,
    name     TEXT,
    city     TEXT,
    country  TEXT,
    lat      REAL,
    lon      REAL,
    org_id   INTEGER,               -- owning org (brand), e.g. Equinix Inc
    org_name TEXT
);
CREATE TABLE IF NOT EXISTS netfac (
    asn    INTEGER NOT NULL,
    fac_id INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_netfac_asn ON netfac(asn);
CREATE INDEX IF NOT EXISTS idx_netfac_fac ON netfac(fac_id);
CREATE TABLE IF NOT EXISTS network (
    asn     INTEGER PRIMARY KEY,
    name    TEXT,
    website TEXT,                   -- lets a hostname's domain map to its ASN
    org_id  INTEGER                 -- owning org: the ASN->org->facility chain
);                                  -- (fac_org signal; Lumen owns 49 DCs but
                                    -- has zero netfac rows)
CREATE INDEX IF NOT EXISTS idx_network_org ON network(org_id);

-- REFERENCE: which exchange is housed in which facility (PeeringDB ixfac).
-- An IP inside an exchange LAN narrows the answer to these buildings.
CREATE TABLE IF NOT EXISTS ixfac (
    ix_id  INTEGER NOT NULL,
    fac_id INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ixfac_ix ON ixfac(ix_id);

-- REFERENCE: BGP origin ASN per announced prefix (majority vote over a RIS
-- collector's peers; extracted from a bview by `fetch bgp`, imported by a
-- run's reference build). A bare IP's origin ASN -> netfac -> candidate
-- buildings: the fac_bgp signal in run/facility.py. agreement < 1.0
-- flags MOAS/contested prefixes; the signal only trusts unanimous ones.
CREATE TABLE IF NOT EXISTS prefix_origin (
    start     BLOB NOT NULL,
    end       BLOB NOT NULL,
    version   INTEGER NOT NULL,
    prefixlen INTEGER NOT NULL,
    origin    INTEGER NOT NULL,
    agreement REAL DEFAULT 1.0
);
CREATE INDEX IF NOT EXISTS idx_porigin ON prefix_origin(version, start);

-- REFERENCE: the gazetteer — hostname token -> known place. Built by
-- hostname/gazetteer.py from facility cities + airport codes (+ optional
-- GeoNames / UN-LOCODE files).
CREATE TABLE IF NOT EXISTS gazetteer (
    token      TEXT NOT NULL,
    type       TEXT NOT NULL,     -- dns_city / dns_airport / dns_clli / dns_locode
    city       TEXT,
    country    TEXT,
    lat        REAL,
    lon        REAL,
    population INTEGER DEFAULT 0,
    weight     REAL DEFAULT 0.5
);
CREATE INDEX IF NOT EXISTS idx_gaz_token ON gazetteer(token);

-- LEARNED: per-operator dialect — "on this operator, this token means this
-- city" (`kas` -> Kassel on unity-media.net). Mined by run/dialect.py
-- from generation-0 locks only, never from the comparator; holdout_* is the
-- holdout-ON-LOCKS accuracy (deterministic supporter split).
CREATE TABLE IF NOT EXISTS dialect_rule (
    operator   TEXT NOT NULL,          -- registered domain
    token      TEXT NOT NULL,
    city       TEXT NOT NULL,
    country    TEXT,
    lat        REAL,
    lon        REAL,
    n          INTEGER,                -- distinct gen-0 lock IPs supporting
    n_probes   INTEGER,                -- distinct probes among supporters
    purity     REAL,                   -- top-city share among supporters
    holdout_accuracy REAL,
    holdout_n  INTEGER,
    mined_run  TEXT,
    created    TEXT,
    PRIMARY KEY (operator, token)
);

-- THE LOCK LEDGER: one row per (run, ip) that locked — the pass, the
-- generation (0 = class+disk or physics; 1 = inherited from a gen-0
-- neighbor), and the class that made it eligible. Gen-1 rows and rows
-- whose class is 'dialect_rule' NEVER feed dialect mining (no
-- self-confirmation; inherited verdicts are output, never input).
CREATE TABLE IF NOT EXISTS lock (
    run_id     TEXT NOT NULL,
    ip         TEXT NOT NULL,
    pass       INTEGER NOT NULL,
    generation INTEGER NOT NULL DEFAULT 0,
    class      TEXT,                   -- ixp / dns_airport / ... / disk / neighbor
    city       TEXT,
    country    TEXT,
    lat        REAL,
    lon        REAL,
    p          REAL,
    sources    TEXT,
    token      TEXT,                   -- the class evidence's hostname token
    detail     TEXT,
    PRIMARY KEY (run_id, ip)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_lock_gen ON lock(generation);

-- LEARNED: how each operator STRUCTURES its hostnames — digit runs replaced
-- by '#', e.g. "ae-#-#.ear#.amsterdam#". Mined by hostname/templates.py; feeds
-- the `operator` card.
CREATE TABLE IF NOT EXISTS naming_template (
    domain   TEXT NOT NULL,
    template TEXT NOT NULL,
    count    INTEGER,               -- hosts matching this template
    example  TEXT,                  -- one real hostname that produced it
    created  TEXT,
    PRIMARY KEY (domain, template)
);

-- HISTORY: one row per `run` (end-to-end evaluation), so reports can be
-- found and compared later (`stats` shows the recent ones).
CREATE TABLE IF NOT EXISTS run_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started     TEXT,
    finished    TEXT,
    dump        TEXT,
    args        TEXT,               -- the run's parameters, as JSON
    report_path TEXT,
    summary     TEXT,               -- headline numbers, as JSON (numbers,
                                    -- not "65.1%" strings)
    manifest    TEXT                -- inputs that produced the numbers:
                                    -- dump ids, truth epochs, resolver
                                    -- stats, cache ages (JSON)
);

-- DERIVED (REWRITE_PLAN §2b): the adjacency store. Both tables are
-- rebuilt from context files by store/graph.py — never the source of
-- truth, always droppable. Edges are DIRECTED in probe->destination
-- orientation between consecutive RESPONDING hops; deltas are SIGNED
-- (rtt_b - rtt_a) and gates must use the per-pair DISTRIBUTION
-- (p10/median with a minimum n), never one small delta — far pairs
-- flukily produce small deltas (18.5% intra-city sign noise).
CREATE TABLE IF NOT EXISTS edge (
    ip_a            TEXT NOT NULL,
    ip_b            TEXT NOT NULL,
    n_traces        INTEGER NOT NULL,
    n_probes        INTEGER NOT NULL,
    n_days          INTEGER NOT NULL DEFAULT 1,
    delta_n         INTEGER NOT NULL DEFAULT 0,
    delta_p10       REAL,
    delta_median    REAL,
    delta_p90       REAL,
    min_hop_gap     INTEGER,
    mpls_share      REAL,
    spans_gap_run   REAL,           -- share of occurrences bracketing a '*' run
    same_origin_asn INTEGER,        -- NULL unknown / 0 / 1 (bview join)
    first_seen      TEXT,
    last_seen       TEXT,
    PRIMARY KEY (ip_a, ip_b)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_edge_b ON edge(ip_b);

CREATE TABLE IF NOT EXISTS node (
    ip              TEXT PRIMARY KEY,
    appearances     INTEGER NOT NULL,
    n_probes        INTEGER NOT NULL,
    n_days          INTEGER NOT NULL DEFAULT 1,
    ptr_current     TEXT,
    ptr_changed_at  TEXT,
    verdict_city    TEXT,           -- filled by the batch scorer (pass 1+2)
    verdict_cc      TEXT,
    verdict_p       REAL,
    verdict_sources TEXT,
    distinct_anchor_cities INTEGER, -- >=2 == the ambiguity/backbone flag
    stability_days  INTEGER DEFAULT 0,
    disk_radius_km  REAL,           -- Phase R: tightest sound probe disk
    disk_lat        REAL,
    disk_lon        REAL,
    anycast_suspect INTEGER DEFAULT 0,  -- mutually-inconsistent disks
    is_skeleton     INTEGER DEFAULT 0,  -- high recurrence x degree
    first_seen      TEXT,
    last_seen       TEXT
) WITHOUT ROWID;

-- FROZEN (measured poison kill): gazetteer tokens whose verdicts
-- systematically contradicted co-hostname anchors ("fab" -> Farnborough
-- class). Loaded from hostname/poison_frozen.py, consulted by hostname/places.py.
CREATE TABLE IF NOT EXISTS token_block (
    token      TEXT PRIMARY KEY,
    wrong_rate REAL,
    n          INTEGER,
    epoch      TEXT,
    created    TEXT
);
