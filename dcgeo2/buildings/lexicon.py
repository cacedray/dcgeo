"""What a hostname says about the building it sits in.

The lexicon is built from the merged building list (buildings.csv), never
from names in code. Per building it holds:

  operator tokens  the operator key ("equinix", "digitalrealty"), the keys of
                   the org / OSM operator / brand names, the curated brand
                   aliases of data/buildings/operator_aliases.csv that map to
                   the same key ("interxion" -> digitalrealty), and the rDNS
                   abbreviations of data/buildings/rdns_tokens.csv ("eqix")
  site codes       codes in the building's names: "Equinix FR5" -> fr5,
                   "Digital Realty AMS17" -> ams17 (buildings.sites.site_codes)
  name words       distinctive words of the building's names that are not an
                   operator token, a code, a place, a street word or generic,
                   and that occur in at most NAME_MAX_DF building groups; plus
                   the building-specific abbreviations of rdns_tokens.csv
                   ("thn" for the building whose name has "(Docklands North)")
  web domain       the second-level label of the building's website
                   ("equinix" for www.equinix.com)

A hostname is cut into pieces ("ae1.cr2.eqixfr5.nynex.de" -> words eqixfr5,
nynex, ...; codes cr2, fr5 (after the operator prefix eqix)). match() looks
the pieces up among the buildings near the hop's city claim and returns
every hit with its kind:

  code+op   a site code of a building AND a token of that building's
            operator in the same hostname (also glued: "eqixfr5", "eqx-pa3")
  code      a site code of a near building, no operator token
  name      a distinctive name word of a near building
  site-num  an operator token directly followed by a number ("eqx8",
            "itx7") and a near building of that operator with that site
            number in its codes (FR8; FRA7 inside "FRA1-27")
  operator  a third party's hostname names the operator (tenant) -> every
            near building of that operator
  owner-domain  the hostname is under the operator's own domain and names no
            building ("*.fra05.atlas.cogentco.com" -> Cogent's building):
            the org-owns-the-building prior, circular with the AS link
  metro-code  a site code whose letters are an IATA metro / airport code
            ("fra1", "ams2", "lon1") and no operator token: operators number
            their own PoPs this way, so it is measured but by default not
            used for placement (DCGEO_PLACE_METRO_CODES)

and whether the hostname sits under the operator's own domain (own) or a
third party's (tenant). Interface prefixes (ae, xe, et ...) are never codes.
"""
from __future__ import annotations

import csv
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .. import settings
from ..hostname.operator import registered_domain
from ..hostname.tokens import INTERFACE_PREFIXES, NOISE
from . import operators
from .sites import STREET_WORDS, site_codes

RDNS_TOKENS_CSV = settings.REFERENCE_DATA / "buildings" / "rdns_tokens.csv"
NAME_FIELDS = ("pdb_name", "pdb_aka", "pdb_name_long", "osm_name", "osm_alt_name",
               "osm_short_name", "osm_ref", "osm_other_names")
OPERATOR_FIELDS = ("org_name", "osm_operator", "osm_brand", "osm_owner")
KIND_RANK = {"code+op": 0, "code": 1, "site-num": 2, "name": 3, "operator": 4,
             "owner-domain": 5, "metro-code": 6}
KINDS = tuple(KIND_RANK)
# What a kind is evidence of: a building named in the hostname (token), a
# third party naming the operator it sits with (tenant), the hostname's own
# operator owning buildings nearby (owner: a prior, circular with the AS
# link), or an operator's own PoP number (metro).
GROUP = {"code+op": "token", "code": "token", "site-num": "token", "name": "token",
         "operator": "tenant", "owner-domain": "owner", "metro-code": "metro"}
TOKEN_KINDS = frozenset(k for k, g in GROUP.items() if g == "token")
# Code lists and ranges in building names: "FRA1-27", "FRA29-32",
# "AMS3/5/7/8/10", "DC1-DC15,DC21-DC22" (expanded up to MAX_RANGE codes).
CODE_LIST = re.compile(r"(?<![a-z0-9])([a-z]{2,4})[ -]?0*(\d{1,2})"
                       r"((?:\s*[-/,&]\s*(?:[a-z]{2,4})?[ -]?0*\d{1,2}(?![0-9]))+)")
CODE_ITEM = re.compile(r"\s*([-/,&])\s*([a-z]{2,4})?[ -]?0*(\d{1,2})")
MAX_RANGE = 40
MIN_OPERATOR_TOKEN = 3
PIECE = re.compile(r"([a-z]+)([0-9]*)")
# Router vocabulary: words in countless hostnames that name a role, never an
# operator or a building (generic language, not names).
ROUTER_WORDS = frozenset("""
core edge border gateway backbone router rtr peer peering transit customer
cust static dynamic host hosting dsl cable fiber pool dhcp ptr rev reverse
mgmt loopback bundle ether access agg aggregation dist metro ring
""".split())
# Second-level labels that are public-suffix words, never an operator.
SUFFIX_WORDS = frozenset("net com org edu gov mil biz info ne or ac ad go gob".split())


@dataclass
class Building:
    bid: str                 # pdb:<fac_id> or osm:<site>
    group: str               # physical building (shared by co-located facilities)
    source: str              # pdb / both / osm
    osm_kind: str
    name: str
    lat: float | None
    lon: float | None
    city: str
    cc: str
    op_key: str
    fac_id: int | None
    op_tokens: set = field(default_factory=set)
    codes: set = field(default_factory=set)
    words: set = field(default_factory=set)
    web: str = ""
    code_nums: set = field(default_factory=set)   # site numbers of the codes
    name_words: set = field(default_factory=set)  # every word of every name


def _split(value: str) -> list[str]:
    return [v.strip() for v in (value or "").split(" | ") if v.strip()]


def _sld(domain_or_url: str) -> str:
    """'equinix' from 'https://www.equinix.com/...' or 'equinix.net'."""
    text = (domain_or_url or "").lower().strip()
    text = re.sub(r"^[a-z]+://", "", text).split("/")[0].split(":")[0]
    if not text or "." not in text:
        return ""
    sld = registered_domain(text).split(".")[0]
    # "slt.com.lk" -> "com": an unlisted two-level suffix, not an operator
    return "" if len(sld) < 3 or sld in NOISE or sld in SUFFIX_WORDS else sld


def expand_codes(text: str, op_key: str = "") -> frozenset:
    """Member codes of code lists and ranges in a name: "FRA1-27" -> fra1 ..
    fra27, "AMS3/5/7" -> ams3 ams5 ams7. Single codes come from
    sites.site_codes."""
    out = set()
    for m in CODE_LIST.finditer(operators.fold(text)):
        letters, first, tail = m.group(1), int(m.group(2)), m.group(3)
        if op_key and (letters in op_key):
            continue
        prev = first
        out.add(f"{letters}{first}")
        for sep, other, num in CODE_ITEM.findall(tail):
            n = int(num)
            if other and other != letters:
                break
            if sep == "-" and prev < n <= prev + MAX_RANGE:
                out.update(f"{letters}{k}" for k in range(prev, n + 1))
            elif sep != "-":
                out.add(f"{letters}{n}")
            prev = n
    return frozenset(out)


def rdns_tokens() -> list[dict]:
    """The curated rDNS abbreviations (token -> operator key, use flag)."""
    if not RDNS_TOKENS_CSV.exists():
        return []
    with open(RDNS_TOKENS_CSV, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def load_buildings(path: Path, with_opname: bool) -> list[Building]:
    """The rows of buildings.csv as Building records (operator-name-match
    rows only when `with_opname`)."""
    out = []
    with open(path, encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            if r["osm_kind"] == "operator-name-match" and not with_opname:
                continue
            fac = r["building_id"].split(":", 1)[1] if r["building_id"].startswith(
                "pdb:") else None
            b = Building(
                bid=r["building_id"], group=r["group_id"] or r["building_id"],
                source=r["source"], osm_kind=r["osm_kind"], name=r["name"],
                lat=float(r["lat"]) if r["lat"] else None,
                lon=float(r["lon"]) if r["lon"] else None,
                city=r["city"], cc=r["country"], op_key=r["operator_key"],
                fac_id=int(fac) if fac else None)
            b._row = r
            out.append(b)
    return out


class Lexicon:
    """Operator tokens, site codes, name words and web domains of buildings."""

    def __init__(self, buildings: list[Building], place_words: frozenset,
                 name_max_df: int, disabled: frozenset = frozenset(),
                 metro_letters: frozenset = frozenset()):
        self.disabled = set(disabled)   # "kind:token" entries switched off
        self.metro_letters = metro_letters
        by_word, phrases, _ = operators.aliases()
        alias_tokens = defaultdict(set)              # operator key -> aliases
        for alias, key in by_word.items():
            alias_tokens[key].add(alias)
        self.curated = {}
        building_tokens = []                         # (token, key, name part)
        for row in rdns_tokens():
            if row.get("use", "1").strip() != "1":
                continue
            token, key = row["token"].strip(), row["operator_key"].strip()
            self.curated[token] = key
            part = (row.get("building_match") or "").strip()
            if part:
                building_tokens.append((token, key, part.lower()))
            else:
                alias_tokens[key].add(token)
        bad = (operators.STOP | operators.GENERIC_TERMS | STREET_WORDS | NOISE
               | ROUTER_WORDS)
        self.bad_words = bad
        word_groups = defaultdict(set)
        raw_words = {}
        for b in buildings:
            r = b._row
            keys = {b.op_key} | {operators.op_key(r.get(f2, "")) for f2 in OPERATOR_FIELDS}
            keys.discard("")
            toks = set()
            for k in keys:
                toks.add(k)
                toks |= alias_tokens.get(k, set())
            b.op_tokens = {t for t in toks if t in self.curated or (
                len(t) >= MIN_OPERATOR_TOKEN and t.isascii() and t.isalnum()
                and t not in bad and t not in place_words
                and t not in metro_letters)}
            names = [n for f2 in NAME_FIELDS for n in _split(r.get(f2, ""))]
            codes = set()
            for n in names:
                codes |= site_codes(n, b.op_key) | expand_codes(n, b.op_key)
            b.name_words = {w for n in names for w in operators.words(n)}
            b.codes = {c for c in codes
                       if PIECE.fullmatch(c).group(1) not in INTERFACE_PREFIXES}
            b.code_nums = {int(PIECE.fullmatch(c).group(2)) for c in b.codes}
            words = set()
            for n in names:
                for w in operators.words(n):
                    if (len(w) >= 4 and w.isalpha() and w.isascii() and w not in bad
                            and w not in place_words and w not in b.op_tokens
                            and not any(w.startswith(t) or t.startswith(w)
                                        for t in b.op_tokens)):
                        words.add(w)
            raw_words[b.bid] = words
            b.curated_words = {t for t, key, part in building_tokens
                               if key == b.op_key and any(part in n.lower() for n in names)}
            for w in words:
                word_groups[w].add(b.group)
            b.web = _sld(r.get("website", ""))
        any_op = {t for b in buildings for t in b.op_tokens}
        for b in buildings:
            # a word that is some building's operator token ("nikhef" in the
            # OSM name of a neighbour) is an operator match, not a name match
            b.words = {w for w in raw_words[b.bid]
                       if len(word_groups[w]) <= name_max_df and w not in any_op}
            b.words |= b.curated_words
        self.all_op_tokens = sorted({t for b in buildings for t in b.op_tokens},
                                    key=lambda t: (-len(t), t))
        # former brands (alias -> a different key): they stand for the
        # buildings whose names still carry the brand, when there are such
        self.brands = frozenset(a for a, k in by_word.items() if a != k)

    def is_on(self, kind: str, token: str) -> bool:
        return f"{kind}:{token}" not in self.disabled


@dataclass
class Pieces:
    words: set           # letter runs (and letter+digit tokens as written)
    codes: set           # (code, glued operator token or '') e.g. ("fr5", "eqix")
    sld: str             # second-level label of the registered domain
    sites: set = field(default_factory=set)   # (operator token, number): eqx8


def hostname_pieces(hostname: str, op_tokens: list[str]) -> Pieces:
    """Words and site codes of a hostname. A letter run glued to digits gives
    a code (fra01 -> fra1); a run that starts with an operator token and
    ends in 2-4 letters plus digits gives the operator and a code
    (eqixfr5 -> eqix + fr5, interxionfra11 -> interxion + fra11); a
    letters-only part followed by a digits-only part gives a code too
    (ams-17 -> ams17). An operator token directly followed by a number is
    that operator's site number (eqx8, itx7, telecity-3)."""
    h = hostname.lower().rstrip(".")
    words, codes, sites = set(), set(), set()
    op_set = set(op_tokens)
    for label in h.split("."):
        parts = re.split(r"[-_]", label)
        for i, part in enumerate(parts):
            for m in PIECE.finditer(part):
                letters, digits = m.group(1), m.group(2)
                if len(letters) < 2:
                    continue
                words.add(letters)
                if digits and len(digits) <= 2 and letters in op_set:
                    sites.add((letters, int(digits)))
                if (not digits and letters in op_set and m.end() == len(part)
                        and i + 1 < len(parts) and parts[i + 1].isdigit()
                        and len(parts[i + 1]) <= 2):
                    sites.add((letters, int(parts[i + 1])))
                if digits and len(digits) <= 3:
                    words.add(letters + digits)
                    num = str(int(digits))
                    if 2 <= len(letters) <= 4 and letters not in INTERFACE_PREFIXES:
                        codes.add((letters + num, ""))
                    for t in op_tokens:
                        if letters.startswith(t) and 2 <= len(letters) - len(t) <= 4:
                            rest = letters[len(t):]
                            if rest not in INTERFACE_PREFIXES:
                                codes.add((rest + num, t))
                                words.add(t)
                            break
                elif not digits:
                    # (no operator prefix without digits: "bundle" would
                    # give "bund", "colocation" "colo")
                    if (2 <= len(letters) <= 4 and m.end() == len(part)
                            and i + 1 < len(parts) and parts[i + 1].isdigit()
                            and len(parts[i + 1]) <= 2
                            and letters not in INTERFACE_PREFIXES):
                        codes.add((letters + str(int(parts[i + 1])), ""))
    return Pieces(words, codes, _sld(registered_domain(h)) if "." in h else "", sites)


@dataclass
class Hit:
    bid: str
    kind: str
    token: str           # what matched in the hostname ("eqix+fr5", "nikhef")
    own: bool            # hostname under the building operator's own domain


def match(pieces: Pieces, near: list[Building], lex: Lexicon) -> list[Hit]:
    """Every rDNS hit among the near buildings, best kind per building."""
    best: dict = {}

    def add(b, kind, token, own):
        if not lex.is_on(kind, token):
            return
        old = best.get(b.bid)
        if old is None or KIND_RANK[kind] < KIND_RANK[old.kind]:
            best[b.bid] = Hit(b.bid, kind, token, own)

    words, sld = pieces.words, pieces.sld
    # a former brand in the hostname points at the near buildings whose
    # names still carry it, when any does
    used_brands = {t for t in words if t in lex.brands}
    named = {t for t in used_brands if any(t in b.name_words for b in near)}
    for b in near:
        own = bool(sld) and (sld == b.web or sld in b.op_tokens)
        ops = sorted(t for t in b.op_tokens if t in words
                     and not (t in named and t not in b.name_words))
        if own and not ops:
            ops = ["domain:" + sld]
        for t, num in pieces.sites:
            if t in ops and num in b.code_nums:
                add(b, "site-num", f"{t}{num}", own)
        for code, glued in pieces.codes:
            if code not in b.codes:
                continue
            if glued and glued in b.op_tokens:
                add(b, "code+op", f"{glued}+{code}", own)
            elif ops and not glued:
                for t in ops:
                    add(b, "code+op", f"{t}+{code}", own)
            elif not glued:
                letters = PIECE.fullmatch(code).group(1)
                add(b, "metro-code" if letters in lex.metro_letters else "code",
                    code, own)
        for w in b.words:
            if w in words:
                add(b, "name", w, own)
        for t in ops:
            add(b, "owner-domain" if own else "operator", t, own)
    return list(best.values())


def strongest(hits: list[Hit]) -> tuple[str, list[Hit]]:
    """(best kind, the hits of that kind)."""
    if not hits:
        return "", []
    top = min(KIND_RANK[h.kind] for h in hits)
    kind = KINDS[top]
    return kind, [h for h in hits if h.kind == kind]
