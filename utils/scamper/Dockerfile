# scamper's warts toolchain in a small Linux image — used for CAIDA Ark
# dumps the same way zdns-bp is used for PTR resolution:
#   gzip -dc x.warts.gz | docker run --rm -i scamper-bp sc_warts2json
# (the Debian package ships the converters: sc_warts2json, sc_wartsdump,
# sc_analysis_dump; we only ever read warts, never probe, so the image
# needs no capabilities)
FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends scamper \
    && rm -rf /var/lib/apt/lists/*
