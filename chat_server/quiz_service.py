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

from common_keys import _ordered_quiz_gemini_keys

_NES312_CHAPTER_TOPICS: dict[int, str] = {
    1: "Chapter 1 - Computer Networks & Internet: network edge/core, circuit vs packet switching, delay (transmission/propagation/queuing/processing), throughput, protocol layers & encapsulation.",
    2: "Chapter 2 - Application Layer: HTTP/1.1/2/3, persistent vs non-persistent connections, DNS hierarchy/iterative vs recursive queries/records, socket programming.",
    3: "Chapter 3 - Transport Layer: multiplexing/demultiplexing, UDP checksum/header, TCP reliability, Seq/Ack numbers, RTT & timeout estimation, flow control, congestion control (AIMD/slow start/fast recovery).",
    4: "Chapter 4 - Network Layer (Data Plane): IPv4 header/fragmentation, CIDR/subnetting/VLSM, longest-prefix matching forwarding table, IPv6 addressing/transition, NAT.",
    5: "Chapter 5 - Network Layer (Control Plane & Routing): Link-State (Dijkstra/OSPF), Distance-Vector (Bellman-Ford/RIP/count-to-infinity), intra-AS vs inter-AS routing (BGP), SDN control/data plane.",
    6: "Chapter 6 - Link Layer & LANs: error detection/CRC, multiple access (ALOHA/CSMA/CD/CSMA/CA/TDMA/FDMA), ARP, Ethernet frames, switches vs routers, VLANs.",
}


def _build_nes312_chapter_slots(count: int, chapters_pool: list[int]) -> list[int]:
    pool = chapters_pool if chapters_pool else [1, 2, 3, 4, 5, 6]
    rng = random.Random()
    shuffled = list(pool)
    rng.shuffle(shuffled)

    if count == 5 and len(shuffled) >= 5:
        slots = list(shuffled[:5])
        rng.shuffle(slots)
        return slots

    if count == 10:
        # 1 from each of the 6 chapters + 4 distributed across chapters
        slots = list(shuffled[:6])
        while len(slots) < 10:
            slots.append(rng.choice(shuffled))
        rng.shuffle(slots)
        return slots[:10]

    if count == 20:
        # 2 from each of the 6 chapters + 8 distributed across chapters
        slots = []
        for ch in shuffled[:6]:
            slots.extend([ch, ch])
        while len(slots) < 20:
            slots.append(rng.choice(shuffled))
        rng.shuffle(slots)
        return slots[:20]

    if count == 30:
        # 5 from each of the 6 chapters = 30
        slots = []
        for ch in shuffled[:6]:
            slots.extend([ch] * 5)
        rng.shuffle(slots)
        return slots[:30]

    slots = []
    for ch in shuffled:
        if len(slots) < count:
            slots.append(ch)
    while len(slots) < count:
        slots.append(rng.choice(shuffled))
    rng.shuffle(slots)
    return slots[:count]



_NOISE_PREFIX_RE = re.compile(
    r"^(?:Variant|Applied Check|Protocol Scenario|Challenging Case|Edge-Case Analysis|Multi-Factor Evaluation|Bottleneck\s*&\s*Trade-off Check)\s*(?:\([^)]*\))?\s*:\s*",
    re.IGNORECASE,
)
_NOISE_SUFFIX_RE = re.compile(
    r"(?:\s*\[Ch\.?\s*\d+\s*#\d+\]|\s*\(Set\s*\d+\))+$",
    re.IGNORECASE,
)

def _clean_nes312_quiz_text(text: str) -> str:
    s = str(text or "").strip()
    if not s:
        return ""
    prev = None
    while prev != s:
        prev = s
        s = _NOISE_PREFIX_RE.sub("", s).strip()
        s = _NOISE_SUFFIX_RE.sub("", s).strip()
    s = re.sub(r"\s+", " ", s).strip()
    return s



def _build_smart_mcq_options(question_text: str, answer_text: str, raw_options: list[str]) -> list[str]:
    ans = _clean_nes312_quiz_text(answer_text)
    q_low = (question_text or "").lower()

    cleaned_raw: list[str] = []
    for opt in (raw_options or []):
        co = _clean_nes312_quiz_text(str(opt or ""))
        if co and co not in cleaned_raw:
            cleaned_raw.append(co)

    distractors: list[str] = []
    if any(k in q_low for k in ("cwnd", "ssthresh", "mss", "rtt", "window", "throughput", "delay", "queue", "hop", "prefix", "/2", "/3")):
        distractors = [
            "Doubles every RTT regardless of packet loss or buffer overflow.",
            "Remains fixed at 1 segment regardless of link bandwidth or RTT.",
            "Drops to zero after every successful ACK without retransmission.",
        ]
    elif any(k in q_low for k in ("tcp", "udp", "ack", "syn", "fin", "congestion", "flow control")):
        distractors = [
            "UDP guarantees ordered delivery and congestion window halving on loss.",
            "TCP disables sequence numbers and flow control when buffers are full.",
            "ACK numbers always echo the sender's physical MAC address.",
        ]
    elif any(k in q_low for k in ("dns", "http", "dhcp", "arp", "mac", "ip", "cidr", "subnet", "routing", "ospf", "rip", "bgp", "vlan")):
        distractors = [
            "ARP resolves domain names into public IPv6 prefixes across autonomous systems.",
            "Switches forward frames by modifying IP TTL values at Layer 3.",
            "RIP uses link bandwidth in Mbps as its metric with infinity set at 64.",
        ]
    else:
        distractors = [
            "It eliminates queuing and propagation delays across all network links.",
            "It operates exclusively at Layer 1 without parsing protocol headers.",
            "It replaces routing and transport reliability with static cable length.",
        ]

    ordered: list[str] = []
    if ans:
        ordered.append(ans)
    for item in cleaned_raw + distractors:
        if item and item not in ordered:
            ordered.append(item)
        if len(ordered) == 4:
            break

    while len(ordered) < 4:
        ordered.append(f"None of the above networking mechanisms ({len(ordered)}).")

    return ordered[:4]


def _extract_quiz_questions_robust(raw_text: str) -> list[dict[str, Any]]:
    if not raw_text or not isinstance(raw_text, str):
        return []
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict) and isinstance(parsed.get("questions"), list):
            return [x for x in parsed["questions"] if isinstance(x, dict) and x.get("question")]
        if isinstance(parsed, list):
            return [x for x in parsed if isinstance(x, dict) and x.get("question")]
    except Exception:
        pass

    # Salvage complete JSON objects inside the output even if truncated at the end
    objects: list[dict[str, Any]] = []
    start_idx: int | None = None
    depth = 0
    in_str = False
    escape = False
    for idx, ch in enumerate(cleaned):
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start_idx = idx
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start_idx is not None:
                    snippet = cleaned[start_idx : idx + 1]
                    try:
                        obj = json.loads(snippet)
                        if isinstance(obj, dict) and obj.get("question"):
                            objects.append(obj)
                    except Exception:
                        pass
                    start_idx = None
    return objects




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

    diff_raw = str(data.get("difficulty") or "veryfast").strip().lower()
    if diff_raw not in ("easy", "veryfast", "hard"):
        diff_raw = "veryfast"

    q_type_raw = str(data.get("question_type") or data.get("type") or "mixed").strip().lower()
    if q_type_raw not in ("mcq", "solve", "mixed"):
        q_type_raw = "mixed"

    raw_chapters = data.get("chapters")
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
            strict_ch = [q for q in pool if int(q.get("chapter") or 0) in chapters_list]
            if strict_ch:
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
            if 45 <= len(q_txt) <= 450:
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
                    opts[0] = ans_text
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

        prompt = (
            f"Using the provided NES 312 Computer Networks bank questions as reference, create EXACTLY {count} distinct questions.\n"
            f"Difficulty rule ({diff_raw}): Keep difficulty AT LEAST equal to or HARDER than the reference questions (never easier/shallower). "
            f"If difficulty is 'hard', make them challenging exam questions with multi-step reasoning, formulas, edge cases, and bottlenecks.\n"
            f"Allowed chapters: {target_chapters}. CRITICAL RULE: Every single question, its options, answer, and explanation MUST belong STRICTLY to its assigned chapter's topic:\n"+ "\n".join([f"  - Chapter {c}: {_NES312_CHAPTER_TOPICS.get(c, f'NES 312 Chapter {c}')}" for c in target_chapters]) + "\n"+ "Never mix concepts, protocols, or options from a different chapter into a question assigned to another chapter.\n"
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
            matched_ch = _detect_chapter_from_q(item, base_target)
            # If user requested specific chapters and question is outside them, remap or keep within allowed chapters
            if chapters_list and matched_ch not in chapters_list:
                matched_ch = chapters_list[0]
            out_q.append(_normalize_q(item, i, forced_chapter=matched_ch))

        if len(out_q) < count:
            missing = count - len(out_q)
            extra_items = _synthesize_harder_variants(source_candidates, missing, start_id=len(out_q) + 1)
            for ex in extra_items:
                if len(out_q) >= count:
                    break
                forced_ch = target_chapters[len(out_q) % len(target_chapters)]
                out_q.append(_normalize_q(ex, len(out_q) + 1, forced_chapter=forced_ch))

        out_q = out_q[:count]
        for idx, q_obj in enumerate(out_q, start=1):
            q_obj["id"] = idx
            q_obj["difficulty"] = diff_raw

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

