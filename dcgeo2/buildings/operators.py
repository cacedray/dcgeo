"""Operator keys: one short word per datacenter operator, from any name.

"Equinix, Inc.", "Equinix FR5" and an OSM operator tag "Equinix" all give
"equinix"; "Interxion" gives "digitalrealty" through the curated alias table
data/buildings/operator_aliases.csv (no operator names live in this code).

The key is the first significant word of a name; a few generic first words
("digital", "iron", "global", ...) take the next word with them, so
"Digital Realty" -> "digitalrealty" and "Iron Mountain" -> "ironmountain".
This is the rule of the 2026-12 comparison (experiments/dc-datasets/compare,
common.py), kept so its thresholds stay valid.
"""
from __future__ import annotations

import csv
import re
import unicodedata
from collections import Counter
from functools import lru_cache

from .. import settings

ALIASES_CSV = settings.REFERENCE_DATA / "buildings" / "operator_aliases.csv"

# Words that never name an operator on their own: legal forms, datacenter
# vocabulary, filler. Generic language, not names.
STOP = frozenset("""
data center centre centers centres datacenter datacentre datacenters datacentres
rechenzentrum gmbh inc ltd llc ag co kg sa sas bv nv plc pte pty srl spa sl oy ab as
corp corporation company the group limited global services service und and de la le
of dc idc colo colocation campus building facility bldg site holding holdings
дата центр цод
pt tbk cv jsc pjsc ojsc cjsc ooo oao zao pao ltda sro sdn bhd kk sac sae eirl sarl
""".split())
# First words that are too generic alone and take the next word with them.
JOIN_NEXT = frozenset("digital iron global china data american united".split())
# Words that make a poor search term for the widening pull (they appear in the
# names of countless unrelated buildings and offices).
GENERIC_TERMS = frozenset("""
national internet exchange association asociacion asosiasi camara cabase pt
open advanced network networks telecom telecommunications communications
technology technologies systems solutions cloud fiber fibre infrastructure
one first city metro east west north south central new
africa america asia europe pacific bridge crown element leading spark stream switch
""".split())


def fold(text: str) -> str:
    """Lower-case without accents; non-Latin letters are kept."""
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def words(text: str) -> list[str]:
    """The words of a name: "e-shelter" -> eshelter, "Level(3)" -> level 3."""
    text = fold(text).replace("e-shelter", "eshelter")
    text = re.sub(r"[^\w ]+", " ", text.replace("-", " ").replace(".", ""))
    return text.replace("_", " ").split()


@lru_cache(maxsize=1)
def aliases() -> tuple[dict, list, list]:
    """(word -> key, [(phrase, key)], [(alias, key) usable as search words])."""
    by_word, phrases, searchable = {}, [], []
    if ALIASES_CSV.exists():
        with open(ALIASES_CSV, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                alias, key = row["alias"].strip(), row["operator_key"].strip()
                if " " in alias or not alias.isascii():
                    phrases.append((" ".join(words(alias)), key))
                else:
                    by_word[alias] = key
                if row.get("widen", "0").strip() == "1":
                    searchable.append((alias, key))
    return by_word, phrases, searchable


def key_and_words(*names) -> tuple[str, list[str]]:
    """(operator key, the words it was made of) of the first name that has a
    significant word; ('', []) when none has."""
    by_word, phrases, _ = aliases()
    for name in names:
        if not name:
            continue
        joined = " ".join(words(name))
        for phrase, key in phrases:
            if phrase and phrase in joined:
                return key, phrase.split()
        toks = [t for t in words(name) if t not in STOP and not t.isdigit()]
        if not toks:
            continue
        used = toks[:2] if toks[0] in JOIN_NEXT and len(toks) > 1 else toks[:1]
        key = "".join(used)
        return by_word.get(key, key), used
    return "", []


def op_key(*names) -> str:
    """The operator key of the first usable name."""
    return key_and_words(*names)[0]


def compatible(a: str, b: str) -> bool:
    """Same key, or one a prefix of the other of at least 3 letters
    (eir / eircom, cogent / cogentco)."""
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    return len(short) >= 3 and long_.startswith(short)


def osm_key(tags: dict) -> str:
    """Operator key of an OSM object: operator, then name, owner, brand."""
    return op_key(tags.get("operator"), tags.get("name"), tags.get("owner"),
                  tags.get("brand"))


# ----------------------------------------------------------------------
# Operators for the widening pull, derived from the PeeringDB dump
# ----------------------------------------------------------------------
def pdb_operators(facilities: list[dict], min_facilities: int,
                  place_words: frozenset = frozenset(),
                  osm_keys: frozenset | None = None) -> list[dict]:
    """Operator keys of the PeeringDB orgs that own at least
    `min_facilities` facilities, with the search term made from their name.

    One row per key: key, term (regex: the key's words joined by an optional
    space or hyphen), the orgs behind it, their facility count, and
    `searchable` (1 = used in the widening pull). A key is not searchable
    when its words are shorter than 3 letters, non-Latin, generic
    (GENERIC_TERMS), a place or country name (`place_words`), or, when
    `osm_keys` is given, never used as operator key by a tagged OSM
    datacenter (a word OSM mappers do not use for datacenters would
    mostly find unrelated buildings). `why_not` says which rule fired."""
    per_org = Counter(f.get("org_id") for f in facilities)
    names = {f.get("org_id"): f.get("org_name") or "" for f in facilities}
    rows: dict = {}
    for org_id, n in per_org.items():
        if n < min_facilities or not names.get(org_id):
            continue
        key, used = key_and_words(names[org_id])
        if not key:
            continue
        row = rows.setdefault(key, {"key": key, "words": used, "orgs": [],
                                    "facilities": 0})
        row["orgs"].append(names[org_id])
        row["facilities"] += n
    out = []
    for row in sorted(rows.values(), key=lambda r: (-r["facilities"], r["key"])):
        text = "".join(row["words"])
        phrase = " ".join(row["words"])
        why_not = ("short" if len(text) < 3 else
                   "non-latin" if not text.isascii() else
                   "generic" if all(w in GENERIC_TERMS for w in row["words"]) else
                   "place-name" if phrase in place_words else
                   "not-on-osm-datacenters" if osm_keys is not None
                   and row["key"] not in osm_keys else "")
        out.append({"key": row["key"], "term": "[ -]?".join(row["words"]),
                    "searchable": int(not why_not), "why_not": why_not,
                    "facilities": row["facilities"],
                    "orgs": " | ".join(sorted(row["orgs"]))})
    return out


def widen_terms(operators: list[dict]) -> list[str]:
    """The search terms of the widening pull: the searchable PeeringDB keys
    plus the curated aliases (widen=1) of those keys."""
    keys = {r["key"] for r in operators if r["searchable"]}
    terms = [r["term"] for r in operators if r["searchable"]]
    terms += [alias for alias, key in aliases()[2] if key in keys]
    return sorted(set(terms))


def word_pattern(terms: list[str]) -> str:
    """One case-insensitive POSIX regex that finds any term as a whole word."""
    return "(^|[^[:alnum:]])(" + "|".join(terms) + ")([^[:alnum:]]|$)"

