# dcgeo -- learning datacenter-geolocation engine.
# Build from inside the dcgeo/ folder:  docker build -t dcgeo .
FROM python:3.11-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# The build context (this folder) becomes the importable `dcgeo` package.
COPY . /app/dcgeo

# State DB lives on a mounted volume so restarts are instant.
ENV DCGEO_DATA=/data
VOLUME /data
EXPOSE 8080

ENTRYPOINT ["python", "-m", "dcgeo"]
CMD ["stats"]
