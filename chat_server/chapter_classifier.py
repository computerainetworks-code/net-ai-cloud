"""Word-boundary chapter classifier for NES 312 (Kurose & Ross, ch. 1-6).
Used to verify that a quiz question really belongs to the chapter it is labelled with."""
import re
from typing import Dict, Optional, Tuple

# (regex, weight). Strong, chapter-specific terms weigh 3; shared/general terms weigh 1.
_TERMS: Dict[int, list] = {
    1: [(r"propagation delay|transmission delay|queu(e)?ing delay|processing delay|nodal delay|end-to-end delay", 4),
        (r"traffic intensity|store-and-forward|circuit[- ]switch\w*|packet[- ]switch\w*|statistical multiplexing", 4),
        (r"\bfdm\b|\btdm\b|\bdsl\b|\bhfc\b|\bisp\b|tier-1|access network|protocol stack|encapsulation|link utilization", 3),
        (r"throughput|bottleneck|bandwidth-delay|packet loss|\bbps\b|\bmbps\b|\bgbps\b", 1)],
    2: [(r"\bhttps?\b|\bcookies?\b|web cache|proxy|conditional get|if-modified-since|persistent|non-persistent", 4),
        (r"\bsmtp\b|\bpop3\b|\bimap\b|\bdns\b|resource record|\bcname\b|\bmx\b|authoritative|\btld\b|recursive quer|iterative quer|root server", 4),
        (r"\bp2p\b|bittorrent|tit-for-tat|\bcdn\b|\bdash\b|\bftp\b|client-server|socket programming|tcp socket|udp socket|\bdht\b", 3),
        (r"\bsocket\b|application[- ]layer|\burl\b|web page", 1)],
    3: [(r"\brdt\b|go-back-n|\bgbn\b|selective repeat|sliding window|pipelin\w+|\bcwnd\b|\bssthresh\b|\baimd\b|slow start", 4),
        (r"congestion (control|window|avoidance)|flow control|\brwnd\b|fast retransmit|fast recovery|(de)?multiplexing", 4),
        (r"three-way handshake|3-way handshake|\bmss\b|estimatedrtt|devrtt|timeout ?interval|sequence number|\btcp\b|\budp\b|transport[- ]layer", 3),
        (r"\bsegment\w*|\back\b|\bchecksum\b|\brtt\b|retransmi\w+", 1)],
    4: [(r"\bsubnet\w*|\bcidr\b|\bipv4\b|\bipv6\b|longest[- ]prefix|forwarding table|\bnat\b|\bdhcp\b|fragmentation|dual[- ]stack|tunnell?ing", 4),
        (r"openflow|match[- ]plus[- ]action|input port|output port|switching fabric|head-of-line|\bttl\b|ip address\w*|\bmask\b|/\d{1,2}\b", 3),
        (r"\brouter\w*|\bdatagram\w*|network[- ]layer|data plane|\bsdn\b|\bicmp\b", 1)],
    5: [(r"dijkstra|link[- ]state|distance[- ]vector|bellman-ford|count[- ]to[- ]infinity|poison(ed)? reverse|split horizon", 5),
        (r"\brip\b|\bospf\b|\bbgp\b|\bibgp\b|\bebgp\b|as-path|autonomous system|intra-as|inter-as|hot[- ]potato|is-is", 4),
        (r"routing algorithm|least-cost|control plane|\bsnmp\b|netconf|\bsdn\b|\bicmp\b|traceroute", 2)],
    6: [(r"\bvlans?\b|csma(/c[ad])?|\baloha\b|slotted|mac address|switch table|self-learning|\barp\b|\bcrc\b|cyclic redundancy|parity|hamming", 5),
        (r"multiple access|\btdma\b|\bfdma\b|\bcdma\b|802\.11|802\.3|802\.1q|link[- ]layer|data[- ]link|\bnic\b|collision|backoff|ethernet|\bmpls\b|\bframe\b|data center", 4),
        (r"\bswitch(es)?\b|wi-?fi|\bmac\b", 1)],
}
_COMPILED = {c: [(re.compile(p, re.I), w) for p, w in lst] for c, lst in _TERMS.items()}

_DANGLING = ("continuing from", "from the previous question", "using the combined", "based on the previous",
             "in the previous question", "from question", "shown in the figure", "in the figure", "the diagram above",
             "refer to the figure", "as shown below", "the table above")


def _blob(q: dict) -> str:
    return " ".join([str(q.get("question") or ""), str(q.get("answer") or ""),
                     " ".join(str(o) for o in (q.get("options") or []))])


def is_dangling(q: dict) -> bool:
    low = str(q.get("question") or "").lower()
    return any(m in low for m in _DANGLING)


def scores(q: dict) -> Dict[int, int]:
    text = _blob(q)
    out = {}
    for ch, rules in _COMPILED.items():
        s = 0
        for rx, w in rules:
            s += min(3, len(rx.findall(text))) * w
        out[ch] = s
    return out


def classify(q: dict) -> Tuple[Optional[int], int, Dict[int, int]]:
    """Returns (chapter or None if unclear, confidence 0-100, all scores)."""
    sc = scores(q)
    ranked = sorted(sc.items(), key=lambda kv: kv[1], reverse=True)
    (c1, s1), (c2, s2) = ranked[0], ranked[1]
    if s1 < 4:
        return None, 0, sc
    conf = int(100 * (s1 - s2) / s1)
    return (c1, conf, sc) if conf >= 25 else (None, conf, sc)


def belongs_to(q: dict, chapter: int) -> bool:
    """True only if the question is clearly about `chapter` and not dangling."""
    if is_dangling(q):
        return False
    ch, _, sc = classify(q)
    if ch == chapter:
        return True
    # tolerate a tie-ish case where the labelled chapter is within 25% of the best score
    best = max(sc.values())
    return best >= 4 and sc.get(chapter, 0) >= 0.75 * best and sc.get(chapter, 0) >= 4
