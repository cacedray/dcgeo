# zdns for bulk reverse DNS

`atlas_tokenize.py`'s resolve step uses [zdns](https://github.com/zmap/zdns)
(zmap) for bulk PTR resolution instead of per-IP `socket.gethostbyaddr`. zmap
ships no Windows binary, so locally zdns runs in a small Linux container; the
same setup transfers to the Linux HPC.

## Build the local image (one time)

```sh
docker build -t zdns-bp zdns/
```

## How the script calls it

The resolve step (only change in `atlas_tokenize.py`, marked with
`BP scaling change` banners) shells out via a configurable command and parses
zdns's JSONL. All knobs are environment variables:

| env var            | default                      | meaning |
|--------------------|------------------------------|---------|
| `ZDNS_CMD`         | `docker run --rm -i zdns-bp` | how to invoke zdns |
| `ZDNS_NAMESERVERS` | `1.1.1.1,8.8.8.8,9.9.9.9`    | recursive resolvers; empty = `--iterative` |
| `ZDNS_THREADS`     | `1000`                       | concurrent queries |
| `ZDNS_RETRIES`     | `3`                          | per-name retries |

If the `zdns` command can't be launched, the script automatically falls back to
the original `gethostbyaddr` thread pool.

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
