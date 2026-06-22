"""Pattern decoders + embedded reference data for hostname geo-hints.

The gazetteer handles *lookup-table* hints (city names, airport/metro codes).
This module handles *pattern* hints that can't be pre-enumerated:

    CLLI-style codes   "bstnma" -> Boston, MA   ("bstn" city + "ma" state)
    region/state codes "tas"    -> Tasmania, AU
    country codes      "de"     -> DE            (consistency only, never alone)

These are exactly the signals the old exact-set tokenizer threw away. Decoders
are conservative: a code only fires when its shape is unambiguous (a 6-char CLLI
ending in a real US/CA state, a distinctive 3-letter region code, etc.).
"""
from __future__ import annotations

from dataclasses import dataclass

from . import config


@dataclass
class Cand:
    city: str
    country: str
    lat: float | None
    lon: float | None
    source: str
    weight: float
    detail: str = ""


# --- US states + DC (approx centroids) ---------------------------------------
US_STATES = {
    "al": ("Alabama", 32.8, -86.8), "ak": ("Alaska", 64.2, -149.5),
    "az": ("Arizona", 34.2, -111.7), "ar": ("Arkansas", 34.9, -92.4),
    "ca": ("California", 37.2, -119.3), "co": ("Colorado", 39.0, -105.5),
    "ct": ("Connecticut", 41.6, -72.7), "dc": ("Washington", 38.9, -77.0),
    "de": ("Delaware", 39.0, -75.5), "fl": ("Florida", 28.6, -82.4),
    "ga": ("Georgia", 32.6, -83.4), "hi": ("Hawaii", 20.3, -156.4),
    "ia": ("Iowa", 42.0, -93.5), "id": ("Idaho", 44.4, -114.6),
    "il": ("Illinois", 40.0, -89.2), "in": ("Indiana", 39.9, -86.3),
    "ks": ("Kansas", 38.5, -98.4), "ky": ("Kentucky", 37.5, -85.3),
    "la": ("Louisiana", 31.0, -92.0), "ma": ("Massachusetts", 42.3, -71.8),
    "md": ("Maryland", 39.0, -76.8), "me": ("Maine", 45.4, -69.2),
    "mi": ("Michigan", 44.3, -85.4), "mn": ("Minnesota", 46.3, -94.3),
    "mo": ("Missouri", 38.4, -92.5), "ms": ("Mississippi", 32.7, -89.7),
    "mt": ("Montana", 46.9, -110.5), "nc": ("North Carolina", 35.6, -79.4),
    "nd": ("North Dakota", 47.5, -100.5), "ne": ("Nebraska", 41.5, -99.8),
    "nh": ("New Hampshire", 43.7, -71.6), "nj": ("New Jersey", 40.2, -74.7),
    "nm": ("New Mexico", 34.4, -106.1), "nv": ("Nevada", 39.3, -116.6),
    "ny": ("New York", 42.9, -75.5), "oh": ("Ohio", 40.3, -82.8),
    "ok": ("Oklahoma", 35.6, -97.5), "or": ("Oregon", 44.0, -120.5),
    "pa": ("Pennsylvania", 40.9, -77.8), "ri": ("Rhode Island", 41.7, -71.6),
    "sc": ("South Carolina", 33.9, -80.9), "sd": ("South Dakota", 44.4, -100.2),
    "tn": ("Tennessee", 35.9, -86.4), "tx": ("Texas", 31.5, -99.3),
    "ut": ("Utah", 39.3, -111.7), "va": ("Virginia", 37.5, -78.9),
    "vt": ("Vermont", 44.1, -72.7), "wa": ("Washington", 47.4, -120.5),
    "wi": ("Wisconsin", 44.6, -90.0), "wv": ("West Virginia", 38.6, -80.6),
    "wy": ("Wyoming", 43.0, -107.6),
}
CA_PROV = {
    "ab": ("Alberta", 53.9, -116.6), "bc": ("British Columbia", 53.7, -127.6),
    "mb": ("Manitoba", 53.8, -98.8), "nb": ("New Brunswick", 46.5, -66.5),
    "nl": ("Newfoundland", 53.1, -57.7), "ns": ("Nova Scotia", 45.0, -63.0),
    "nt": ("Northwest Territories", 64.8, -124.8), "on": ("Ontario", 50.0, -85.0),
    "pe": ("Prince Edward Island", 46.4, -63.2), "qc": ("Quebec", 52.0, -72.0),
    "sk": ("Saskatchewan", 54.0, -106.0), "yt": ("Yukon", 64.3, -135.0),
}
# Distinctive (>=3-letter) region codes only -- 2-letter AU codes collide too much.
REGION_CODES = {
    "nsw": ("New South Wales", "AU", -32.0, 147.0),
    "vic": ("Victoria", "AU", -37.0, 144.5),
    "qld": ("Queensland", "AU", -22.0, 144.0),
    "tas": ("Tasmania", "AU", -42.0, 147.0),
    "act": ("Australian Capital Territory", "AU", -35.5, 149.0),
    "sgp": ("Singapore", "SG", 1.35, 103.8),
}

# IATA *metropolitan* codes (not airport rows in OpenFlights -> missing before).
IATA_METRO = {
    "lon": ("London", "GB", 51.5, -0.13), "par": ("Paris", "FR", 48.85, 2.35),
    "nyc": ("New York", "US", 40.7, -74.0), "mil": ("Milan", "IT", 45.46, 9.19),
    "was": ("Washington", "US", 38.9, -77.0), "chi": ("Chicago", "US", 41.88, -87.63),
    "tyo": ("Tokyo", "JP", 35.68, 139.7), "mow": ("Moscow", "RU", 55.75, 37.62),
    "sao": ("Sao Paulo", "BR", -23.55, -46.63), "rio": ("Rio de Janeiro", "BR", -22.9, -43.2),
    "bue": ("Buenos Aires", "AR", -34.6, -58.4), "osa": ("Osaka", "JP", 34.69, 135.5),
    "ber": ("Berlin", "DE", 52.52, 13.4), "rom": ("Rome", "IT", 41.9, 12.5),
    "sel": ("Seoul", "KR", 37.57, 126.98), "sto": ("Stockholm", "SE", 59.33, 18.07),
}

# Common carrier CLLI city abbreviations (first 4-6 chars). High-value: Verizon,
# AT&T etc. name interfaces this way and the old vocab decoded none of them.
CLLI_CITY = {
    "bstn": ("Boston", "US"), "nwrk": ("Newark", "US"), "nycm": ("New York", "US"),
    "phla": ("Philadelphia", "US"), "wash": ("Washington", "US"),
    "bltm": ("Baltimore", "US"), "pitb": ("Pittsburgh", "US"),
    "syrc": ("Syracuse", "US"), "albq": ("Albuquerque", "US"),
    "chcg": ("Chicago", "US"), "dlls": ("Dallas", "US"), "hstn": ("Houston", "US"),
    "atln": ("Atlanta", "US"), "miam": ("Miami", "US"), "denv": ("Denver", "US"),
    "sntc": ("Santa Clara", "US"), "snjs": ("San Jose", "US"),
    "sfca": ("San Francisco", "US"), "lsan": ("Los Angeles", "US"),
    "sttl": ("Seattle", "US"), "rcmd": ("Richmond", "US"), "asbn": ("Ashburn", "US"),
    "stls": ("St Louis", "US"), "cmbr": ("Cambridge", "US"),
    "mnht": ("Manhattan", "US"), "tcrl": ("Tukwila", "US"),
    "tor": ("Toronto", "CA"), "mtrl": ("Montreal", "CA"), "vanc": ("Vancouver", "CA"),
}

# ISO 3166-1 alpha-2 (validation set for the consistency-only country signal).
COUNTRY_CODES = frozenset("""
ad ae af ag ai al am ao aq ar as at au aw ax az ba bb bd be bf bg bh bi bj bl bm
bn bo bq br bs bt bv bw by bz ca cc cd cf cg ch ci ck cl cm cn co cr cu cv cw cx
cy cz de dj dk dm do dz ec ee eg eh er es et fi fj fk fm fo fr ga gb gd ge gf gg
gh gi gl gm gn gp gq gr gs gt gu gw gy hk hm hn hr ht hu id ie il im in io iq ir
is it je jm jo jp ke kg kh ki km kn kp kr kw ky kz la lb lc li lk lr ls lt lu lv
ly ma mc md me mf mg mh mk ml mm mn mo mp mq mr ms mt mu mv mw mx my mz na nc ne
nf ng ni nl no np nr nu nz om pa pe pf pg ph pk pl pm pn pr ps pt pw py qa re ro
rs ru rw sa sb sc sd se sg sh si sj sk sl sm sn so sr ss st sv sx sy sz tc td tf
tg th tj tk tl tm tn to tr tt tv tw tz ua ug um us uy uz va vc ve vg vi vn vu wf
ws ye yt za zm zw
""".split())


def decode_token(token: str) -> list[Cand]:
    """Return geo Candidates a single token decodes to (may be empty)."""
    out: list[Cand] = []
    t = token.lower()
    P = config.PRIORS

    # IATA metro code
    if t in IATA_METRO:
        city, cc, lat, lon = IATA_METRO[t]
        out.append(Cand(city, cc, lat, lon, "dns_metro", P["dns_metro"], t))

    # distinctive region/state code
    if t in REGION_CODES:
        name, cc, lat, lon = REGION_CODES[t]
        out.append(Cand(name, cc, lat, lon, "dns_region", P.get("dns_region", 0.55), t))

    # CLLI-style: 6 chars, head is a *known* city abbrev, tail is the US/CA state.
    # We deliberately do NOT decode unknown heads from the state suffix alone --
    # countless 6-char tokens end in a valid 2-letter state code by chance.
    if len(t) == 6 and t.isalpha():
        head, tail = t[:4], t[4:6]
        if head in CLLI_CITY:
            city, cc = CLLI_CITY[head]
            st = US_STATES.get(tail) or CA_PROV.get(tail)
            lat, lon = (st[1], st[2]) if st else (None, None)
            out.append(Cand(city, cc, lat, lon, "dns_clli", P["dns_clli"], t))

    # bare country code -- consistency only (no city, low weight)
    if len(t) == 2 and t in COUNTRY_CODES:
        out.append(Cand("", t.upper(), None, None, "dns_country",
                        P.get("dns_country", 0.30), t))

    return out
