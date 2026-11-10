//! context mode: RIPE Atlas dump -> context file.
//!
//! One row per hop slot, and one per distinct IP when a slot saw several;
//! silent slots are rows with an empty ip:
//!
//!   trace_id msm_id prb_id dst reached hop ip minrtt nreplies mpls
//!
//! trace_id is the 1-based line number in the dump. Rows of a trace are
//! contiguous and sorted by hop number. Chunks are compressed in parallel
//! into separate gzip members and written in input order, so the rows do
//! not depend on thread scheduling. (With lbzip2 the chunk boundaries follow
//! the pipe reads, so the compressed bytes can differ between runs; the
//! decompressed file is always the same.)

use crate::input::{create_file, open_bzip2, LineChunks};
use rayon::iter::{ParallelBridge, ParallelIterator};
use std::collections::BTreeMap;
use std::io::{BufWriter, Write};

const HEADER: &[u8] =
    b"#dcgeo-context v1\ttrace_id\tmsm_id\tprb_id\tdst\treached\thop\tip\tminrtt\tnreplies\tmpls\n";

#[derive(serde::Deserialize)]
struct Trace {
    msm_id: Option<u64>,
    prb_id: Option<u64>,
    dst_addr: Option<String>,
    #[serde(default)]
    destination_ip_responded: Option<bool>,
    #[serde(default)]
    result: Vec<HopEntry>,
}

#[derive(serde::Deserialize)]
struct HopEntry {
    hop: Option<i64>,
    #[serde(default)]
    result: Vec<Reply>,
}

#[derive(serde::Deserialize)]
struct Reply {
    from: Option<String>,
    rtt: Option<f64>,
    icmpext: Option<IcmpExtension>,
}

#[derive(serde::Deserialize)]
struct IcmpExtension {
    #[serde(default)]
    obj: Vec<IcmpObject>,
}

#[derive(serde::Deserialize)]
struct IcmpObject {
    mpls: Option<serde_json::Value>,
}

#[derive(Default, Clone, Copy)]
struct Counts {
    raw_lines: u64,
    traces: u64,
    slots: u64,
    no_reply: u64,
    rows: u64,
    multi_ip_slots: u64,
    reached_traces: u64,
}

impl Counts {
    fn add(&mut self, other: &Counts) {
        self.raw_lines += other.raw_lines;
        self.traces += other.traces;
        self.slots += other.slots;
        self.no_reply += other.no_reply;
        self.rows += other.rows;
        self.multi_ip_slots += other.multi_ip_slots;
        self.reached_traces += other.reached_traces;
    }
}

/// One answering IP of a hop slot: (ip, lowest rtt, number of replies).
type SlotReply = (String, Option<f64>, u32);

/// One chunk of dump lines -> one gzip member of context rows.
fn convert_chunk(buffer: &[u8], lines_before: u64) -> (Vec<u8>, Counts) {
    let mut counts = Counts::default();
    let mut out = flate2::write::GzEncoder::new(
        Vec::with_capacity(buffer.len() / 4),
        flate2::Compression::new(6),
    );
    let mut line_no = lines_before;
    let mut slots: Vec<(i64, bool, Vec<SlotReply>)> = Vec::with_capacity(48);
    for line in buffer.split(|&b| b == b'\n') {
        line_no += 1;
        if line.is_empty() {
            continue;
        }
        counts.raw_lines += 1;
        let Ok(trace) = serde_json::from_slice::<Trace>(line) else {
            continue; // like the Python parser: skip lines that are not JSON (here also lines with wrongly typed fields)
        };
        counts.traces += 1;
        let dst = trace.dst_addr.as_deref().unwrap_or("");
        let mut reached = trace.destination_ip_responded.unwrap_or(false);
        slots.clear();
        for (i, entry) in trace.result.iter().enumerate() {
            let mut replies: Vec<SlotReply> = Vec::new();
            let mut mpls = false;
            for reply in &entry.result {
                if reply
                    .icmpext
                    .as_ref()
                    .is_some_and(|ext| ext.obj.iter().any(|o| o.mpls.is_some()))
                {
                    mpls = true;
                }
                let Some(sender) = reply.from.as_deref() else { continue };
                if sender.is_empty() {
                    continue;
                }
                if !dst.is_empty() && sender == dst {
                    reached = true;
                }
                match replies.iter_mut().find(|(ip, _, _)| ip == sender) {
                    Some(known) => {
                        known.2 += 1;
                        if let Some(rtt) = reply.rtt {
                            if known.1.is_none_or(|best| rtt < best) {
                                known.1 = Some(rtt);
                            }
                        }
                    }
                    None => replies.push((sender.to_string(), reply.rtt, 1)),
                }
            }
            slots.push((entry.hop.unwrap_or(i as i64 + 1), mpls, replies));
        }
        slots.sort_by_key(|slot| slot.0);
        if reached {
            counts.reached_traces += 1;
        }
        let msm = trace.msm_id.map(|v| v.to_string()).unwrap_or_default();
        let prb = trace.prb_id.map(|v| v.to_string()).unwrap_or_default();
        let reached_flag = u8::from(reached);
        for (hop, mpls, replies) in slots.iter() {
            counts.slots += 1;
            let mpls_flag = u8::from(*mpls);
            if replies.is_empty() {
                counts.no_reply += 1;
                counts.rows += 1;
                writeln!(out, "{line_no}\t{msm}\t{prb}\t{dst}\t{reached_flag}\t{hop}\t\t\t0\t{mpls_flag}")
                    .expect("gzip write");
                continue;
            }
            if replies.len() > 1 {
                counts.multi_ip_slots += 1;
            }
            for (ip, rtt, n) in replies {
                counts.rows += 1;
                let rtt_text = rtt.map(|r| r.to_string()).unwrap_or_default();
                writeln!(
                    out,
                    "{line_no}\t{msm}\t{prb}\t{dst}\t{reached_flag}\t{hop}\t{ip}\t{rtt_text}\t{n}\t{mpls_flag}"
                )
                .expect("gzip write");
            }
        }
    }
    (out.finish().expect("gzip finish"), counts)
}

pub fn run(dump: &str, out_path: &str, limit: u64) {
    let started = std::time::Instant::now();
    let chunks = LineChunks::new(open_bzip2(dump), limit);
    let out_file = create_file(out_path);

    // Workers compress chunks in parallel; one writer thread puts the gzip
    // members back in chunk order. (The chunk iterator itself is pulled
    // sequentially, so its enumerate() index is stable.)
    let (sender, receiver) = std::sync::mpsc::sync_channel::<(u64, Vec<u8>)>(64);
    let writer = std::thread::spawn(move || {
        let mut w = BufWriter::with_capacity(1 << 22, out_file);
        let mut header = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::new(6));
        header.write_all(HEADER).expect("header");
        w.write_all(&header.finish().expect("header")).expect("write");
        let mut waiting: BTreeMap<u64, Vec<u8>> = BTreeMap::new();
        let mut next = 0u64;
        for (index, member) in receiver {
            waiting.insert(index, member);
            while let Some(member) = waiting.remove(&next) {
                w.write_all(&member).expect("write");
                next += 1;
            }
        }
        assert!(waiting.is_empty(), "context writer lost a chunk");
        w.flush().expect("flush");
    });

    let counts = chunks
        .enumerate()
        .par_bridge()
        .map(|(index, (buffer, lines_before))| {
            let (member, counts) = convert_chunk(&buffer, lines_before);
            sender.send((index as u64, member)).expect("writer alive");
            counts
        })
        .reduce(Counts::default, |mut a, b| {
            a.add(&b);
            a
        });
    drop(sender);
    writer.join().expect("writer thread");

    let meta = serde_json::json!({
        "version": 1,
        "dump": dump,
        "builder": "dcgeo-parse",
        "limit": limit,
        "raw_lines": counts.raw_lines,
        "traces": counts.traces,
        "hop_slots": counts.slots,
        "no_reply": counts.no_reply,
        "rows": counts.rows,
        "multi_ip_slots": counts.multi_ip_slots,
        "reached_traces": counts.reached_traces,
    });
    std::fs::write(format!("{out_path}.meta.json"), format!("{meta:#}")).expect("meta write");
    eprintln!(
        "[dcgeo-parse] context: {} traces -> {} slots ({} no-reply) -> {} rows in {:.1}s",
        counts.traces,
        counts.slots,
        counts.no_reply,
        counts.rows,
        started.elapsed().as_secs_f32()
    );
}
