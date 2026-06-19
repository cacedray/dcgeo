"""Experiment: can DNS interface tokens be matched to PeeringDB facility locations?

Reads (read-only) the already-tokenized outputs produced by the existing
scripts in ../out/ and an OpenFlights airport dump in ./data/, then runs two
matching passes over the reverse-DNS hop tokens:

  Pass 1 - match hop tokens against facility CITY tokens.
  Pass 2 - same, but the location vocabulary is augmented with the IATA
           airport codes of those facility cities.

For each pass it reports the share of hops that contain at least one location
token (a "hit"). Nothing outside ./ (experiment/) is written.
"""

import csv
import re
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
HOP_TOKENS = ROOT / "out" / "hop_tokens.csv"
FACILITIES = ROOT / "out" / "facilities.csv"
AIRPORTS = HERE / "data" / "airports.dat"
OUT = HERE / "out"

# Generic words that appear inside city names but carry no geolocation power
# on their own (they would match almost any hostname). Tracked separately so we
# can report a hit-rate with and without them.
GENERIC_CITY_WORDS = {
    "city", "saint", "san", "santa", "los", "las", "new", "old", "north",
    "south", "east", "west", "fort", "port", "lake", "park", "valley",
    "beach", "village", "town", "heights", "grand", "great", "big", "de",
    "la", "le", "el", "du", "des", "upper", "lower", "central",
}


def tokenize_name(name):
    """Same rule peeringDB_tokenize.py uses for facility names/cities."""
    words = re.split(r"[^a-z0-9]+", name.lower())
    return [w for w in words if w.isalpha() and len(w) > 1]


def load_hops():
    with open(HOP_TOKENS, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        r["token_set"] = set(r["tokens"].split())
    return rows


def load_facility_cities():
    """Return (city_tokens, facility_city_names)."""
    city_tokens = set()
    city_names = set()
    with open(FACILITIES, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            city = (r["city"] or "").strip()
            if not city:
                continue
            city_names.add(city.lower())
            city_tokens.update(tokenize_name(city))
    return city_tokens, city_names


def load_city_to_iata():
    """Map normalised city name -> set of lower-case IATA codes (real airports)."""
    city_to_iata = {}
    with open(AIRPORTS, newline="", encoding="utf-8") as fh:
        for row in csv.reader(fh):
            if len(row) < 5:
                continue
            city, iata = row[2].strip().lower(), row[4].strip()
            if len(iata) == 3 and iata.isalpha() and iata != "\\N":
                city_to_iata.setdefault(city, set()).add(iata.lower())
    return city_to_iata


def iata_for_facility_cities(city_names, city_to_iata):
    codes = set()
    matched_cities = 0
    for city in city_names:
        hit = city_to_iata.get(city)
        if hit:
            codes |= hit
            matched_cities += 1
    return codes, matched_cities


def run_pass(hops, vocab):
    """Return (hits, Counter of which vocab tokens caused hits)."""
    hits = 0
    driver = Counter()
    for r in hops:
        matched = r["token_set"] & vocab
        if matched:
            hits += 1
            driver.update(matched)
    return hits, driver


def pct(n, total):
    return f"{100 * n / total:.1f}%" if total else "n/a"


def main():
    OUT.mkdir(exist_ok=True)

    hops = load_hops()
    total = len(hops)
    city_tokens_raw, city_names = load_facility_cities()
    city_to_iata = load_city_to_iata()
    iata_codes, matched_cities = iata_for_facility_cities(city_names, city_to_iata)

    # Honest city vocabulary: drop generic words AND 2-letter tokens. The latter
    # are dominated by country codes ("de" from Rio de Janeiro, etc.) that match
    # DNS country-code labels rather than naming a city.
    city_tokens = {t for t in city_tokens_raw
                   if len(t) >= 3 and t not in GENERIC_CITY_WORDS}

    vocab1 = city_tokens                      # pass 1: city name tokens
    vocab2 = city_tokens | iata_codes         # pass 2: + IATA codes

    h1, d1 = run_pass(hops, vocab1)
    h2, d2 = run_pass(hops, vocab2)
    # Raw (unfiltered) baseline, kept only as a transparency footnote.
    h1_raw, _ = run_pass(hops, city_tokens_raw)

    # How many pass-2 hits are driven *only* by an IATA code (no city word)?
    iata_only = sum(
        1 for r in hops
        if (r["token_set"] & iata_codes) and not (r["token_set"] & city_tokens)
    )

    lines = []

    def out(s=""):
        print(s)
        lines.append(s)

    out("=" * 64)
    out("DNS interface tokens  ->  PeeringDB facility location  (experiment)")
    out("=" * 64)
    out(f"hops (reverse-DNS hostnames) : {total}")
    out(f"distinct facility cities     : {len(city_names)}")
    out(f"  ... with an IATA airport   : {matched_cities}")
    out(f"facility city tokens (>=3ch) : {len(city_tokens)}")
    out(f"IATA codes added in pass 2   : {len(iata_codes)}")
    out("")
    out("-- PASS 1: hop tokens vs facility CITY tokens --")
    out(f"   hits: {h1}/{total}  =  {pct(h1, total)}")
    out(f"   top city tokens driving hits: "
        + ", ".join(f"{t}({c})" for t, c in d1.most_common(12)))
    out("")
    out("-- PASS 2: hop tokens vs city tokens + IATA airport codes --")
    out(f"   hits: {h2}/{total}  =  {pct(h2, total)}")
    out(f"   hits driven ONLY by an IATA code: {iata_only}/{total} "
        f"= {pct(iata_only, total)}")
    out(f"   top IATA codes driving hits: "
        + ", ".join(f"{t}({c})" for t, c in d2.most_common(25) if t in iata_codes))
    out("")
    out(f"   absolute gain pass1 -> pass2: +{h2 - h1} hops "
        f"({pct(h1, total)} -> {pct(h2, total)})")
    out("")
    out(f"   [footnote] raw pass-1 incl. 2-letter/generic tokens: "
        f"{h1_raw}/{total} = {pct(h1_raw, total)} (inflated by country codes)")
    out("=" * 64)

    (OUT / "report.txt").write_text("\n".join(lines), encoding="utf-8")

    # Per-hop detail so the matches can be eyeballed.
    with open(OUT / "hop_matches.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["ip", "hostname", "tokens",
                    "matched_city_tokens", "matched_iata", "hit_pass1", "hit_pass2"])
        for r in hops:
            mc = sorted(r["token_set"] & city_tokens)
            mi = sorted(r["token_set"] & iata_codes)
            w.writerow([r["ip"], r["hostname"], r["tokens"],
                        " ".join(mc), " ".join(mi),
                        int(bool(mc)), int(bool(mc or mi))])

    print(f"\nwrote {OUT / 'report.txt'} and {OUT / 'hop_matches.csv'}")


if __name__ == "__main__":
    main()
