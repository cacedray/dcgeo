//! edges mode: context files -> path graph TSVs.
//!
//! An edge joins two consecutive answering hops of a trace (probe towards
//! destination; the first IP of a multi-IP slot; no self-edges). Per edge:
//! how often the pair occurred, probe count, the signed RTT deltas
//! (rtt_b - rtt_a) as nearest-rank p10/median/p90, the smallest hop gap,
//! the share of occurrences where either end carried MPLS and the share
//! with silent hops in between. Per node: appearances, probes, and the
//! tightest RTT of up to 8 probes (for the probe disks). Output is sorted
//! by IP, so the files are deterministic.
//!
//! The Python fallback (dcgeo2/ingest/context_files.py) rounds the
//! percentile rank half to even and keeps the first of two equally loose
//! probes; this code rounds half away from zero and keeps the last, and
//! reads RTTs as f32. Results agree except in such ties.

use crate::input::{create_file, open_gzip};
use std::collections::{HashMap, HashSet};
use std::io::{BufRead, BufReader, BufWriter, Write};

/// Probes whose tightest RTT is kept per node.
const TIGHTEST_PROBES: usize = 8;

#[derive(Default)]
struct Edge {
    n_traces: u64,    // occurrences of the pair
    probes: HashSet<u32>,
    deltas: Vec<f32>,
    min_hop_gap: i64,
    gap_traces: u64,  // occurrences with at least one silent hop in between
    mpls_traces: u64, // occurrences where either end carried MPLS
    files: u64,       // bit mask over the input file index
}

#[derive(Default)]
struct Node {
    appearances: u64,
    probes: HashSet<u32>,
    files: u64,
    tightest: Vec<(u32, f32)>, // (probe, lowest rtt)
}

fn new_edge() -> Edge {
    Edge { min_hop_gap: i64::MAX, ..Default::default() }
}

fn keep_tightest(observations: &mut Vec<(u32, f32)>, probe: u32, rtt: f32) {
    if let Some(known) = observations.iter_mut().find(|(p, _)| *p == probe) {
        if rtt < known.1 {
            known.1 = rtt;
        }
        return;
    }
    if observations.len() < TIGHTEST_PROBES {
        observations.push((probe, rtt));
        return;
    }
    let (loosest, loosest_rtt) = observations
        .iter()
        .enumerate()
        .max_by(|a, b| a.1 .1.total_cmp(&b.1 .1))
        .map(|(i, e)| (i, e.1))
        .unwrap();
    if rtt < loosest_rtt {
        observations[loosest] = (probe, rtt);
    }
}

/// Nearest-rank percentile of a sorted slice.
fn percentile(sorted: &[f32], q: f64) -> f32 {
    sorted[((sorted.len() - 1) as f64 * q).round() as usize]
}

/// (number of files, first file index, last file index) of a bit mask.
fn file_span(mask: u64) -> (u32, u32, u32) {
    (mask.count_ones(), mask.trailing_zeros(), 63 - mask.leading_zeros())
}

fn gzip_writer(path: &str) -> flate2::write::GzEncoder<BufWriter<std::fs::File>> {
    flate2::write::GzEncoder::new(
        BufWriter::with_capacity(1 << 22, create_file(path)),
        flate2::Compression::new(6),
    )
}

/// One answering hop of the current trace: (hop, ip index, rtt, mpls).
type Hop = (i64, u32, Option<f32>, bool);

fn add_trace_edges(hops: &[Hop], file_bit: u64, edges: &mut HashMap<(u32, u32), Edge>) {
    for pair in hops.windows(2) {
        let (hop_a, a, rtt_a, mpls_a) = pair[0];
        let (hop_b, b, rtt_b, mpls_b) = pair[1];
        if a == b {
            continue; // the same router on consecutive TTLs
        }
        let edge = edges.entry((a, b)).or_insert_with(new_edge);
        edge.n_traces += 1;
        edge.files |= file_bit;
        let gap = hop_b - hop_a - 1;
        if gap < edge.min_hop_gap {
            edge.min_hop_gap = gap;
        }
        if gap > 0 {
            edge.gap_traces += 1;
        }
        if mpls_a || mpls_b {
            edge.mpls_traces += 1;
        }
        if let (Some(ra), Some(rb)) = (rtt_a, rtt_b) {
            edge.deltas.push(rb - ra);
        }
    }
}

pub fn run(inputs: &[String], out_edges: &str, out_nodes: &str, out_disks: Option<&str>) {
    let started = std::time::Instant::now();
    if inputs.len() > 64 {
        eprintln!("[dcgeo-parse] edges: at most 64 context files at once");
        std::process::exit(2);
    }
    let mut index_of: HashMap<String, u32> = HashMap::new();
    let mut names: Vec<String> = Vec::new();
    let mut edges: HashMap<(u32, u32), Edge> = HashMap::new();
    let mut nodes: HashMap<u32, Node> = HashMap::new();
    let mut total_rows = 0u64;

    for (file_index, path) in inputs.iter().enumerate() {
        let file_bit = 1u64 << file_index;
        let reader = BufReader::with_capacity(1 << 20, open_gzip(path));
        let mut current_trace: u64 = 0;
        let mut trace_probe: u32 = 0;
        let mut hops: Vec<Hop> = Vec::with_capacity(32);
        let mut last_hop: i64 = i64::MIN;

        for line in reader.lines() {
            let Ok(line) = line else { break };
            if line.is_empty() || line.starts_with('#') {
                continue;
            }
            total_rows += 1;
            let mut fields = line.split('\t');
            let (Some(trace_id), Some(_msm), Some(probe), Some(_dst), Some(_reached), Some(hop), Some(ip)) = (
                fields.next(),
                fields.next(),
                fields.next(),
                fields.next(),
                fields.next(),
                fields.next(),
                fields.next(),
            ) else {
                continue;
            };
            let min_rtt = fields.next().unwrap_or("");
            let _replies = fields.next();
            let mpls = fields.next() == Some("1");
            let Ok(trace_id) = trace_id.parse::<u64>() else { continue };
            if trace_id != current_trace {
                add_trace_edges(&hops, file_bit, &mut edges);
                hops.clear();
                current_trace = trace_id;
                last_hop = i64::MIN;
                trace_probe = probe.parse::<u32>().unwrap_or(0);
            }
            if ip.is_empty() {
                continue; // a silent hop only shows up as a hop gap
            }
            let hop: i64 = hop.parse().unwrap_or(0);
            let index = match index_of.get(ip) {
                Some(&i) => i,
                None => {
                    let i = names.len() as u32;
                    index_of.insert(ip.to_string(), i);
                    names.push(ip.to_string());
                    i
                }
            };
            let node = nodes.entry(index).or_default();
            node.appearances += 1;
            node.files |= file_bit;
            node.probes.insert(trace_probe);
            let rtt = min_rtt.parse::<f32>().ok();
            if let Some(r) = rtt {
                if r > 0.0 {
                    keep_tightest(&mut node.tightest, trace_probe, r);
                }
            }
            if hop == last_hop {
                continue; // further IPs of a multi-IP slot count for the node only
            }
            last_hop = hop;
            hops.push((hop, index, rtt, mpls));
            // the probe joins the edge's probe set as soon as the pair appears
            if hops.len() >= 2 {
                let previous = hops[hops.len() - 2].1;
                if previous != index {
                    edges
                        .entry((previous, index))
                        .or_insert_with(new_edge)
                        .probes
                        .insert(trace_probe);
                }
            }
        }
        add_trace_edges(&hops, file_bit, &mut edges);
        eprintln!(
            "[dcgeo-parse] edges: read {} ({} of {}) in {:.1}s",
            std::path::Path::new(path).file_name().map(|s| s.to_string_lossy()).unwrap_or_default(),
            file_index + 1,
            inputs.len(),
            started.elapsed().as_secs_f32()
        );
    }

    let mut edge_list: Vec<(&(u32, u32), &Edge)> = edges.iter().collect();
    edge_list.sort_unstable_by(|x, y| {
        (names[x.0 .0 as usize].as_str(), names[x.0 .1 as usize].as_str())
            .cmp(&(names[y.0 .0 as usize].as_str(), names[y.0 .1 as usize].as_str()))
    });
    let mut w = gzip_writer(out_edges);
    writeln!(
        w,
        "#dcgeo-edges v1\tip_a\tip_b\tn_traces\tn_probes\tn_files\tfile_first\tfile_last\tdelta_n\tdelta_p10\tdelta_median\tdelta_p90\tmin_hop_gap\tmpls_share\tgap_share"
    )
    .expect("edges write");
    for (&(a, b), edge) in edge_list {
        let mut deltas = edge.deltas.clone();
        deltas.sort_unstable_by(f32::total_cmp);
        let (n_files, first, last) = file_span(edge.files);
        let (p10, median, p90) = if deltas.is_empty() {
            (String::new(), String::new(), String::new())
        } else {
            (
                format!("{:.3}", percentile(&deltas, 0.10)),
                format!("{:.3}", percentile(&deltas, 0.50)),
                format!("{:.3}", percentile(&deltas, 0.90)),
            )
        };
        writeln!(
            w,
            "{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{:.4}\t{:.4}",
            names[a as usize],
            names[b as usize],
            edge.n_traces,
            edge.probes.len(),
            n_files,
            first,
            last,
            deltas.len(),
            p10,
            median,
            p90,
            if edge.min_hop_gap == i64::MAX { 0 } else { edge.min_hop_gap },
            edge.mpls_traces as f64 / edge.n_traces.max(1) as f64,
            edge.gap_traces as f64 / edge.n_traces.max(1) as f64,
        )
        .expect("edges write");
    }
    w.finish().expect("edges finish").flush().expect("edges flush");

    let mut node_list: Vec<(&u32, &Node)> = nodes.iter().collect();
    node_list.sort_unstable_by(|x, y| names[*x.0 as usize].cmp(&names[*y.0 as usize]));
    let mut w = gzip_writer(out_nodes);
    writeln!(w, "#dcgeo-nodes v1\tip\tappearances\tn_probes\tn_files\tfile_first\tfile_last")
        .expect("nodes write");
    for &(&index, node) in &node_list {
        let (n_files, first, last) = file_span(node.files);
        writeln!(
            w,
            "{}\t{}\t{}\t{}\t{}\t{}",
            names[index as usize],
            node.appearances,
            node.probes.len(),
            n_files,
            first,
            last
        )
        .expect("nodes write");
    }
    w.finish().expect("nodes finish").flush().expect("nodes flush");

    if let Some(path) = out_disks {
        let mut w = gzip_writer(path);
        writeln!(w, "#dcgeo-disks v1\tip\tprb:minrtt,...").expect("disks write");
        for &(&index, node) in &node_list {
            if node.tightest.is_empty() {
                continue;
            }
            let mut tightest = node.tightest.clone();
            tightest.sort_unstable_by(|a, b| a.1.total_cmp(&b.1).then(a.0.cmp(&b.0)));
            let pairs: Vec<String> = tightest.iter().map(|(p, r)| format!("{p}:{r:.3}")).collect();
            writeln!(w, "{}\t{}", names[index as usize], pairs.join(",")).expect("disks write");
        }
        w.finish().expect("disks finish").flush().expect("disks flush");
    }
    eprintln!(
        "[dcgeo-parse] edges: {} rows -> {} edges, {} nodes in {:.1}s",
        total_rows,
        edges.len(),
        nodes.len(),
        started.elapsed().as_secs_f32()
    );
}
