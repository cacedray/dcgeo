# dcgeo-parse — the fast dump parsers

Three jobs, one binary. `atlas` and `ipinfo` are called automatically by
`python -m dcgeo run` / `indrun` when the Docker image exists (pure-Python
fallbacks always remain the semantic reference):

- **atlas mode** (default): RIPE Atlas dump (`.bz2`, ~30 GB decompressed)
  → unique hop `from` values. Parallel bzip2 (`lbzip2`) + parallel JSON.
- **dsts mode**: same dump → one `dst_addr<TAB>count<TAB>responded` row per
  unique destination. The from-values alone cannot say which IPs were
  *targets*, so anything splitting intermediate hops from destinations needs
  this (`experiment/coverage_matrix.py`). Skips the `result` array during
  deserialization, so it is faster than atlas mode: 64 s vs 77 s on the
  12.1M-traceroute 2026-07-23 dump (a Python equivalent took 392 s, and
  returned the identical 183,520 destinations).
- **ipinfo mode**: IPinfo location dump (`.json.gz`, ~100M prefix lines) +
  hop IPs on stdin → longest-prefix location per IP as JSON rows. Gzip is
  a single stream (serial inflate) — the win is parallel line matching.

## Division of labour (why output is unfiltered)

The binary emits **raw** `result[].result[].from` values plus a
`# traceroutes N` header. The public-IP filter stays in Python
(`atlas.is_public`) so filtering semantics are byte-identical to the legacy
pipeline by construction — the helper only accelerates decompression + JSON.

## Build (once)

```powershell
docker build -t dcgeo-parse utils/dcgeo-parse/
```

## Run manually

```powershell
docker run --rm -v C:\data:/data:ro dcgeo-parse /data/traceroute-2026-07-23T2300.bz2
docker run --rm -v C:\data:/data:ro dcgeo-parse dsts /data/traceroute-2026-07-23T2300.bz2
Get-Content ips.txt | docker run --rm -i -v ...:/data:ro dcgeo-parse ipinfo /data/ipinfo_location.json.gz
```

From Git Bash, prefix with `MSYS_NO_PATHCONV=1` or the `/data/...` argument
is rewritten to a Windows path before the container sees it.

`--limit N` counts raw lines exactly like the Python parsers' limits.
Override how dcgeo invokes it with `DCGEO_PARSE_CMD` (atlas) /
`DCGEO_IPINFO_CMD` (ipinfo) — placeholders `{dir}`, `{name}`, `{path}`,
`{limit}`.

## Verify (must hold before trusting a new build)

Same dump, both parsers, identical IP sets:

```powershell
python - <<'PY'
from dcgeo.ingest import atlas
fast, n_fast = atlas.unique_hop_ips(r"<dump>", 200000)          # helper path
slow = set(); n = 0
for rec in atlas.iter_traceroutes(r"<dump>", 200000):
    slow |= atlas.hop_ips(rec); n += 1
print("records", n_fast, n, "| only-fast", len(fast - slow), "| only-slow", len(slow - fast))
PY
```

Both "only" counts must be 0 and the record counts equal.
