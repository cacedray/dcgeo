"""`explain` — the whole story of ONE hostname, label by label.

This is the rDNS microscope. `find` gives you the verdict; `explain` shows the
reading that led there, plus everything the hostname says that is NOT
geography:

    python -m dcgeo explain ae-1-3502.ear2.amsterdam1.level3.net
    python -m dcgeo explain 62-113-153-4.static.example.de --ip 62.113.153.4
    python -m dcgeo explain <host> --llm     # + a local-model gloss per label

For every dot-label it reports, piece by piece: operator/TLD membership, geo
readings (via the same gazetteer/decoders the real signal uses — what you see
is what the scorer saw), structural readings (interface, role, access type,
assignment, service, AS numbers — parts.py), plain numbers, and unknowns. It
ends with the fused geo verdict including the noisy-OR arithmetic, so you can
follow how the probability was built.
"""
from __future__ import annotations

import re

from ..core import config
from ..hostname import parts, places
from ..hostname.domains import registered_domain
from ..hostname.tokenize import INTERFACE_PREFIXES

_PIECE_RE = re.compile(r"[a-z]+|\d+")


def _pieces_of(label: str) -> list[dict]:
    """Break one label into readable pieces and collect every reading."""
    out: list[dict] = []
    for part in re.split(r"[-_]", label):
        if not part:
            continue
        # "as5511" — an autonomous-system reference — must be read as a whole
        asn = parts.asn_of(part)
        if asn is not None:
            out.append({"text": part, "kind": "asn", "asn": asn,
                        "readings": [("asn", f"autonomous system AS{asn}")]})
            continue
        runs = _PIECE_RE.findall(part)
        for i, piece in enumerate(runs):
            if piece.isdigit():
                out.append({"text": piece, "kind": "number", "readings": []})
                continue
            entry = {"text": piece, "kind": "word",
                     "readings": list(parts.alpha_readings(piece))}
            # interface prefixes read strongest at the START of a part
            # ("ae" in "ae-1-3502"); flag weaker mid-part hits as such
            if piece in INTERFACE_PREFIXES and i > 0:
                entry["readings"] = [(k, m + " (mid-label — less certain)")
                                     if k == "interface" else (k, m)
                                     for k, m in entry["readings"]]
            out.append(entry)
    return out


def explain(conn, hostname: str, ip: str | None = None) -> dict:
    """Structured explanation. Keys: hostname, ip, operator, labels,
    embedded_ip, verdict. Everything JSON-serializable."""
    hostname = hostname.strip().rstrip(".").lower()
    domain = registered_domain(hostname)
    labels = hostname.split(".")
    dom_start = len(labels) - len(domain.split("."))

    # the corpus may already know which IP carries this name
    if ip is None:
        row = conn.execute("SELECT ip FROM observation WHERE hostname=? LIMIT 1",
                           (hostname,)).fetchone()
        ip = row["ip"] if row else None

    out_labels = []
    for idx, label in enumerate(labels):
        if idx >= dom_start:
            kind = "tld" if idx == len(labels) - 1 else "operator"
            out_labels.append({"label": label, "index": idx, "kind": kind,
                               "pieces": [], "geo": []})
            continue
        pieces = _pieces_of(label)
        # geo readings for each alpha piece, via the exact same lookup the
        # DNS signal uses (gazetteer + decoders)
        geo = []
        for p in pieces:
            if p["kind"] != "word" or len(p["text"]) < 2:
                continue
            for c in places.token_candidates(conn, p["text"]):
                geo.append({"token": p["text"], "source": c.source,
                            "city": c.city, "country": c.country,
                            "weight": c.weight})
        # resolve any 'asn' pieces against the PeeringDB network table
        for p in pieces:
            if p["kind"] == "asn":
                r = conn.execute("SELECT name FROM network WHERE asn=?",
                                 (p["asn"],)).fetchone()
                if r and r["name"]:
                    p["readings"] = [("asn", f"AS{p['asn']} = {r['name']} "
                                             f"(PeeringDB)")]
        out_labels.append({"label": label, "index": idx, "kind": "name",
                           "pieces": pieces, "geo": geo})

    quad, ip_verdict = parts.find_embedded_ip(hostname, ip)

    # the fused geo verdict, built exactly like `find` builds it
    from .lookup import locate
    verdict = locate(conn, hostname if ip is None else ip)

    return {
        "hostname": hostname,
        "ip": ip,
        "operator": domain,
        "labels": out_labels,
        "embedded_ip": {"numbers": quad, "verdict": ip_verdict} if quad else None,
        "verdict": verdict,
    }


# ---------------------------------------------------------------------------
# pretty text rendering
# ---------------------------------------------------------------------------
_KIND_TAG = {
    "interface": "interface", "role": "role", "access": "access",
    "assignment": "assign", "service": "service", "marker": "marker",
    "maybe": "maybe", "asn": "asn",
}


def render(exp: dict, gloss: dict | None = None) -> str:
    """The human-readable explanation (what the CLI prints by default)."""
    L: list[str] = []
    w = L.append
    w("=" * 66)
    w(f" {exp['hostname']}")
    w("=" * 66)
    w(f" operator : {exp['operator']}")
    w(f" ip       : {exp['ip'] or 'unknown (not in corpus — pass --ip)'}")
    w("")
    w(" label by label (right to left — names get more specific leftwards)")
    for lab in reversed(exp["labels"]):
        if len(lab["label"]) > 19:        # long labels get their own line
            w(f"   {lab['label']}")
            head = " " * 23
        else:
            head = f"   {lab['label']:<20}"
        lines = []
        if lab["kind"] == "tld":
            lines.append("top-level domain")
        elif lab["kind"] == "operator":
            lines.append(f"operator name ({exp['operator']})")
        else:
            seen_geo = set()
            for g in lab["geo"]:
                key = (g["token"], g["source"], g["city"], g["country"])
                if key in seen_geo:
                    continue
                seen_geo.add(key)
                place = g["city"] or g["country"]
                lines.append(f"geo: \"{g['token']}\" -> {place}"
                             f"{', ' + g['country'] if g['city'] and g['country'] else ''}"
                             f"  ({g['source']} {g['weight']:.2f})")
            for p in lab["pieces"]:
                for kind, meaning in p["readings"]:
                    tag = _KIND_TAG.get(kind, kind)
                    lines.append(f"{tag}: \"{p['text']}\" = {meaning}")
                if p["kind"] == "number":
                    lines.append(f"number: {p['text']} (unit/port/site index)")
                elif p["kind"] == "word" and not p["readings"] and not any(
                        g["token"] == p["text"] for g in lab["geo"]):
                    lines.append(f"word: \"{p['text']}\" (no reading — candidate "
                                 f"for a new rule or dictionary entry)")
            if not lines:
                lines.append("(nothing recognized)")
        if gloss and lab["label"] in gloss:
            lines.append(f"model: {gloss[lab['label']]}")
        for i, ln in enumerate(lines):
            w((head if i == 0 else " " * 23) + ln)
    if exp["embedded_ip"]:
        e = exp["embedded_ip"]
        note = {"is_ip": "this is the device's own IP written into the name "
                         "(auto-generated, typical consumer/pool PTR)",
                "is_ip_reversed": "the device's own IP, written in REVERSE",
                "looks_like_ip": "four byte-sized numbers — looks like an "
                                 "embedded IP address"}[e["verdict"]]
        w("")
        w(f" embedded ip : {'-'.join(str(n) for n in e['numbers'])} -> {note}")
    v = exp["verdict"]
    w("")
    if v.get("located"):
        srcs = ", ".join(v.get("sources", []))
        w(f" geo verdict : {v['city'] or '?'}, {v['country'] or '?'}   "
          f"p={v['probability']}   (sources: {srcs})")
        f = v.get("fusion")
        if f:
            w(f"   fusion math : {f['formula']}")
        for c in v.get("conflicts", []):
            w(f"   conflict    : {c['city']}, {c['country']}  p={c['probability']}")
    else:
        w(" geo verdict : not located (no geo evidence fired)")
    w("=" * 66)
    return "\n".join(L)
