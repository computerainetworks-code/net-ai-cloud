"""Course-material retrieval for NES 312 (Pinecone documents-search + official syllabus).

* Pinecone host is cached (no describe_index on every question).
* Several queries run in parallel: the raw question, an English expansion of Arabic
  networking terms, the English words typed inside the question, and a chapter hint.
* Results are merged with reciprocal-rank fusion and de-duplicated.
* Syllabus / instructor / grading questions always get the official syllabus text.
"""
import json
import os
import re
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Tuple

_API_VERSION = "2026-07"
_HOST_CACHE: Dict[str, object] = {"host": "", "ts": 0.0}
_RESULT_CACHE: Dict[str, Tuple[float, List[str]]] = {}
_CACHE_LOCK = threading.Lock()
LAST_ERROR = ""

_SYL_PATH = Path(__file__).resolve().parent / "syllabus_context.txt"
try:
    SYLLABUS_TEXT = _SYL_PATH.read_text(encoding="utf-8", errors="ignore").strip()
except Exception:
    SYLLABUS_TEXT = ""

CHAPTER_TOPICS: Dict[int, List[str]] = {
    1: ["packet switching versus circuit switching", "nodal delay transmission propagation queuing processing delay",
        "throughput bottleneck link end-to-end", "traffic intensity queuing delay", "protocol layers encapsulation OSI",
        "access networks DSL cable HFC", "packet loss buffer", "Internet structure ISPs tier-1"],
    2: ["HTTP persistent non-persistent response time RTT", "HTTP cookies web cache conditional GET", "SMTP POP3 IMAP email",
        "DNS hierarchy root TLD authoritative resource records", "peer-to-peer BitTorrent file distribution time",
        "socket programming TCP UDP", "CDN video streaming DASH"],
    3: ["UDP checksum segment", "reliable data transfer rdt3.0 stop-and-wait utilization", "go-back-N selective repeat sliding window",
        "TCP segment sequence number acknowledgment", "TCP RTT estimation timeout interval", "TCP flow control receive window",
        "TCP connection management three-way handshake teardown", "TCP congestion control slow start AIMD fast recovery", "TCP throughput"],
    4: ["router architecture input port output port switching fabric queuing", "IPv4 datagram format fragmentation",
        "IPv4 addressing subnet CIDR", "DHCP", "NAT network address translation", "IPv6 tunneling dual stack",
        "generalized forwarding SDN OpenFlow match action", "longest prefix matching forwarding table"],
    5: ["Dijkstra link-state routing algorithm", "distance vector Bellman-Ford count to infinity poison reverse",
        "OSPF intra-AS routing", "BGP inter-AS routing AS-PATH hot potato", "ICMP traceroute", "SDN control plane",
        "network management SNMP NETCONF"],
    6: ["error detection parity checksum CRC", "multiple access protocols ALOHA slotted ALOHA efficiency",
        "CSMA/CD Ethernet binary exponential backoff", "MAC address ARP", "Ethernet frame structure",
        "link-layer switch self-learning forwarding", "VLAN", "MPLS", "802.11 wireless CSMA/CA", "data center networks"],
}

# Arabic / dialect networking vocabulary -> English search terms (books are in English)
_GLOSSARY: List[Tuple[str, str]] = [
    (r"مصافح|هاندشيك", "TCP three-way handshake SYN SYN-ACK ACK connection establishment"),
    (r"ازدحام|زحمة", "TCP congestion control slow start AIMD cwnd ssthresh"),
    (r"تحكم.{0,6}بالتدفق|flow", "TCP flow control receive window rwnd"),
    (r"نقل موثوق|الموثوق|موثوقية", "reliable data transfer rdt stop-and-wait"),
    (r"نافذة|منزلق", "sliding window go-back-N selective repeat"),
    (r"تأخير|تاخير|تأخر", "delay transmission propagation queuing processing nodal"),
    (r"سرعة النقل|معدل النقل|throughput", "throughput bottleneck link"),
    (r"تحويل الحزم|تبديل الحزم", "packet switching"),
    (r"تحويل الدوائر|تبديل الدوائر", "circuit switching FDM TDM"),
    (r"طبقة التطبيق|طبقة التطبيقات", "application layer protocols"),
    (r"طبقة النقل", "transport layer multiplexing demultiplexing"),
    (r"طبقة الشبكة", "network layer data plane control plane"),
    (r"طبقة الربط|طبقة الوصلة|link layer", "link layer LAN frames"),
    (r"كوكيز|كعكات", "HTTP cookies"),
    (r"كاش|ذاكرة مؤقتة|تخزين مؤقت", "web caching proxy server conditional GET"),
    (r"بريد|ايميل|إيميل", "SMTP POP3 IMAP electronic mail"),
    (r"نطاق|دي ?ان ?اس|اسماء النطاق|أسماء النطاق", "DNS domain name system resource records"),
    (r"قرين|نظير", "peer-to-peer P2P BitTorrent"),
    (r"مقبس|سوكيت|socket", "socket programming TCP UDP"),
    (r"عنون|عنوان.{0,4}(ip|آي)|ايبي|آي بي", "IP addressing IPv4 subnet CIDR"),
    (r"شبكة فرعية|سب ?نت|subnet", "subnet CIDR address mask"),
    (r"ترجمة العناوين|ناط|nat", "NAT network address translation"),
    (r"موجه|راوتر|router", "router forwarding table input port output port"),
    (r"جدول التوجيه|جدول التحويل", "forwarding table longest prefix matching"),
    (r"خوارزمية التوجيه|توجيه", "routing algorithm link-state distance-vector"),
    (r"ديجكستر|دايجسترا|dijkstra", "Dijkstra link-state algorithm least-cost path"),
    (r"متجه المسافة|بيلمان", "distance vector Bellman-Ford count to infinity poison reverse"),
    (r"اشتباك|تصادم|collision", "collision CSMA/CD multiple access"),
    (r"كشف الأخطاء|كشف الاخطاء|الاخطاء", "error detection parity checksum CRC"),
    (r"سويتش|مبدل", "link-layer switch self-learning MAC table"),
    (r"فيلان|vlan", "VLAN virtual LAN 802.1Q"),
    (r"عنوان.{0,4}(mac|ماك)|ماك|arp", "MAC address ARP"),
    (r"ايثرنت|إيثرنت", "Ethernet frame CSMA/CD"),
    (r"واي ?فاي|لاسلكي", "802.11 wireless LAN CSMA/CA"),
    (r"سيلبس|السيلبس|منهاج|خطة المادة|توزيع العلامات", "NES 312 syllabus course overview grading"),
    (r"دكتور|مدرس|استاذ|أستاذ", "NES 312 instructor Dr. Mohammad Al-Rousan"),
    (r"الكتاب|المقرر", "Computer Networking A Top-Down Approach Kurose Ross textbook"),
    (r"بروتوكول", "protocol"),
    (r"حزمة|حزم|باكيت", "packet"),
    (r"بروكسي", "proxy server"),
    (r"اس ?ام ?تي ?بي", "SMTP"),
    (r"اتش ?تي ?تي ?بي", "HTTP"),
    (r"ال ?(?:tcp|تي سي بي)", "TCP"),
    (r"يو ?دي ?بي", "UDP"),
]
_GLOSSARY_RX = [(re.compile(p, re.I), e) for p, e in _GLOSSARY]
_CHAPTER_RX = re.compile(r"(?:chapter|ch\.?|شابتر|فصل|الفصل|الشابتر)\s*(\d)", re.I)
_ORD_AR = {"الاول": 1, "الأول": 1, "الثاني": 2, "الثالث": 3, "الرابع": 4, "الخامس": 5, "السادس": 6}
_META_RX = re.compile(
    r"syllabus|instructor|professor|lecturer|\bdr\.?\b|doctor|e-?mail|office|grading|grade|textbook|nes ?312|prerequisite|"
    r"attendance|deadline|due|project|exam|assessment|schedule|who teaches|"
    r"سيلبس|منهاج|دكتور|مدرس|استاذ|أستاذ|بريد|ايميل|إيميل|المادة|مادة|الساعات المكتبية|علامات|توزيع|مشروع|امتحان|موعد|تسليم|دوام|حضور|غياب|متطلب|كتاب|مين بدرس|من يدرس",
    re.I,
)


def is_meta_question(q: str) -> bool:
    return bool(_META_RX.search(q or ""))


def _host() -> str:
    now = time.time()
    if _HOST_CACHE["host"] and now - float(_HOST_CACHE["ts"]) < 6 * 3600:
        return str(_HOST_CACHE["host"])
    api_key = os.environ.get("PINECONE_API_KEY", "").strip()
    index = (os.environ.get("PINECONE_INDEX_NAME") or "netaiproj").strip()
    host = (os.environ.get("PINECONE_HOST") or "").strip()
    if not host and api_key:
        from pinecone import Pinecone  # type: ignore
        desc = Pinecone(api_key=api_key).describe_index(index)
        host = getattr(desc, "host", None) or (desc.get("host") if isinstance(desc, dict) else "")
    if host and not host.startswith("http"):
        host = "https://" + host
    _HOST_CACHE["host"], _HOST_CACHE["ts"] = host, now
    return host


def _search_one(query: str, top_k: int = 8) -> List[str]:
    global LAST_ERROR
    api_key = os.environ.get("PINECONE_API_KEY", "").strip()
    ns = (os.environ.get("PINECONE_NAMESPACE") or "__default__").strip()
    if not api_key or not query.strip():
        return []
    try:
        host = _host()
        if not host:
            return []
        payload = json.dumps({
            "top_k": top_k,
            "include_fields": ["chunk_text", "text", "content", "title"],
            "score_by": [{"type": "embed", "field": "chunk_text", "query": query[:900]}],
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{host}/namespaces/{ns}/documents/search", data=payload, method="POST",
            headers={"Content-Type": "application/json", "Api-Key": api_key, "X-Pinecone-API-Version": _API_VERSION},
        )
        with urllib.request.urlopen(req, timeout=9) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        out = []
        for m in (data.get("matches") or data.get("documents") or data.get("results") or []):
            if not isinstance(m, dict):
                continue
            txt = str(m.get("chunk_text") or m.get("text") or m.get("content") or "").strip()
            title = str(m.get("title") or m.get("_id") or "").strip()
            if txt:
                out.append(f"[{title}] {txt}" if title and title.lower() not in txt.lower() else txt)
        return out
    except Exception as exc:  # network / key problems must not crash chat
        LAST_ERROR = str(exc)[:200]
        return []


def expand_queries(question: str) -> List[str]:
    q = re.sub(r"\s+", " ", (question or "").strip())
    queries = [q[:700]]
    extra = []
    meta = is_meta_question(q)
    for rx, eng in _GLOSSARY_RX:
        if rx.search(q) and eng not in extra:
            if meta and "SMTP" in eng and not re.search(r"smtp|pop3|imap|بروتوكول", q, re.I):
                continue
            extra.append(eng)
    latin = re.findall(r"[A-Za-z][A-Za-z0-9/\-\.]{1,}(?:\s+[A-Za-z][A-Za-z0-9/\-\.]+){0,3}", q)
    latin_q = " ".join(dict.fromkeys(w.strip() for w in latin))[:300]
    if latin_q and latin_q.lower() != q.lower():
        queries.append(latin_q)
    if extra:
        queries.append(" ".join(extra[:4])[:400])
    m = _CHAPTER_RX.search(q)
    ch = int(m.group(1)) if m else next((v for k, v in _ORD_AR.items() if k in q), 0)
    if 1 <= ch <= 6:
        queries.append("; ".join(CHAPTER_TOPICS[ch][:4]))
    return list(dict.fromkeys(x for x in queries if x.strip()))[:4]


def _fuse(result_lists: List[List[str]], limit: int) -> List[str]:
    score: Dict[str, float] = {}
    text: Dict[str, str] = {}
    for lst in result_lists:
        for rank, chunk in enumerate(lst):
            key = re.sub(r"\W+", "", chunk[:200].lower())
            score[key] = score.get(key, 0.0) + 1.0 / (rank + 3)
            text.setdefault(key, chunk)
    ordered = sorted(score, key=lambda k: score[k], reverse=True)
    return [text[k] for k in ordered[:limit]]


def search_chunks(question: str, limit: int = 9) -> List[str]:
    key = re.sub(r"\s+", " ", (question or "").strip().lower())[:300]
    now = time.time()
    with _CACHE_LOCK:
        hit = _RESULT_CACHE.get(key)
        if hit and now - hit[0] < 900:
            return hit[1]
    queries = expand_queries(question)
    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(_search_one, queries))
    chunks = _fuse(results, limit)
    if chunks:
        with _CACHE_LOCK:
            if len(_RESULT_CACHE) > 300:
                _RESULT_CACHE.clear()
            _RESULT_CACHE[key] = (now, chunks)
    return chunks


def build_context(question: str, explicit_ctx: str = "", max_chars: int = 6500) -> str:
    """Final context block handed to the LLM: official syllabus (if relevant) + course chunks."""
    global LAST_ERROR
    LAST_ERROR = ""
    parts: List[str] = []
    if explicit_ctx and explicit_ctx.strip():
        parts.append(explicit_ctx.strip()[:2500])
    meta = is_meta_question(question)
    if meta and SYLLABUS_TEXT:
        parts.append("[NES 312 Official Syllabus]\n" + SYLLABUS_TEXT[:8500])
    parts.extend(c[:1300] for c in search_chunks(question, limit=7 if meta else 9))
    if not os.environ.get("PINECONE_API_KEY", "").strip():
        LAST_ERROR = "PINECONE_API_KEY missing"
    return "\n---\n".join(parts)[: max_chars + (6000 if meta else 0)]


def chapter_chunks(chapter: int, n_topics: int = 3, rng=None, per_topic: int = 4) -> List[str]:
    """Course chunks for a chapter: random sub-topics -> variety between quizzes."""
    import random
    r = rng or random
    topics = CHAPTER_TOPICS.get(chapter, [])
    picks = r.sample(topics, min(n_topics, len(topics))) if topics else []
    queries = [f"{t}" for t in picks]
    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(lambda t: _search_one(t, per_topic), queries))
    return _fuse(results, per_topic * n_topics)
