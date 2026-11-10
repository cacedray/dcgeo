"""Reading the IPinfo snapshot mirror (IPinfo snapshots).

Credentials come from a local JSON file (settings.MIRROR_CREDS).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from .. import settings

MIRROR_INTERNAL = "http://127.0.0.1:9000"     
MIRROR_REGION = os.environ.get("DCGEO_MIRROR_REGION", "us-east-1")
HEADERS = {"User-Agent": "dcgeo-fetch (research)"}


def credentials():
    """(access key, secret, console base URL) from a local JSON file."""
    if not settings.MIRROR_CREDS.exists():
        return None
    creds = json.loads(settings.MIRROR_CREDS.read_text())
    if not (creds.get("accessKey") and creds.get("secretKey")):
        return None
    return creds["accessKey"], creds["secretKey"], creds["url"].split("/api/")[0]


def download_url(path: str, params: dict | None = None, expires: int = 3600) -> str:
    """A presigned S3 GET, wrapped in the mirror's download endpoint."""
    access_key, secret, console = credentials()
    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    scope = f"{now.strftime('%Y%m%d')}/{MIRROR_REGION}/s3/aws4_request"

    def encode(s, safe=""):
        return urllib.parse.quote(str(s), safe=safe + "-_.~")

    query = dict(params or {})
    query.update({"X-Amz-Algorithm": "AWS4-HMAC-SHA256",
                  "X-Amz-Credential": f"{access_key}/{scope}",
                  "X-Amz-Date": amz_date, "X-Amz-Expires": str(expires),
                  "X-Amz-SignedHeaders": "host"})
    canonical_query = "&".join(f"{encode(k)}={encode(v)}"
                               for k, v in sorted(query.items()))
    canonical_uri = encode(path, safe="/")
    host = urllib.parse.urlparse(MIRROR_INTERNAL).netloc
    canonical_request = "\n".join(["GET", canonical_uri, canonical_query,
                                   f"host:{host}\n", "host", "UNSIGNED-PAYLOAD"])
    string_to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope,
                                hashlib.sha256(canonical_request.encode()).hexdigest()])
    key = ("AWS4" + secret).encode()
    for part in (now.strftime("%Y%m%d"), MIRROR_REGION, "s3", "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    signature = hmac.new(key, string_to_sign.encode(), hashlib.sha256).hexdigest()
    signed = (f"{MIRROR_INTERNAL}{canonical_uri}?{canonical_query}"
              f"&X-Amz-Signature={signature}")
    encoded = base64.urlsafe_b64encode(signed.encode()).decode().rstrip("=")
    return f"{console}/api/v1/download-shared-object/{encoded}"


def list_objects(bucket: str, prefix: str = "") -> list[tuple[str, str, int]]:
    """(key, last modified, size) of every object under prefix."""
    out, token = [], ""
    while True:
        params = {"list-type": "2", "max-keys": "1000"}
        if prefix:
            params["prefix"] = prefix
        if token:
            params["continuation-token"] = token
        url = download_url(f"/{bucket}", params)
        with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS),
                                    timeout=60) as r:
            body = r.read().decode("utf-8", "replace")
        out += [(k, d, int(s)) for k, d, s in zip(
            re.findall(r"<Key>([^<]*)</Key>", body),
            re.findall(r"<LastModified>([^<]*)</LastModified>", body),
            re.findall(r"<Size>([^<]*)</Size>", body))]
        next_token = re.findall(r"<NextContinuationToken>([^<]*)<", body)
        if not next_token:
            return out
        token = next_token[0]
