//! Reading compressed inputs as chunks of whole lines.

use std::io::Read;
use std::process::{Command, Stdio};

/// Decompressed bytes per chunk handed to a worker thread.
const CHUNK_SIZE: usize = 8 << 20;

pub fn open_file(path: &str) -> std::fs::File {
    std::fs::File::open(path).unwrap_or_else(|e| {
        eprintln!("[dcgeo-parse] cannot open {path}: {e}");
        std::process::exit(2);
    })
}

pub fn create_file(path: &str) -> std::fs::File {
    std::fs::File::create(path).unwrap_or_else(|e| {
        eprintln!("[dcgeo-parse] cannot create {path}: {e}");
        std::process::exit(2);
    })
}

/// A bzip2 file as a byte stream: `lbzip2 -dc` (parallel) when installed,
/// else the built-in single-threaded decoder.
pub fn open_bzip2(path: &str) -> Box<dyn Read + Send> {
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
            eprintln!("[dcgeo-parse] lbzip2 not found, using the built-in bzip2 decoder");
            Box::new(bzip2::read::MultiBzDecoder::new(open_file(path)))
        }
    }
}

/// A gzip file (one or several members) as a byte stream.
pub fn open_gzip(path: &str) -> Box<dyn Read + Send> {
    Box::new(flate2::read::MultiGzDecoder::new(open_file(path)))
}

/// Splits a stream into chunks that end on a line break. Each item is
/// (chunk, number of lines before it), so workers can number lines exactly.
/// With a limit, reading stops after that many lines.
pub struct LineChunks {
    source: Box<dyn Read + Send>,
    carry: Vec<u8>,
    limit: u64,
    lines_seen: u64,
    done: bool,
}

impl LineChunks {
    pub fn new(source: Box<dyn Read + Send>, limit: u64) -> Self {
        LineChunks { source, carry: Vec::new(), limit, lines_seen: 0, done: false }
    }
}

impl Iterator for LineChunks {
    type Item = (Vec<u8>, u64);

    fn next(&mut self) -> Option<(Vec<u8>, u64)> {
        loop {
            if self.done {
                return None;
            }
            let mut buffer = std::mem::take(&mut self.carry);
            buffer.reserve(CHUNK_SIZE + (1 << 16));
            let mut block = [0u8; 1 << 16];
            let mut at_end = false;
            while buffer.len() < CHUNK_SIZE {
                match self.source.read(&mut block) {
                    Ok(0) => {
                        at_end = true;
                        break;
                    }
                    Ok(n) => buffer.extend_from_slice(&block[..n]),
                    Err(e) => {
                        eprintln!("[dcgeo-parse] read error: {e}");
                        at_end = true;
                        break;
                    }
                }
            }
            let mut chunk = if at_end {
                self.done = true;
                buffer
            } else {
                match memchr::memrchr(b'\n', &buffer) {
                    Some(last_break) => {
                        self.carry = buffer.split_off(last_break + 1);
                        buffer
                    }
                    None => buffer, // a single line longer than CHUNK_SIZE
                }
            };
            if chunk.is_empty() {
                if self.done {
                    return None;
                }
                continue;
            }
            let first_line = self.lines_seen;
            let mut lines = memchr::memchr_iter(b'\n', &chunk).count() as u64;
            if *chunk.last().unwrap() != b'\n' {
                lines += 1; // an unterminated last line still counts
            }
            if self.limit > 0 && self.lines_seen + lines >= self.limit {
                let keep = (self.limit - self.lines_seen) as usize;
                if let Some(cut) = memchr::memchr_iter(b'\n', &chunk).nth(keep.saturating_sub(1)) {
                    chunk.truncate(cut + 1);
                }
                self.done = true;
                self.lines_seen = self.limit;
            } else {
                self.lines_seen += lines;
            }
            return Some((chunk, first_line));
        }
    }
}
