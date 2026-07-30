//! dcgeo-parse — compiled heavy lifting for dcgeo's dump processing.
//!
//! Five modes, one binary:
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
//!       JSON rows {"ip","city","region","cc","lat","lon"} on stdout: the
//!       longest-prefix location per hop IP, replicating
//!       dcgeo/ingest/ipinfo.py's pure-Python scan (same regex-before-
//!       parse trick, same longest-prefix + first-line-wins tie rule).
//!
//!   dcgeo-parse context <atlas.bz2> --out <ctx.tsv.gz> [--limit N]
//!       The v1.0 unit of data: one row per hop-slot occurrence (and one
//!       per distinct `from` IP when a slot saw several), no-reply slots
//!       included as empty-ip rows. Columns:
//!         trace_id msm_id prb_id dst reached hop ip minrtt nreplies mpls
//!       trace_id = raw line number in the dump (1-based), so a context
//!       file joins back to its dump deterministically. Rows of one trace
//!       are contiguous, slots sorted by hop number (pathstats parity).
//!       Output is a multi-member gzip written in chunk order — bytes are
//!       deterministic for a given dump. A sidecar `<out>.meta.json`
//!       carries the funnel counts (raw lines, traces, slots, no-reply).
//!       UNFILTERED like the atlas mode: Python applies is_public().
//!
//!   dcgeo-parse edges --out-edges <e.tsv.gz> --out-nodes <n.tsv.gz>
//!                     <ctx1.tsv.gz> [<ctx2.tsv.gz> ...]
//!       Derive the adjacency store from context files: one row per
//!       directed pair of CONSECUTIVE RESPONDING hops (probe->dst
//!       orientation, first-IP-per-slot convention), with the SIGNED
//!       delta distribution (p10/median/p90 of rtt_b - rtt_a), probe
//!       and trace counts, hop-gap and MPLS stats; plus one row per
//!       node (ip, appearances, distinct probes). Output sorted by IP
//!       string — byte-deterministic, so `drop + re-derive` checksums
//!       are comparable. file_first/file_last index into the input
//!       list (Python maps them to dump dates).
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
    region: String,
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
        let region = v
            .get("region")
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
                        region: region.clone(),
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
            "ip": ip, "city": h.city, "region": h.region, "cc": h.cc,
            "lat": h.lat, "lon": h.lon,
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
// context mode — the per-hop-occurrence TSV that everything v1.0 eats
// ----------------------------------------------------------------------
#[derive(serde::Deserialize)]
struct CtxRec {
    msm_id: Option<u64>,
    prb_id: Option<u64>,
    dst_addr: Option<String>,
    #[serde(default)]
    destination_ip_responded: Option<bool>,
    #[serde(default)]
    result: Vec<CtxHop>,
}
#[derive(serde::Deserialize)]
struct CtxHop {
    hop: Option<i64>,
    #[serde(default)]
    result: Vec<CtxProbe>,
}
#[derive(serde::Deserialize)]
struct CtxProbe {
    from: Option<String>,
    rtt: Option<f64>,
    icmpext: Option<CtxIcmpExt>,
}
#[derive(serde::Deserialize)]
struct CtxIcmpExt {
    #[serde(default)]
    obj: Vec<CtxIcmpObj>,
}
#[derive(serde::Deserialize)]
struct CtxIcmpObj {
    mpls: Option<serde_json::Value>,
}

#[derive(Default, Clone, Copy)]
struct CtxStats {
    raw_lines: u64,
    traces: u64,
    slots: u64,
    no_reply: u64,
    rows: u64,
    multi_ip_slots: u64,
    reached_traces: u64,
}

impl CtxStats {
    fn add(&mut self, o: &CtxStats) {
        self.raw_lines += o.raw_lines;
        self.traces += o.traces;
        self.slots += o.slots;
        self.no_reply += o.no_reply;
        self.rows += o.rows;
        self.multi_ip_slots += o.multi_ip_slots;
        self.reached_traces += o.reached_traces;
    }
}

/// One chunk of dump lines -> one INDEPENDENT gzip member of TSV rows.
/// trace_id = base + line offset (1-based raw line number in the dump), so
/// the output is deterministic no matter how chunks are scheduled.
fn context_chunk(buf: &[u8], base: u64) -> (Vec<u8>, CtxStats) {
    use std::io::Write as _;
    let mut st = CtxStats::default();
    let mut enc = flate2::write::GzEncoder::new(
        Vec::with_capacity(buf.len() / 4),
        flate2::Compression::new(6),
    );
    let mut line_no = base;
    // reused per record: (hop_no, mpls, per-slot distinct IPs in first-seen
    // order with their min rtt + reply count; empty vec = no-reply slot)
    let mut slots: Vec<(i64, bool, Vec<(String, Option<f64>, u32)>)> = Vec::with_capacity(48);
    for line in buf.split(|&b| b == b'\n') {
        line_no += 1;
        if line.is_empty() {
            continue;
        }
        st.raw_lines += 1;
        let Ok(rec) = serde_json::from_slice::<CtxRec>(line) else {
            continue; // parity: Python skips lines json.loads rejects
        };
        st.traces += 1;
        let dst = rec.dst_addr.as_deref().unwrap_or("");
        let mut reached = rec.destination_ip_responded.unwrap_or(false);
        slots.clear();
        for (i, e) in rec.result.iter().enumerate() {
            let mut ips: Vec<(String, Option<f64>, u32)> = Vec::new();
            let mut mpls = false;
            for p in &e.result {
                if p.icmpext.as_ref().is_some_and(|x| {
                    x.obj.iter().any(|o| o.mpls.is_some())
                }) {
                    mpls = true;
                }
                let Some(f) = p.from.as_deref() else { continue };
                if f.is_empty() {
                    continue;
                }
                if !dst.is_empty() && f == dst {
                    reached = true;
                }
                match ips.iter_mut().find(|(ip, _, _)| ip == f) {
                    Some(slot) => {
                        slot.2 += 1;
                        if let Some(r) = p.rtt {
                            if slot.1.is_none_or(|b| r < b) {
                                slot.1 = Some(r);
                            }
                        }
                    }
                    None => ips.push((f.to_string(), p.rtt, 1)),
                }
            }
            slots.push((e.hop.unwrap_or(i as i64 + 1), mpls, ips));
        }
        slots.sort_by_key(|s| s.0); // pathstats parity: hop-number order
        if reached {
            st.reached_traces += 1;
        }
        let msm = rec.msm_id.map(|v| v.to_string()).unwrap_or_default();
        let prb = rec.prb_id.map(|v| v.to_string()).unwrap_or_default();
        let r8 = u8::from(reached);
        for (hop, mpls, ips) in slots.iter() {
            st.slots += 1;
            let m8 = u8::from(*mpls);
            if ips.is_empty() {
                st.no_reply += 1;
                st.rows += 1;
                writeln!(enc, "{line_no}\t{msm}\t{prb}\t{dst}\t{r8}\t{hop}\t\t\t0\t{m8}")
                    .expect("gz write");
                continue;
            }
            if ips.len() > 1 {
                st.multi_ip_slots += 1;
            }
            for (ip, rtt, n) in ips {
                st.rows += 1;
                match rtt {
                    Some(r) => writeln!(
                        enc,
                        "{line_no}\t{msm}\t{prb}\t{dst}\t{r8}\t{hop}\t{ip}\t{r}\t{n}\t{m8}"
                    ),
                    None => writeln!(
                        enc,
                        "{line_no}\t{msm}\t{prb}\t{dst}\t{r8}\t{hop}\t{ip}\t\t{n}\t{m8}"
                    ),
                }
                .expect("gz write");
            }
        }
    }
    (enc.finish().expect("gz finish"), st)
}

fn context_main(path: &str, out: &str, limit: u64) {
    let t0 = std::time::Instant::now();
    let chunks = Chunks {
        src: open_bz2(path),
        carry: Vec::new(),
        limit,
        lines_seen: 0,
        done: false,
    };
    let out_file = std::fs::File::create(out).unwrap_or_else(|e| {
        eprintln!("[dcgeo-parse] cannot create {out}: {e}");
        std::process::exit(2);
    });

    // Workers gzip chunks in parallel; ONE writer thread reassembles the
    // members by sequential chunk index, so the output bytes never depend
    // on scheduling. (The Chunks iterator itself runs serially — rayon's
    // par_bridge pulls from it one at a time — so enumerate() is stable.)
    let (tx, rx) = std::sync::mpsc::sync_channel::<(u64, Vec<u8>)>(64);
    let writer = std::thread::spawn(move || {
        use std::io::Write as _;
        let mut w = BufWriter::with_capacity(1 << 22, out_file);
        // deterministic header, its own gzip member
        let mut h = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::new(6));
        h.write_all(b"#dcgeo-context v1\ttrace_id\tmsm_id\tprb_id\tdst\treached\thop\tip\tminrtt\tnreplies\tmpls\n")
            .expect("hdr");
        w.write_all(&h.finish().expect("hdr")).expect("out write");
        let mut pending: std::collections::BTreeMap<u64, Vec<u8>> = Default::default();
        let mut next = 0u64;
        for (idx, member) in rx {
            pending.insert(idx, member);
            while let Some(m) = pending.remove(&next) {
                w.write_all(&m).expect("out write");
                next += 1;
            }
        }
        assert!(pending.is_empty(), "context writer lost a chunk");
        w.flush().expect("out flush");
    });

    let stats = chunks
        .enumerate()
        .par_bridge()
        .map(|(idx, (buf, base))| {
            let (member, st) = context_chunk(&buf, base);
            tx.send((idx as u64, member)).expect("writer alive");
            st
        })
        .reduce(CtxStats::default, |mut a, b| {
            a.add(&b);
            a
        });
    drop(tx);
    writer.join().expect("writer thread");

    let meta = serde_json::json!({
        "version": 1,
        "dump": path,
        "builder": "dcgeo-parse",
        "limit": limit,
        "raw_lines": stats.raw_lines,
        "traces": stats.traces,
        "hop_slots": stats.slots,
        "no_reply": stats.no_reply,
        "rows": stats.rows,
        "multi_ip_slots": stats.multi_ip_slots,
        "reached_traces": stats.reached_traces,
    });
    std::fs::write(format!("{out}.meta.json"), format!("{meta:#}"))
        .expect("meta write");
    eprintln!(
        "[dcgeo-parse] context: {} traces -> {} slots ({} no-reply) -> {} rows in {:.1}s",
        stats.traces,
        stats.slots,
        stats.no_reply,
        stats.rows,
        t0.elapsed().as_secs_f32()
    );
}

// ----------------------------------------------------------------------
// edges mode — context file(s) -> adjacency-store TSVs (edge + node)
// ----------------------------------------------------------------------
#[derive(Default)]
struct EdgeAcc {
    n_traces: u64,
    probes: std::collections::HashSet<u32>,
    deltas: Vec<f32>,
    min_hop_gap: i64,
    gap_occ: u64,  // occurrences where the pair bracketed >=1 silent slot
    mpls_occ: u64, // occurrences where either endpoint slot carried MPLS
    files: u64,    // bitmask over input-file index (<=64 context files)
}
#[derive(Default)]
struct NodeAcc {
    appearances: u64,
    probes: std::collections::HashSet<u32>,
    files: u64,
    /// the tightest per-probe min-RTT observations (probe, ms), capped —
    /// the raw material for Phase R probe disks. 8 distinct probes is
    /// enough to pick the tightest sound disk and to catch mutually
    /// inconsistent ones (anycast), without a 60M-entry (ip,probe) map.
    tight: Vec<(u32, f32)>,
}

const TIGHT_CAP: usize = 8;

fn tight_update(v: &mut Vec<(u32, f32)>, prb: u32, rtt: f32) {
    if let Some(slot) = v.iter_mut().find(|(p, _)| *p == prb) {
        if rtt < slot.1 {
            slot.1 = rtt;
        }
        return;
    }
    if v.len() < TIGHT_CAP {
        v.push((prb, rtt));
        return;
    }
    // replace the loosest entry if this observation is tighter
    let (mi, m) = v
        .iter()
        .enumerate()
        .max_by(|a, b| a.1 .1.total_cmp(&b.1 .1))
        .map(|(i, e)| (i, e.1))
        .unwrap();
    if rtt < m {
        v[mi] = (prb, rtt);
    }
}

fn pctl(sorted: &[f32], q: f64) -> f32 {
    // nearest-rank on the sorted vec — deterministic, no interpolation
    let idx = ((sorted.len() - 1) as f64 * q).round() as usize;
    sorted[idx]
}

fn edges_main(inputs: &[String], out_edges: &str, out_nodes: &str, out_disks: Option<&str>) {
    use std::io::Write as _;
    let t0 = std::time::Instant::now();
    let mut intern: HashMap<String, u32> = HashMap::new();
    let mut names: Vec<String> = Vec::new();
    let mut edges: HashMap<(u32, u32), EdgeAcc> = HashMap::new();
    let mut nodes: HashMap<u32, NodeAcc> = HashMap::new();
    if inputs.len() > 64 {
        eprintln!("[dcgeo-parse] edges: at most 64 context files per derive");
        std::process::exit(2);
    }

    let mut total_rows = 0u64;
    for (fi, path) in inputs.iter().enumerate() {
        let fbit = 1u64 << fi;
        let f = open_file(path);
        let src = std::io::BufReader::with_capacity(
            1 << 20,
            flate2::read::MultiGzDecoder::new(f),
        );
        // per-trace responding sequence, first-IP-per-slot convention:
        // (hop, ip_idx, rtt, mpls)
        let mut cur_trace: u64 = 0;
        let mut seq: Vec<(i64, u32, Option<f32>, bool)> = Vec::with_capacity(32);
        let mut last_hop: i64 = i64::MIN;

        macro_rules! flush_trace {
            () => {
                if seq.len() >= 2 {
                    for w in seq.windows(2) {
                        let (h_a, a, r_a, m_a) = w[0];
                        let (h_b, b, r_b, m_b) = w[1];
                        if a == b {
                            continue; // same router across TTLs: no self-edge
                        }
                        let e = edges.entry((a, b)).or_insert_with(|| EdgeAcc {
                            min_hop_gap: i64::MAX,
                            ..Default::default()
                        });
                        e.n_traces += 1;
                        e.files |= fbit;
                        let gap = h_b - h_a - 1;
                        if gap < e.min_hop_gap {
                            e.min_hop_gap = gap;
                        }
                        if gap > 0 {
                            e.gap_occ += 1;
                        }
                        if m_a || m_b {
                            e.mpls_occ += 1;
                        }
                        if let (Some(ra), Some(rb)) = (r_a, r_b) {
                            e.deltas.push(rb - ra);
                        }
                    }
                }
                seq.clear();
            };
        }

        let mut prb_of_trace: u32 = 0;
        for line in src.lines() {
            let Ok(line) = line else { break };
            if line.is_empty() || line.starts_with('#') {
                continue;
            }
            total_rows += 1;
            let mut it = line.split('\t');
            let (Some(tid), Some(_msm), Some(prb), Some(_dst), Some(_re), Some(hop), Some(ip)) = (
                it.next(),
                it.next(),
                it.next(),
                it.next(),
                it.next(),
                it.next(),
                it.next(),
            ) else {
                continue;
            };
            let minrtt = it.next().unwrap_or("");
            let _nrep = it.next();
            let mpls = it.next() == Some("1");
            let Ok(tid) = tid.parse::<u64>() else { continue };
            if tid != cur_trace {
                flush_trace!();
                cur_trace = tid;
                last_hop = i64::MIN;
                prb_of_trace = prb.parse::<u32>().unwrap_or(0);
            }
            if ip.is_empty() {
                continue; // silent slot: visible to edges only via hop gaps
            }
            let hop: i64 = hop.parse().unwrap_or(0);
            let idx = match intern.get(ip) {
                Some(&i) => i,
                None => {
                    let i = names.len() as u32;
                    intern.insert(ip.to_string(), i);
                    names.push(ip.to_string());
                    i
                }
            };
            let n = nodes.entry(idx).or_default();
            n.appearances += 1;
            n.files |= fbit;
            n.probes.insert(prb_of_trace);
            let rtt = minrtt.parse::<f32>().ok();
            if let Some(r) = rtt {
                if r > 0.0 {
                    tight_update(&mut n.tight, prb_of_trace, r);
                }
            }
            if hop == last_hop {
                continue; // extra IPs of a multi-IP slot: node-only
            }
            last_hop = hop;
            seq.push((hop, idx, rtt, mpls));
            // the edge's probe set is recorded here (at push) so the flush
            // macro never needs the probe id; same pair set as windows(2)
            if seq.len() >= 2 {
                let a = seq[seq.len() - 2].1;
                if a != idx {
                    edges
                        .entry((a, idx))
                        .or_insert_with(|| EdgeAcc {
                            min_hop_gap: i64::MAX,
                            ..Default::default()
                        })
                        .probes
                        .insert(prb_of_trace);
                }
            }
        }
        flush_trace!();
        eprintln!(
            "[dcgeo-parse] edges: read {} ({} of {}) in {:.1}s",
            std::path::Path::new(path)
                .file_name()
                .map(|s| s.to_string_lossy())
                .unwrap_or_default(),
            fi + 1,
            inputs.len(),
            t0.elapsed().as_secs_f32()
        );
    }

    // deterministic output: sort by IP strings, not intern order
    let file_span = |mask: u64| {
        let first = mask.trailing_zeros();
        let last = 63 - mask.leading_zeros();
        (mask.count_ones(), first, last)
    };

    let mut edge_keys: Vec<(&(u32, u32), &EdgeAcc)> = edges.iter().collect();
    edge_keys.sort_unstable_by(|x, y| {
        (names[x.0 .0 as usize].as_str(), names[x.0 .1 as usize].as_str())
            .cmp(&(names[y.0 .0 as usize].as_str(), names[y.0 .1 as usize].as_str()))
    });
    let mut w = flate2::write::GzEncoder::new(
        BufWriter::with_capacity(
            1 << 22,
            std::fs::File::create(out_edges).unwrap_or_else(|e| {
                eprintln!("[dcgeo-parse] cannot create {out_edges}: {e}");
                std::process::exit(2);
            }),
        ),
        flate2::Compression::new(6),
    );
    writeln!(
        w,
        "#dcgeo-edges v1\tip_a\tip_b\tn_traces\tn_probes\tn_files\tfile_first\tfile_last\tdelta_n\tdelta_p10\tdelta_median\tdelta_p90\tmin_hop_gap\tmpls_share\tgap_share"
    )
    .expect("edges write");
    for (&(a, b), acc) in edge_keys {
        let mut d = acc.deltas.clone();
        d.sort_unstable_by(f32::total_cmp);
        let (nf, ff, fl) = file_span(acc.files);
        let (p10, med, p90) = if d.is_empty() {
            (String::new(), String::new(), String::new())
        } else {
            (
                format!("{:.3}", pctl(&d, 0.10)),
                format!("{:.3}", pctl(&d, 0.50)),
                format!("{:.3}", pctl(&d, 0.90)),
            )
        };
        writeln!(
            w,
            "{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{:.4}\t{:.4}",
            names[a as usize],
            names[b as usize],
            acc.n_traces,
            acc.probes.len(),
            nf,
            ff,
            fl,
            d.len(),
            p10,
            med,
            p90,
            if acc.min_hop_gap == i64::MAX { 0 } else { acc.min_hop_gap },
            acc.mpls_occ as f64 / acc.n_traces.max(1) as f64,
            acc.gap_occ as f64 / acc.n_traces.max(1) as f64,
        )
        .expect("edges write");
    }
    w.finish().expect("edges finish").flush().expect("edges flush");

    let mut node_keys: Vec<(&u32, &NodeAcc)> = nodes.iter().collect();
    node_keys.sort_unstable_by(|x, y| names[*x.0 as usize].cmp(&names[*y.0 as usize]));
    let mut w = flate2::write::GzEncoder::new(
        BufWriter::with_capacity(
            1 << 22,
            std::fs::File::create(out_nodes).unwrap_or_else(|e| {
                eprintln!("[dcgeo-parse] cannot create {out_nodes}: {e}");
                std::process::exit(2);
            }),
        ),
        flate2::Compression::new(6),
    );
    writeln!(w, "#dcgeo-nodes v1\tip\tappearances\tn_probes\tn_files\tfile_first\tfile_last")
        .expect("nodes write");
    for &(&idx, acc) in &node_keys {
        let (nf, ff, fl) = file_span(acc.files);
        writeln!(
            w,
            "{}\t{}\t{}\t{}\t{}\t{}",
            names[idx as usize],
            acc.appearances,
            acc.probes.len(),
            nf,
            ff,
            fl
        )
        .expect("nodes write");
    }
    w.finish().expect("nodes finish").flush().expect("nodes flush");

    // optional Phase R projection: per IP, its tightest per-probe min-RTT
    // observations — `prb:rtt` pairs sorted by rtt (deterministic)
    if let Some(path) = out_disks {
        let mut w = flate2::write::GzEncoder::new(
            BufWriter::with_capacity(
                1 << 22,
                std::fs::File::create(path).unwrap_or_else(|e| {
                    eprintln!("[dcgeo-parse] cannot create {path}: {e}");
                    std::process::exit(2);
                }),
            ),
            flate2::Compression::new(6),
        );
        writeln!(w, "#dcgeo-disks v1\tip\tprb:minrtt,...").expect("disks write");
        for &(&idx, acc) in &node_keys {
            if acc.tight.is_empty() {
                continue;
            }
            let mut t = acc.tight.clone();
            t.sort_unstable_by(|a, b| a.1.total_cmp(&b.1).then(a.0.cmp(&b.0)));
            let s: Vec<String> = t
                .iter()
                .map(|(p, r)| format!("{p}:{r:.3}"))
                .collect();
            writeln!(w, "{}\t{}", names[idx as usize], s.join(","))
                .expect("disks write");
        }
        w.finish().expect("disks finish").flush().expect("disks flush");
    }
    eprintln!(
        "[dcgeo-parse] edges: {} rows -> {} edges, {} nodes in {:.1}s",
        total_rows,
        edges.len(),
        nodes.len(),
        t0.elapsed().as_secs_f32()
    );
}

// ----------------------------------------------------------------------
fn main() {
    let mut mode = "atlas";
    let mut paths: Vec<String> = Vec::new();
    let mut limit = 0u64;
    let mut out: Option<String> = None;
    let mut out_edges: Option<String> = None;
    let mut out_nodes: Option<String> = None;
    let mut out_disks: Option<String> = None;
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
        Some("context") => {
            mode = "context";
            args.next();
        }
        Some("edges") => {
            mode = "edges";
            args.next();
        }
        _ => {}
    }
    let need = |v: Option<String>, flag: &str| {
        v.unwrap_or_else(|| {
            eprintln!("[dcgeo-parse] {flag} needs a value");
            std::process::exit(2);
        })
    };
    while let Some(a) = args.next() {
        match a.as_str() {
            "--limit" => {
                limit = need(args.next(), "--limit").parse().unwrap_or_else(|_| {
                    eprintln!("[dcgeo-parse] --limit needs a number");
                    std::process::exit(2);
                })
            }
            "--out" => out = Some(need(args.next(), "--out")),
            "--out-edges" => out_edges = Some(need(args.next(), "--out-edges")),
            "--out-nodes" => out_nodes = Some(need(args.next(), "--out-nodes")),
            "--out-disks" => out_disks = Some(need(args.next(), "--out-disks")),
            "-h" | "--help" => {
                eprintln!(
                    "usage: dcgeo-parse <atlas.bz2> [--limit N]\n       \
                     dcgeo-parse dsts <atlas.bz2> [--limit N]\n       \
                     dcgeo-parse ipinfo <dump.json.gz> [--limit N]  (hop IPs on stdin)\n       \
                     dcgeo-parse context <atlas.bz2> --out <ctx.tsv.gz> [--limit N]\n       \
                     dcgeo-parse edges --out-edges <e.tsv.gz> --out-nodes <n.tsv.gz> <ctx...>"
                );
                return;
            }
            p => paths.push(p.to_string()),
        }
    }
    if mode == "edges" {
        let (Some(oe), Some(on)) = (out_edges, out_nodes) else {
            eprintln!("[dcgeo-parse] edges needs --out-edges and --out-nodes");
            std::process::exit(2);
        };
        if paths.is_empty() {
            eprintln!("[dcgeo-parse] edges needs at least one context file");
            std::process::exit(2);
        }
        for p in &paths {
            if !std::path::Path::new(p).is_file() {
                eprintln!("[dcgeo-parse] no such file: {p}");
                std::process::exit(2);
            }
        }
        edges_main(&paths, &oe, &on, out_disks.as_deref());
        return;
    }
    let Some(path) = paths.into_iter().next() else {
        eprintln!("usage: dcgeo-parse [dsts|ipinfo|context|edges] <dump> [--limit N]");
        std::process::exit(2);
    };
    if !std::path::Path::new(&path).is_file() {
        eprintln!("[dcgeo-parse] no such file: {path}");
        std::process::exit(2);
    }
    match mode {
        "ipinfo" => ipinfo_main(&path, limit),
        "dsts" => dsts_main(&path, limit),
        "context" => {
            let Some(out) = out else {
                eprintln!("[dcgeo-parse] context needs --out <file.tsv.gz>");
                std::process::exit(2);
            };
            context_main(&path, &out, limit)
        }
        _ => atlas_main(&path, limit),
    }
}
