# zdns (zmap) built from source into a small Linux image.
# Used locally on Windows via:  docker run --rm -i zdns-bp PTR --iterative ...
# The same image converts to an Apptainer/Singularity .sif for the HPC, or the
# cluster's native `zdns` binary can be used directly (set ZDNS_CMD=zdns).
FROM golang:1.25-alpine AS build
RUN apk add --no-cache git
RUN go install github.com/zmap/zdns/v2@latest

FROM alpine:3.20
RUN apk add --no-cache ca-certificates
COPY --from=build /go/bin/zdns /usr/local/bin/zdns
ENTRYPOINT ["zdns"]
