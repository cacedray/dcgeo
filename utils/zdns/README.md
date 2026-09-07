# zdns for bulk reverse DNS

dcgeo resolves PTRs in bulk with [zdns](https://github.com/zmap/zdns) (zmap)
instead of per-IP `socket.gethostbyaddr`. zmap ships no Windows binary, so
locally zdns runs in a small Linux container; the same setup transfers to the
Linux HPC.

The caller is `dcgeo/ingest/ptr.py`. The measurements below were made on the
original caller, week-1's `atlas_tokenize.py` (now in `archive/legacy/`), and
still describe why the image is configured the way it is.

## Build the local image (one time)

```sh
docker build -t zdns-bp utils/zdns/
```

## How dcgeo calls it

`ingest/ptr.py` shells out via a configurable command and parses zdns's JSONL.
All knobs are environment variables (defaults as of dcgeo 2.0):

| env var             | default                      | meaning |
|---------------------|------------------------------|---------|
| `ZDNS_CMD`          | `docker run --rm -i zdns-bp` | how to invoke zdns |
| `ZDNS_NAMESERVERS`  | 8 resolvers, four providers  | recursive resolvers; empty = `--iterative` |
| `ZDNS_THREADS`      | `2000`                       | concurrent queries |
| `ZDNS_RETRIES`      | `3`                          | per-query retries inside zdns |
| `ZDNS_RETRY_PASSES` | `1`                          | extra passes over transient failures |

If the `zdns` command can't be launched, resolution falls back to a
`gethostbyaddr` thread pool.

## Why recursive, not iterative

On the local 2.4 GB slice (8,242 unique hop IPs):

| mode                              | resolved        | time   |
|-----------------------------------|-----------------|--------|
| `--iterative`                     | 3,374 (41%)     | ~108 s |
| recursive (public resolvers)      | ~5,000–5,150 (62%) | ~5 s |
| original `gethostbyaddr`          | 5,496 (67%)     | minutes |

Recursive resolution (caching resolver) is far faster and recovers far more PTRs
than iterative, which times out on direct-to-authoritative queries and misses
RFC 2317 classless `in-addr.arpa` delegations.

## Running on the HPC

zdns is Linux-native, so on the cluster either use the native binary or convert
this image to Apptainer/Singularity:

```sh
# native binary already on PATH:
export ZDNS_CMD="zdns"

# or build a .sif from this image:
apptainer build zdns.sif docker-daemon://zdns-bp:latest
export ZDNS_CMD="apptainer run zdns.sif"

# point at a local caching resolver (unbound) to keep recall at 20 TB scale
# without hammering public resolvers:
export ZDNS_NAMESERVERS="127.0.0.1"
```

To process an entire dump rather than the first `LIMIT` traceroutes, set
`LIMIT = 0` (or `None`) in `atlas_tokenize.py`.
