"""LLM proposer for per-operator naming conventions (Aleph-style).

Given a sample of one operator's hostnames, ask Claude to infer the naming
convention(s) and emit, per class, a regex that captures the geographic hint in a
named group `geo` plus the hint's type. The LLM only ever sees a few hundred
*templates* per domain -- it never touches the millions of individual hosts -- so
cost is bounded. Every proposed rule is then validated against the IPinfo/IXP
anchors in rules.py before it is trusted; the model proposes, the data decides.

Runnable when `pip install anthropic` and `ANTHROPIC_API_KEY` are present; the
algorithmic miner is the always-available fallback. Built on the current Claude
models (default claude-opus-4-8) with structured outputs.
"""
from __future__ import annotations

import json
import os

LLM_MODEL = os.environ.get("DCGEO_LLM_MODEL", "claude-opus-4-8")

HINT_TYPES = ["clli", "iata", "metro", "region", "city", "locode", "country"]

_SCHEMA = {
    "type": "object",
    "properties": {
        "classes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "regex": {"type": "string",
                              "description": "Python regex with a named group "
                                             "(?P<geo>...) capturing the geo hint"},
                    "hint_type": {"type": "string", "enum": HINT_TYPES},
                    "example": {"type": "string"},
                },
                "required": ["regex", "hint_type", "example"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["classes"],
    "additionalProperties": False,
}

_PROMPT = """You are reverse-engineering the reverse-DNS naming convention of one network \
operator so geographic location hints can be extracted automatically.

Below are sample PTR hostnames from the domain "{domain}". Operators encode the \
router's location with conventions such as IATA airport codes (fra, lhr), IATA \
metro codes (lon, par, nyc), CLLI-style codes (bstnma = Boston MA), UN/LOCODE \
(usnyc), region/state codes (tas = Tasmania, nsw), or plain city names.

Identify each distinct naming class and, for each, write a Python regular \
expression that captures the geographic hint in a named group (?P<geo>...). \
Classify the hint type. Ignore interface names (ae0, xe-1), equipment IDs, and \
customer/pool numbers. If a label position is ambiguous, prefer the one that is \
consistently a place. Return only classes you are confident about.

Hostnames:
{samples}
"""


def available() -> bool:
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def propose_rules(domain: str, samples: list[str]) -> list[dict]:
    """Return [{regex, hint_type, example}] proposed by the LLM (unvalidated)."""
    import anthropic

    client = anthropic.Anthropic()
    prompt = _PROMPT.format(domain=domain, samples="\n".join(samples[:120]))
    resp = client.messages.create(
        model=LLM_MODEL,
        max_tokens=8000,
        thinking={"type": "adaptive"},
        output_config={"format": {"type": "json_schema", "schema": _SCHEMA}},
        messages=[{"role": "user", "content": prompt}],
    )
    text = next((b.text for b in resp.content if b.type == "text"), "")
    try:
        return json.loads(text).get("classes", [])
    except json.JSONDecodeError:
        return []
