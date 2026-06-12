"""Explore a PeeringDB dump: facilities, the ASN-to-facility graph, and a
location vocabulary built by tokenizing facility names.

Usage:
    python week1_peeringdb.py path/to/peeringdb_dump.json.bz2
"""
import argparse
import bz2
import csv
import json
import re
from collections import Counter, defaultdict
from pathlib import Path


def load_dump(path):
    """Read a PeeringDB dump (.json or .json.bz2) into {table: [records]}."""
    open_fn = bz2.open if path.suffix == ".bz2" else open
    with open_fn(path, "rt", encoding="utf-8") as fh:
        dump = json.load(fh)
    return {table: block["data"] for table, block in dump.items()}


def tokenize(name):
    """Split a facility name into lowercase word tokens.

    "Equinix DC1 - Frankfurt" -> ["equinix", "dc", "frankfurt"]
    Pure numbers and one-letter fragments are dropped.
    """
    words = re.split(r"[^a-z0-9]+", name.lower())
    return [w for w in words if w.isalpha() and len(w) > 1]


def write_csv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dump", type=Path, help="PeeringDB dump (.json or .json.bz2)")
    parser.add_argument("-o", "--out", type=Path, default=Path("out"),
                        help="output directory (default: ./out)")
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True)

    db = load_dump(args.dump)
    facilities = db["fac"]
    networks = {n["id"]: n for n in db["net"]}
    print(f"facilities={len(facilities)}  networks={len(networks)}  "
          f"presences={len(db['netfac'])}\n")

    # Facilities and their coordinates.
    write_csv(args.out / "facilities.csv",
              ["fac_id", "name", "city", "country", "clli", "lat", "lon"],
              [[f["id"], f["name"], f["city"], f["country"],
                f["clli"], f["latitude"], f["longitude"]] for f in facilities])
    with_coords = sum(1 for f in facilities if f["latitude"] is not None)
    print(f"facilities with coordinates: {with_coords}/{len(facilities)}")

    # ASN -> facility, via the netfac join table. One network has one ASN;
    # a facility can host many networks, so a facility maps to many ASNs.
    asns_per_facility = defaultdict(set)
    presences = []
    for nf in db["netfac"]:
        net = networks.get(nf["net_id"])
        if net:
            asns_per_facility[nf["fac_id"]].add(net["asn"])
            presences.append([net["asn"], net["name"], nf["fac_id"], nf["name"]])
    write_csv(args.out / "asn_to_fac.csv",
              ["asn", "net_name", "fac_id", "fac_name"], presences)

    multi_asn = sum(1 for asns in asns_per_facility.values() if len(asns) > 1)
    print(f"facilities hosting more than one ASN: {multi_asn}/{len(asns_per_facility)}")

    # Tokenize facility names into a location vocabulary.
    cities = {f["city"].lower() for f in facilities if f["city"]}
    tokens = Counter()
    name_tokens = []
    for f in facilities:
        toks = tokenize(f["name"])
        tokens.update(toks)
        name_tokens.append([f["id"], f["name"], " ".join(toks)])
    write_csv(args.out / "facility_tokens.csv",
              ["fac_id", "name", "tokens"], name_tokens)

    city_tokens = [(t, n) for t, n in tokens.most_common() if t in cities]
    print(f"distinct tokens: {len(tokens)}  (matching a known city: {len(city_tokens)})")
    print("most common city tokens:",
          ", ".join(t for t, _ in city_tokens[:12]))


if __name__ == "__main__":
    main()
