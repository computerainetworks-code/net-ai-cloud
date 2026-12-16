import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Set

BACKEND_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND_DIR))

import ai_keys_manager as keys_mgr  # type: ignore

TARGET_PER_CHAPTER = 50
BATCH_SIZE = 3
COOLDOWN_BETWEEN_BATCHES = 2
COOLDOWN_BETWEEN_CHAPTERS = 60

CHAPTER_SCOPE: Dict[int, str] = {
    1: "Chapter 1: Internet overview, network edge/core, packet vs circuit switching, throughput, and delay components (transmission, propagation, queuing, processing).",
    2: "Chapter 2: Application layer principles, HTTP/HTTPS, web caching, SMTP/email, DNS (root/TLD/authoritative, iterative vs recursive, A/AAAA/CNAME/NS/MX records), and socket programming.",
    3: "Chapter 3: Transport layer services, multiplexing/demultiplexing, UDP, reliable data transfer principles (rdt/pipelining/GBN/SR), TCP segments, RTT/timeout estimation, flow control, and congestion control (slow start, AIMD, fast retransmit, fast recovery).",
    4: "Chapter 4: Network layer data plane, router architecture, forwarding tables, longest-prefix matching, IPv4/IPv6 addressing, subnetting, CIDR, NAT, DHCP, and ICMP.",
    5: "Chapter 5: Network layer control plane, routing algorithms (Link-State / Dijkstra vs Distance-Vector / Bellman-Ford), RIP, OSPF, BGP, count-to-infinity, split horizon, poison reverse, and SDN.",
    6: "Chapter 6: Link layer and LANs, error detection/correction (parity, checksum, CRC), multiple access protocols (ALOHA, slotted ALOHA, CSMA, CSMA/CD, CSMA/CA), ARP, Ethernet/MAC frames, switches vs routers, and VLANs.",
}


def reset_bank_file(cache_path: Path) -> None:
    cache_path.write_text(
        json.dumps({"questions": [], "updated_at": int(time.time()), "fresh_reset": True}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    try:
        if hasattr(keys_mgr, "_SERVER_QUIZ_POOL"):
            keys_mgr._SERVER_QUIZ_POOL = []
        if hasattr(keys_mgr, "_SERVER_QUIZ_LOADED_AT"):
            keys_mgr._SERVER_QUIZ_LOADED_AT = 0.0
    except Exception:
        pass
    print("🗑️ تم مسح quiz_bank_cache.json والبدء من الصفر (Chapter 1 -> Chapter 6).")


def _extract_json_array(raw_text: str) -> List[Dict[str, Any]]:
    cleaned = (raw_text or "").strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)

    start = cleaned.find("[")
    end = cleaned.rfind("]")
    if start != -1 and end != -1 and end > start:
        try:
            data = json.loads(cleaned[start : end + 1])
            if isinstance(data, list):
                return [x for x in data if isinstance(x, dict)]
        except Exception:
            pass

    items: List[Dict[str, Any]] = []
    for m in re.finditer(r"\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", cleaned):
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict) and obj.get("question"):
                items.append(obj)
        except Exception:
            continue
    return items


def _validate_and_normalize(raw_item: Dict[str, Any], chapter: int) -> Dict[str, Any] | None:
    q = str(raw_item.get("question") or "").strip()
    ans = str(raw_item.get("answer") or "").strip()
    exp = str(raw_item.get("explanation") or "").strip()
    q_type = str(raw_item.get("type") or "mcq").strip().lower()
    if q_type not in ("mcq", "solve"):
        q_type = "mcq"

    if len(q) < 20 or not ans:
        return None

    all_texts = [ans, exp] + (
        raw_item.get("options") or [] if isinstance(raw_item.get("options"), list) else []
    )
    if any(re.search(r"\(Option\s*\d+\)", str(s), re.IGNORECASE) for s in all_texts):
        return None

    opts: List[str] = []
    if q_type == "mcq":
        raw_opts = raw_item.get("options")
        if not isinstance(raw_opts, list):
            return None
        seen_o = set()
        dedup_opts: List[str] = []
        for o in raw_opts:
            s = str(o).strip()
            if s and s.lower() not in seen_o:
                seen_o.add(s.lower())
                dedup_opts.append(s)
        if len(dedup_opts) < 4:
            return None
        opts = dedup_opts[:4]
        if ans not in opts:
            matched = next((o for o in opts if o.lower() == ans.lower()), None)
            if matched:
                ans = matched
            else:
                opts[-1] = ans

    return {
        "chapter": chapter,
        "type": q_type,
        "difficulty": "hard",
        "question": q,
        "options": opts if q_type == "mcq" else [],
        "answer": ans,
        "explanation": exp or f"Derived directly from Chapter {chapter} concepts and calculations.",
    }


def generate_batch_for_chapter(chapter: int, batch_size: int, seen_questions: Set[str]) -> List[Dict[str, Any]]:
    scope = CHAPTER_SCOPE[chapter]
    prompt = (
        f"You are creating challenging university-level Computer Networks exam questions strictly from {scope}\n"
        f"Generate {batch_size} distinct, rigorous, HARD-level questions ONLY from this exact chapter's concepts.\n"
        "Strict rules:\n"
        "1. Every question MUST belong strictly to this chapter—do NOT mix topics from other chapters.\n"
        "2. Make questions challenging and analytical (edge cases, protocol trade-offs, multi-step calculations where applicable).\n"
        "3. Whenever a question uses specific numbers (rates, sizes, delays, window sizes, prefixes, metrics), "
        "the answer and explanation MUST use those EXACT same numbers consistently.\n"
        "4. For 'mcq' questions, provide exactly 4 distinct, realistic options (never use '(Option 1)' or duplicate strings), and 'answer' MUST match one of the 4 options.\n"
        "5. Mix 'mcq' and 'solve' questions.\n"
        "Return ONLY a valid JSON array of objects with keys: "
        "'chapter' (integer), 'type' ('mcq' or 'solve'), 'difficulty' ('hard'), "
        "'question' (string), 'options' (array of 4 strings for mcq, [] for solve), 'answer' (string), 'explanation' (string)."
    )

    try:
        text, provider = keys_mgr.generate_text_with_fallback(
            prompt=prompt,
            system_instruction="Output strictly valid JSON without markdown fences or extra commentary.",
            temperature=0.35,
        )
    except Exception as exc:
        print(f"      [Retry/Fallback Notice] Provider temporarily failed: {exc}")
        return []

    print(f"      [Provider used: {provider}] chars: {len(text)}")
    parsed = _extract_json_array(text)
    accepted: List[Dict[str, Any]] = []
    for item in parsed:
        norm = _validate_and_normalize(item, chapter)
        if not norm:
            continue
        key = norm["question"].strip().lower()
        if key in seen_questions:
            continue
        seen_questions.add(key)
        accepted.append(norm)
    return accepted


def main(target_per_chapter: int = TARGET_PER_CHAPTER, chapters: List[int] | None = None) -> None:
    cache_path = BACKEND_DIR / "quiz_bank_cache.json"
    reset_bank_file(cache_path)

    all_questions: List[Dict[str, Any]] = []
    seen_questions: Set[str] = set()
    ch_list = chapters or [1, 2, 3, 4, 5, 6]

    for idx_ch, ch in enumerate(ch_list):
        ch_questions: List[Dict[str, Any]] = []
        attempt = 0
        print(f"\n=== Chapter {ch}: target {target_per_chapter} questions ===")

        while len(ch_questions) < target_per_chapter:
            attempt += 1
            needed = min(BATCH_SIZE, target_per_chapter - len(ch_questions))
            print(f"  -> [Ch.{ch}] Attempt #{attempt}: requesting {needed} questions ({len(ch_questions)}/{target_per_chapter})...")
            added = generate_batch_for_chapter(ch, needed, seen_questions)

            if added:
                ch_questions.extend(added)
                all_questions.extend(added)
                for q_i, q_obj in enumerate(all_questions, start=1):
                    q_obj["id"] = q_i
                cache_path.write_text(
                    json.dumps({"questions": all_questions, "updated_at": int(time.time())}, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                try:
                    keys_mgr.save_server_quiz_cache(added)
                except Exception:
                    pass
                print(f"     ✅ Saved +{len(added)} -> Chapter {ch} progress: {len(ch_questions)}/{target_per_chapter}")
            else:
                backoff = min(60, 20 * min(attempt, 3))
                print(f"     ⏳ Rate-limit/provider error on attempt #{attempt}; cooling down {backoff}s before retry...")
                time.sleep(backoff)
                continue

            if len(ch_questions) < target_per_chapter:
                time.sleep(COOLDOWN_BETWEEN_BATCHES)

        print(f"🎉 Finished Chapter {ch} ({len(ch_questions)}/{target_per_chapter}).")
        if idx_ch < len(ch_list) - 1:
            print(f"💤 Cooling down {COOLDOWN_BETWEEN_CHAPTERS}s before Chapter {ch_list[idx_ch + 1]}...")
            time.sleep(COOLDOWN_BETWEEN_CHAPTERS)

    print("\n=== ALL CHAPTERS DONE ===")
    for ch in ch_list:
        c_count = sum(1 for q in all_questions if int(q.get("chapter") or 0) == ch)
        print(f"  Chapter {ch}: {c_count}/{target_per_chapter}")
    print(f"Total questions saved: {len(all_questions)}")


if __name__ == "__main__":
    main(target_per_chapter=TARGET_PER_CHAPTER, chapters=[1, 2, 3, 4, 5, 6])
