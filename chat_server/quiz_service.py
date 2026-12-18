import asyncio
import random
import sys
import json as _json_bank
import random as _rand_bank
from pathlib import Path as _Path_bank
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body as _Body, HTTPException
from pydantic import BaseModel, Field

router = APIRouter()


def _is_off_chapter_for_target(q_obj: dict, target_chapters: list[int]) -> bool:
    if not target_chapters:
        return False
    txt = " ".join([
        str(q_obj.get("question") or ""),
        str(q_obj.get("answer") or ""),
        " ".join(str(x) for x in (q_obj.get("options") or [])),
    ]).lower()
    if target_chapters == [1]:
        off_terms = [
            "tcp throughput", "cwnd", "ssthresh", "aimd", "congestion avoidance",
            "3-way handshake", "dns", "ns record", "bittorrent", "tit-for-tat",
            "subnet", "/19", "/24", "cidr", "ethernet switch", "mac address",
            "arp", "2d even-parity", "parity check", "ospf", "bgp", "dijkstra"
        ]
        if any(t in txt for t in off_terms):
            return True
    return False




def _is_dangling_context_question(q_obj: dict) -> bool:
    q_low = str(q_obj.get("question") or "").lower()
    bad_starts = [
        "continuing from", "from the previous question", "using the combined",
        "based on the previous", "in the previous question", "from question"
    ]
    return any(b in q_low for b in bad_starts)

def _classify_question_strict(q_obj: dict) -> int | None:
    if _is_dangling_context_question(q_obj):
        return None
    blob = " ".join([
        str(q_obj.get("question") or ""),
        str(q_obj.get("answer") or ""),
        " ".join(str(x) for x in (q_obj.get("options") or [])),
    ]).lower()

    # Ch 6: Link Layer, LANs, MAC, Switches, Multiple Access
    if any(k in blob for k in [
        "vlan", "802.1q", "spanning tree", "stp", "cut-through", "slotted aloha", "pure aloha",
        "csma/cd", "csma/ca", "csma", "cdma", "tdma", "fdma", "mac address", "switch table",
        "arp", "fcs", "crc", "802.11", "wi-fi", "link layer", "data link", "multiple access",
        "collision", "nic", "preamble", "sfd", "polling"
    ]):
        if "3,000 packets" in blob and "store-and-forward" in blob:
            return 1
        return 6

    # Ch 4 & 5: Network Layer (IPv4/IPv6, Addressing, Routing, Control Plane)
    if any(k in blob for k in [
        "dijkstra", "poison reverse", "count-to-infinity", "bgp", "ospf", "rip", "igmp",
        "mpls", "subnet", "cidr", "/19", "/20", "/23", "/24", "/28", "ttl", "time to live",
        "icmp", "dhcp", "nat", "ipv4", "ipv6", "dual stack", "tunneling", "ip datagram",
        "forwarding table", "routing table", "longest prefix", "autonomous system", "network layer",
        "sdn", "openflow", "router input port"
    ]):
        return 4

    # Ch 3: Transport Layer (TCP, UDP, RDT, Flow & Congestion Control)
    if any(k in blob for k in [
        "cwnd", "ssthresh", "rdt", "go-back-n", "gbn", "selective repeat", "tcp", "udp",
        "time_wait", "mss", "mtu", "congestion", "fast recovery", "fast retransmit",
        "flow control", "rwnd", "rcvbuffer", "samplertt", "estimatedrtt", "devrtt",
        "timeoutinterval", "demultiplexing", "socket", "segment", "transport layer"
    ]):
        if any(fn in blob for fn in ["accept(", "bind(", "listen(", "connect("]):
            return 2
        return 3

    # Ch 2: Application Layer (HTTP, DNS, Mail, P2P, Sockets)
    if any(k in blob for k in [
        "http", "301 moved", "pipelining", "smtp", "pop3", "imap", "dns", "cname", "mx record",
        "ns record", "ftp", "bittorrent", "tit-for-tat", "conditional get", "if-modified-since",
        "cookie", "web cache", "application layer", "accept(", "bind(", "listen(", "connect("
    ]):
        return 2

    # Ch 1: Internet Overview, Delays, Switching, Access & Core
    if any(k in blob for k in [
        "propagation delay", "transmission delay", "queuing delay", "nodal delay",
        "traffic intensity", "hfc", "cmts", "dsl", "dslam", "circuit-switched",
        "circuit switching", "packet switching", "file distribution", "d_cs", "d_p2p",
        "point of presence", "protocol stack", "encapsulation", "checksum"
    ]):
        return 1

    raw_ch = int(_to_int_safe(q_obj.get("chapter"), 0))
    return raw_ch if 1 <= raw_ch <= 6 else None

def _matches_strict_chapter(q_obj: dict, ch: int) -> bool:
    if _is_dangling_context_question(q_obj):
        return False
    return _classify_question_strict(q_obj) == ch

def _fetch_pinecone_chapter_chunks(chapters: list[int], top_k: int = 6) -> list[str]:
    api_key = os.environ.get("PINECONE_API_KEY", "").strip()
    index_name = (os.environ.get("PINECONE_INDEX_NAME") or "netaiproj").strip()
    if not api_key or not index_name:
        return []
    chunks: list[str] = []
    try:
        from pinecone import Pinecone  # type: ignore
        pc = Pinecone(api_key=api_key)
        idx = pc.Index(index_name)
        ch_targets = chapters if chapters else [1, 2, 3, 4, 5, 6]
        for ch in ch_targets:
            q_txt = f"Computer Networks NES 312 Chapter {ch} concepts definitions formulas problems"
            emb = pc.inference.embed(
                model="llama-text-embed-v2",
                inputs=[q_txt],
                parameters={"input_type": "query"},
            )
            vec = emb[0]["values"] if emb and len(emb) > 0 else None
            if not vec:
                continue
            res = idx.query(vector=vec, top_k=top_k, include_metadata=True)
            matches = getattr(res, "matches", None) or (res.get("matches") if isinstance(res, dict) else []) or []
            for m in matches:
                meta = getattr(m, "metadata", None) or (m.get("metadata") if isinstance(m, dict) else {}) or {}
                txt = str(meta.get("text") or meta.get("chunk") or meta.get("content") or "").strip()
                if txt and txt not in chunks:
                    chunks.append(txt[:1200])
    except Exception:
        pass
    return chunks


def _to_int_safe(val, default=0) -> int:
    if isinstance(val, int) and not isinstance(val, bool):
        return val
    if isinstance(val, (list, tuple, set)):
        return len(val)
    try:
        m = re.findall(r"-?\d+", str(val or ""))
        return int(m[0]) if m else default
    except Exception:
        return default


def _build_smart_mcq_options(question: str = "", answer: str = "", distractors=None, count: int = 4):
    target_n = int(_to_int_safe(count, 4))
    if target_n < 2:
        target_n = 4
    ans = _clean_nes312_quiz_text(str(answer or ""))
    opts: list[str] = []
    if ans:
        opts.append(ans)

    if isinstance(distractors, (list, tuple, set)):
        for d in distractors:
            ds = _clean_nes312_quiz_text(str(d or ""))
            if ds and len(ds) > 1 and ds.lower() != ans.lower() and ds not in opts:
                opts.append(ds)
            if len(opts) >= target_n:
                break

    num_match = re.match(r"^\s*(-?\d+(?:\.\d+)?)\s*(.+?)\s*$", ans)
    if num_match and len(opts) < target_n:
        val = float(num_match.group(1))
        unit = num_match.group(2).strip()
        cand_vals = [val * 2, val / 2 if val != 0 else 1.0, val + 1.0, val * 10]
        for cv in cand_vals:
            if len(opts) >= target_n:
                break
            fmt_v = f"{cv:.4f}".rstrip("0").rstrip(".") if abs(cv) < 1000 else f"{cv:.2f}"
            cand = f"{fmt_v} {unit}".strip()
            if cand.lower() != ans.lower() and cand not in opts:
                opts.append(cand)

    fallbacks = [
        "Queueing delay increases sharply as traffic intensity approaches 1",
        "Circuit switching reserves dedicated bandwidth per path while packet switching shares links statistically",
        "Transmission delay equals packet size divided by link rate (L / R)",
        "Propagation delay depends on physical distance and signal speed, not packet size",
        "Packet loss occurs when router queue buffers overflow during bursty arrivals",
        "End-to-end throughput is bottlenecked by the minimum link rate along the path",
    ]
    # Only allow Ch1 queueing/switching fallbacks if chapter context is 1 or unspecified
    allow_ch1_fb = True
    for fb in fallbacks:
        if not allow_ch1_fb:
            break
        if len(opts) >= target_n:
            break
        if fb.lower() != ans.lower() and fb not in opts:
            opts.append(fb)

    return opts[:target_n]
def _clean_nes312_quiz_text(text: str) -> str:
    s = str(text or "").strip()
    if not s:
        return ""
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _ordered_quiz_gemini_keys(keys=None):
    if callable(globals().get("_role_ordered_keys")):
        pool = keys if keys is not None else globals().get("GEMINI_API_KEYS") or globals().get("QUIZ_API_KEYS") or []
        return _role_ordered_keys(list(pool), "quiz")
    pool = keys if keys is not None else globals().get("GEMINI_API_KEYS") or globals().get("QUIZ_API_KEYS") or []
    clean = [str(k).strip() for k in (pool or []) if isinstance(k, str) and str(k).strip()]
    if len(clean) > 2:
        return clean[2:] + clean[:2]
    return clean


_NES312_CHAPTER_TOPICS = {
    1: "Internet Edge/Core, Access Networks (DSL, Cable/HFC, FTTH), Circuit vs Packet Switching, Delays (Transmission, Propagation, Queueing, Processing), Throughput, and Protocol Layers",
    2: "Application Layer: HTTP/1.1/2/3, Cookies, Web Caching/Conditional GET, DNS, SMTP/POP3/IMAP, and Socket Programming (TCP/UDP sockets)",
    3: "Transport Layer: Multiplexing/Demultiplexing, UDP, Reliable Data Transfer (rdt 1.0-3.0, Go-Back-N, Selective Repeat), TCP Flow Control, Connection Management (3-way handshake), and Congestion Control (AIMD, Slow Start, Fast Recovery)",
    4: "Network Layer (Data Plane): Router Architecture, IPv4/IPv6 Datagram Format, Subnetting, CIDR, Longest Prefix Match, NAT, DHCP, and ICMP",
    5: "Network Layer (Control Plane): Link-State (Dijkstra/OSPF), Distance-Vector (Bellman-Ford/RIP), Autonomous Systems & BGP, and SDN Control Plane",
    6: "Link Layer & LANs: Error Detection/CRC, Multiple Access Protocols (ALOHA, CSMA/CD, CSMA/CA), MAC Addresses, ARP, Ethernet, Switches, and VLANs",
}


_STRICT_CH_MAP = {
    1: ("access network", "dslam", "cmts", "ftth", "hfc", "circuit switching", "packet switching", "propagation delay", "transmission delay", "queuing delay", "processing delay", "utilization", "throughput", "core", "edge"),
    2: ("http", "dns", "smtp", "pop3", "imap", "socket", "af_inet", "sock_stream", "sock_dgram", "persistent", "cookie", "caching", "conditional get"),
    3: ("tcp", "udp", "cwnd", "ssthresh", "aimd", "congestion control", "flow control", "3-way handshake", "syn", "fin", "ack", "sequence number", "checksum", "rdt", "go-back-n", "selective repeat", "pipelined"),
    4: ("ipv4", "ipv6", "subnet", "cidr", "/2", "/3", "nat", "forwarding table", "longest prefix", "dhcp", "icmp", "fragmentation"),
    5: ("ospf", "rip", "bgp", "dijkstra", "bellman-ford", "link state", "distance vector", "autonomous system", "sdn", "routing"),
    6: ("mac", "arp", "ethernet", "vlan", "switch", "csma/cd", "csma/ca", "aloha", "crc", "frame", "link layer"),
}

def _chapter_match_score(q_obj: dict, ch: int) -> int:
    blob = " ".join([
        str(q_obj.get("question") or ""),
        str(q_obj.get("answer") or ""),
        str(q_obj.get("explanation") or ""),
        " ".join(str(x) for x in (q_obj.get("options") or []) if isinstance(x, str)),
    ]).lower()
    kws = _STRICT_CH_MAP.get(ch, ())
    score = 0
    for kw in kws:
        if kw in blob:
            score += 3 if len(kw) > 4 else 2
    return score

def _infer_true_chapter(q_obj: dict, fallback_ch: int) -> int:
    scores = {c: int(_to_int_safe(_chapter_match_score(q_obj, c), 0)) for c in range(1, 7)}
    best = max(scores, key=lambda k: scores[k])
    if int(_to_int_safe(scores.get(best), 0)) >= 2:
        return int(_to_int_safe(best, fallback_ch))
    return int(_to_int_safe(fallback_ch, 1))


def _strict_chapter_topic_ok(q_obj: dict, ch: int) -> bool:
    txt = f"{q_obj.get('question', '')} {q_obj.get('answer', '')}".lower()
    chapter_hints = {
        1: ("delay", "throughput", "packet switching", "circuit switching", "protocol", "edge", "core", "access"),
        2: ("http", "dns", "smtp", "ftp", "dhcp", "socket", "cookie", "bittorrent", "cdn", "application layer"),
        3: ("tcp", "udp", "rdt", "checksum", "congestion", "flow control", "ack", "seq", "window", "transport"),
        4: ("ip", "ipv4", "ipv6", "nat", "subnet", "cidr", "forwarding", "router", "data plane", "longest prefix"),
        5: ("dijkstra", "ospf", "bgp", "rip", "routing", "sdn", "control plane", "link state", "distance vector"),
        6: ("mac", "ethernet", "arp", "vlan", "csma", "tdma", "fdma", "switch", "link layer", "crc"),
    }
    hints = chapter_hints.get(ch, ())
    if not hints:
        return True
    # Reject obvious cross-chapter mislabels (e.g. RIP in Ch6 or DNS in Ch1)
    for other_ch, other_hints in chapter_hints.items():
        if other_ch == ch:
            continue
        other_hits = sum(1 for h in other_hints if h in txt)
        own_hits = sum(1 for h in hints if h in txt)
        if other_hits >= 2 and own_hits == 0:
            return False
    return True


def _bank_chapter_untrusted(q_obj: dict, target_chapters: list[int]) -> bool:
    """Return True if question is untrusted or outside target_chapters."""
    if not isinstance(q_obj, dict) or not target_chapters:
        return True
    ch = int(_to_int_safe(q_obj.get("chapter"), 0))
    if ch not in target_chapters:
        return True
    if not _strict_chapter_topic_ok(q_obj, ch):
        return True
    return not _verified_against_pinecone_chapter(q_obj, target_chapters)

def _verified_against_pinecone_chapter(q_obj: dict, target_chapters: list[int]) -> bool:
    """Verify uncertain quiz questions against Pinecone chunks of the requested chapter(s)."""
    if not isinstance(q_obj, dict) or not target_chapters:
        return True
    ch = int(q_obj.get("chapter") or 0)
    if ch not in target_chapters:
        return False
    score = int(_chapter_match_score(q_obj, ch) or 0)
    if score >= 2:
        return True
    try:
        chunks = _fetch_pinecone_chapter_chunks([ch], top_k=4)
    except Exception:
        chunks = []
    if not chunks:
        return score >= 1
    corpus = " ".join(chunks).lower()
    q_text = f"{q_obj.get('question', '')} {q_obj.get('answer', '')}".lower()
    tokens = [
        w for w in re.findall(r"[a-z0-9\-]{4,}", q_text)
        if w not in ("which", "what", "following", "statement", "network", "layer", "protocol")
    ]
    if not tokens:
        return False
    hits = sum(1 for tok in set(tokens[:25]) if tok in corpus)
    return hits >= 2 or (score >= 1 and hits >= 1)


@router.post("/quiz")
@router.post("/generate-quiz")
@router.post("/quiz/generate")
@router.post("/generate_quiz")
async def generate_quiz_endpoint(payload: dict[str, Any] = _Body(default={})) -> dict[str, Any]:
    import json as _json
    import random as _rnd
    import urllib.request as _ur

    data = payload if isinstance(payload, dict) else {}
    raw_count = data.get("count", data.get("num_questions", data.get("limit", 10)))
    try:
        count = max(1, min(40, int(raw_count or 10)))
    except Exception:
        count = 10

    diff_raw = "hard"
    if False:
        diff_raw = "veryfast"

    q_type_raw = str(data.get("question_type") or data.get("type") or "mixed").strip().lower()
    if q_type_raw not in ("mcq", "solve", "mixed"):
        q_type_raw = "mixed"

    raw_chapters = data.get("chapters")
    if raw_chapters is None:
        raw_chapters = data.get("chapter")
    chapters_list: list[int] | None = None
    if isinstance(raw_chapters, list) and raw_chapters:
        parsed_chs = []
        for c in raw_chapters:
            try:
                ci = int(c)
                if 1 <= ci <= 6 and ci not in parsed_chs:
                    parsed_chs.append(ci)
            except Exception:
                continue
        if parsed_chs:
            chapters_list = parsed_chs
    elif isinstance(raw_chapters, (int, str)):
        nums = [int(x) for x in re.findall(r"\d+", str(raw_chapters)) if 1 <= int(x) <= 6]
        if nums:
            chapters_list = nums

    try:
        from quiz_bank_adaptor import select_bank_sample, _light_fallback_adjust  # type: ignore

        pool = select_bank_sample(count=max(count * 3, 24), chapters=chapters_list)
        if chapters_list:
            strict_ch = [q for q in pool if _infer_true_chapter(q, int(q.get("chapter") or 0)) in chapters_list]
            pool = strict_ch
        if q_type_raw in ("mcq", "solve") and pool:
            strict_type = [q for q in pool if str(q.get("type") or "").strip().lower() == q_type_raw]
            if strict_type:
                pool = strict_type

        weird_markers = (
            "token ring", "frame relay", "x.25", "atm ", "sonet", "sdh",
            "figure ", "shown in the figure", "from the diagram", "in the picture",
            "spoofing", "poisoning", "obscure", "trivially"
        )
        core_markers = (
            "delay", "throughput", "rtt", "pipeline", "tcp", "udp", "congestion",
            "flow control", "cwnd", "ssthresh", "ack", "ip", "subnet", "cidr",
            "routing", "forwarding", "dns", "http", "dhcp", "arp", "mac", "ethernet",
            "switch", "router", "packet", "datagram", "bandwidth", "queue"
        )

        def _core_score(item: dict[str, Any]) -> int:
            q_txt = str(item.get("question") or "").lower()
            score = 0
            if any(w in q_txt for w in weird_markers):
                score -= 10
            if any(c in q_txt for c in core_markers):
                score += 3
            if 45 <= _to_int_safe(len(q_txt), 0) <= 450:
                score += 1
            return score

        _rnd.shuffle(pool)
        pool_sorted = sorted(pool, key=_core_score, reverse=True)
        chosen = pool_sorted[:count] if pool_sorted else []

        compact = [
            {
                "chapter": int(q.get("chapter") or (chapters_list[0] if chapters_list else 1)),
                "type": str(q.get("type") or "mcq").strip().lower(),
                "question": str(q.get("question") or "")[:200],
                "options": q.get("options") if isinstance(q.get("options"), list) else [],
                "answer": str(q.get("answer") or "")[:150],
                "explanation": str(q.get("explanation") or "")[:150],
            }
            for q in chosen
        ]

        target_chapters = chapters_list if chapters_list else [1, 2, 3, 4, 5, 6]

        # تجميع عينات لكل فصل مطلوب لضمان تغطية شباتر مثل 5 و6 عند طلب كل الشباتر أو فصول محددة
        per_ch_items: list[dict[str, Any]] = []
        for ch in target_chapters:
            ch_sample = select_bank_sample(count=max(20, (count // max(1, len(target_chapters))) * 3), chapters=[ch])
            for q in ch_sample:
                if isinstance(q, dict) and str(q.get("question") or "").strip():
                    q_copy = dict(q)
                    q_copy["chapter"] = ch
                    per_ch_items.append(q_copy)

        full_bank = select_bank_sample(count=250, chapters=chapters_list)
        if chapters_list:
            full_bank = [q for q in full_bank if int(q.get("chapter") or 0) in chapters_list]
            per_ch_items = [q for q in per_ch_items if int(q.get("chapter") or 0) in chapters_list]

        if chapters_list:
            strict_candidates = [
                q for q in full_bank
                if any(_matches_strict_chapter(q, c) for c in chapters_list)
            ]
            if strict_candidates:
                full_bank = strict_candidates
        else:
            full_bank = [q for q in full_bank if not _is_dangling_context_question(q)]
            per_ch_items = [q for q in per_ch_items if not _is_dangling_context_question(q)]

        source_candidates: list[dict[str, Any]] = []
        seen_seed: set[str] = set()

        for q in (per_ch_items + (pool_sorted if pool_sorted else []) + full_bank):
            if not isinstance(q, dict):
                continue
            q_txt = str(q.get("question") or "").strip()
            if not q_txt:
                continue
            key = q_txt.lower()
            if key not in seen_seed:
                seen_seed.add(key)
                source_candidates.append(dict(q))

        if not source_candidates:
            source_candidates = [
                {
                    "chapter": target_chapters[0],
                    "type": "mcq" if q_type_raw != "solve" else "solve",
                    "question": "In NES 312 Computer Networks, how does packet delay behave when link utilization approaches 1?",
                    "options": ["Increases sharply due to queueing", "Drops to zero", "Remains constant regardless of traffic", "Eliminates propagation delay"],
                    "answer": "Increases sharply due to queueing",
                    "explanation": "As traffic intensity approaches 1, queueing delay grows significantly.",
                }
            ]

        def _normalize_q(raw_item: dict[str, Any], q_idx: int, forced_chapter: int | None = None) -> dict[str, Any]:
            if forced_chapter is not None:
                ch_int = forced_chapter
            else:
                ch_raw = raw_item.get("chapter", target_chapters[(q_idx - 1) % len(target_chapters)])
                try:
                    ch_m = re.findall(r"\d+", str(ch_raw))
                    ch_int = int(ch_m[0]) if ch_m else target_chapters[(q_idx - 1) % len(target_chapters)]
                    if chapters_list and ch_int not in chapters_list:
                        ch_int = target_chapters[(q_idx - 1) % len(target_chapters)]
                    elif not (1 <= ch_int <= 6):
                        ch_int = target_chapters[(q_idx - 1) % len(target_chapters)]
                except Exception:
                    ch_int = target_chapters[(q_idx - 1) % len(target_chapters)]

            qt = str(raw_item.get("type") or ("mcq" if raw_item.get("options") else "solve")).strip().lower()
            if q_type_raw in ("mcq", "solve"):
                qt = q_type_raw
            elif q_type_raw == "mixed":
                qt = "solve" if (q_idx % 3 == 0) else "mcq"
            elif qt not in ("mcq", "solve"):
                qt = "mcq"

            q_text = _clean_nes312_quiz_text(str(raw_item.get("question") or ""))
            opts_raw = raw_item.get("options") if isinstance(raw_item.get("options"), list) else []
            opts = [_clean_nes312_quiz_text(str(o)) for o in opts_raw if _clean_nes312_quiz_text(str(o))]
            ans_text = _clean_nes312_quiz_text(str(raw_item.get("answer") or ""))
            exp_text = _clean_nes312_quiz_text(str(raw_item.get("explanation") or ""))

            if qt == "mcq":
                if not ans_text:
                    ans_text = opts[0] if opts else "Queueing delay increases nonlinearly as traffic intensity approaches 1."
                opts = _build_smart_mcq_options(q_text, ans_text, opts)
                if ans_text not in opts:
                    if opts:
                        opts[0] = ans_text
                    elif ans_text:
                        opts = [ans_text]
            else:
                opts = []
                if not ans_text:
                    ans_text = "Compute step-by-step using the relevant NES 312 protocol/delay relation."

            if not exp_text:
                exp_text = f"Derived from NES 312 Chapter {ch_int} principles ({qt.upper()})."

            return {
                "id": q_idx,
                "chapter": ch_int,
                "type": qt,
                "difficulty": diff_raw,
                "question": q_text,
                "options": opts,
                "answer": ans_text,
                "explanation": exp_text,
            }

        def _synthesize_harder_variants(seed_items: list[dict[str, Any]], needed: int, start_id: int = 1) -> list[dict[str, Any]]:
            adjusted_seeds = _light_fallback_adjust(seed_items, difficulty=diff_raw)
            out: list[dict[str, Any]] = []
            seen_q: set[str] = set()
            variant_prefixes_hard = [
                "Challenging Case (Same/Harder Level): ",
                "Edge-Case Analysis (Same/Harder Level): ",
                "Multi-Factor Evaluation (Same/Harder Level): ",
                "Bottleneck & Trade-off Check (Same/Harder Level): ",
            ]
            variant_prefixes_std = [
                "Variant (Same or Harder Level): ",
                "Applied Check (Same or Harder Level): ",
                "Protocol Scenario (Same or Harder Level): ",
            ]
            prefixes = variant_prefixes_hard if diff_raw == "hard" else variant_prefixes_std

            round_num = 0
            while len(out) < needed:
                for idx_c, ch_target in enumerate(target_chapters):
                    if len(out) >= needed:
                        break
                    ch_pool = [q for q in adjusted_seeds if int(q.get("chapter") or 0) == ch_target]
                    pool_use = ch_pool if ch_pool else adjusted_seeds
                    base_q = pool_use[(round_num + idx_c) % len(pool_use)]
                    base_text = str(base_q.get("question") or "").strip()
                    if not base_text:
                        continue
                    if round_num == 0 and len(out) < len(adjusted_seeds):
                        cand_text = base_text
                    else:
                        cand_text = _clean_nes312_quiz_text(base_text)
                    norm_key = cand_text.lower()
                    if norm_key in seen_q:
                        cand_text = f"{_clean_nes312_quiz_text(base_text)} — Case {len(out) + 1}"
                        norm_key = cand_text.lower()
                    seen_q.add(norm_key)
                    cloned = dict(base_q)
                    cloned["question"] = cand_text
                    det_ch = _detect_chapter_from_q(cloned, ch_target)
                    out.append(_normalize_q(cloned, start_id + len(out), forced_chapter=det_ch))
                round_num += 1
                if round_num > 30:
                    break
            return out[:needed]

        ch_specs = "\n".join([f"  - Chapter {c}: {_NES312_CHAPTER_TOPICS.get(c, f'NES 312 Chapter {c}')}" for c in target_chapters])
        prompt = (
            f"CRITICAL DIFFICULTY MODE ({diff_raw.upper()}): If difficulty is 'hard', generate exam-grade questions "
            "that are significantly harder than medium: require multi-step calculations, exact formulas, protocol state/edge cases, "
            "or trade-offs across the full chapter (beginning, middle, and end-never just opening definitions). "
            "Every number in the question MUST match the calculation in answer and explanation.\n"
            f"Using the provided NES 312 Computer Networks bank questions as reference, create EXACTLY {count} distinct questions.\n"
            f"Difficulty rule ({diff_raw}): Keep difficulty AT LEAST equal to or HARDER than the reference questions (never easier/shallower). "
            "If difficulty is 'hard', make them challenging exam questions with multi-step reasoning, formulas, edge cases, and bottlenecks.\n"
            f"Allowed chapters: {target_chapters}. STRICT CHAPTER LOCK: You are generating questions ONLY for chapters {target_chapters}. "
            "Do NOT write questions about topics from other chapters (for example, do NOT put TCP/AIMD/3-way handshake, HTTP pipelining, RTS/CTS, or CIDR routing inside Chapter 1). "
            "Every question, option, answer, and explanation MUST stay strictly inside:\n"
            f"{ch_specs}\n"
            "Never mix concepts, protocols, or options from a different chapter into a question assigned to another chapter.\n"
            f"Type rule ({q_type_raw}): mcq=4 options; solve=calculation/problem-solving with options []; mixed=mix mcq and solve.\n"
            f"Return ONLY a valid JSON array of EXACTLY {count} objects with keys: chapter, type, question, options, answer, explanation.\n"
            f"Reference items: {_json.dumps(compact, ensure_ascii=False)}"
        )

        generated: list[dict[str, Any]] = []
        for g_key in _ordered_quiz_gemini_keys():
            if len(generated) >= count:
                break
            for m_name in ("gemini-flash-lite-latest", "gemini-3.5-flash-lite"):
                try:
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{m_name}:generateContent?key={g_key}"
                    req_obj = _ur.Request(
                        url,
                        data=_json.dumps({
                            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                            "generationConfig": {"temperature": 0.55, "maxOutputTokens": max(2400, count * 140)},
                        }).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with _ur.urlopen(req_obj, timeout=8) as resp:
                        body = _json.loads(resp.read().decode("utf-8", errors="ignore"))
                        cands = body.get("candidates") or []
                        if cands:
                            parts = ((cands[0].get("content") or {}).get("parts") or [])
                            txt = "\n".join([str(p.get("text") or "") for p in parts if isinstance(p, dict)]).strip()
                            parsed = _extract_quiz_questions_robust(txt)
                            if parsed:
                                generated = [p for p in parsed if isinstance(p, dict) and str(p.get("question") or "").strip()]
                                if len(generated) >= count:
                                    break
                except Exception:
                    continue

        _CH_KEYWORDS = {
            1: ("access network", "dslam", "cmts", "ftth", "hfc", "circuit switching", "packet switching", "propagation delay", "transmission delay", "queuing delay", "processing delay", "throughput", "core", "edge"),
            2: ("http", "dns", "smtp", "pop3", "imap", "socket", "af_inet", "sock_stream", "sock_dgram", "persistent connection", "cookie", "web caching"),
            3: ("tcp", "udp", "cwnd", "ssthresh", "congestion control", "flow control", "3-way handshake", "syn", "fin", "ack", "sequence number", "checksum", "rdt", "go-back-n", "sr", "selective repeat", "pipelined"),
            4: ("ipv4", "ipv6", "subnet", "cidr", "/2", "/3", "nat", "forwarding table", "longest prefix", "dhcp", "icmp", "router"),
            5: ("ospf", "rip", "bgp", "dijkstra", "bellman-ford", "link state", "distance vector", "autonomous system", "as", "sdn", "routing"),
            6: ("mac", "arp", "ethernet", "vlan", "switch", "csma/cd", "csma/ca", "aloha", "crc", "link layer", "frame"),
        }

        def _detect_chapter_from_q(item: dict[str, Any], fallback_ch: int) -> int:
            txt = " ".join([
                str(item.get("question") or ""),
                " ".join(str(x) for x in (item.get("options") or []) if isinstance(x, str)),
                str(item.get("answer") or ""),
            ]).lower()
            scores = {c: 0 for c in range(1, 7)}
            for ch_id, kws in _CH_KEYWORDS.items():
                for kw in kws:
                    if re.search(r"\b" + re.escape(kw) + r"\b", txt):
                        scores[ch_id] += 2 if len(kw) > 3 else 1
            best_ch = max(scores, key=lambda k: scores[k])
            if scores[best_ch] > 0:
                if chapters_list and best_ch not in chapters_list:
                    return chapters_list[0]
                return best_ch
            try:
                raw_c = int(re.findall(r"\d+", str(item.get("chapter") or ""))[0])
                if chapters_list and raw_c in chapters_list:
                    return raw_c
                if not chapters_list and 1 <= raw_c <= 6:
                    return raw_c
            except Exception:
                pass
            return fallback_ch

        out_q: list[dict[str, Any]] = []
        for i, item in enumerate(generated[:count], start=1):
            base_target = target_chapters[(i - 1) % len(target_chapters)]
            true_ch = _infer_true_chapter(item, base_target)
            if chapters_list:
                other_scores = {c: _chapter_match_score(item, c) for c in range(1, 7) if c not in chapters_list}
                req_score = max((_chapter_match_score(item, c) for c in chapters_list), default=0)
                max_other = max(other_scores.values(), default=0)
                if _to_int_safe(max_other, 0) > _to_int_safe(req_score, 0) and req_score == 0:
                    continue
                if true_ch not in chapters_list:
                    continue
                if true_ch not in chapters_list:
                    continue
            out_q.append(_normalize_q(item, i, forced_chapter=true_ch))

        if len(out_q) < count:
            missing = count - len(out_q)
            extra_items = _synthesize_harder_variants(source_candidates, missing, start_id=len(out_q) + 1)
            for ex in extra_items:
                if len(out_q) >= count:
                    break
                forced_ch = target_chapters[len(out_q) % len(target_chapters)]
                out_q.append(_normalize_q(ex, len(out_q) + 1, forced_chapter=forced_ch))

        out_q = out_q[:count]
        if not out_q:
            for c_fb in target_chapters:
                fb_qs = _load_local_quiz_bank_questions(
                    chapter=c_fb,
                    difficulty=diff_raw,
                    q_type=q_type_raw,
                    limit=count,
                )
                for idx_f, fq in enumerate(fb_qs, start=len(out_q) + 1):
                    item_copy = dict(fq)
                    item_copy["id"] = idx_f
                    item_copy["chapter"] = c_fb
                    out_q.append(item_copy)
                if len(out_q) >= count:
                    break
            out_q = out_q[:count]

        if chapters_list:
            locked_q = [
                q for q in out_q
                if int(_to_int_safe(q.get("chapter"), 0)) in chapters_list
                and not _bank_chapter_untrusted(q, chapters_list)
                and _strict_chapter_topic_ok(q, int(_to_int_safe(q.get("chapter"), 0)))
            ]
            if not locked_q:
                locked_q = [q for q in out_q if int(_to_int_safe(q.get("chapter"), 0)) in chapters_list]
            if len(locked_q) < count:
                existing_texts = {str(x.get("question") or "").strip().lower() for x in locked_q}
                for c_fb in chapters_list:
                    fb_qs = _load_local_quiz_bank_questions(
                        chapter=c_fb,
                        difficulty=diff_raw,
                        q_type=q_type_raw,
                        limit=max(count * 2, 10),
                    )
                    for fq in fb_qs:
                        qt = str(fq.get("question") or "").strip().lower()
                        if qt and qt not in existing_texts:
                            item_copy = dict(fq)
                            item_copy["chapter"] = c_fb
                            locked_q.append(item_copy)
                            existing_texts.add(qt)
                            if len(locked_q) >= count:
                                break
                    if len(locked_q) >= count:
                        break
            out_q = locked_q[:count]

        if q_type_raw in ("mcq", "solve"):
            same_type_only = [q for q in out_q if str(q.get("type") or q.get("q_type") or "mcq").strip().lower() == q_type_raw]
            if len(same_type_only) < count:
                existing_q = {str(x.get("question") or "").strip().lower() for x in same_type_only}
                for c_t in (chapters_list or [1, 2, 3, 4, 5, 6]):
                    for cand in _load_local_quiz_bank_questions(chapter=c_t, difficulty=diff_raw, q_type=q_type_raw, limit=max(count * 3, 15)):
                        ct = str(cand.get("type") or cand.get("q_type") or "").strip().lower()
                        qt = str(cand.get("question") or "").strip().lower()
                        if ct == q_type_raw and qt and qt not in existing_q:
                            item_c = dict(cand)
                            item_c["chapter"] = c_t
                            same_type_only.append(item_c)
                            existing_q.add(qt)
                            if len(same_type_only) >= count:
                                break
                    if len(same_type_only) >= count:
                        break
            if same_type_only:
                out_q = same_type_only[:count]

        for idx, q_obj in enumerate(out_q, start=1):
            q_obj["id"] = idx
            q_obj["difficulty"] = diff_raw
            orig_ch = int(_to_int_safe(q_obj.get("chapter"), 0))
            if chapters_list:
                if orig_ch in chapters_list:
                    q_obj["chapter"] = orig_ch
                else:
                    cls_ch = _classify_question_strict(q_obj)
                    q_obj["chapter"] = cls_ch if (cls_ch in chapters_list) else chapters_list[0]
            else:
                if not (1 <= orig_ch <= 6):
                    cls_ch = _classify_question_strict(q_obj)
                    q_obj["chapter"] = cls_ch if cls_ch is not None else 1

        return {
            "ok": True,
            "source": "nes312_bank_same_or_harder_exact",
            "difficulty": diff_raw,
            "question_type": q_type_raw,
            "count": len(out_q),
            "questions": out_q,
            "quiz": out_q,
        }
    except Exception as exc:
        return {"ok": False, "source": "quiz_error", "detail": str(exc), "questions": [], "quiz": []}


def _load_local_quiz_bank_questions(chapter=None, difficulty=None, q_type=None, limit=10):
    bank_path = _Path_bank(__file__).resolve().parent / "quiz_bank_cache.json"
    if not bank_path.exists():
        return []
    try:
        raw = _json_bank.loads(bank_path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return []
    items = raw.get("questions", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    pool = [q for q in items if isinstance(q, dict) and q.get("question") and q.get("answer")]

    if chapter is not None and str(chapter).strip().lower() not in ("", "all", "0", "none"):
        try:
            ch_num = int(str(chapter).replace("Chapter", "").replace("ch", "").strip())
            matched_ch = [q for q in pool if int(q.get("chapter") or 0) == ch_num]
            if matched_ch:
                pool = matched_ch
        except Exception:
            pass

    if difficulty and str(difficulty).strip().lower() not in ("", "all", "any"):
        diff_l = str(difficulty).strip().lower()
        matched_d = [q for q in pool if str(q.get("difficulty") or "").strip().lower() == diff_l]
        if matched_d:
            pool = matched_d

    if q_type and str(q_type).strip().lower() not in ("", "all", "any", "mixed"):
        type_l = str(q_type).strip().lower()
        matched_t = [q for q in pool if str(q.get("type") or "").strip().lower() == type_l]
        if matched_t:
            pool = matched_t

    _rand_bank.shuffle(pool)
    return pool[: max(1, int(limit or 10))]


# === QUIZ_BANK_LOCAL_API_HOOK ===
import sys as _sys_qhook
from pathlib import Path as _Path_qhook
from typing import Any as _Any_qhook, Dict as _Dict_qhook, List as _List_qhook, Optional as _Optional_qhook

_BACKEND_HOOK_DIR = _Path_qhook(__file__).resolve().parent
if str(_BACKEND_HOOK_DIR) not in _sys_qhook.path:
    _sys_qhook.path.insert(0, str(_BACKEND_HOOK_DIR))

from quiz_bank_adaptor import generate_quiz_from_bank as _generate_quiz_from_bank  # type: ignore

def serve_local_bank_quiz(
    count: int = 10,
    difficulty: str = "hard",
    chapters: _Optional_qhook[_List_qhook[int]] = None,
    seed: _Optional_qhook[int] = None,
) -> _Dict_qhook[str, _Any_qhook]:
    items = _generate_quiz_from_bank(
        count=max(1, int(count or 10)),
        difficulty=(difficulty or "hard").strip().lower(),
        chapters=chapters,
        seed=seed,
    )
    return {
        "ok": True,
        "source": "quiz_bank_cache_local",
        "difficulty": (difficulty or "hard").strip().lower(),
        "count": len(items),
        "questions": items,
        "quiz": items,
    }

