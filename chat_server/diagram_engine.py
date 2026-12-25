"""Diagrams for net.AI.

1. Verified templates for the classic NES 312 figures (handshake, DNS, DHCP, ARP, GBN/SR, ...):
   if the question is about one of them the diagram is deterministic = correct by construction.
2. Anything else asked by the model is normalised into the Mermaid subset that the Flutter app
   can really draw, and dropped if it is not drawable.
"""
import re
from typing import List, Optional, Tuple

# ---------------------------------------------------------------- normaliser
_SEQ_MSG = re.compile(r"^(.+?)\s*(-->>|->>|-->|->|--x|-x|--\)|-\))\s*[+-]?\s*(.+?)\s*:\s*(.*)$")


def _ident(name: str, table: dict) -> str:
    key = re.sub(r"\s+", " ", (name or "").strip().strip("\"'`"))
    if key not in table:
        base = re.sub(r"[^A-Za-z0-9_]", "", key.replace(" ", "_"))[:18]
        if len(base) < 2:
            base = f"P{len(table) + 1}"
        used, cand, n = set(table.values()), base, 2
        while cand in used:
            cand, n = f"{base}{n}", n + 1
        table[key] = cand
    return table[key]


def _clean_label(t: str) -> str:
    t = re.sub(r"<br\s*/?>", " ", t or "", flags=re.I).replace('"', "'").replace("`", "'")
    t = re.sub(r"[\[\]{}|]", " ", t)
    return re.sub(r"\s+", " ", t).strip()[:80]


def _normalize_sequence(lines: List[str]) -> str:
    table: dict = {}
    parts: List[str] = []
    msgs = []
    skip = ("sequencediagram", "autonumber", "note ", "loop ", "alt ", "else", "opt ", "end", "activate",
            "deactivate", "rect ", "par ", "and ", "title")
    for ln in lines:
        s = ln.strip()
        m_p = re.match(r"^(?:participant|actor)\s+(.+?)(?:\s+as\s+(.+))?$", s, re.I)
        if m_p:
            nm = (m_p.group(2) or m_p.group(1)).strip()
            parts.append(_ident(nm, table))
            if m_p.group(2):
                table.setdefault(m_p.group(1).strip(), table[nm])
            continue
        if s.lower().startswith(skip):
            continue
        m = _SEQ_MSG.match(s)
        if m:
            msgs.append((_ident(m.group(1), table), "-->>" if m.group(2).startswith("--") else "->>",
                         _ident(m.group(3), table), _clean_label(m.group(4))))
    if not msgs:
        return ""
    actors: List[str] = []
    for a in parts + [x for m in msgs for x in (m[0], m[2])]:
        if a not in actors:
            actors.append(a)
    if len(actors) < 2:
        return ""
    out = ["sequenceDiagram"] + [f"    participant {a}" for a in actors]
    out += [f"    {a} {ar} {b}: {l or 'message'}" for a, ar, b, l in msgs[:26]]
    return "\n".join(out)


def _linearize(ids: dict, edges: list) -> tuple:
    """The app draws flowcharts as ONE vertical column (consecutive boxes joined by arrows).
    Branches and loops would produce wrong/overlapping arrows, so they are folded into the box text:
    'Collision detected? (yes: Abort and send jam signal; no: Frame sent)'."""
    out: dict = {}
    for a, l, b in edges:
        out.setdefault(a, []).append((l, b))
    incoming = {b for _a, _l, b in edges}
    start = next((n for n in ids if n not in incoming), next(iter(ids)))
    order, seen, notes, chain_lbl = [], set(), {}, {}
    cur, prev, pending_lbl = start, None, ""
    while cur is not None and cur not in seen:
        seen.add(cur)
        order.append(cur)
        if prev is not None:
            chain_lbl[(prev, cur)] = pending_lbl
        outs = out.get(cur, [])
        primary = None
        pref = [o for o in outs if o[0].lower() in ("yes", "نعم", "y", "true", "ok", "success")]
        for lbl, tgt in pref + outs:
            if tgt not in seen:
                primary = (lbl, tgt)
                break
        for lbl, tgt in outs:
            if primary and (lbl, tgt) == primary:
                continue
            back = tgt in seen
            txt = (f"{lbl}: " if lbl else "") + ("back to " if back else "") + ids.get(tgt, tgt)
            notes.setdefault(cur, []).append(txt)
        if primary is None:
            break
        pending_lbl, prev, cur = primary[0], cur, primary[1]
    return order, notes, chain_lbl


def _normalize_flow(lines: List[str]) -> str:
    ids: dict = {}
    edges = []

    def node(raw: str) -> str:
        raw = re.sub(r":::\w+", "", raw).strip()
        m = re.match(r"^([A-Za-z0-9_\-]+)\s*(?:\[\[?\(?\"?(.+?)\"?\)?\]?\]|\(\(?\"?(.+?)\"?\)?\)|\{\"?(.+?)\"?\})\s*$", raw)
        if m:
            nid, lbl = m.group(1), (m.group(2) or m.group(3) or m.group(4) or "")
        else:
            nid, lbl = (re.sub(r"[^A-Za-z0-9_]", "_", raw)[:12] or "N"), raw
        lbl = _clean_label(lbl)
        if nid not in ids:
            ids[nid] = lbl or nid
        elif lbl and ids[nid] == nid:
            ids[nid] = lbl
        return nid

    for ln in lines:
        s = ln.strip()
        if re.match(r"^(flowchart|graph|subgraph|end$|style |classdef |class |click |linkstyle |direction )", s, re.I) or s.startswith("%%"):
            continue
        s = re.sub(r"--\s+([^-<>|][^>]*?)\s+-->", r"-->|\1|", s)
        s = re.sub(r"-\.\s+(.+?)\s+\.->", r"-.->|\1|", s)
        toks = re.split(r"\s*(-->|---|==>|-\.->)\s*(?:\|([^|]*)\|)?\s*", s)
        if len(toks) < 4:
            if s:
                node(s)
            continue
        prev = node(toks[0])
        i = 1
        while i + 2 <= len(toks) - 1:
            nxt = node(toks[i + 2])
            edges.append((prev, _clean_label(toks[i + 1] or ""), nxt))
            prev, i = nxt, i + 3
    if not ids or (not edges and len(ids) < 2):
        return ""
    order, notes, chain_lbl = _linearize(ids, edges)
    order = order[:8]                                   # short stage diagrams read better
    def label(n: str) -> str:
        extra = (" (" + "; ".join(notes.get(n, []))[:60] + ")") if notes.get(n) else ""
        return re.sub(r"\s+", " ", (ids[n] + extra)).replace("[", " ").replace("]", " ")[:90]
    out = ["flowchart TD"]
    if len(order) == 1:
        return ""
    for i in range(len(order) - 1):
        a, b = order[i], order[i + 1]
        l = chain_lbl.get((a, b), "")
        out.append(f"    {a}[{label(a)}] -->{('|' + l + '|') if l else ''} {b}[{label(b)}]")
    return "\n".join(out)


def normalize(code: str) -> str:
    code = re.sub(r"```(?:mermaid)?", "", code or "", flags=re.I).strip()
    lines = [ln for ln in code.splitlines() if ln.strip()]
    if not lines:
        return ""
    head = next((ln.strip().lower() for ln in lines if ln.strip().lower().startswith(("sequencediagram", "flowchart", "graph"))), "")
    return (_normalize_sequence(lines) if head.startswith("sequencediagram") else _normalize_flow(lines))


# Python port of the Flutter parsers: "is this diagram really drawable by the app?"
def is_drawable(code: str) -> bool:
    lines = [ln.strip() for ln in (code or "").splitlines() if ln.strip() and not ln.strip().startswith("%%")]
    if not lines:
        return False
    if lines[0].startswith("sequenceDiagram"):
        actors, steps = set(), 0
        for ln in lines[1:]:
            if ln.startswith("participant "):
                actors.add(ln.split(None, 1)[1].strip())
                continue
            m = re.match(r"^([A-Za-z0-9_\-]+)\s*(->>|-->>|->|-->)\s*([A-Za-z0-9_\-]+)\s*:?\s*(.*)$", ln)
            if m:
                actors.update([m.group(1), m.group(3)])
                steps += 1
        return len(actors) >= 2 and steps >= 1
    nodes = 0
    for ln in lines:
        if re.match(r"^(flowchart|graph)\b", ln):
            continue
        nodes += 1
    return nodes >= 2


# ---------------------------------------------------------------- verified templates
def _seq(*rows: str, actors: Tuple[str, ...]) -> str:
    return "sequenceDiagram\n" + "\n".join(f"    participant {a}" for a in actors) + "\n" + "\n".join(f"    {r}" for r in rows)


_T = {}
_T["tcp_handshake"] = ("TCP three-way handshake", "المصافحة الثلاثية في TCP", _seq(
    "Client ->> Server: SYN (seq = x)",
    "Server -->> Client: SYN-ACK (seq = y, ack = x+1)",
    "Client ->> Server: ACK (ack = y+1)",
    "Client ->> Server: Data (connection established)", actors=("Client", "Server")))
_T["tcp_teardown"] = ("TCP connection teardown", "إغلاق اتصال TCP", _seq(
    "Client ->> Server: FIN",
    "Server -->> Client: ACK",
    "Server -->> Client: FIN",
    "Client ->> Server: ACK (then TIME_WAIT)", actors=("Client", "Server")))
_T["dns_iter"] = ("DNS iterative resolution", "الاستعلام المتكرر Iterative في DNS", _seq(
    "Host ->> LocalDNS: Query www.example.com",
    "LocalDNS ->> RootDNS: Query",
    "RootDNS -->> LocalDNS: Address of TLD server",
    "LocalDNS ->> TLDDNS: Query",
    "TLDDNS -->> LocalDNS: Address of authoritative",
    "LocalDNS ->> AuthDNS: Query",
    "AuthDNS -->> LocalDNS: IP of www.example.com",
    "LocalDNS -->> Host: IP address", actors=("Host", "LocalDNS", "RootDNS", "TLDDNS", "AuthDNS")))
_T["dns_rec"] = ("DNS recursive resolution", "الاستعلام التعاودي Recursive في DNS", _seq(
    "Host ->> LocalDNS: Query www.example.com",
    "LocalDNS ->> RootDNS: Query",
    "RootDNS ->> TLDDNS: Query",
    "TLDDNS ->> AuthDNS: Query",
    "AuthDNS -->> TLDDNS: IP address",
    "TLDDNS -->> RootDNS: IP address",
    "RootDNS -->> LocalDNS: IP address",
    "LocalDNS -->> Host: IP address", actors=("Host", "LocalDNS", "RootDNS", "TLDDNS", "AuthDNS")))
_T["dhcp"] = ("DHCP DORA", "خطوات DHCP الأربعة (DORA)", _seq(
    "Client ->> Server: DHCP Discover (broadcast)",
    "Server -->> Client: DHCP Offer (IP + lease)",
    "Client ->> Server: DHCP Request",
    "Server -->> Client: DHCP ACK", actors=("Client", "Server")))
_T["arp"] = ("ARP resolution", "عمل بروتوكول ARP", _seq(
    "HostA ->> LAN: ARP Request (broadcast)",
    "LAN ->> HostB: Who has IP of B?",
    "HostB -->> HostA: ARP Reply (MAC of B)",
    "HostA ->> HostB: Frame to the MAC of B", actors=("HostA", "LAN", "HostB")))
_T["gbn"] = ("Go-Back-N (N=4, pkt2 lost)", "Go-Back-N مع ضياع الحزمة 2", _seq(
    "Sender ->> Receiver: pkt0",
    "Sender ->> Receiver: pkt1",
    "Sender -->> Receiver: pkt2 (lost)",
    "Sender ->> Receiver: pkt3 (discarded)",
    "Receiver -->> Sender: ACK0",
    "Receiver -->> Sender: ACK1",
    "Receiver -->> Sender: ACK1 (duplicate)",
    "Sender ->> Receiver: timeout: resend pkt2",
    "Sender ->> Receiver: resend pkt3",
    "Receiver -->> Sender: ACK2",
    "Receiver -->> Sender: ACK3", actors=("Sender", "Receiver")))
_T["sr"] = ("Selective Repeat (N=4, pkt2 lost)", "Selective Repeat مع ضياع الحزمة 2", _seq(
    "Sender ->> Receiver: pkt0",
    "Sender ->> Receiver: pkt1",
    "Sender -->> Receiver: pkt2 (lost)",
    "Sender ->> Receiver: pkt3",
    "Receiver -->> Sender: ACK0",
    "Receiver -->> Sender: ACK1",
    "Receiver -->> Sender: ACK3 (pkt3 buffered)",
    "Sender ->> Receiver: timeout: resend only pkt2",
    "Receiver -->> Sender: ACK2 (deliver pkt2, pkt3)", actors=("Sender", "Receiver")))
_T["http_basic"] = ("HTTP request/response", "طلب واستجابة HTTP", _seq(
    "Client ->> Server: TCP handshake (1 RTT)",
    "Client ->> Server: HTTP GET /index.html",
    "Server -->> Client: 200 OK + base HTML file",
    "Client ->> Server: GET referenced objects",
    "Server -->> Client: Objects (same connection)", actors=("Client", "Server")))
_T["http_cache"] = ("Conditional GET with a web cache", "الـ Web Cache مع Conditional GET", _seq(
    "Client ->> Proxy: GET object",
    "Proxy ->> Server: GET + If-Modified-Since",
    "Server -->> Proxy: 304 Not Modified",
    "Proxy -->> Client: Object from the cache", actors=("Client", "Proxy", "Server")))
_T["smtp"] = ("Sending e-mail", "مسار إرسال الإيميل", _seq(
    "Alice ->> MailA: Send message",
    "MailA ->> MailB: SMTP over TCP (port 25)",
    "Bob ->> MailB: Retrieve (IMAP or POP3)",
    "MailB -->> Bob: Message delivered", actors=("Alice", "MailA", "MailB", "Bob")))
_T["nat"] = ("NAT translation", "ترجمة العناوين NAT", _seq(
    "Host ->> NAT: src 10.0.0.1:3345",
    "NAT ->> Server: src 138.76.29.7:5001",
    "Server -->> NAT: dst 138.76.29.7:5001",
    "NAT -->> Host: dst 10.0.0.1:3345", actors=("Host", "NAT", "Server")))
_T["csma_cd"] = ("CSMA/CD", "خوارزمية CSMA/CD", (
    "flowchart TD\n"
    "    A[1 Sense the channel] --> B[2 Channel idle?]\n"
    "    B -->|yes| C[3 Transmit and keep listening]\n"
    "    C --> D[4 Collision detected?]\n"
    "    D -->|no| E[5 Frame sent successfully]\n"
    "    E --> F[If busy or collision: jam, backoff K x 512 bit times, then sense again]"))
_T["layers"] = ("Internet protocol stack and encapsulation", "طبقات الإنترنت والتغليف", (
    "flowchart TD\n"
    "    A[Application layer: message] --> B[Transport layer: segment]\n"
    "    B --> C[Network layer: datagram]\n"
    "    C --> D[Link layer: frame]\n"
    "    D --> E[Physical layer: bits]"))
_T["delay"] = ("Nodal delay components", "مكونات تأخير العقدة", (
    "flowchart TD\n"
    "    A[Processing delay: check header and choose link] --> B[Queuing delay: wait in the output buffer]\n"
    "    B --> C[Transmission delay = L / R]\n"
    "    C --> D[Propagation delay = d / s]\n"
    "    D --> E[Total nodal delay = sum of the four]"))
_T["tcp_cong"] = ("TCP congestion control", "التحكم بالازدحام في TCP", (
    "flowchart TD\n"
    "    A[Slow Start: cwnd doubles every RTT] -->|cwnd reaches ssthresh| B[Congestion Avoidance: cwnd + 1 MSS per RTT]\n"
    "    B -->|3 duplicate ACKs| C[Fast Recovery: ssthresh = cwnd/2, cwnd = ssthresh + 3 MSS]\n"
    "    C -->|new ACK| D[Return to Congestion Avoidance with cwnd = ssthresh]\n"
    "    D -->|timeout at any time| E[ssthresh = cwnd/2, cwnd = 1 MSS, back to Slow Start]"))
_T["router"] = ("Router architecture", "مكونات الراوتر", (
    "flowchart TD\n"
    "    A[Input port: lookup and forwarding] --> B[Switching fabric]\n"
    "    B --> C[Output port: queuing and scheduling]\n"
    "    C --> D[Routing processor runs routing algorithms and builds the forwarding table]"))

_RULES: List[Tuple[str, str]] = [
    ("tcp_handshake", r"three[- ]?way|3[- ]?way|handshake|مصافح|هاندشيك|syn[- ]?ack|فتح اتصال|\btcp\b"),
    ("tcp_teardown", r"teardown|tear down|connection (close|closing|termination)|time[_ ]?wait|اغلاق الاتصال|إغلاق الاتصال|انهاء الاتصال|إنهاء الاتصال|\bfin\b"),
    ("gbn", r"go[- ]?back[- ]?n|\bgbn\b"),
    ("sr", r"selective[- ]?repeat"),
    ("tcp_cong", r"slow start|congestion (control|avoidance)|aimd|fast recovery|الازدحام|ازدحام"),
    ("dhcp", r"\bdhcp\b|discover.{0,20}offer"),
    ("arp", r"\barp\b|address resolution"),
    ("http_cache", r"conditional get|web cache|http cache|\bcache\b|proxy server|if-modified|الكاش|كاش"),
    ("http_basic", r"http (request|response|get|message)|persistent|non-persistent|طلب http"),
    ("smtp", r"\bsmtp\b|send(ing)? an? e-?mail|ارسال ايميل|إرسال إيميل|مسار الايميل"),
    ("nat", r"\bnat\b|network address translation|ترجمة العناوين"),
    ("csma_cd", r"csma/?cd|binary exponential|backoff"),
    ("layers", r"encapsulation|protocol stack|5[- ]layer|five[- ]layer|internet layers|طبقات الانترنت|طبقات الإنترنت|التغليف"),
    ("delay", r"nodal delay|components of delay|delay components|مكونات التأخير|اربع انواع التأخير|أنواع التأخير"),
    ("router", r"router architecture|switching fabric|input port|output port|مكونات الراوتر|معمارية الراوتر"),
]
_DNS_RX = re.compile(r"\bdns\b|دي ?ان ?اس|أسماء النطاق|اسماء النطاق")
_DNS_ACTION = re.compile(r"resol|quer|lookup|iterative|recursive|how.*work|steps|خطوات|استعلام|تحليل|كيف|يشتغل|تعاودي|متكرر", re.I)
_EXPLICIT = re.compile(r"diagram|draw|mermaid|chart|figure|visual|illustrate|sequence|flow ?chart|ارسم|رسم|مخطط|رسمة|وضح(ها)? برسم|شكل", re.I)


def is_explicit(question: str) -> bool:
    return bool(_EXPLICIT.search(question or ""))


def pick_templates(question: str, max_n: int = 2) -> List[str]:
    q = (question or "").lower()
    found: List[str] = []
    if _DNS_RX.search(q) and _DNS_ACTION.search(q):
        found.append("dns_rec" if re.search(r"recursive|تعاودي|recursion", q) else "dns_iter")
    for key, rx in _RULES:
        if re.search(rx, q, re.I) and key not in found:
            found.append(key)
    return found[:max_n]


def pick_template(question: str) -> Optional[str]:
    f = pick_templates(question, 1)
    return f[0] if f else None


def template_code(key: str) -> str:
    return _T[key][2]


def template_caption(key: str, arabic: bool) -> str:
    return _T[key][1] if arabic else _T[key][0]


def all_templates() -> List[str]:
    return list(_T)


# Step-by-step reading guide for a student who sees the diagram for the first time: key -> (arabic steps, english steps, arabic tip, english tip)
_EXPL = {
    "tcp_handshake": (
        ["الـ Client بيبعت SYN يعني \"بدي أفتح اتصال معك\" ومعه رقم تسلسل ابتدائي x.",
         "الـ Server بيرد بـ SYN-ACK يعني \"موافق\"، وبيأكد رقم الـ Client (ack = x+1) وبيحط رقم تسلسل خاص فيه y.",
         "الـ Client بيرد بـ ACK ويأكد رقم الـ Server (ack = y+1)، وهيك الاتصال صار جاهز.",
         "بعدها الطرفين بيبدأوا يتبادلوا البيانات."],
        ["The client sends SYN meaning \"I want to open a connection\", with an initial sequence number x.",
         "The server answers SYN-ACK meaning \"agreed\": it acknowledges x (ack = x+1) and picks its own sequence number y.",
         "The client sends ACK for y (ack = y+1); the connection is now established.",
         "Only now do the two sides exchange application data."],
        "للحفظ: ثلاث رسائل بالترتيب SYN ثم SYN-ACK ثم ACK.", "To remember: three messages in order SYN, SYN-ACK, ACK."),
    "tcp_teardown": (
        ["الـ Client بيبعت FIN يعني \"خلصت، ما عندي بيانات أبعتها\".",
         "الـ Server بيرد ACK ليأكد إنه استلم الطلب.",
         "لما الـ Server يخلص من إرسال بياناته بيبعت FIN من عنده.",
         "الـ Client بيرد ACK وبيضل منتظر شوي بحالة TIME_WAIT عشان يتأكد إنه آخر ACK وصل، وبعدها بيسكر."],
        ["The client sends FIN: \"I have no more data to send\".",
         "The server replies ACK to confirm it received the request.",
         "When the server has finished sending its own data it sends its FIN.",
         "The client replies ACK and waits in TIME_WAIT to make sure the last ACK arrives, then closes."],
        "للحفظ: كل طرف بيسكر اتجاهه لحاله، فهي 4 رسائل.", "To remember: each side closes its own direction, so it takes 4 messages."),
    "dns_iter": (
        ["الـ Host بيسأل الـ Local DNS عن عنوان www.example.com.",
         "الـ Local DNS بيسأل الـ Root server، والـ Root ما بيعرف العنوان بس بيرد بعنوان خادم الـ TLD (.com).",
         "الـ Local DNS بيسأل خادم الـ TLD، وبيرد بعنوان الـ Authoritative server.",
         "الـ Local DNS بيسأل الـ Authoritative server وهو اللي بيعطيه الـ IP الحقيقي.",
         "الـ Local DNS بيرجع الجواب للـ Host."],
        ["The host asks its local DNS server for www.example.com.",
         "The local DNS asks the root server, which does not know the address but replies with the TLD (.com) server.",
         "The local DNS asks the TLD server, which replies with the authoritative server.",
         "The local DNS asks the authoritative server, which gives the real IP address.",
         "The local DNS returns the answer to the host."],
        "Iterative يعني الـ Local DNS هو اللي بيلف على الخوادم واحد واحد.", "Iterative: the local DNS itself visits the servers one by one."),
    "dns_rec": (
        ["الـ Host بيسأل الـ Local DNS.",
         "الـ Local DNS بيطلب من الـ Root server يحل السؤال، والـ Root بيمرره للـ TLD ومن بعدها للـ Authoritative server.",
         "الـ Authoritative server بيرجع الـ IP والجواب بيرجع بنفس الطريق للخلف لحد الـ Local DNS.",
         "الـ Local DNS بيعطي الجواب للـ Host."],
        ["The host asks the local DNS server.",
         "The local DNS asks the root server to resolve it; the root passes the query to the TLD server and then to the authoritative server.",
         "The authoritative server returns the IP and the answer travels back along the same path to the local DNS.",
         "The local DNS gives the answer to the host."],
        "Recursive يعني كل خادم بيحمّل الخادم اللي بعده مسؤولية الحل.", "Recursive: each server hands the job to the next one."),
    "dhcp": (
        ["Discover: الجهاز الجديد بيصرخ (broadcast) \"في حدا DHCP server؟\".",
         "Offer: الـ Server بيعرض عنوان IP ومدة إيجار (lease).",
         "Request: الجهاز بيقول \"تمام، بدي هالعنوان\".",
         "ACK: الـ Server بيثبّت العنوان وبيعطيه المعلومات الباقية (mask وgateway وDNS)."],
        ["Discover: the new host broadcasts \"is there a DHCP server?\".",
         "Offer: the server offers an IP address and a lease time.",
         "Request: the host answers \"OK, I want that address\".",
         "ACK: the server confirms and sends the rest (mask, gateway, DNS)."],
        "للحفظ: DORA = Discover, Offer, Request, ACK.", "To remember: DORA = Discover, Offer, Request, ACK."),
    "arp": (
        ["HostA بده يبعت لـ HostB وبيعرف الـ IP بس مش الـ MAC، فبيبعت ARP Request بالـ broadcast.",
         "الطلب بيوصل لكل الأجهزة على نفس الشبكة المحلية.",
         "بس HostB بيعرف إنه المقصود وبيرد ARP Reply مباشرة لـ HostA ومعه عنوان الـ MAC.",
         "هسه HostA بيبعت الـ Frame على عنوان الـ MAC الصحيح."],
        ["HostA knows B's IP but not its MAC, so it broadcasts an ARP Request.",
         "Every node on the LAN receives it.",
         "Only HostB recognises its IP and answers with a unicast ARP Reply carrying its MAC.",
         "HostA now sends the frame to the correct MAC address."],
        "ARP بيحوّل عنوان IP إلى عنوان MAC داخل نفس الشبكة.", "ARP maps an IP address to a MAC address inside one LAN."),
    "gbn": (
        ["الـ Sender بيبعت 4 حزم ورا بعض (النافذة N=4)، والحزمة pkt2 بتضيع.",
         "الـ Receiver بيستقبل pkt3 بس مش بالترتيب، فبيرميها وبيعيد ACK1 (آخر حزمة صحيحة).",
         "بعد انتهاء الـ timeout الـ Sender بيرجع لـ pkt2 وبيعيد إرسالها هي وكل اللي بعدها (pkt3).",
         "هسه الـ Receiver بيستقبلهم بالترتيب وبيرد ACK2 ثم ACK3."],
        ["The sender transmits 4 packets back to back (window N=4); pkt2 is lost.",
         "The receiver gets pkt3 out of order, discards it and repeats ACK1 (last in-order packet).",
         "After the timeout the sender goes back to pkt2 and resends it and everything after it (pkt3).",
         "The receiver now gets them in order and answers ACK2 then ACK3."],
        "Go-Back-N: ACK تراكمي والمستقبل ما بيخزن حزم خارج الترتيب.", "Go-Back-N: cumulative ACKs, the receiver does not buffer out-of-order packets."),
    "sr": (
        ["الـ Sender بيبعت 4 حزم والحزمة pkt2 بتضيع.",
         "الـ Receiver بيخزّن pkt3 عنده (buffer) وبيرد ACK3 لأنها وصلت صح.",
         "بعد الـ timeout الـ Sender بيعيد إرسال pkt2 فقط.",
         "الـ Receiver بيرد ACK2 وبيسلّم pkt2 و pkt3 للتطبيق بالترتيب."],
        ["The sender transmits 4 packets and pkt2 is lost.",
         "The receiver buffers pkt3 and sends ACK3 because it arrived correctly.",
         "After the timeout the sender resends ONLY pkt2.",
         "The receiver sends ACK2 and delivers pkt2 and pkt3 to the application in order."],
        "Selective Repeat: ACK لكل حزمة لحالها وإعادة إرسال الضائعة فقط.", "Selective Repeat: individual ACKs and only the lost packet is resent."),
    "http_basic": (
        ["الـ Client بيفتح اتصال TCP مع الـ Server (بياخد RTT واحد).",
         "بيبعت طلب HTTP GET للصفحة /index.html.",
         "الـ Server بيرد 200 OK ومعه ملف الـ HTML.",
         "بعدين الـ Client بيطلب الأشياء اللي بالصفحة (صور وغيره) على نفس الاتصال."],
        ["The client opens a TCP connection to the server (1 RTT).",
         "It sends an HTTP GET request for /index.html.",
         "The server replies 200 OK with the HTML file.",
         "The client then requests the objects referenced in the page over the same connection."],
        "Persistent connection يعني اتصال واحد لكل الأشياء.", "A persistent connection serves all objects on one TCP connection."),
    "http_cache": (
        ["الـ Client بيطلب الملف من الـ Proxy (الكاش).",
         "إذا الملف عند الـ Proxy، بيسأل الـ Server بـ GET مع If-Modified-Since.",
         "الـ Server بيرد 304 Not Modified بدون ما يبعت الملف، يعني النسخة المخزنة لسا صالحة.",
         "الـ Proxy بيعطي الـ Client الملف من الكاش بسرعة."],
        ["The client requests the object from the proxy cache.",
         "If the proxy already has a copy it asks the server with GET + If-Modified-Since.",
         "The server answers 304 Not Modified without sending the file: the cached copy is still valid.",
         "The proxy serves the object to the client from its cache, quickly."],
        "الفايدة: توفير وقت وعرض نطاق.", "Benefit: lower delay and less bandwidth."),
    "smtp": (
        ["Alice بتكتب الرسالة وبتبعتها لسيرفر الإيميل تبعها (MailA).",
         "MailA بيحولها لسيرفر Bob (MailB) عبر SMTP على TCP port 25.",
         "Bob بيسحب الرسالة من MailB باستخدام IMAP أو POP3.",
         "الرسالة بتوصل لـ Bob."],
        ["Alice writes the message and sends it to her mail server (MailA).",
         "MailA relays it to Bob's server (MailB) using SMTP over TCP port 25.",
         "Bob retrieves the message from MailB with IMAP or POP3.",
         "The message is delivered to Bob."],
        "SMTP للإرسال بين السيرفرات، و IMAP/POP3 للسحب.", "SMTP pushes mail between servers; IMAP/POP3 pull it."),
    "nat": (
        ["الجهاز الداخلي 10.0.0.1 بيبعت من بورت 3345 على سيرفر خارجي.",
         "الـ NAT بيغيّر عنوان المصدر لعنوانه العام 138.76.29.7 وبورت جديد 5001، وبيسجل هالتحويل بالجدول.",
         "السيرفر بيرد على 138.76.29.7:5001.",
         "الـ NAT بيلاقي السطر بالجدول وبيرجّع العنوان الأصلي 10.0.0.1:3345 للجهاز."],
        ["The internal host 10.0.0.1 sends from port 3345 to an outside server.",
         "The NAT rewrites the source to its public address 138.76.29.7 and a new port 5001 and records it in its table.",
         "The server replies to 138.76.29.7:5001.",
         "The NAT looks up the table and translates it back to 10.0.0.1:3345."],
        "جدول الـ NAT هو اللي بيربط (عنوان وبورت داخلي) بـ (عنوان وبورت عام).", "The NAT table maps (internal IP, port) to (public IP, port)."),
    "csma_cd": (
        ["الجهاز بيسمع القناة (Sense) قبل ما يرسل.",
         "إذا القناة فاضية بيبدأ الإرسال، وإذا مشغولة بيضل يسمع.",
         "وهو بيرسل بيضل يسمع عشان يكتشف تصادم (Collision).",
         "إذا ما صار تصادم، الـ Frame انبعت بنجاح.",
         "إذا صار تصادم: بيوقف ويبعت إشارة Jam، وبيستنى وقت عشوائي (Binary Exponential Backoff) وبعدين بيرجع يسمع من جديد."],
        ["The node senses the channel before sending.",
         "If it is idle it transmits; if busy it keeps sensing.",
         "While transmitting it keeps listening to detect a collision.",
         "If there is no collision the frame was sent successfully.",
         "On a collision it aborts, sends a jam signal, waits a random time (binary exponential backoff) and senses again."],
        "CD = Collision Detection.", "CD = Collision Detection."),
    "layers": (
        ["طبقة التطبيق (Application) بتنتج الرسالة (message).",
         "طبقة النقل (Transport) بتقسمها وبتضيف header فتصير segment.",
         "طبقة الشبكة (Network) بتضيف عناوين IP فتصير datagram.",
         "طبقة الربط (Link) بتضيف عناوين MAC فتصير frame.",
         "الطبقة الفيزيائية (Physical) بتبعتها كـ bits على السلك."],
        ["The application layer produces the message.",
         "The transport layer splits it and adds a header, making a segment.",
         "The network layer adds IP addresses, making a datagram.",
         "The link layer adds MAC addresses, making a frame.",
         "The physical layer sends the bits over the wire."],
        "كل طبقة بتضيف header لما تنزل وبتشيله لما تطلع (Encapsulation).", "Each layer adds a header going down and removes it going up (encapsulation)."),
    "delay": (
        ["Processing: الراوتر بيفحص الـ header وبيقرر على أي link يبعت.",
         "Queuing: الحزمة بتستنى دورها بالـ buffer.",
         "Transmission = L / R: الوقت لدفع كل البتات على الـ link.",
         "Propagation = d / s: الوقت اللي بتحتاجه الإشارة لتقطع المسافة.",
         "المجموع بيعطيك Total nodal delay."],
        ["Processing: the router checks the header and picks the outgoing link.",
         "Queuing: the packet waits its turn in the buffer.",
         "Transmission = L / R: time to push all the bits onto the link.",
         "Propagation = d / s: time for the signal to travel the distance.",
         "Their sum is the total nodal delay."],
        "انتبه: L بالبت، R بالبت بالثانية، d بالمتر، s سرعة الانتشار.", "Mind the units: L in bits, R in bps, d in meters, s propagation speed."),
    "tcp_cong": (
        ["Slow Start: الـ cwnd بيبدأ صغير وبيتضاعف كل RTT.",
         "لما يوصل cwnd لـ ssthresh بنتحول لـ Congestion Avoidance وبيزيد 1 MSS كل RTT.",
         "إذا وصلت 3 duplicate ACKs: Fast Recovery، ssthresh = cwnd/2 و cwnd = ssthresh + 3 MSS.",
         "لما يجي ACK جديد بنرجع لـ Congestion Avoidance.",
         "إذا صار timeout بأي وقت: ssthresh = cwnd/2 و cwnd = 1 MSS ونرجع لـ Slow Start."],
        ["Slow Start: cwnd starts small and doubles every RTT.",
         "When cwnd reaches ssthresh we switch to Congestion Avoidance: +1 MSS per RTT.",
         "On 3 duplicate ACKs: Fast Recovery, ssthresh = cwnd/2 and cwnd = ssthresh + 3 MSS.",
         "A new ACK returns us to Congestion Avoidance.",
         "On a timeout at any time: ssthresh = cwnd/2, cwnd = 1 MSS and back to Slow Start."],
        "الـ timeout أخطر من الـ duplicate ACKs.", "A timeout is treated as more serious than duplicate ACKs."),
    "router": (
        ["الحزمة بتوصل على Input port وبيصير lookup بجدول الـ forwarding.",
         "الـ Switching fabric بينقلها من الـ input للـ output port الصحيح.",
         "الـ Output port بيحطها بالطابور وبيجدولها قبل ما تنبعت.",
         "الـ Routing processor بيشغّل خوارزميات التوجيه وبيبني جدول الـ forwarding."],
        ["The packet arrives at an input port and the forwarding table is looked up.",
         "The switching fabric moves it from the input to the correct output port.",
         "The output port queues and schedules it before transmission.",
         "The routing processor runs the routing algorithms and builds the forwarding table."],
        "Data plane = الأول والتاني والتالت، Control plane = الرابع.", "Data plane = steps 1-3, control plane = step 4."),
}


def explanation(key: str, arabic: bool) -> str:
    e = _EXPL.get(key)
    if not e:
        return ""
    steps, tip = (e[0], e[2]) if arabic else (e[1], e[3])
    head = "**شرح المخطط خطوة بخطوة:**" if arabic else "**Reading the diagram step by step:**"
    body = "\n".join(f"{i}. {t}" for i, t in enumerate(steps, 1))
    return f"{head}\n{body}\n\n{tip}"



# ---------------------------------------------------------------- reply post-processing
_BLOCK_RX = re.compile(r"```mermaid\s*([\s\S]*?)```", re.I)



def _sanitize_arabic_intro(text: str, arabic: bool, keys: List[str]) -> str:
    if not arabic or not text:
        return text
    has_ar = any("\u0600" <= ch <= "\u06ff" for ch in text)
    en_markers = ("Client sends", "Server responds", "sequence number", "handshake", "acknowledging")
    if (not has_ar) or any(m.lower() in text.lower() for m in en_markers):
        if "tcp_handshake" in keys:
            return (
                "1. يبدأ العميل بإرسال مقطع SYN برقم تسلسل ابتدائي x لطلب فتح الاتصال.\n"
                "2. يرد الخادم بمقطع SYN-ACK لتأكيد x (ack = x+1) وإرسال رقم تسلسله y.\n"
                "3. يرسل العميل ACK لتأكيد y (ack = y+1)، فما الذي يضمنه هذا الترتيب قبل إرسال البيانات؟"
            )
    return text

def finalize_reply(question: str, reply: str, arabic: bool) -> Tuple[str, str]:
    """Returns (reply_text_with_fixed_diagram, mermaid_code).
    * template match  -> verified diagram replaces whatever the model drew (or is appended)
    * otherwise       -> the model's own diagram is normalised; undrawable ones are removed
    """
    reply = reply or ""
    keys = pick_templates(question, 2)
    if keys:
        stripped = _BLOCK_RX.sub("", reply).rstrip()
        blocks = "".join(
            f"\n\n**{template_caption(k, arabic)}**\n```mermaid\n{template_code(k)}\n```\n\n{explanation(k, arabic)}"
            for k in keys)
        stripped = _sanitize_arabic_intro(stripped, arabic, keys)
        return f"{stripped}{blocks}", template_code(keys[0])

    last_code = ""

    def _sub(m):
        nonlocal last_code
        fixed = normalize(m.group(1))
        if fixed and is_drawable(fixed):
            last_code = fixed
            return "```mermaid\n" + fixed + "\n```"
        return ""

    out = _BLOCK_RX.sub(_sub, reply)
    return out.strip(), last_code
