//! dcgeo-parse — compiled heavy lifting for dcgeo's dump processing.
//!
//! Three modes, one binary:
//!
//!   dcgeo-parse <atlas.bz2> [--limit N]
//!       RIPE Atlas dump -> `# traceroutes N` + unique raw
//!       `result[].result[].from` values, sorted, one per line.
//!       UNFILTERED on purpose: Python applies is_public(), so filter
//!       semantics can't drift from the legacy parser.
//!
//!   dcgeo-parse dsts <atlas.bz2> [--limit N]
//!       Same dump -> `# traceroutes N` + one `dst_addr<TAB>count<TAB>
//!       responded` row per unique destination, sorted. Lets hop-level
//!       work separate INTERMEDIATE hops from DESTINATIONS, which the
//!       atlas mode's from-values alone cannot express. Also UNFILTERED.
//!
//!   dcgeo-parse ipinfo <dump.json.gz> [--limit N]
//!       IPinfo location dump + hop IPs on STDIN (one per line) ->
//!       JSON rows {"ip","city","cc","lat","lon"} on stdout: the
//!       longest-prefix location per hop IP, replicating
//!       dcgeo/ingest/ipinfo.py's pure-Python scan (same regex-before-
//!       parse trick, same longest-prefix + first-line-wins tie rule).
//!
//! Decompression: bz2 via `lbzip2 -dc` (parallel) with serial fallback;
//! gzip via flate2 (serial — gzip has no parallel block structure, but
//! inflation is cheap; the win is parallel line processing via rayon).
//! `--limit N` counts raw lines exactly like the Python parsers.

use rayon::iter::{ParallelBridge, ParallelIterator};
use std::collections::HashMap;
use std::io::{BufRead, BufWriter, Read, Write};
use std::process::{Command, Stdio};

const CHUNK: usize = 8 << 20; // decompressed bytes per parallel work unit

// ----------------------------------------------------------------------
// shared: stream -> chunks of complete lines (+ first raw line number)
// ----------------------------------------------------------------------
struct Chunks {
    src: Box<dyn Read + Send>,
    carry: Vec<u8>,
    limit: u64,
    lines_seen: u64,
    done: bool,
}

impl Iterator for Chunks {
    type Item = (Vec<u8>, u64);

    fn next(&mut self) -> Option<(Vec<u8>, u64)> {
        loop {
            if self.done {
                return None;
            }
            let mut buf = std::mem::take(&mut self.carry);
            buf.reserve(CHUNK + (1 << 16));
            let mut tmp = [0u8; 1 << 16];
            let mut eof = false;
            while buf.len() < CHUNK {
                match self.src.read(&mut tmp) {
                    Ok(0) => {
                        eof = true;
                        break;
                    }
                    Ok(n) => buf.extend_from_slice(&tmp[..n]),
                    Err(e) => {
                        eprintln!("[dcgeo-parse] read error: {e}");
                        eof = true;
                        break;
                    }
                }
            }
            let mut chunk = if eof {
                self.done = true;
                buf
            } else {
                match memchr::memrchr(b'\n', &buf) {
                    Some(pos) => {
                        self.carry = buf.split_off(pos + 1);
                        buf
                    }
                    None => buf, // pathological: line longer than CHUNK
                }
            };
            if chunk.is_empty() {
                if self.done {
                    return None;
                }
                continue;
            }
            let base = self.lines_seen;
            let mut nl = memchr::memchr_iter(b'\n', &chunk).count() as u64;
            if *chunk.last().unwrap() != b'\n' {
                nl += 1; // unterminated final line still counts
            }
            if self.limit > 0 && self.lines_seen + nl >= self.limit {
                let keep = (self.limit - self.lines_seen) as usize;
                if let Some(cut) =
                    memchr::memchr_iter(b'\n', &chunk).nth(keep.saturating_sub(1))
                {
                    chunk.truncate(cut + 1);
                }
                self.done = true;
                self.lines_seen = self.limit;
            } else {
                self.lines_seen += nl;
            }
            return Some((chunk, base));
        }
    }
}

fn open_bz2(path: &str) -> Box<dyn Read + Send> {
    match Command::new("lbzip2")
        .args(["-dc", path])
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
    {
        Ok(child) => {
            eprintln!("[dcgeo-parse] decompressing with lbzip2 (parallel)");
            Box::new(child.stdout.expect("piped stdout"))
        }
        Err(_) => {
            eprintln!("[dcgeo-parse] lbzip2 not found — built-in serial bzip2");
            Box::new(bzip2::read::MultiBzDecoder::new(open_file(path)))
        }
    }
}

fn open_file(path: &str) -> std::fs::File {
    std::fs::File::open(path).unwrap_or_else(|e| {
        eprintln!("[dcgeo-parse] cannot open {path}: {e}");
        std::process::exit(2);
    })
}

// ----------------------------------------------------------------------
// atlas mode
// ----------------------------------------------------------------------
#[derive(serde::Deserialize)]
struct Rec {
    #[serde(default)]
    result: Vec<Hop>,
}
#[derive(serde::Deserialize)]
struct Hop {
    #[serde(default)]
    result: Vec<Probe>,
}
#[derive(serde::Deserialize)]
struct Probe {
    from: Option<String>,
}

fn atlas_chunk(buf: &[u8]) -> (std::collections::HashSet<String>, u64) {
    let mut set = std::collections::HashSet::new();
    let mut recs = 0u64;
    for line in buf.split(|&b| b == b'\n') {
        if line.is_empty() {
            continue;
        }
        let Ok(rec) = serde_json::from_slice::<Rec>(line) else {
            continue; // parity: Python skips lines json.loads rejects
        };
        recs += 1;
        for hop in rec.result {
            for probe in hop.result {
                if let Some(ip) = probe.from {
                    if !ip.is_empty() {
                        set.insert(ip);
                    }
                }
            }
        }
    }
    (set, recs)
}

fn atlas_main(path: &str, limit: u64) {
    let t0 = std::time::Instant::now();
    let chunks = Chunks {
        src: open_bz2(path),
        carry: Vec::new(),
        limit,
        lines_seen: 0,
        done: false,
    };
    let (set, recs) = chunks
        .par_bridge()
        .map(|(buf, _)| atlas_chunk(&buf))
        .reduce(
            || (std::collections::HashSet::new(), 0),
            |(a, ca), (b, cb)| {
                let (mut big, small) = if a.len() >= b.len() { (a, b) } else { (b, a) };
                big.extend(small);
                (big, ca + cb)
            },
        );

    let mut ips: Vec<&String> = set.iter().collect();
    ips.sort_unstable();
    let stdout = std::io::stdout();
    let mut w = BufWriter::with_capacity(1 << 20, stdout.lock());
    writeln!(w, "# traceroutes {recs}").expect("stdout");
    for ip in &ips {
        writeln!(w, "{ip}").expect("stdout");
    }
    w.flush().expect("stdout");
    eprintln!(
        "[dcgeo-parse] {recs} traceroutes -> {} unique from-values in {:.1}s",
        ips.len(),
        t0.elapsed().as_secs_f32()
    );
}

// ----------------------------------------------------------------------
// dsts mode — the per-traceroute destination, for hop-vs-destination splits
// ----------------------------------------------------------------------
/// Deliberately ignores `result`: serde skips the big hop array without
/// allocating it, so this is much cheaper than the atlas mode per line.
#[derive(serde::Deserialize)]
struct DstRec {
    dst_addr: Option<String>,
    #[serde(default)]
    destination_ip_responded: Option<bool>,
}

fn dsts_chunk(buf: &[u8]) -> (HashMap<String, (u64, bool)>, u64) {
    let mut map: HashMap<String, (u64, bool)> = HashMap::new();
    let mut recs = 0u64;
    for line in buf.split(|&b| b == b'\n') {
        if line.is_empty() {
            continue;
        }
        let Ok(rec) = serde_json::from_slice::<DstRec>(line) else {
            continue; // parity: Python skips lines json.loads rejects
        };
        recs += 1;
        let Some(dst) = rec.dst_addr else { continue };
        if dst.is_empty() {
            continue;
        }
        let e = map.entry(dst).or_insert((0, false));
        e.0 += 1;
        e.1 |= rec.destination_ip_responded.unwrap_or(false);
    }
    (map, recs)
}

fn dsts_main(path: &str, limit: u64) {
    let t0 = std::time::Instant::now();
    let chunks = Chunks {
        src: open_bz2(path),
        carry: Vec::new(),
        limit,
        lines_seen: 0,
        done: false,
    };
    let (map, recs) = chunks
        .par_bridge()
        .map(|(buf, _)| dsts_chunk(&buf))
        .reduce(
            || (HashMap::new(), 0),
            |(a, ca), (b, cb)| {
                let (mut big, small) = if a.len() >= b.len() { (a, b) } else { (b, a) };
                for (k, (c, r)) in small {
                    let e = big.entry(k).or_insert((0, false));
                    e.0 += c;
                    e.1 |= r;
                }
                (big, ca + cb)
            },
        );

    let mut rows: Vec<(&String, &(u64, bool))> = map.iter().collect();
    rows.sort_unstable_by(|a, b| a.0.cmp(b.0));
    let stdout = std::io::stdout();
    let mut w = BufWriter::with_capacity(1 << 20, stdout.lock());
    writeln!(w, "# traceroutes {recs}").expect("stdout");
    for (dst, (count, resp)) in &rows {
        writeln!(w, "{dst}\t{count}\t{}", u8::from(*resp)).expect("stdout");
    }
    w.flush().expect("stdout");
    eprintln!(
        "[dcgeo-parse] {recs} traceroutes -> {} unique destinations in {:.1}s",
        rows.len(),
        t0.elapsed().as_secs_f32()
    );
}

// ----------------------------------------------------------------------
// ipinfo mode
// ----------------------------------------------------------------------
struct IpTable {
    v4: Vec<u32>,
    v4s: Vec<String>,
    v6: Vec<u128>,
    v6s: Vec<String>,
}

fn read_ip_table() -> IpTable {
    let mut v4: Vec<(u32, String)> = Vec::new();
    let mut v6: Vec<(u128, String)> = Vec::new();
    for line in std::io::stdin().lock().lines() {
        let Ok(line) = line else { break };
        let s = line.trim();
        if s.is_empty() {
            continue;
        }
        match s.parse::<std::net::IpAddr>() {
            Ok(std::net::IpAddr::V4(a)) => v4.push((u32::from(a), s.to_string())),
            Ok(std::net::IpAddr::V6(a)) => v6.push((u128::from(a), s.to_string())),
            Err(_) => {}
        }
    }
    v4.sort_unstable_by(|a, b| a.0.cmp(&b.0));
    v4.dedup_by(|a, b| a.0 == b.0);
    v6.sort_unstable_by(|a, b| a.0.cmp(&b.0));
    v6.dedup_by(|a, b| a.0 == b.0);
    IpTable {
        v4s: v4.iter().map(|t| t.1.clone()).collect(),
        v4: v4.into_iter().map(|t| t.0).collect(),
        v6s: v6.iter().map(|t| t.1.clone()).collect(),
        v6: v6.into_iter().map(|t| t.0).collect(),
    }
}

enum Bounds {
    V4(u32, u32, u8),
    V6(u128, u128, u8),
}

/// CIDR -> range bounds, replicating ipinfo.py's _net_bounds: hand-rolled
/// IPv4 (strict a.b.c.d/plen), IPv6 via full parse with host bits masked
/// (strict=False); bare IPv6 address counts as /128 like ip_network does.
fn net_bounds(net: &str) -> Option<Bounds> {
    if net.contains(':') {
        let (addr_s, plen) = match net.split_once('/') {
            Some((a, p)) => (a, p.trim().parse::<u32>().ok()?),
            None => (net, 128),
        };
        if plen > 128 {
            return None;
        }
        let a: std::net::Ipv6Addr = addr_s.trim().parse().ok()?;
        let base = u128::from(a);
        let host = if plen == 0 {
            u128::MAX
        } else {
            (1u128 << (128 - plen)) - 1
        };
        Some(Bounds::V6(base & !host, base | host, plen as u8))
    } else {
        let (addr_s, plen_s) = net.split_once('/')?;
        let plen = plen_s.trim().parse::<u32>().ok()?;
        if plen > 32 {
            return None;
        }
        let mut oct = [0u32; 4];
        let mut n = 0;
        for part in addr_s.split('.') {
            if n == 4 {
                return None;
            }
            oct[n] = part.trim().parse::<u32>().ok()?;
            n += 1;
        }
        // octets > 255: Python computes bounds that can never match a real
        // IP (they exceed u32); skipping gives the same outcome
        if n != 4 || oct.iter().any(|&o| o > 255) {
            return None;
        }
        let base = (oct[0] << 24) | (oct[1] << 16) | (oct[2] << 8) | oct[3];
        let host = if plen == 0 {
            u32::MAX
        } else {
            (1u32 << (32 - plen)) - 1
        };
        Some(Bounds::V4(base & !host, base | host, plen as u8))
    }
}

/// The cheap pre-parse extraction: value of `"network": "..."` in the raw
/// line, no JSON parsing (mirrors ipinfo.py's NET_RE).
fn find_network<'a>(line: &'a [u8], finder: &memchr::memmem::Finder) -> Option<&'a str> {
    let pos = finder.find(line)?;
    let mut i = pos + 9; // over `"network"`
    while i < line.len() && line[i].is_ascii_whitespace() {
        i += 1;
    }
    if i >= line.len() || line[i] != b':' {
        return None;
    }
    i += 1;
    while i < line.len() && line[i].is_ascii_whitespace() {
        i += 1;
    }
    if i >= line.len() || line[i] != b'"' {
        return None;
    }
    i += 1;
    let end = memchr::memchr(b'"', &line[i..])? + i;
    std::str::from_utf8(&line[i..end]).ok()
}

struct Hit {
    plen: u8,
    order: u64, // global raw line number: ties go to the earlier line
    city: String,
    cc: String,
    lat: Option<f64>,
    lon: Option<f64>,
}

type Hits = HashMap<(u8, u32), Hit>; // (ip version, index into IpTable)

fn value_f64(v: &serde_json::Value) -> Option<f64> {
    match v {
        serde_json::Value::Number(n) => n.as_f64(),
        serde_json::Value::String(s) => s.trim().parse().ok(),
        _ => None,
    }
}

fn ipinfo_chunk(buf: &[u8], base: u64, tab: &IpTable) -> (Hits, u64) {
    let finder = memchr::memmem::Finder::new(b"\"network\"");
    let mut hits: Hits = HashMap::new();
    let mut order = base;
    for raw in buf.split_inclusive(|&b| b == b'\n') {
        order += 1;
        let Some(net) = find_network(raw, &finder) else {
            continue;
        };
        let Some(bounds) = net_bounds(net) else {
            continue;
        };
        let (lo, hi, ver, plen) = match bounds {
            Bounds::V4(s, e, p) => (
                tab.v4.partition_point(|&x| x < s),
                tab.v4.partition_point(|&x| x <= e),
                4u8,
                p,
            ),
            Bounds::V6(s, e, p) => (
                tab.v6.partition_point(|&x| x < s),
                tab.v6.partition_point(|&x| x <= e),
                6u8,
                p,
            ),
        };
        if lo >= hi {
            continue; // none of our IPs in this prefix — skip the JSON parse
        }
        let Ok(v) = serde_json::from_slice::<serde_json::Value>(raw) else {
            continue;
        };
        let city = v
            .get("city")
            .and_then(|x| x.as_str())
            .unwrap_or("")
            .to_string();
        let pick = |k: &str| {
            v.get(k)
                .and_then(|x| x.as_str())
                .filter(|s| !s.is_empty())
                .map(str::to_string)
        };
        let cc = pick("country_code")
            .or_else(|| pick("country"))
            .unwrap_or_default()
            .to_uppercase();
        let lat = v.get("latitude").and_then(value_f64);
        let lon = v.get("longitude").and_then(value_f64);
        let (lat, lon) = if lat.is_some() && lon.is_some() {
            (lat, lon)
        } else {
            (None, None) // parity: Python nulls BOTH when either fails
        };
        for idx in lo..hi {
            let key = (ver, idx as u32);
            let better = match hits.get(&key) {
                None => true,
                Some(h) => plen > h.plen, // equal plen: earlier line stays
            };
            if better {
                hits.insert(
                    key,
                    Hit {
                        plen,
                        order,
                        city: city.clone(),
                        cc: cc.clone(),
                        lat,
                        lon,
                    },
                );
            }
        }
    }
    let scanned = order - base;
    (hits, scanned)
}

fn ipinfo_main(path: &str, limit: u64) {
    let t0 = std::time::Instant::now();
    let tab = read_ip_table();
    eprintln!(
        "[dcgeo-parse] ipinfo: matching {} IPv4 + {} IPv6 hop IPs",
        tab.v4.len(),
        tab.v6.len()
    );
    let chunks = Chunks {
        src: Box::new(flate2::read::MultiGzDecoder::new(open_file(path))),
        carry: Vec::new(),
        limit,
        lines_seen: 0,
        done: false,
    };
    let tab_ref = &tab;
    let (hits, lines) = chunks
        .par_bridge()
        .map(|(buf, base)| ipinfo_chunk(&buf, base, tab_ref))
        .reduce(
            || (Hits::new(), 0),
            |(mut a, ca), (b, cb)| {
                for (k, h) in b {
                    match a.get(&k) {
                        Some(c) if h.plen < c.plen => {}
                        Some(c) if h.plen == c.plen && h.order >= c.order => {}
                        _ => {
                            a.insert(k, h);
                        }
                    }
                }
                (a, ca + cb)
            },
        );

    let stdout = std::io::stdout();
    let mut w = BufWriter::with_capacity(1 << 20, stdout.lock());
    for ((ver, idx), h) in &hits {
        let ip = if *ver == 4 {
            &tab.v4s[*idx as usize]
        } else {
            &tab.v6s[*idx as usize]
        };
        let row = serde_json::json!({
            "ip": ip, "city": h.city, "cc": h.cc, "lat": h.lat, "lon": h.lon,
        });
        writeln!(w, "{row}").expect("stdout");
    }
    w.flush().expect("stdout");
    eprintln!(
        "[dcgeo-parse] ipinfo: {lines} prefix lines scanned -> {} hops located in {:.1}s",
        hits.len(),
        t0.elapsed().as_secs_f32()
    );
}

// ----------------------------------------------------------------------
fn main() {
    let mut mode = "atlas";
    let mut path: Option<String> = None;
    let mut limit = 0u64;
    let mut args = std::env::args().skip(1).peekable();
    match args.peek().map(String::as_str) {
        Some("ipinfo") => {
            mode = "ipinfo";
            args.next();
        }
        Some("dsts") => {
            mode = "dsts";
            args.next();
        }
        _ => {}
    }
    while let Some(a) = args.next() {
        match a.as_str() {
            "--limit" => {
                limit = args.next().and_then(|v| v.parse().ok()).unwrap_or_else(|| {
                    eprintln!("[dcgeo-parse] --limit needs a number");
                    std::process::exit(2);
                })
            }
            "-h" | "--help" => {
                eprintln!(
                    "usage: dcgeo-parse <atlas.bz2> [--limit N]\n       \
                     dcgeo-parse dsts <atlas.bz2> [--limit N]\n       \
                     dcgeo-parse ipinfo <dump.json.gz> [--limit N]  (hop IPs on stdin)"
                );
                return;
            }
            p => path = Some(p.to_string()),
        }
    }
    let Some(path) = path else {
        eprintln!("usage: dcgeo-parse [dsts|ipinfo] <dump> [--limit N]");
        std::process::exit(2);
    };
    if !std::path::Path::new(&path).is_file() {
        eprintln!("[dcgeo-parse] no such file: {path}");
        std::process::exit(2);
    }
    match mode {
        "ipinfo" => ipinfo_main(&path, limit),
        "dsts" => dsts_main(&path, limit),
        _ => atlas_main(&path, limit),
    }
}
