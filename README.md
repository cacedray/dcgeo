# dcgeo — where does a traceroute hop live?

dcgeo takes the routers seen in traceroutes (an IP address and its
reverse-DNS name) and says **where they are**: the city or metro, and where
possible the **datacenter building**. Every claim carries the evidence
behind it and a probability. IPinfo is only used to grade the result after
the run has made its claims; it never places a hop.

Plain Python 3.10+ (standard library only) plus three small Docker images
for the heavy lifting (a Rust dump parser, zdns, scamper).

## How it works (short)

```
trace set     RIPE Atlas / M-Lab / own scamper traces -> one row per hop
pass 0        path graph (who follows whom, RTT deltas) + a probe disk per IP
reverse DNS   zdns for every hop IP
lock loop     fuse evidence (IXP LANs, airport/CLLI/LOCODE/city codes in
              hostnames, learned per-operator "dialect" rules, the disk),
              lock the hops that pass the gates, mine new dialect rules
              from those locks, inherit cities across 1 ms graph edges
buildings     map every city claim to the PeeringDB / OSM buildings near it
evaluation    only now open IPinfo and grade
export        one decision-table row per hop IP (110 columns), run report
```

The full documentation is in [`dcgeo2/README.md`](dcgeo2/README.md); every
decision column is described in [`dcgeo2/DECISION_TABLE.md`](dcgeo2/DECISION_TABLE.md).

## Inputs (not in the repo)

A run needs public measurement dumps; `python -m dcgeo2 fetch` downloads
them into `dcgeo2/input/dumps/<source>/`, or put files there yourself.

| dump | source | role |
|---|---|---|
| `traceroute-*.bz2` | [RIPE Atlas daily dumps](https://data-store.ripe.net/datasets/atlas-daily-dumps/) | the traces whose hops get located |
| `*-scamper1-*.tgz` | [M-Lab](https://www.measurementlab.net/) public GCS bucket | second trace source (optional) |
| `*.warts` | your own scamper campaign | own vantage point (optional) |
| `probes.*.json.bz2` | RIPE Atlas probe archive | probe coordinates (required) |
| `peeringdb_*.json` | [PeeringDB via CAIDA](https://publicdata.caida.org/datasets/peeringdb/) | facilities, exchanges, ASNs |
| `bview.*.gz` | [RIPE RIS](https://data.ris.ripe.net/) | BGP prefix -> origin ASN |
| `ipinfo_location.*.json.gz` | IPinfo (needs a token or a download link) | comparator for grading only |

Static place vocabularies (GeoNames, UN/LOCODE, airports, derived reference
tables) are tracked in `data/`. Count on ~40 GB of disk for a full set.

## Run

```powershell
docker build -t dcgeo-parse dcgeo2/docker/dcgeo-parse/
docker build -t zdns-bp     dcgeo2/docker/zdns/
docker build -t scamper-bp  dcgeo2/docker/scamper/

python -m dcgeo2 fetch          # download the inputs
python -m dcgeo2 indrun 20000   # quick independent run on 20k traces per source
```

Results land in `dcgeo2/output/runs/<run>/` (`<run>.decisions.csv` is the
main result).

## Repository

```
dcgeo2/   the pipeline (ingest · hostname · pipeline · buildings · evaluation · export · storage · docker)
data/     tracked static reference tables
```

The git history goes back to the first tokenizer scripts and shows the
engine's earlier generations (`dcgeo/`, `v2dcgeo/`) before the current
`dcgeo2` package.
