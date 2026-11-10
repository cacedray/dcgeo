# scamper's warts tools; dcgeo2 uses sc_warts2json to read the warts files
# of our own scamper campaign. Read-only use, no probing capabilities needed.
#   docker build -t scamper-bp dcgeo2/docker/scamper/
FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends scamper \
    && rm -rf /var/lib/apt/lists/*
