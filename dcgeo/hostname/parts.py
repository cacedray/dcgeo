"""What the NON-geographic parts of a hostname stand for.

The geo pipeline (tokenize -> gazetteer/decode) hunts for places and throws
everything else away. But the discarded parts carry real information — a PTR
name is a little machine-readable sentence about the router:

    ae-1-3502.ear2.amsterdam1.level3.net
    │          │    │          └── who runs it (operator)
    │          │    └── where it is (geo) + a site number
    │          └── what JOB the router does (ear = edge aggregation router) #2
    └── which PORT this address sits on (ae = aggregated Ethernet bundle 1.3502)

This module is the dictionary for those other parts, distilled from operator
naming studies (Chabarek & Barford "Decoding Router Interface Names"; CAIDA's
Hoiho work) plus conventions seen in this repo's own 290k-hostname corpus:

    INTERFACE  port names: type of link + speed class (xe = 10G Ethernet ...)
    ROLE       the router's job in the network (cr = core router, gw = gateway)
    ACCESS     last-mile technology for consumer lines (dsl, cable, ftth ...)
    ASSIGNMENT how the address is handed out (static, dyn, pool, dhcp, nat)
    SERVICE    what the box serves (dns, mail, web, vpn)
    plus patterns: "as5511" = an AS number, four number pieces = the IP
    address written into its own name (typical for auto-generated consumer
    PTRs).

Some short tokens honestly mean several things ("res" = residential OR
reserved); those return every reading — explain.py shows them all rather than
pretending to know.

Nothing here feeds the geolocation score. It exists to EXPLAIN hostnames
(explain.py / the `operator` card) and to give the LLM rule proposer context.
"""
from __future__ import annotations

import re

# ---------------------------------------------------------------------------
# port / interface names   (label-initial, usually followed by slot numbers)
# ---------------------------------------------------------------------------
INTERFACE = {
    "ae":  "aggregated Ethernet bundle — several ports acting as one link (Juniper)",
    "xe":  "10 Gigabit Ethernet port (Juniper)",
    "ge":  "1 Gigabit Ethernet port (Juniper)",
    "et":  "40/100 Gigabit Ethernet port (Juniper)",
    "te":  "10 Gigabit Ethernet port (Cisco TenGigE)",
    "hu":  "100 Gigabit Ethernet port (Cisco HundredGigE)",
    "fa":  "Fast Ethernet port, 100 Mbit/s (Cisco — legacy)",
    "gi":  "Gigabit Ethernet port (Cisco)",
    "gig": "Gigabit Ethernet port",
    "eth": "Ethernet port",
    "ether": "Ethernet port",
    "be":  "Bundle-Ether — aggregated link (Cisco)",
    "po":  "Port-Channel — aggregated link (Cisco)",
    "lag": "link aggregation group — several ports acting as one link",
    "bundle": "aggregated link bundle",
    "vlan": "VLAN subinterface (virtual, tagged traffic)",
    "irb": "integrated routing+bridging interface (virtual)",
    "bvi": "bridge virtual interface",
    "lo":  "loopback — the router's own stable address, not a physical port",
    "tun": "tunnel interface",
    "gre": "GRE tunnel interface",
    "so":  "SONET/SDH port (legacy long-haul)",
    "pos": "Packet-over-SONET port (legacy long-haul)",
    "ser": "serial port (legacy)",
    "mgmt": "management interface",
    "hundredgige": "100 Gigabit Ethernet port (Cisco)",
    "tengige": "10 Gigabit Ethernet port (Cisco)",
    "tengigabitethernet": "10 Gigabit Ethernet port (Cisco)",
    "gigabitethernet": "Gigabit Ethernet port (Cisco)",
    "bond": "bonded link (Linux naming)",
}

# ---------------------------------------------------------------------------
# router roles   (what job the box does in the network)
# ---------------------------------------------------------------------------
ROLE = {
    "cr":   "core router — backbone of the network",
    "core": "core/backbone device",
    "br":   "border router — edge towards other networks",
    "bdr":  "border router",
    "border": "border router",
    "ar":   "aggregation/access router — bundles many customer links",
    "agg":  "aggregation device",
    "er":   "edge router",
    "ear":  "edge aggregation router",
    "edge": "edge device",
    "pe":   "provider-edge router (MPLS: where customers attach)",
    "ce":   "customer-edge router (the customer's side of the link)",
    "cpe":  "customer-premises equipment (the box at the customer)",
    "gw":   "gateway",
    "bb":   "backbone",
    "rr":   "route reflector (BGP internals)",
    "rt":   "router",
    "rtr":  "router",
    "sw":   "switch",
    "hsa":  "high-speed access device",
    "bras": "broadband remote access server (where DSL/PPP sessions land)",
    "bng":  "broadband network gateway (where consumer sessions land)",
    "msc":  "mobile switching centre",
    "ix":   "internet exchange (peering point)",
    "ixp":  "internet exchange point",
    "peer": "peering link (traffic swapped with another network)",
    "peering": "peering link",
    "transit": "transit link (paid upstream connectivity)",
    "cust": "customer-facing link",
    "customer": "customer-facing link",
    "client": "customer-facing link",
    "pop":  "point of presence (an operator site)",
    "dc":   "datacenter",
}

# ---------------------------------------------------------------------------
# last-mile access technology   (mostly consumer lines)
# ---------------------------------------------------------------------------
ACCESS = {
    "dsl":  "DSL line (phone-wire broadband)",
    "adsl": "ADSL line",
    "vdsl": "VDSL line",
    "cable": "cable-modem line (DOCSIS)",
    "docsis": "cable-modem line (DOCSIS)",
    "ftth": "fibre-to-the-home line",
    "fttb": "fibre-to-the-building line",
    "fttx": "fibre access line",
    "fiber": "fibre line",
    "fibre": "fibre line",
    "pon":  "passive optical network (fibre)",
    "gpon": "gigabit passive optical network (fibre)",
    "wifi": "wireless access",
    "wlan": "wireless access",
    "wireless": "wireless access",
    "wimax": "WiMAX wireless access (legacy)",
    "lte":  "LTE mobile access",
    "mobile": "mobile network",
    "mob":  "mobile network",
    "gprs": "mobile network (legacy)",
    "sat":  "satellite access",
    "dialup": "dial-up access (legacy)",
    "dial": "dial-up access (legacy)",
}

# ---------------------------------------------------------------------------
# how the address is assigned / translated
# ---------------------------------------------------------------------------
ASSIGNMENT = {
    "static":  "statically assigned address (fixed per customer)",
    "dynamic": "dynamically assigned address (changes over time)",
    "dyn":     "dynamically assigned address",
    "pool":    "address from a shared pool (consumer, usually dynamic)",
    "dhcp":    "DHCP-assigned address",
    "ppp":     "PPP session address (consumer broadband)",
    "pppoe":   "PPPoE session address (consumer broadband)",
    "nat":     "behind network address translation",
    "cgn":     "behind carrier-grade NAT (address shared by many customers)",
    "cgnat":   "behind carrier-grade NAT",
    "unn":     "unnumbered / unallocated marker",
    "unused":  "unused address marker",
    "reserved": "reserved address marker",
    "infra":   "infrastructure address",
}

# ---------------------------------------------------------------------------
# what the machine serves (when the PTR names a server, not a router port)
# ---------------------------------------------------------------------------
SERVICE = {
    "ns":   "name server (DNS)",
    "dns":  "DNS server",
    "resolver": "DNS resolver",
    "mx":   "mail exchanger",
    "mail": "mail server",
    "smtp": "mail (SMTP) server",
    "web":  "web server",
    "www":  "web server",
    "vpn":  "VPN endpoint",
    "proxy": "proxy server",
    "cdn":  "content-delivery node",
    "cache": "cache node",
    "ntp":  "time (NTP) server",
    "vps":  "virtual private server",
    "srv":  "server",
    "server": "server",
    "host": "generic host",
    "smokeping": "latency-measurement host",
    "monitor": "monitoring host",
}

# tokens that honestly carry several meanings — report all readings
AMBIGUOUS = {
    "res":  ["residential customer line", "reserved address"],
    "biz":  ["business customer line"],
    "bus":  ["business customer line"],
    "ded":  ["dedicated line"],
    "col":  ["colocation customer", "Cologne (city hint)"],
    "stat": ["statically assigned address", "status/statistics host"],
}

IP_MARKER = {
    "v4": "marks this as the IPv4 address of the device",
    "ipv4": "marks this as the IPv4 address of the device",
    "ip4": "marks this as the IPv4 address of the device",
    "v6": "marks this as the IPv6 address of the device",
    "ipv6": "marks this as the IPv6 address of the device",
    "ip6": "marks this as the IPv6 address of the device",
    "ip": "generic 'this is an IP' filler",
}

_ASN_RE = re.compile(r"^as(\d{2,10})$")


def alpha_readings(piece: str) -> list[tuple[str, str]]:
    """Every structural reading of one lowercase letter-run, as
    (kind, meaning) pairs. Empty when the dictionary doesn't know it."""
    out = []
    if piece in INTERFACE:
        out.append(("interface", INTERFACE[piece]))
    if piece in ROLE:
        out.append(("role", ROLE[piece]))
    if piece in ACCESS:
        out.append(("access", ACCESS[piece]))
    if piece in ASSIGNMENT:
        out.append(("assignment", ASSIGNMENT[piece]))
    if piece in SERVICE:
        out.append(("service", SERVICE[piece]))
    if piece in IP_MARKER:
        out.append(("marker", IP_MARKER[piece]))
    for meaning in AMBIGUOUS.get(piece, ()):
        out.append(("maybe", meaning))
    return out


def asn_of(part: str) -> int | None:
    """'as5511' -> 5511 (an autonomous-system reference), else None."""
    m = _ASN_RE.match(part)
    return int(m.group(1)) if m else None


def find_embedded_ip(hostname: str, ip: str | None = None):
    """Does the hostname contain an IPv4 address written into itself?

    Auto-generated consumer PTRs do this constantly: 77.64.144.1 becomes
    "77-64-144-1.pool.example.net" or reversed "1-144-64-77...". We collect
    every digit-run in order and look for 4 consecutive runs that each fit in
    a byte — and, when the real IP is known, check whether they ARE that IP
    (forward or reversed).

    Returns (matched_numbers, verdict) where verdict is one of
    'is_ip' / 'is_ip_reversed' / 'looks_like_ip' / None.

    Against the real IP, the four octets may spread across labels
    ("1.2.3.4" -> "1-2.3-4.pool..."). WITHOUT the real IP we only trust four
    byte-sized numbers inside a SINGLE label ("1-120-255-254") — router port
    numbers like "8-1-4" plus a stray unit digit would match otherwise.
    """
    octets = None
    if ip and "." in ip and ":" not in ip:
        try:
            octets = [int(o) for o in ip.split(".")]
        except ValueError:
            octets = None

    if octets:
        runs = [int(n) for n in re.findall(r"\d+", hostname) if len(n) <= 3]
        for i in range(len(runs) - 3):
            quad = runs[i:i + 4]
            if quad == octets:
                return quad, "is_ip"
            if quad == octets[::-1]:
                return quad, "is_ip_reversed"
        return None, None

    for label in hostname.split("."):
        runs = [int(n) for n in re.findall(r"\d+", label) if len(n) <= 3]
        for i in range(len(runs) - 3):
            quad = runs[i:i + 4]
            if all(0 <= n <= 255 for n in quad):
                return quad, "looks_like_ip"
    return None, None
