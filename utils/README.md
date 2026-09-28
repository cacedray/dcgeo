# utils/ — the compiled helpers dcgeo shells out to

Three things dcgeo cannot do in pure Python at this scale, each packaged as a
Docker image so the same command works on this Windows machine and on a Linux
HPC. One folder per image; the folder IS the build context.

| folder | image | what it does | called by |
|---|---|---|---|
| `dcgeo-parse/` | `dcgeo-parse` | Rust. Atlas dump → hop IPs / destinations / context rows / graph TSVs, and IPinfo longest-prefix lookups. Minutes instead of half hours. | `dcgeo/ingest/atlas.py`, `ingest/ipinfo.py`, `store/graph.py` |
| `zdns/` | `zdns-bp` | bulk reverse DNS (zmap's zdns — no Windows binary exists) | `dcgeo/ingest/ptr.py` |
| `scamper/` | `scamper-bp` | `sc_warts2json`: warts → JSON (CAIDA Ark, our own campaign) | `dcgeo/collect/sources/scamper.py`, `experiment/scripts/{retro_runs,caida_pretest}.py` |

Build all three (once):

```sh
docker build -t dcgeo-parse utils/dcgeo-parse/
docker build -t zdns-bp     utils/zdns/
docker build -t scamper-bp  utils/scamper/
```

`python -m dcgeo info` reports whether the images are present.

**Code references the IMAGE NAME, never this path.** `docker run ... dcgeo-parse
context ...` does not care where the Dockerfile lives, which is why these
folders can move without touching the pipeline — only the `docker build`
commands in the docs point here. Keep it that way.

**Every image is a fast path, not a dependency**, with one exception. dcgeo-parse
and zdns both have pure-Python fallbacks that stay the semantic reference (the
Rust output is checked byte-identical to the Python parser's, and `ptr.py` falls
back to a `gethostbyaddr` thread pool). scamper-bp has no fallback: warts is a
binary format with no Python reader here, so the CAIDA arm needs the image.

M-Lab needs none of this — M-Lab archives scamper's JSON output, so
`retro_runs._mlab_chunk` reads it with `tarfile` + `json.loads` directly.

Each folder's own README carries the detail: modes and measured timings for
`dcgeo-parse`, resolver knobs and the recursive-vs-iterative measurement for
`zdns`. `scamper/` is a six-line Dockerfile and is documented in the row above.
