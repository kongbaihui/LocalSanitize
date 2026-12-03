"""Recognize service addresses lexically, without resolving or opening them."""

from ipaddress import IPv6Address, ip_address, ip_network
import re


LOCAL_RANGES = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                                      "127.0.0.0/8", "169.254.0.0/16", "100.64.0.0/10",
                                      "::1/128", "fc00::/7", "fe80::/10")))
LOCAL_SUFFIXES = (".internal", ".lan", ".local", ".localhost", ".localdomain", ".intranet",
                  ".corp", ".home.arpa", ".svc")
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
DNS = rf"{LABEL}(?:\.{LABEL})*"
V6 = r"(?=[a-f0-9]{0,4}:[a-f0-9]{0,4}:)(?:[a-f0-9]{1,4}:|::)[a-f0-9:.]{0,44}(?:%[\w.-]+)?"
HOST = rf"(?:\[{V6}\]|{DNS})"
# Stop at prose and markup delimiters. Unmatched closing parentheses are trimmed below.
TAIL = r"""(?:[/?#][^\s　<>"'`|，。；、：（）“”‘’]*)?"""
URL = re.compile(rf"""(?<![a-z0-9_])(?:https?|wss?|ssh|sftp|ftp)://(?:[^/@\s<>"'`|]+@)?(?P<host>{HOST})(?::(?P<port>[0-9]+))?(?![a-z0-9_:-]|\.[a-z0-9]){TAIL}""", re.I | re.ASCII)
BARE = re.compile(rf"(?<![a-z0-9_.@-])(?P<host>\[{V6}\]|{V6}|{LABEL}(?:\.{LABEL})+|localhost)(?::(?P<port>[0-9]+))?(?![a-z0-9_:-]|\.[a-z0-9]){TAIL}", re.I | re.ASCII)
SERVICE = re.compile(rf"(?P<host>{HOST})(?::(?P<port>[0-9]+))?{TAIL}", re.I | re.ASCII)
VERSION = re.compile(r"(?:版本(?:号)?|version|ver)[ \t:=：]*$", re.I)


def valid_port(value):
    return re.fullmatch(r"[0-9]{1,5}", value) is not None and 1 <= int(value) <= 65535


def classify(host):
    host = host.strip("[]").lower()
    try:
        addr = ip_address(host)
    except ValueError:
        if re.fullmatch(DNS, host, re.ASCII) and not re.fullmatch(r"[0-9.]+", host):
            return "local" if "." not in host or host.endswith(LOCAL_SUFFIXES) else "domain"
        return None
    if isinstance(addr, IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return "local" if any(addr in net for net in LOCAL_RANGES) else "ip"


def candidate(match, url, text):
    host, port = match["host"], match["port"]
    if not port and ":" in host:
        host = host.rstrip(".")
    kind = classify(host)
    if not kind or (port is not None and not valid_port(port)):
        return None
    if not url and not port and VERSION.search(text[max(0, match.start() - 20):match.start()]):
        return None
    if not (kind == "local" or (kind == "ip" and (url or port)) or (url and port)):
        return None
    authority_end = match.end("port" if port else "host")
    tail = text[authority_end:match.end()].rstrip(".,;!?")
    for left, right in (("(", ")"), ("[", "]")):
        excess = tail.count(right) - tail.count(left)
        if excess > 0:
            tail = tail[:len(tail) - min(excess, len(tail) - len(tail.rstrip(right)))]
    end = authority_end + len(tail) - (len(match["host"]) - len(host))
    return match.start(), end, "内网地址" if kind == "local" else "服务地址"


def network_spans(text):
    # Scan the gaps separately so a URL yields one editable decision for the whole endpoint.
    def bare(start, end):
        for match in BARE.finditer(text, start, end):
            hit = candidate(match, False, text)
            if hit:
                yield hit

    cursor = 0
    for match in URL.finditer(text):
        yield from bare(cursor, match.start())
        hit = candidate(match, True, text)
        if hit:
            yield hit
        else:
            # Public documentation can itself quote an internal address in its path or query.
            yield from bare(match.end("host"), match.end())
        cursor = match.end()
    yield from bare(cursor, len(text))


def valid_service(value):
    match = URL.fullmatch(value) or SERVICE.fullmatch(value)
    if match:
        return bool(classify(match["host"]) and (not match["port"] or valid_port(match["port"])))
    return ":" in value and classify(value) in ("local", "ip")


def explicit_port(value):
    if value.isdecimal() and len(value) <= 5:
        value = str(int(value))
    if valid_port(value):
        return int(value)
    match = URL.fullmatch(value) or SERVICE.fullmatch(value)
    if match and match["port"] and valid_port(match["port"]):
        return int(match["port"])
    return None
