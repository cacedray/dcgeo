"""LLM proposers — a language model READS an operator's hostnames and
proposes the naming rule; the data then validates it (rules.py).

Two interchangeable providers, same contract, same downstream validation:

    claude   Anthropic API (model config.LLM_MODEL, default claude-opus-4-8).
             Strongest proposals. Needs `pip install anthropic` and
             ANTHROPIC_API_KEY. Costs money per call.
    ollama   a local model served by Ollama (config.OLLAMA_MODEL, default
             qwen3:8b). Free, offline, runs on this machine's GPU. Weaker
             than Claude, but validation filters bad proposals anyway.

Because every proposal is validated against anchored hosts before it is
stored, a weaker model costs recall (fewer rules survive), never correctness.
That is what makes the free local path safe to use.

The prompt shows the model a sample of hostnames PLUS the operator's mined
naming templates (learn/templates.py) — the grammar summary — and asks for
regex + hint-type per naming class, as strict JSON (both providers use
schema-constrained output, so the reply parses or the call fails cleanly).

Also here: `gloss_hostname()` — the small helper `explain --llm` uses to let
the local model gloss each label of one hostname.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

from ..core import config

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
{templates}
Identify each distinct naming class and, for each, write a Python regular \
expression that captures the geographic hint in a named group (?P<geo>...). \
Classify the hint type. Ignore interface names (ae0, xe-1), equipment IDs, and \
customer/pool numbers. If a label position is ambiguous, prefer the one that is \
consistently a place. Return only classes you are confident about.

Rules for the regex: match digit runs with \\d+ — if templates are shown above, \
their '#' is a placeholder for digits and must NEVER appear in a regex. Merge \
classes that differ only in a role word or numbering into ONE regex (use \
alternation). Return at most 5 classes, most common first.

Hostnames:
{samples}
"""


# ---------------------------------------------------------------------------
# provider availability
# ---------------------------------------------------------------------------
def claude_available() -> bool:
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def ollama_available() -> bool:
    """True when the local Ollama server answers AND the configured model is
    pulled. Never raises — a dead server just means False."""
    try:
        with urllib.request.urlopen(config.OLLAMA_URL + "/api/tags", timeout=2) as r:
            tags = json.load(r)
    except (OSError, ValueError):
        return False
    names = {m.get("name", "") for m in tags.get("models", [])}
    want = config.OLLAMA_MODEL
    return any(n == want or n.split(":")[0] == want for n in names)


def pick_provider(requested: str = "auto") -> str:
    """Resolve 'auto'/'claude'/'ollama' to a usable provider or exit with a
    message that says exactly what is missing."""
    if requested in ("claude", "ollama"):
        ok = claude_available() if requested == "claude" else ollama_available()
        if not ok:
            hint = ("needs `pip install anthropic` and ANTHROPIC_API_KEY"
                    if requested == "claude" else
                    f"needs the Ollama server running and `ollama pull "
                    f"{config.OLLAMA_MODEL}` (override: DCGEO_OLLAMA_MODEL)")
            raise SystemExit(f"LLM provider '{requested}' unavailable — {hint}")
        return requested
    if claude_available():
        return "claude"
    if ollama_available():
        return "ollama"
    raise SystemExit(
        "no LLM provider available.\n"
        "  claude: `pip install anthropic` + ANTHROPIC_API_KEY, or\n"
        f"  ollama: start Ollama and `ollama pull {config.OLLAMA_MODEL}`\n"
        "(or drop --llm to use the algorithmic miner — no LLM needed)")


# ---------------------------------------------------------------------------
# proposing rules
# ---------------------------------------------------------------------------
def propose_rules(domain: str, samples: list[str], provider: str = "auto",
                  conn=None) -> list[dict]:
    """[{regex, hint_type, example}, ...] proposed by the chosen provider.
    Unvalidated — rules.mine() replays each against the anchors."""
    provider = pick_provider(provider)
    tmpl_block = ""
    if conn is not None:
        from . import templates
        rows = templates.for_domain(conn, domain)[:6]
        if rows:
            tmpl_block = ("\nTheir naming templates (digits replaced by #, "
                          "with host counts):\n" +
                          "\n".join(f"  {r['count']:>6}x  {r['template']}"
                                    for r in rows) + "\n")
    prompt = _PROMPT.format(domain=domain, templates=tmpl_block,
                            samples="\n".join(samples[:120]))
    raw = (_ask_claude(prompt) if provider == "claude"
           else _ask_ollama(prompt, _SCHEMA))
    try:
        classes = json.loads(raw).get("classes", [])
    except (json.JSONDecodeError, AttributeError):
        return []
    # Local models make two SYSTEMATIC formatting mistakes we can repair
    # instead of discarding (validation still decides if the rule is good):
    # they copy the templates' '#' placeholder into the regex, and they drop
    # the (?P<geo>...) group name. Then dedupe — validating each proposal
    # costs a full pass over the operator's anchors.
    seen = set()
    out = []
    for c in classes:
        c["regex"] = _repair_regex(c.get("regex", ""))
        key = (c["regex"], c.get("hint_type"))
        if c["regex"] and key not in seen:
            seen.add(key)
            out.append(c)
    return out[:8]


def _repair_regex(regex: str) -> str:
    """Fix the two known proposal defects: '#' meant \\d+, and a missing
    (?P<geo>...) name on the capturing group."""
    if not regex:
        return regex
    r = regex.replace("#", r"\d+")
    try:
        rx = re.compile(r)
    except re.error:
        return r                          # let validation drop it
    if "geo" not in rx.groupindex and rx.groups >= 1:
        # name the first plain capturing group ( -> (?P<geo>
        r = re.sub(r"(?<!\\)\((?!\?)", "(?P<geo>", r, count=1)
    return r


def _ask_claude(prompt: str) -> str:
    import anthropic

    client = anthropic.Anthropic()
    resp = client.messages.create(
        model=config.LLM_MODEL,
        max_tokens=8000,
        thinking={"type": "adaptive"},
        output_config={"format": {"type": "json_schema", "schema": _SCHEMA}},
        messages=[{"role": "user", "content": prompt}],
    )
    return next((b.text for b in resp.content if b.type == "text"), "")


def _ask_ollama(prompt: str, schema: dict, timeout: int = 180) -> str:
    """One chat call to the local Ollama server with schema-constrained
    output. `think: false` skips the thinking phase of reasoning models
    (qwen3); servers too old to know the field get a retry without it."""
    body = {
        "model": config.OLLAMA_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "format": schema,
        "stream": False,
        "think": False,
        "options": {"temperature": 0},
    }
    for attempt in (0, 1):
        try:
            req = urllib.request.Request(
                config.OLLAMA_URL + "/api/chat",
                data=json.dumps(body).encode(), method="POST",
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r).get("message", {}).get("content", "")
        except urllib.error.HTTPError:
            if attempt == 0:
                body.pop("think", None)     # retry once for older servers
                continue
            return ""
        except (OSError, ValueError):
            return ""
    return ""


# ---------------------------------------------------------------------------
# glossing one hostname (used by `explain --llm`; local model only — this is
# a cheap task and shouldn't cost API money)
# ---------------------------------------------------------------------------
def gloss_hostname(hostname: str, labels: list[str]) -> dict | None:
    """{label: short explanation} from the local model, or None if Ollama is
    not available. Best-effort — explain works fine without it."""
    if not ollama_available():
        return None
    uniq = sorted(set(labels))
    schema = {"type": "object",
              "properties": {lb: {"type": "string"} for lb in uniq},
              "required": uniq, "additionalProperties": False}
    prompt = (
        "This is the reverse-DNS hostname of an internet router or host:\n\n"
        f"    {hostname}\n\n"
        "For EACH dot-separated label, explain in at most 10 words what that "
        "label most likely stands for (interface, router role, place, "
        "operator, id number, ...). Answer as JSON mapping each label to its "
        "explanation.")
    raw = _ask_ollama(prompt, schema, timeout=60)
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
