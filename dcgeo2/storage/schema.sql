-- dcgeo2 state database. Applied on every connect; every statement is
-- CREATE ... IF NOT EXISTS, so it is safe to run again.
--
-- IP ranges are stored as fixed-width big-endian BLOBs (4 bytes IPv4,
-- 16 bytes IPv6) so byte comparison equals numeric comparison.

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- Every hop IP seen so far with its latest reverse-DNS answer.
CREATE TABLE IF NOT EXISTS observation (
    ip          TEXT PRIMARY KEY,
    version     INTEGER NOT NULL,      -- 4 or 6
    hostname    TEXT,                  -- PTR name, NULL if none
    rcode       TEXT,                  -- resolver status (NOERROR, NXDOMAIN, ...)
    resolved_at TEXT,
    seen_count  INTEGER NOT NULL DEFAULT 1,
    sources     TEXT,
    first_seen  TEXT,
    last_seen   TEXT
);
CREATE INDEX IF NOT EXISTS idx_obs_host ON observation(hostname);

-- PeeringDB: exchange peering-LAN prefixes.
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

-- PeeringDB: datacenter buildings and their owning organisation.
CREATE TABLE IF NOT EXISTS facility (
    fac_id   INTEGER PRIMARY KEY,
    name     TEXT,
    city     TEXT,
    country  TEXT,
    lat      REAL,
    lon      REAL,
    org_id   INTEGER,
    org_name TEXT
);

-- PeeringDB: which ASN is present in which building.
CREATE TABLE IF NOT EXISTS netfac (
    asn    INTEGER NOT NULL,
    fac_id INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_netfac_asn ON netfac(asn);
CREATE INDEX IF NOT EXISTS idx_netfac_fac ON netfac(fac_id);

-- PeeringDB: networks (ASN -> name, website, organisation).
CREATE TABLE IF NOT EXISTS network (
    asn     INTEGER PRIMARY KEY,
    name    TEXT,
    website TEXT,
    org_id  INTEGER
);
CREATE INDEX IF NOT EXISTS idx_network_org ON network(org_id);

-- PeeringDB: which exchange is housed in which building.
CREATE TABLE IF NOT EXISTS ixfac (
    ix_id  INTEGER NOT NULL,
    fac_id INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ixfac_ix ON ixfac(ix_id);

-- BGP: origin ASN per announced prefix, voted over the RIS collector peers.
-- agreement < 1.0 means the peers disagreed.
CREATE TABLE IF NOT EXISTS prefix_origin (
    start     BLOB NOT NULL,
    end       BLOB NOT NULL,
    version   INTEGER NOT NULL,
    prefixlen INTEGER NOT NULL,
    origin    INTEGER NOT NULL,
    agreement REAL DEFAULT 1.0
);
CREATE INDEX IF NOT EXISTS idx_porigin ON prefix_origin(version, start);

-- Hostname token -> known place (facility cities, airports, GeoNames, LOCODE).
CREATE TABLE IF NOT EXISTS gazetteer (
    token      TEXT NOT NULL,
    type       TEXT NOT NULL,           -- dns_city / dns_airport / dns_locode / ...
    city       TEXT,
    country    TEXT,
    lat        REAL,
    lon        REAL,
    population INTEGER DEFAULT 0,
    weight     REAL DEFAULT 0.5
);
CREATE INDEX IF NOT EXISTS idx_gaz_token ON gazetteer(token);

-- Tokens whose gazetteer reading is known to be wrong (never read as places).
CREATE TABLE IF NOT EXISTS token_block (
    token      TEXT PRIMARY KEY,
    wrong_rate REAL,
    n          INTEGER,
    epoch      TEXT,
    created    TEXT
);

-- Mined dialect rules: on this operator, this token means this city.
CREATE TABLE IF NOT EXISTS dialect_rule (
    operator         TEXT NOT NULL,     -- registered domain
    token            TEXT NOT NULL,
    city             TEXT NOT NULL,
    country          TEXT,
    lat              REAL,
    lon              REAL,
    n                INTEGER,           -- supporting locked IPs
    n_probes         INTEGER,           -- supporters seen by 2+ probes
    purity           REAL,              -- share of supporters at the top place
    holdout_accuracy REAL,
    holdout_n        INTEGER,
    mined_run        TEXT,
    created          TEXT,
    PRIMARY KEY (operator, token)
);

-- The lock ledger: one row per (run, ip) that locked.
-- generation 0 = locked on its own evidence, 1 = inherited from a neighbor.
CREATE TABLE IF NOT EXISTS lock (
    run_id     TEXT NOT NULL,
    ip         TEXT NOT NULL,
    pass       INTEGER NOT NULL,
    generation INTEGER NOT NULL DEFAULT 0,
    class      TEXT,
    city       TEXT,
    country    TEXT,
    lat        REAL,
    lon        REAL,
    p          REAL,
    sources    TEXT,
    token      TEXT,
    detail     TEXT,
    PRIMARY KEY (run_id, ip)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_lock_gen ON lock(generation);

-- One row per run with its headline numbers and inputs (JSON).
CREATE TABLE IF NOT EXISTS run_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started     TEXT,
    finished    TEXT,
    dump        TEXT,
    args        TEXT,
    report_path TEXT,
    summary     TEXT,
    manifest    TEXT
);

-- The path graph of the current trace set, rebuilt by every run.
-- Edges point from probe towards destination between consecutive answering
-- hops; delta_* describe rtt_b - rtt_a over all traces of the pair.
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
    spans_gap_run   REAL,               -- share of traces with silent hops between
    same_origin_asn INTEGER,            -- NULL unknown / 0 / 1
    first_seen      TEXT,
    last_seen       TEXT,
    PRIMARY KEY (ip_a, ip_b)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_edge_b ON edge(ip_b);

CREATE TABLE IF NOT EXISTS node (
    ip                     TEXT PRIMARY KEY,
    appearances            INTEGER NOT NULL,
    n_probes               INTEGER NOT NULL,
    n_days                 INTEGER NOT NULL DEFAULT 1,
    ptr_current            TEXT,
    distinct_anchor_cities INTEGER,     -- >= 2: next to several locked cities
    disk_radius_km         REAL,        -- tightest probe disk
    disk_lat               REAL,
    disk_lon               REAL,
    anycast_suspect        INTEGER DEFAULT 0,
    is_skeleton            INTEGER DEFAULT 0,
    first_seen             TEXT,
    last_seen              TEXT
) WITHOUT ROWID;
