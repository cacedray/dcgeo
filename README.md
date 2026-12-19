# dcgeo: locating datacenters through the routers in front of them

Where is the internet physically? Content, clouds and interconnection sit in
a few thousand datacenter buildings, but which network is in which building,
and where a given server or router really is, is rarely published. Public
sources disagree, IP geolocation databases often default whole networks to
one headquarters city, and operators move infrastructure without telling
anyone.

dcgeo works on that question from the measurement side. Every traceroute on
the internet passes through routers that sit inside datacenters and exchange
points. If those routers can be located reliably, first to a city and then
to a building, the datacenters and the networks present in them become
visible from public data alone.

So dcgeo takes the routers seen in traceroutes (an IP address and its
reverse-DNS name) and says **where they are**: the city or metro, and where
possible the **datacenter building**. Every claim carries the evidence
behind it and a probability, and a hop with too little evidence is left
unplaced rather than guessed.

## Why this is hard

* **Router names are the best clue, and every operator writes them
  differently.** `ae-1.r21.frnkge13.de.bb.gin.ntt.net`,
  `be3.kas.unity-media.net`, `xe-0-0-1.fra4.tfbnw.net`: airport codes, CLLI
  codes, city fragments and internal PoP names mixed with interface noise.
  The same three letters mean different cities at different operators
  (`kas` is Kassel at one operator and Kas, Sudan, in a gazetteer).
* **Most hops have no useful name at all**, so location has to come from
  where they sit in the path and how fast packets reach them.
* **There is no clean ground truth.** Commercial databases are useful as a
  comparison, but they copy operator self-reports and bulk defaults, so they
  cannot be the answer key.

## The approach

```
trace set     RIPE Atlas, M-Lab and own scamper traces -> one row per hop
pass 0        path graph (which IPs follow each other, with RTT deltas)
              and a probe disk per IP: speed of light in fibre bounds how
              far a hop can be from the probe that measured it
reverse DNS   zdns for every hop IP
lock loop     fuse the evidence of each hop (IXP peering LANs, airport,
              CLLI, UN/LOCODE and city codes in hostnames, the probe disk),
              lock the hops that pass strict gates, then learn each
              operator's naming "dialect" from those locks and apply it;
              hops next to a locked router within 1 ms can inherit its city
buildings     map every city claim to the PeeringDB / OpenStreetMap
              datacenter buildings near it, ranked by which networks are
              present in each building (IXP membership, BGP origin, org)
evaluation    only now open IPinfo and grade the claims against it
export        one decision-table row per hop IP, plus a run report
```

Key design choices:

* **Physics as a veto.** A claimed city outside the hop's RTT disk is
  refused, whatever the hostname says.
* **Self-taught naming rules.** Dialect rules ("at this operator, `kas`
  means Kassel") are mined only from the pipeline's own confident locks and
  must pass support, purity and holdout tests. External databases never
  teach the model.
* **Grading kept apart from placing.** IPinfo is opened only after all
  claims are made, and no code that places a hop can read it.
* **Everything on the record.** Each hop IP gets one row with 110 columns:
  every candidate, every gate it passed or failed, and why a hop was refused.

## Inputs

All inputs are public measurement or registry dumps (IPinfo excepted).
`python -m dcgeo2 fetch` downloads them into `dcgeo2/input/dumps/<source>/`,
or put the files there yourself.

| dump | source | role |
|---|---|---|
| `traceroute-*.bz2` | [RIPE Atlas daily dumps](https://data-store.ripe.net/datasets/atlas-daily-dumps/) | the traces whose hops get located |
| `*-scamper1-*.tgz` | [M-Lab](https://www.measurementlab.net/) public GCS bucket | second trace source (optional) |
| `*.warts` | your own scamper campaign | own vantage point (optional) |
| `probes.*.json.bz2` | RIPE Atlas probe archive | probe coordinates (required) |
| `peeringdb_*.json` | [PeeringDB via CAIDA](https://publicdata.caida.org/datasets/peeringdb/) | facilities, exchanges, networks |
| `bview.*.gz` | [RIPE RIS](https://data.ris.ripe.net/) | BGP prefix to origin ASN |
| `ipinfo_location.*.json.gz` | IPinfo (token or download link) | comparison for grading only |

Static place vocabularies (GeoNames, UN/LOCODE, airports and derived
reference tables) are tracked in `data/`. A full set of dumps takes about
40 GB of disk.

## Running it

Python 3.10+ with the standard library only, plus three Docker images for
the heavy work: a Rust parser for the Atlas dumps, zdns for bulk reverse DNS
and scamper for warts files.

```powershell
docker build -t dcgeo-parse dcgeo2/docker/dcgeo-parse/
docker build -t zdns-bp     dcgeo2/docker/zdns/
docker build -t scamper-bp  dcgeo2/docker/scamper/

python -m dcgeo2 fetch          # download the inputs
python -m dcgeo2 indrun 20000   # quick independent run, 20k traces per source
```

Results land in `dcgeo2/output/runs/<run>/`; `<run>.decisions.csv` is the
main result. The full documentation is in [`dcgeo2/README.md`](dcgeo2/README.md)
and every decision column is described in
[`dcgeo2/DECISION_TABLE.md`](dcgeo2/DECISION_TABLE.md).

## Repository

```
dcgeo2/   the pipeline
  ingest/       downloads, trace sources, reverse DNS, reference tables
  hostname/     tokenizer, gazetteer and code decoders for router names
  pipeline/     evidence, fusion, lock loop, dialect rules, buildings
  buildings/    merged PeeringDB + OpenStreetMap building list and placement
  evaluation/   IPinfo grading, opened after the claims
  export/       decision table and run report
  storage/      SQLite schema and run ledger
  docker/       dcgeo-parse (Rust), zdns, scamper
data/     tracked static reference tables
```

The git history goes back to the first tokenizer scripts and shows the
engine's earlier generations (`dcgeo/`, `v2dcgeo/`) before the current
`dcgeo2` package.
