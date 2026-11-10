//! ipinfo mode: hop IPs on stdin -> their IPinfo location as JSON lines.
//!
//! Same scan as dcgeo2/evaluation/ipinfo.py: the "network" field of each
//! line is read without parsing the JSON, and only lines whose prefix
//! contains one of our IPs are parsed. The longest prefix wins; between
//! equal prefixes the earlier line wins.

use crate::input::{open_gzip, LineChunks};
use rayon::iter::{ParallelBridge, ParallelIterator};
use std::collections::HashMap;
use std::io::{BufRead, BufWriter, Write};

/// Our IPs per address family, sorted, with their original spelling.
struct HopIps {
    v4: Vec<u32>,
    v4_text: Vec<String>,
    v6: Vec<u128>,
    v6_text: Vec<String>,
}

fn read_hop_ips() -> HopIps {
    let mut v4: Vec<(u32, String)> = Vec::new();
    let mut v6: Vec<(u128, String)> = Vec::new();
    for line in std::io::stdin().lock().lines() {
        let Ok(line) = line else { break };
        let text = line.trim();
        if text.is_empty() {
            continue;
        }
        match text.parse::<std::net::IpAddr>() {
            Ok(std::net::IpAddr::V4(a)) => v4.push((u32::from(a), text.to_string())),
            Ok(std::net::IpAddr::V6(a)) => v6.push((u128::from(a), text.to_string())),
            Err(_) => {}
        }
    }
    v4.sort_unstable_by(|a, b| a.0.cmp(&b.0));
    v4.dedup_by(|a, b| a.0 == b.0);
    v6.sort_unstable_by(|a, b| a.0.cmp(&b.0));
    v6.dedup_by(|a, b| a.0 == b.0);
    HopIps {
        v4_text: v4.iter().map(|t| t.1.clone()).collect(),
        v4: v4.into_iter().map(|t| t.0).collect(),
        v6_text: v6.iter().map(|t| t.1.clone()).collect(),
        v6: v6.into_iter().map(|t| t.0).collect(),
    }
}

enum Range {
    V4(u32, u32, u8),
    V6(u128, u128, u8),
}

/// CIDR -> address range, parsed the same way as the Python scan: IPv4 by
/// hand (a.b.c.d/len), IPv6 with host bits masked; a bare IPv6 address is
/// a /128.
fn prefix_range(network: &str) -> Option<Range> {
    if network.contains(':') {
        let (address, plen) = match network.split_once('/') {
            Some((a, p)) => (a, p.trim().parse::<u32>().ok()?),
            None => (network, 128),
        };
        if plen > 128 {
            return None;
        }
        let base = u128::from(address.trim().parse::<std::net::Ipv6Addr>().ok()?);
        let host = if plen == 0 { u128::MAX } else { (1u128 << (128 - plen)) - 1 };
        Some(Range::V6(base & !host, base | host, plen as u8))
    } else {
        let (address, plen) = network.split_once('/')?;
        let plen = plen.trim().parse::<u32>().ok()?;
        if plen > 32 {
            return None;
        }
        let mut octets = [0u32; 4];
        let mut n = 0;
        for part in address.split('.') {
            if n == 4 {
                return None;
            }
            octets[n] = part.trim().parse::<u32>().ok()?;
            n += 1;
        }
        // Python accepts octets above 255 and gets a range no real IP falls
        // into; skipping the line gives the same result
        if n != 4 || octets.iter().any(|&o| o > 255) {
            return None;
        }
        let base = (octets[0] << 24) | (octets[1] << 16) | (octets[2] << 8) | octets[3];
        let host = if plen == 0 { u32::MAX } else { (1u32 << (32 - plen)) - 1 };
        Some(Range::V4(base & !host, base | host, plen as u8))
    }
}

/// The value of `"network": "..."` in a raw line.
fn network_field<'a>(line: &'a [u8], finder: &memchr::memmem::Finder) -> Option<&'a str> {
    let mut i = finder.find(line)? + 9; // past `"network"`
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

struct Location {
    plen: u8,
    line: u64, // global line number, for the tie rule
    city: String,
    region: String,
    cc: String,
    lat: Option<f64>,
    lon: Option<f64>,
}

/// (ip version, index into HopIps) -> best location so far
type Found = HashMap<(u8, u32), Location>;

fn json_number(value: &serde_json::Value) -> Option<f64> {
    match value {
        serde_json::Value::Number(n) => n.as_f64(),
        serde_json::Value::String(s) => s.trim().parse().ok(),
        _ => None,
    }
}

fn scan_chunk(buffer: &[u8], lines_before: u64, ips: &HopIps) -> (Found, u64) {
    let finder = memchr::memmem::Finder::new(b"\"network\"");
    let mut found: Found = HashMap::new();
    let mut line_no = lines_before;
    for raw in buffer.split_inclusive(|&b| b == b'\n') {
        line_no += 1;
        let Some(network) = network_field(raw, &finder) else { continue };
        let Some(range) = prefix_range(network) else { continue };
        let (lo, hi, version, plen) = match range {
            Range::V4(first, last, p) => (
                ips.v4.partition_point(|&x| x < first),
                ips.v4.partition_point(|&x| x <= last),
                4u8,
                p,
            ),
            Range::V6(first, last, p) => (
                ips.v6.partition_point(|&x| x < first),
                ips.v6.partition_point(|&x| x <= last),
                6u8,
                p,
            ),
        };
        if lo >= hi {
            continue; // none of our IPs in this prefix
        }
        let Ok(record) = serde_json::from_slice::<serde_json::Value>(raw) else { continue };
        let text = |key: &str| record.get(key).and_then(|x| x.as_str()).unwrap_or("").to_string();
        let non_empty = |key: &str| {
            record
                .get(key)
                .and_then(|x| x.as_str())
                .filter(|s| !s.is_empty())
                .map(str::to_string)
        };
        let city = text("city");
        let region = text("region");
        let cc = non_empty("country_code")
            .or_else(|| non_empty("country"))
            .unwrap_or_default()
            .to_uppercase();
        let lat = record.get("latitude").and_then(json_number);
        let lon = record.get("longitude").and_then(json_number);
        // like the Python scan: both coordinates or neither
        let (lat, lon) = if lat.is_some() && lon.is_some() { (lat, lon) } else { (None, None) };
        for index in lo..hi {
            let key = (version, index as u32);
            let better = match found.get(&key) {
                None => true,
                Some(known) => plen > known.plen, // equal length: the earlier line stays
            };
            if better {
                found.insert(
                    key,
                    Location {
                        plen,
                        line: line_no,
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
    (found, line_no - lines_before)
}

pub fn run(dump: &str, limit: u64) {
    let started = std::time::Instant::now();
    let ips = read_hop_ips();
    eprintln!(
        "[dcgeo-parse] ipinfo: matching {} IPv4 + {} IPv6 hop IPs",
        ips.v4.len(),
        ips.v6.len()
    );
    let ips_ref = &ips;
    let (found, lines) = LineChunks::new(open_gzip(dump), limit)
        .par_bridge()
        .map(|(buffer, lines_before)| scan_chunk(&buffer, lines_before, ips_ref))
        .reduce(
            || (Found::new(), 0),
            |(mut a, lines_a), (b, lines_b)| {
                for (key, location) in b {
                    match a.get(&key) {
                        Some(known) if location.plen < known.plen => {}
                        Some(known) if location.plen == known.plen && location.line >= known.line => {}
                        _ => {
                            a.insert(key, location);
                        }
                    }
                }
                (a, lines_a + lines_b)
            },
        );

    let stdout = std::io::stdout();
    let mut w = BufWriter::with_capacity(1 << 20, stdout.lock());
    for ((version, index), location) in &found {
        let ip = if *version == 4 {
            &ips.v4_text[*index as usize]
        } else {
            &ips.v6_text[*index as usize]
        };
        let row = serde_json::json!({
            "ip": ip, "city": location.city, "region": location.region,
            "cc": location.cc, "lat": location.lat, "lon": location.lon,
        });
        writeln!(w, "{row}").expect("stdout");
    }
    w.flush().expect("stdout");
    eprintln!(
        "[dcgeo-parse] ipinfo: {lines} prefix lines scanned -> {} hops located in {:.1}s",
        found.len(),
        started.elapsed().as_secs_f32()
    );
}
