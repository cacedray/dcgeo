# zdns (zmap's bulk DNS tool) for the reverse-DNS step. zmap ships no
# Windows binary, so it runs in this small Linux image.
#   docker build -t zdns-bp dcgeo2/docker/zdns/
# On Linux a native zdns works too: export ZDNS_CMD=zdns
FROM golang:1.25-alpine AS build
RUN apk add --no-cache git
RUN go install github.com/zmap/zdns/v2@latest

FROM alpine:3.20
RUN apk add --no-cache ca-certificates
COPY --from=build /go/bin/zdns /usr/local/bin/zdns
ENTRYPOINT ["zdns"]
