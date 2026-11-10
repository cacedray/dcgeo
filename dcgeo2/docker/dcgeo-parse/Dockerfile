# dcgeo-parse: build with the Rust toolchain, run on slim Debian with lbzip2
# (parallel bzip2 decompression, the main speed-up for Atlas dumps).
#   docker build -t dcgeo-parse dcgeo2/docker/dcgeo-parse/
FROM rust:1-bookworm AS build
WORKDIR /src
COPY Cargo.toml Cargo.lock ./
COPY src ./src
RUN cargo build --release --locked

FROM debian:bookworm-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends lbzip2 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /src/target/release/dcgeo-parse /usr/local/bin/dcgeo-parse
ENTRYPOINT ["dcgeo-parse"]
