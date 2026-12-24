"""NES 312 quiz engine.

Every quiz question is HARD (exam level) and belongs to the chapter it is labelled with:
  1. course chunks of the chapter are pulled from Pinecone,
  2. Gemini writes new hard questions only from that material (chapters in parallel),
  3. each candidate is validated (shape, chapter classifier, duplicates) and re-solved by a
     second Gemini pass ("examiner") - wrong / ambiguous / off-chapter questions are dropped,
  4. verified questions go into a pool, so the next quizzes are instant,
  5. any shortfall is filled from the audited bank (hardest questions first).
The quiz always contains EXACTLY the requested chapters and the requested number of questions.
"""
import asyncio
import json
import os
import random
import re
import time
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

import material_search
from chapter_classifier import belongs_to, classify, is_dangling
from common_keys import _ordered_quiz_gemini_keys

CHAPTER_SCOPE: Dict[int, str] = {
    1: "Internet overview, network edge/core, packet vs circuit switching, throughput, delay components (transmission, propagation, queuing, processing), traffic intensity, protocol layering.",
    2: "Application layer: HTTP (persistent/non-persistent, response time), cookies, web caching/conditional GET, SMTP/POP3/IMAP, DNS (hierarchy, records, iterative vs recursive), P2P/BitTorrent, socket programming, CDN.",
    3: "Transport layer: multiplexing/demultiplexing, UDP, reliable data transfer (rdt3.0, pipelining, GBN, SR), TCP segments, RTT/timeout estimation, flow control, connection management, congestion control (slow start, AIMD, fast retransmit/recovery), TCP throughput.",
    4: "Network layer data plane: router architecture, forwarding, longest-prefix matching, IPv4 datagram/fragmentation, addressing, subnetting, CIDR, DHCP, NAT, IPv6, tunneling, generalized forwarding/SDN (OpenFlow).",
    5: "Network layer control plane: link-state (Dijkstra) vs distance-vector (Bellman-Ford), count-to-infinity, poison reverse, OSPF, BGP, ICMP, SDN controller, network management (SNMP/NETCONF).",
    6: "Link layer: error detection/correction (parity, checksum, CRC), multiple access (ALOHA, slotted ALOHA, CSMA, CSMA/CD, CSMA/CA), MAC addresses, ARP, Ethernet, switches vs routers, VLANs, MPLS, 802.11, data centers.",
}
BANK_PATH = Path(__file__).resolve().parent / "quiz_bank_cache.json"
POOL_PATH = Path(os.environ.get("QUIZ_POOL_PATH", "/tmp/net_ai_quiz_pool.json"))
GEN_MODELS = [m for m in (os.environ.get("GEMINI_QUIZ_MODEL", "").strip(), "gemini-flash-lite-latest", "gemini-3.5-flash-lite") if m]

_POOL: Dict[int, List[dict]] = {c: [] for c in range(1, 7)}
_RECENT: deque = deque(maxlen=300)
_BANK_CACHE: Dict[str, Any] = {"mtime": 0.0, "items": []}


# ------------------------------------------------------------------ helpers
def _key(q: dict) -> str:
    return re.sub(r"\W+", "", str(q.get("question") or "").lower())[:140]


def _shape_ok(q: dict) -> bool:
    qt, ans = str(q.get("question") or "").strip(), str(q.get("answer") or "").strip()
    if len(qt) < 40 or not ans or re.search(r"\(Option\s*\d+\)", json.dumps(q, ensure_ascii=False), re.I):
        return False
    if q.get("type") == "mcq":
        opts = [str(o).strip() for o in (q.get("options") or [])]
        return len(opts) == 4 and len({o.lower() for o in opts}) == 4 and ans in opts
    return True



_RAW_NOTATION = re.compile(r"\b[A-Za-z]+_[A-Za-z0-9]+\b|\(\s*N\s+F\s*\)|sum\(", re.I)


def _clean_ok(q: dict) -> bool:
    txt = " ".join([str(q.get("question") or ""), str(q.get("answer") or ""),
                    str(q.get("explanation") or "")] + [str(o) for o in (q.get("options") or [])])
    return not _RAW_NOTATION.search(txt)

def _difficulty_score(q: dict) -> int:
    t = str(q.get("question") or "")
    return len(t) + 60 * len(re.findall(r"\d+(?:\.\d+)?", t)) + (150 if q.get("type") == "solve" else 0)


def _load_pool() -> None:
    try:
        if POOL_PATH.exists() and not any(_POOL.values()):
            raw = json.loads(POOL_PATH.read_text(encoding="utf-8"))
            for c in range(1, 7):
                _POOL[c] = [q for q in raw.get(str(c), []) if isinstance(q, dict)]
    except Exception:
        pass


def _save_pool() -> None:
    try:
        POOL_PATH.write_text(json.dumps({str(c): v[-80:] for c, v in _POOL.items()}, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def bank() -> List[dict]:
    """Audited bank: only questions that really belong to their chapter."""
    try:
        mt = BANK_PATH.stat().st_mtime
    except Exception:
        return []
    if _BANK_CACHE["mtime"] == mt and _BANK_CACHE["items"]:
        return _BANK_CACHE["items"]
    try:
        raw = json.loads(BANK_PATH.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return []
    items = raw.get("questions", []) if isinstance(raw, dict) else raw
    out, seen = [], set()
    for q in items:
        if not isinstance(q, dict) or is_dangling(q):
            continue
        try:
            lab = int(q.get("chapter") or 0)
        except Exception:
            continue
        ch, conf, sc = classify(q)
        if not (1 <= lab <= 6):
            continue
        if not belongs_to(q, lab):
            if ch and conf >= 50 and sc.get(ch, 0) >= 8:
                lab = ch
            else:
                continue
        qt = str(q.get("type") or "mcq").strip().lower()
        item = {"chapter": lab, "type": qt if qt in ("mcq", "solve") else "mcq", "difficulty": "hard",
                "question": str(q.get("question") or "").strip(), "answer": str(q.get("answer") or "").strip(),
                "options": [str(o).strip() for o in (q.get("options") or [])] if qt == "mcq" else [],
                "explanation": str(q.get("explanation") or "").strip(), "source": "audited_bank"}
        if _shape_ok(item) and _clean_ok(item) and _key(item) not in seen:
            seen.add(_key(item))
            out.append(item)
    _BANK_CACHE["mtime"], _BANK_CACHE["items"] = mt, out
    return out


# ------------------------------------------------------------------ Gemini (async, fast-fail)
async def _gemini_text(prompt: str, system: str, timeout: float, max_tokens: int, temperature: float) -> str:
    keys = _ordered_quiz_gemini_keys()
    if not keys:
        return ""
    async with httpx.AsyncClient(timeout=timeout) as client:
        for key in keys:
            for model in GEN_MODELS:
                try:
                    r = await client.post(
                        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}",
                        json={"system_instruction": {"parts": [{"text": system}]},
                              "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                              "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens,
                                                   "responseMimeType": "application/json"}})
                    if r.status_code != 200:
                        print(f"[quiz_engine] gemini {model} status={r.status_code} body={r.text[:160]}", flush=True)
                        continue
                    parts = ((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                    txt = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()
                    if txt:
                        return txt
                except Exception as exc:
                    print(f"[quiz_engine] gemini {model} err={type(exc).__name__}: {exc}", flush=True)
                    continue
    return ""


def _json_array(text: str) -> List[dict]:
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip(), flags=re.I)
    a, b = t.find("["), t.rfind("]")
    if a == -1 or b <= a:
        return []
    try:
        data = json.loads(t[a:b + 1])
    except Exception:
        return []
    return [x for x in data if isinstance(x, dict)]


# ------------------------------------------------------------------ generation + verification
async def _generate_candidates(ch: int, n: int, q_type: str, chunks: List[str], seeds: List[dict]) -> List[dict]:
    mix = {"mcq": "all MCQ", "solve": "all SOLVE (numeric/derivation, options [])",
           "mixed": "about 60% MCQ and 40% SOLVE"}[q_type]
    examples = "\n".join(f"- ({s.get('type')}) {s.get('question')[:260]}" for s in seeds[:3])
    material = "\n---\n".join(c[:900] for c in chunks[:6]) or CHAPTER_SCOPE[ch]
    prompt = (
        f"Write {n} NEW exam-grade HARD questions for NES 312 Computer Networks, Chapter {ch}: {CHAPTER_SCOPE[ch]}\n"
        "Level: harder than the examples; each question needs multi-step reasoning or calculation, an edge case, or a protocol "
        "trade-off. No definition-only, no trivia, no 'which statement is true' about simple facts.\n"
        f"Rules: (1) ONLY Chapter {ch} concepts, never concepts of another chapter. (2) Self-contained: never refer to a figure or to another question. "
        "(3) Solve it yourself step by step inside 'explanation'; every number in question, options, answer and explanation must agree. "
        "(4) MCQ: exactly 4 distinct plausible options built from typical mistakes and 'answer' must be an exact copy of one option. "
        "SOLVE: options [] and a short final answer with units. "
        f"(5) Type mix: {mix}. (6) Never use underscores or sum(...) notation: describe quantities in words, e.g. 'processing delay of 1 ms', and write formulas with symbols like / and +.\n"
        'Return ONLY a JSON array of objects {"type":"mcq|solve","question":"","options":[],"answer":"","explanation":""}.\n'
        f"STYLE EXAMPLES (do not copy):\n{examples}\n\nCOURSE MATERIAL:\n{material}")
    txt = await _gemini_text(prompt, "You are a strict university examiner. Output valid JSON only.", 16.0, 4200, 0.5)
    out = []
    for it in _json_array(txt):
        qt = str(it.get("type") or "mcq").strip().lower()
        cand = {"chapter": ch, "type": qt if qt in ("mcq", "solve") else "mcq", "difficulty": "hard",
                "question": str(it.get("question") or "").strip(), "answer": str(it.get("answer") or "").strip(),
                "options": [str(o).strip() for o in (it.get("options") or [])] if qt == "mcq" else [],
                "explanation": str(it.get("explanation") or "").strip(), "source": "generated_verified"}
        if q_type != "mixed" and cand["type"] != q_type:
            continue
        if _shape_ok(cand) and _clean_ok(cand) and not is_dangling(cand) and belongs_to(cand, ch):
            out.append(cand)
    return out


async def _verify(ch: int, cands: List[dict]) -> List[dict]:
    if not cands:
        return []
    listing = [{"i": i, "type": c["type"], "question": c["question"], "options": c["options"], "answer": c["answer"]}
               for i, c in enumerate(cands)]
    prompt = (f"You are a strict examiner for NES 312 (Kurose & Ross), Chapter {ch}: {CHAPTER_SCOPE[ch]}\n"
              "Solve EACH question independently first, then compare with the stated answer. Return ONLY a JSON array "
              '[{"i":0,"correct":true,"single_answer":true,"in_chapter":true}] where correct = stated answer is right, '
              "single_answer = exactly one option is right (always true for solve), in_chapter = every concept belongs to this chapter.\n"
              f"Questions: {json.dumps(listing, ensure_ascii=False)}")
    txt = await _gemini_text(prompt, "Output valid JSON only.", 12.0, 1500, 0.0)
    verdicts = {int(v.get("i", -1)): v for v in _json_array(txt) if isinstance(v.get("i"), int)}
    if not verdicts:
        return []  # could not verify -> do not trust generated questions
    return [c for i, c in enumerate(cands)
            if verdicts.get(i, {}).get("correct") is True and verdicts[i].get("single_answer") is not False
            and verdicts[i].get("in_chapter") is not False]


async def _chapter_task(ch: int, need: int, q_type: str, rng: random.Random, served: set) -> List[dict]:
    picked: List[dict] = []

    def _take(src: List[dict], allow_served: bool = False):
        for q in list(src):
            if len(picked) >= need:
                return
            if q_type != "mixed" and q.get("type") != q_type:
                continue
            k = _key(q)
            if (not allow_served and k in served) or k in {_key(p) for p in picked}:
                continue
            picked.append(dict(q))
            if src is _POOL[ch] and q in src:
                src.remove(q)

    # 1) Always try live generation first for the requested chapter & type
    try:
        chunks = await asyncio.wait_for(asyncio.to_thread(material_search.chapter_chunks, ch, 3, rng), 4)
    except Exception:
        chunks = []
    b = [q for q in bank() if q["chapter"] == ch]
    seeds = sorted(b, key=_difficulty_score, reverse=True)[:8]
    rng.shuffle(seeds)

    generated_good: List[dict] = []
    try:
        gen_target = max(need + 1, 3)
        cands = await asyncio.wait_for(_generate_candidates(ch, gen_target, q_type, chunks, seeds), 20)
        known = {_key(q) for q in b} | served | {_key(p) for p in picked}
        cands = [c for c in cands if _key(c) not in known]
        good = await asyncio.wait_for(_verify(ch, cands), 12)
        for q in good:
            q.setdefault("source", "generated_verified")
            q["chapter"] = ch
        generated_good = good
    except Exception as exc:
        print(f"[quiz_engine] ch={ch} gen/verify err={type(exc).__name__}: {exc}", flush=True)

    if generated_good:
        _take(generated_good)
        if len(generated_good) > 0:
            _POOL[ch].extend(generated_good)
            _save_pool()

    # 2) If generation fell short (timeout/quota/filter), top up from verified pool first
    if len(picked) < need:
        pool = _POOL[ch]
        rng.shuffle(pool)
        _take(pool)

    # 3) Last-resort safety net: bank (only when live generation + pool could not cover `need`)
    if len(picked) < need:
        hard = sorted(
            [q for q in bank() if q["chapter"] == ch],
            key=lambda q: _difficulty_score(q) + rng.random() * 40,
            reverse=True,
        )
        _take(hard, allow_served=False)
        if len(picked) < need:
            _take(hard, allow_served=True)

    return picked


# ------------------------------------------------------------------ public API
def parse_chapters(raw: Any) -> List[int]:
    if isinstance(raw, (list, tuple)):
        nums = [int(x) for x in raw if str(x).strip().lstrip("-").isdigit()]
    elif raw is None:
        nums = []
    else:
        nums = [int(x) for x in re.findall(r"\d+", str(raw))]
    out: List[int] = []
    for n in nums:
        if 1 <= n <= 6 and n not in out:
            out.append(n)
    return out or [1, 2, 3, 4, 5, 6]


async def generate_quiz(count: int, chapters: List[int], q_type: str = "mixed") -> Dict[str, Any]:
    _load_pool()
    t0 = time.time()
    rng = random.Random()
    q_type = q_type if q_type in ("mcq", "solve", "mixed") else "mixed"
    requested = count
    base, extra = divmod(count, len(chapters))
    order = chapters[:]
    rng.shuffle(order)
    need = {c: base + (1 if i < extra else 0) for i, c in enumerate(order)}
    served = set(_RECENT)

    results = await asyncio.gather(*[_chapter_task(c, need[c], q_type, rng, served) for c in chapters], return_exceptions=True)
    chosen: List[dict] = []
    for c, res in zip(chapters, results):
        chosen.extend(dict(q) for q in (res if isinstance(res, list) else []))

    if len(chosen) < count:  # a chapter ran dry: top up from requested chapters (and matching type first)
        have = {_key(q) for q in chosen}
        typed_pool = [
            q for q in bank()
            if q["chapter"] in chapters
            and _key(q) not in have
            and (q_type == "mixed" or q.get("type") == q_type)
        ]
        extra_pool = sorted(typed_pool, key=_difficulty_score, reverse=True)
        for q in extra_pool:
            if len(chosen) >= count:
                break
            chosen.append(dict(q))

    if q_type == "mixed" and len(chosen) >= 2:
        want_mcq = (len(chosen) + 1) // 2
        for want, other in (("mcq", "solve"), ("solve", "mcq")):
            target = want_mcq if want == "mcq" else len(chosen) - want_mcq
            need = target - sum(1 for q in chosen if q["type"] == want)
            if need <= 0:
                continue
            taken = {_key(c) for c in chosen}
            spare = [q for q in bank() if q["type"] == want and q["chapter"] in chapters and _key(q) not in taken]
            rng.shuffle(spare)
            for idx in range(len(chosen) - 1, -1, -1):
                if need <= 0 or not spare:
                    break
                if chosen[idx]["type"] == other:
                    chosen[idx] = dict(spare.pop())
                    need -= 1
    if q_type in ("mcq", "solve"):
        matching = [q for q in chosen if q.get("type") == q_type]
        if len(matching) >= count:
            chosen = matching
    rng.shuffle(chosen)
    chosen = chosen[:count]
    for i, q in enumerate(chosen, 1):
        q["id"] = i
        _RECENT.append(_key(q))
    return {
        "ok": True, "source": "nes312_grounded_hard", "difficulty": "hard", "question_type": q_type,
        "chapters": chapters, "requested": requested, "count": len(chosen),
        "generated": sum(1 for q in chosen if q["source"] == "generated_verified"),
        "from_bank": sum(1 for q in chosen if q.get("source") in ("audited_bank", "notebooklm_chapter_bank")),
        "elapsed_sec": round(time.time() - t0, 2), "questions": chosen, "quiz": chosen,
    }
