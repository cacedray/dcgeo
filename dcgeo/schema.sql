-- dcgeo state schema (SQLite). Idempotent: safe to re-apply on every connect.
-- IP range keys are stored as fixed-width big-endian BLOBs (4 bytes v4 / 16 v6)
-- so longest-prefix-match works for IPv6 too (64-bit INTEGER cannot hold a v6).

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- Every IP ever seen, with its most recent hostname. The growing corpus.
CREATE TABLE IF NOT EXISTS observation (
    ip         TEXT PRIMARY KEY,
    version    INTEGER NOT NULL,
    hostname   TEXT,
    seen_count INTEGER NOT NULL DEFAULT 1,
    sources    TEXT,
    first_seen TEXT,
    last_seen  TEXT
);
CREATE INDEX IF NOT EXISTS idx_obs_host ON observation(hostname);

-- IXP peering-LAN prefixes (reference, rebuilt from PeeringDB). High-precision.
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

-- PeeringDB facilities (building-level coords) and ASN presence (netfac).
CREATE TABLE IF NOT EXISTS facility (
    fac_id  INTEGER PRIMARY KEY,
    name    TEXT,
    city    TEXT,
    country TEXT,
    lat     REAL,
    lon     REAL
);
CREATE TABLE IF NOT EXISTS netfac (
    asn    INTEGER NOT NULL,
    fac_id INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_netfac_asn ON netfac(asn);

-- Geolocation gazetteer: hostname token -> located place.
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

-- Exact-IP known locations (IPinfo /32 seeds, learned points). O(1) point lookup
-- -- kept separate from prefix_location so 100k+ exact points never turn the
-- range LPM into an O(n) scan.
CREATE TABLE IF NOT EXISTS ip_location (
    ip         TEXT PRIMARY KEY,
    version    INTEGER NOT NULL,
    city       TEXT,
    country    TEXT,
    lat        REAL,
    lon        REAL,
    source     TEXT,
    confidence REAL DEFAULT 0.85
);

-- Known / learned IP-range -> location (IPinfo CIDR cache, learned prefixes).
CREATE TABLE IF NOT EXISTS prefix_location (
    start      BLOB NOT NULL,
    end        BLOB NOT NULL,
    version    INTEGER NOT NULL,
    prefixlen  INTEGER NOT NULL,
    city       TEXT,
    country    TEXT,
    lat        REAL,
    lon        REAL,
    source     TEXT,
    confidence REAL DEFAULT 0.85
);
CREATE INDEX IF NOT EXISTS idx_ploc ON prefix_location(version, start);

-- Per-operator naming rules (filled by the AI learner in phase 3).
CREATE TABLE IF NOT EXISTS operator_rule (
    domain    TEXT NOT NULL,
    regex     TEXT NOT NULL,
    field     INTEGER,
    hint_type TEXT,
    accuracy  REAL,
    samples   INTEGER,
    created   TEXT,
    PRIMARY KEY (domain, regex)
);
