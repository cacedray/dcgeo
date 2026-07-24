# Build the parser in a Rust image, ship it on slim Debian with lbzip2
# (which does the parallel bzip2 decompression — the main speed source).
FROM rust:1-bookworm AS build
WORKDIR /src
COPY Cargo.toml ./
COPY src ./src
RUN cargo build --release

FROM debian:bookworm-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends lbzip2 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /src/target/release/dcgeo-parse /usr/local/bin/dcgeo-parse
ENTRYPOINT ["dcgeo-parse"]
