//! dcgeo-parse: the fast parsers behind dcgeo2's ingest and evaluation steps.
//!
//!   dcgeo-parse context <atlas.bz2> --out <ctx.tsv.gz> [--limit N]
//!       RIPE Atlas dump -> context file (one row per hop occurrence)
//!       plus <ctx.tsv.gz>.meta.json with the counts.
//!
//!   dcgeo-parse edges --out-edges <e.tsv.gz> --out-nodes <n.tsv.gz>
//!                     [--out-disks <d.tsv.gz>] <ctx1.tsv.gz> [<ctx2.tsv.gz> ...]
//!       Context files -> path graph: edges between consecutive answering
//!       hops, nodes, and each IP's tightest RTT per probe.
//!
//!   dcgeo-parse ipinfo <ipinfo.json.gz> [--limit N]   (hop IPs on stdin)
//!       Longest-prefix IPinfo location per hop IP, as JSON lines in no
//!       particular order.
//!
//! The context and ipinfo results equal the Python fallbacks in dcgeo2.
//! The Python edges fallback can differ in rare ties (see edges.rs).
//! `--limit N` counts raw input lines.

mod context;
mod edges;
mod input;
mod ipinfo;

use std::path::Path;
use std::process::exit;

const USAGE: &str = "usage: dcgeo-parse context <atlas.bz2> --out <ctx.tsv.gz> [--limit N]\n       \
                     dcgeo-parse edges --out-edges <e.tsv.gz> --out-nodes <n.tsv.gz> \
                     [--out-disks <d.tsv.gz>] <ctx.tsv.gz>...\n       \
                     dcgeo-parse ipinfo <ipinfo.json.gz> [--limit N]   (hop IPs on stdin)";

fn fail(message: &str) -> ! {
    eprintln!("[dcgeo-parse] {message}");
    exit(2);
}

fn print_usage_and_exit(code: i32) -> ! {
    eprintln!("{USAGE}");
    exit(code);
}

#[derive(Default)]
struct Options {
    files: Vec<String>,
    limit: u64,
    out: Option<String>,
    out_edges: Option<String>,
    out_nodes: Option<String>,
    out_disks: Option<String>,
}

fn parse_options(mut args: impl Iterator<Item = String>) -> Options {
    let mut options = Options::default();
    while let Some(arg) = args.next() {
        let mut value = |flag: &str| {
            args.next()
                .unwrap_or_else(|| fail(&format!("{flag} needs a value")))
        };
        match arg.as_str() {
            "--limit" => {
                options.limit = value("--limit")
                    .parse()
                    .unwrap_or_else(|_| fail("--limit needs a number"))
            }
            "--out" => options.out = Some(value("--out")),
            "--out-edges" => options.out_edges = Some(value("--out-edges")),
            "--out-nodes" => options.out_nodes = Some(value("--out-nodes")),
            "--out-disks" => options.out_disks = Some(value("--out-disks")),
            "-h" | "--help" => print_usage_and_exit(0),
            _ => options.files.push(arg),
        }
    }
    options
}

fn require_file(path: &str) {
    if !Path::new(path).is_file() {
        fail(&format!("no such file: {path}"));
    }
}

/// The one input file of the context and ipinfo modes (further positional
/// arguments are ignored).
fn single_input(options: &Options, mode: &str) -> String {
    let Some(path) = options.files.first() else {
        fail(&format!("{mode} needs an input file"));
    };
    require_file(path);
    path.clone()
}

fn main() {
    let mut args = std::env::args().skip(1);
    let mode = args.next().unwrap_or_default();
    if mode == "-h" || mode == "--help" {
        print_usage_and_exit(0);
    }
    let options = parse_options(args);
    match mode.as_str() {
        "context" => {
            let dump = single_input(&options, "context");
            let Some(out) = options.out.as_deref() else {
                fail("context needs --out <file.tsv.gz>");
            };
            context::run(&dump, out, options.limit);
        }
        "edges" => {
            let (Some(out_edges), Some(out_nodes)) =
                (options.out_edges.as_deref(), options.out_nodes.as_deref())
            else {
                fail("edges needs --out-edges and --out-nodes");
            };
            if options.files.is_empty() {
                fail("edges needs at least one context file");
            }
            options.files.iter().for_each(|f| require_file(f));
            edges::run(&options.files, out_edges, out_nodes, options.out_disks.as_deref());
        }
        "ipinfo" => {
            let dump = single_input(&options, "ipinfo");
            ipinfo::run(&dump, options.limit);
        }
        _ => print_usage_and_exit(2),
    }
}
