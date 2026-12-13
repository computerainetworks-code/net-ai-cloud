
import re as _re_qclean

def _sanitize_quiz_text(val: str) -> str:
    if not val:
        return ""
    s = str(val)
    s = s.replace("\ufffd", "")
    s = _re_qclean.sub(r"[♦•▪◆■□●○★☆►▸▶▼▲❖✦✧⚡]+", " ", s)
    s = _re_qclean.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", s)
    s = _re_qclean.sub(r"[ \t]+", " ", s)
    return s.strip()

from pathlib import Path
import re
from math_tools import (
    calc_subnet_from_cidr,
    calc_transmission_delay,
    calc_propagation_delay,
    calc_bdp,
    format_result,
)
from rag_service import retrieve_context, format_context_blocks, generate_grounded_answer


def _extract_cidr(text: str) -> str | None:
    match = re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}/\d{1,2}\b", text)
    return match.group(0) if match else None


def _to_bps(value: float, unit: str) -> float:
    u = unit.lower()
    if u in ("gbps", "gb/s"):
        return value * 1e9
    if u in ("mbps", "mb/s"):
        return value * 1e6
    if u in ("kbps", "kb/s"):
        return value * 1e3
    return value


def _to_bits(value: float, unit: str) -> float:
    u = unit.lower()
    if u in ("mb", "mbyte", "mbytes", "megabytes"):
        return value * 8 * 1e6
    if u in ("kb", "kbyte", "kbytes", "kilobytes"):
        return value * 8 * 1e3
    if u in ("b", "byte", "bytes"):
        return value * 8
    if u in ("mbits", "megabits"):
        return value * 1e6
    if u in ("kbits", "kilobits"):
        return value * 1e3
    return value


def _to_meters(value: float, unit: str) -> float:
    u = unit.lower()
    if u in ("km", "kilometer", "kilometers"):
        return value * 1000.0
    return value


def _to_mps(value: float, unit: str) -> float:
    u = unit.lower()
    if u in ("km/s", "kms"):
        return value * 1000.0
    return value


def run_math_if_applicable(question: str) -> str:
    results = []

    cidr = _extract_cidr(question)
    if cidr:
        try:
            results.append(format_result(calc_subnet_from_cidr(cidr)))
        except ValueError:
            pass

    # استخراج طول البيانات ومعدل الإرسال إذا ذُكرا صراحةً في السؤال
    size_match = re.search(
        r"\b(\d+(?:\.\d+)?)\s*(bytes?|b|kb|kbytes?|mb|mbytes?|bits?|kbits?|mbits?)\b",
        question,
        re.IGNORECASE,
    )
    rate_match = re.search(
        r"\b(\d+(?:\.\d+)?)\s*(bps|kbps|mbps|gbps|kb/s|mb/s|gb/s)\b",
        question,
        re.IGNORECASE,
    )
    if size_match and rate_match:
        data_bits = _to_bits(float(size_match.group(1)), size_match.group(2))
        rate_bps = _to_bps(float(rate_match.group(1)), rate_match.group(2))
        results.append(format_result(calc_transmission_delay(data_bits=data_bits, link_rate_bps=rate_bps)))

    # استخراج المسافة وسرعة الانتشار إذا ذُكرا صراحةً في السؤال
    dist_match = re.search(
        r"\b(\d+(?:\.\d+)?)\s*(km|kilometers?|m|meters?)\b",
        question,
        re.IGNORECASE,
    )
    speed_match = re.search(
        r"\b(\d+(?:\.\d+)?)\s*(m/s|km/s)\b",
        question,
        re.IGNORECASE,
    )
    if dist_match and speed_match:
        dist_m = _to_meters(float(dist_match.group(1)), dist_match.group(2))
        speed_mps = _to_mps(float(speed_match.group(1)), speed_match.group(2))
        results.append(format_result(calc_propagation_delay(distance_m=dist_m, propagation_speed_mps=speed_mps)))

    # استخراج RTT ومعدل النقل لحساب BDP إذا ذُكرا صراحةً في السؤال
    rtt_match = re.search(r"\bRTT\s*=?\s*(\d+(?:\.\d+)?)\s*(ms|s|sec|seconds?)\b", question, re.IGNORECASE)
    if rtt_match and rate_match:
        rtt_val = float(rtt_match.group(1))
        rtt_sec = rtt_val / 1000.0 if rtt_match.group(2).lower() == "ms" else rtt_val
        bw_bps = _to_bps(float(rate_match.group(1)), rate_match.group(2))
        results.append(format_result(calc_bdp(bandwidth_bps=bw_bps, rtt_sec=rtt_sec)))

    return "\n\n".join(results)



def _load_full_syllabus_text() -> str:
    syl_path = Path(__file__).resolve().parent / "syllabus_context.txt"
    if syl_path.exists():
        try:
            txt = syl_path.read_text(encoding="utf-8").strip()
            if txt:
                return txt
        except Exception:
            pass
    try:
        import pypdf
        pdf_path = Path(__file__).resolve().parent.parent / "database" / "raw_materials" / "NES 312 Syllabus.pdf"
        if pdf_path.exists():
            reader = pypdf.PdfReader(str(pdf_path))
            txt = "\n\n".join(
                f"--- Syllabus Page {i} ---\n{(pg.extract_text() or '').strip()}"
                for i, pg in enumerate(reader.pages, 1)
            ).strip()
            if txt:
                syl_path.write_text(txt, encoding="utf-8")
                return txt
    except Exception:
        pass
    return ""


def _resolve_response_language(question: str) -> str:
    q = (question or "").strip()
    if re.search(r"[\u0600-\u06FF]", q):
        return "ar"
    q_lower = q.lower()
    if re.search(r"\b(in arabic|answer in arabic|explain in arabic|reply in arabic|translate.*arabic)\b", q_lower):
        return "ar"
    return "en"

def _format_conversation_history(history: list[dict] | None, max_raw_msgs: int = 24) -> str:
    if not history or not isinstance(history, list):
        return ""
    cleaned = []
    for item in history:
        if not isinstance(item, dict):
            continue
        role_raw = str(item.get("role") or item.get("sender") or "").strip().lower()
        content = str(item.get("content") or item.get("text") or item.get("message") or "").strip()
        if not content:
            continue
        role = "Assistant" if role_raw in ("assistant", "model", "ai", "bot") else "Student"
        cleaned.append((role, content))
    if not cleaned:
        return ""
    older = cleaned[:-max_raw_msgs] if len(cleaned) > max_raw_msgs else []
    recent = cleaned[-max_raw_msgs:]
    sections = [
        "IMPORTANT MEMORY RULE: The student is continuing the SAME chat session. "
        "When the student refers to a previous question, example, calculation, or explanation without repeating details, "
        "use the conversation history below directly and never ask 'which question' if it was already discussed here."
    ]
    if older:
        summary_lines = []
        for r, c in older[-24:]:
            compact = " ".join(c.split())
            if len(compact) > 180:
                compact = compact[:177] + "..."
            summary_lines.append(f"- {r}: {compact}")
        sections.append("Earlier turns in this same chat:\n" + "\n".join(summary_lines))
    recent_lines = []
    for r, c in recent:
        trimmed = c if len(c) <= 1600 else c[:1597] + "..."
        recent_lines.append(f"{r}: {trimmed}")
    sections.append("Recent turns in this same chat (chronological):\n" + "\n".join(recent_lines))
    return "\n\n".join(sections)

def answer_question(question: str, top_k: int = 4, history: list[dict] | None = None) -> dict:
    effective_top_k = max(int(top_k or 5), 12)
    chunks = retrieve_context(question, top_k=effective_top_k)
    retrieved_text = format_context_blocks(chunks)
    syllabus_text = _load_full_syllabus_text()
    history_text = _format_conversation_history(history)
    parts = []
    if syllabus_text:
        parts.append(f"[FULL COURSE SYLLABUS - NES 312]\n{syllabus_text}")
    if history_text:
        parts.append(f"[CONVERSATION MEMORY - CURRENT CHAT SESSION]\n{history_text}")
    if retrieved_text:
        parts.append(f"[RETRIEVED COURSE MATERIALS - BOOK / SLIDES / QUESTIONS / SYLLABUS]\n{retrieved_text}")
    context_text = "\n\n====================\n\n".join(parts)
    math_text = run_math_if_applicable(question)
    lang = _resolve_response_language(question)
    answer = generate_grounded_answer(
        question=question,
        context_text=context_text,
        math_text=math_text,
        response_language=lang,
    )
    source_ids = [c["id"] for c in chunks]
    if syllabus_text and "NES_312_SYLLABUS" not in source_ids:
        source_ids.insert(0, "NES_312_SYLLABUS")
    return {
        "question": _sanitize_quiz_text(question),
        "answer": _sanitize_quiz_text(answer),
        "sources": source_ids,
        "math_used": math_text or None,
    }

def _extract_json_block(text: str) -> str:
    cleaned = (text or "").strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE | re.MULTILINE)
    cleaned = re.sub(r"\s*```\s*$", "", cleaned, flags=re.MULTILINE).strip()

    first_brace = cleaned.find("{")
    first_bracket = cleaned.find("[")
    candidates = [i for i in (first_brace, first_bracket) if i != -1]
    if not candidates:
        raise ValueError("Model response does not contain a JSON object or array.")

    start = min(candidates)
    depth = 0
    in_string = False
    escape = False
    end_pos = -1

    for i in range(start, len(cleaned)):
        ch = cleaned[i]
        if escape:
            escape = False
            continue
        if ch == "\\" and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if not in_string:
            if ch in "{[":
                depth += 1
            elif ch in "}]":
                depth -= 1
                if depth == 0:
                    end_pos = i
                    break

    if end_pos != -1:
        return cleaned[start : end_pos + 1]
    return cleaned[start:]


def _repair_common_json_issues(json_str: str) -> str:
    # إزالة الفواصل الزائدة قبل } أو ]
    fixed = re.sub(r",\s*([}\]])", r"\1", json_str)
    # إصلاح backslashes مفردة غير متبوعة برمز escape صحيح داخل النصوص
    fixed = re.sub(r'\\(?![\\"/bfnrtu])', r'\\\\', fixed)
    # إغلاق الأقواس غير المغلقة إن انقطع النص عند النهاية
    open_braces = fixed.count("{") - fixed.count("}")
    open_brackets = fixed.count("[") - fixed.count("]")
    if open_brackets > 0:
        fixed += "]" * open_brackets
    if open_braces > 0:
        fixed += "}" * open_braces
    return fixed


def _parse_quiz_json_safely(raw_text: str):
    import json
    block = _extract_json_block(raw_text)
    try:
        return json.loads(block)
    except json.JSONDecodeError:
        repaired = _repair_common_json_issues(block)
        return json.loads(repaired)
def generate_quiz(
    count: int = 5,
    difficulty: str = "medium",
    question_type: str = "mixed",
    chapters_mode: str = "all",
    chapters_text: str = "",
    lang: str = "en",
) -> dict:
    """توليد كويز شامل يغطي كامل الشابتر من أوله لآخره، بسرعة عالية، وبدون ذكر الشابتر أو خلط شابتر بآخر."""
    import os
    import random
    import re
    import time
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from pathlib import Path
    import requests
    import rag_service
    from rag_service import (
        GOOGLE_API_KEY,
        OPENROUTER_API_KEY,
        format_context_blocks,
    )

    try:
        from google import genai
        from google.genai import types as genai_types
    except Exception:
        genai = None
        genai_types = None

    for env_candidate in (
        Path(__file__).resolve().parent / ".env",
        Path(__file__).resolve().parent.parent / ".env",
    ):
        if env_candidate.exists():
            try:
                for raw_line in env_candidate.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line = raw_line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k_part, v_part = line.split("=", 1)
                    k_clean = k_part.strip().strip('"').strip("'")
                    v_clean = v_part.strip().strip('"').strip("'")
                    if k_clean and v_clean:
                        os.environ.setdefault(k_clean, v_clean)
            except Exception:
                pass

    t_start = time.monotonic()
    q_count = int(count or 5)
    if q_count not in (5, 10, 20, 30):
        q_count = max(1, min(q_count, 30))

    if q_count <= 10:
        hard_cap = 20.0
    elif q_count <= 20:
        hard_cap = 30.0
    else:
        hard_cap = 40.0

    max_out_tokens = 2200 if q_count <= 10 else (3600 if q_count <= 20 else 5000)

    def _rem() -> float:
        return max(0.0, hard_cap - (time.monotonic() - t_start))

    def _env_ci(*names: str) -> str:
        env_lower = {k.lower(): (v or "").strip() for k, v in os.environ.items() if (v or "").strip()}
        for name in names:
            val = (os.getenv(name) or "").strip()
            if val:
                return val
            val_l = env_lower.get(name.lower(), "")
            if val_l:
                return val_l
        return ""

    def _split_keys(raw_val: str) -> list[str]:
        if not raw_val:
            return []
        return [x.strip() for x in raw_val.replace("\n", ",").replace(";", ",").split(",") if x.strip()]

    diff_norm = (difficulty or "medium").strip().lower()
    if diff_norm not in ("easy", "medium", "hard"):
        diff_norm = "medium"

    type_raw = (question_type or "mixed").strip().lower()
    if type_raw in ("mcq", "multiple_choice", "multiple-choice"):
        type_norm = "mcq"
    elif type_raw in ("solve", "problem", "problems", "short_answer", "short-answer"):
        type_norm = "solve"
    else:
        type_norm = "mixed"

    mode_norm = (chapters_mode or "all").strip().lower()
    chapter_nums: list[int] = []
    if chapters_text:
        for m in re.findall(r"(?:chapter|ch|شابتر)?\s*0*([1-6])", chapters_text, flags=re.IGNORECASE):
            n = int(m)
            if n not in chapter_nums:
                chapter_nums.append(n)

    if mode_norm == "select" and chapter_nums:
        selected_ch_nums = chapter_nums
    else:
        mode_norm = "all"
        selected_ch_nums = [1, 2, 3, 4, 5, 6]

    lang_norm = "ar" if (lang or "").strip().lower().startswith("ar") else "en"
    lang_rule = (
        "Write ALL questions, options, answers, and explanations in clear Arabic with accurate English networking terms where needed."
        if lang_norm == "ar"
        else "Write ALL questions, options, answers, and explanations strictly in clear technical English."
    )

    hints_map = getattr(rag_service, "_CHAPTER_HINTS", {}) if isinstance(getattr(rag_service, "_CHAPTER_HINTS", None), dict) else {}

    def _spread_chapter_chunks(docs: list[dict], max_total_chars: int = 2400) -> str:
        """ينتقي مقاطع موزّعة من بداية ووسط ونهاية الشابتر دون تضخيم النص."""
        clean_chunks: list[str] = []
        seen_ids: set[str] = set()
        for d in docs:
            if not isinstance(d, dict):
                continue
            did = str(d.get("id") or d.get("_id") or "")
            txt = " ".join(str(d.get("chunk_text") or "").split()).strip()
            if not txt or len(txt) < 40:
                continue
            key = did or txt[:80]
            if key in seen_ids:
                continue
            seen_ids.add(key)
            clean_chunks.append(txt)

        if not clean_chunks:
            return ""

        n = len(clean_chunks)
        if n <= 4:
            picked = clean_chunks
        else:
            idxs = sorted({0, n // 3, (2 * n) // 3, n - 1, n // 2})
            picked = [clean_chunks[i] for i in idxs if i < n]

        per_piece = max(260, min(650, max_total_chars // max(1, len(picked))))
        parts: list[str] = []
        used = 0
        for idx_p, piece in enumerate(picked, 1):
            if used >= max_total_chars:
                break
            take = piece[: min(per_piece, max_total_chars - used)].strip()
            if take:
                parts.append(f"[Part {idx_p}/{len(picked)}] {take}")
                used += len(take)
        return "\n".join(parts)

    chapter_materials: dict[str, str] = {
        f"Chapter {n}": f"Core topics of Chapter {n}: {str(hints_map.get(n) or 'Computer Networks').strip()}"
        for n in selected_ch_nums
    }

    def _fetch_ch_safe(ch_num: int) -> tuple[str, str]:
        lbl = f"Chapter {ch_num}"
        hint = str(hints_map.get(ch_num) or "").strip()
        q_txt = f"{lbl} {hint} overview mechanisms protocols examples problems".strip()
        try:
            docs = []
            if hasattr(rag_service, "retrieve_context_by_chapters"):
                docs = rag_service.retrieve_context_by_chapters(q_txt, [ch_num], top_k=12) or []
            elif hasattr(rag_service, "retrieve_context"):
                raw_d = rag_service.retrieve_context(q_txt, top_k=10) or []
                docs = [
                    d for d in raw_d
                    if isinstance(d, dict)
                    and (not hasattr(rag_service, "_doc_matches_chapters") or rag_service._doc_matches_chapters(d, [ch_num]))
                ]
            strict_d = [
                d for d in docs
                if isinstance(d, dict)
                and (not hasattr(rag_service, "_doc_matches_chapters") or rag_service._doc_matches_chapters(d, [ch_num]))
            ]
            target_docs = strict_d if strict_d else docs
            spread_txt = _spread_chapter_chunks(target_docs, max_total_chars=2200)
            if spread_txt:
                return lbl, spread_txt
            if target_docs:
                txt = format_context_blocks(target_docs[:4]).strip()
                if txt:
                    return lbl, txt[:2200]
        except Exception:
            pass
        return lbl, chapter_materials[lbl]

    m_pool = ThreadPoolExecutor(max_workers=min(6, max(1, len(selected_ch_nums))))
    try:
        fut_to_ch = {m_pool.submit(_fetch_ch_safe, n): n for n in selected_ch_nums}
        fetch_budget = min(7.5, max(3.0, _rem() * 0.28))
        try:
            for fut in as_completed(fut_to_ch, timeout=fetch_budget):
                try:
                    lbl, m_txt = fut.result(timeout=0.4)
                    if m_txt:
                        chapter_materials[lbl] = m_txt
                except Exception:
                    pass
        except Exception:
            for fut, n in fut_to_ch.items():
                if fut.done():
                    try:
                        lbl, m_txt = fut.result(timeout=0.2)
                        if m_txt:
                            chapter_materials[lbl] = m_txt
                    except Exception:
                        pass
    finally:
        m_pool.shutdown(wait=False, cancel_futures=True)

    available_chapters = [f"Chapter {n}" for n in selected_ch_nums]

    diff_guidance = {
        "easy": "Clear conceptual exam questions testing real mechanisms in this chapter (never ask section numbers, TOC, or outline structure).",
        "medium": "Substantial analytical and numerical networking problems requiring multi-step reasoning from this chapter's actual mechanisms (avoid trivial definition recall).",
        "hard": "Rigorous university-level exam problems: multi-step quantitative calculations, protocol state/edge-case analysis, and tricky distractors strictly within this chapter's material.",
    }[diff_norm]

    type_rule = {
        "mcq": 'Every question MUST be type "mcq" with 4 distinct, non-trivial technical options ("A) ...", "B) ...", "C) ...", "D) ...").',
        "solve": 'Every question MUST be type "solve" with "options": [] and a concrete calculation/analysis problem with clear step-by-step derivation in "answer" and "explanation".',
        "mixed": 'Roughly half "mcq" (4 distinct options) and half "solve" ("options": [], concrete calculation/problem-solving questions with "options": []).',
    }[type_norm]

    groq_keys = _split_keys(_env_ci("Groq_API_KEY", "GROQ_API_KEY"))
    g_keys = _split_keys(_env_ci("Google_API_KEY", "GOOGLE_API_KEY") or (GOOGLE_API_KEY or ""))
    or_keys = _split_keys(_env_ci("OpenRouter_API_KEY", "OPENROUTER_API_KEY") or (OPENROUTER_API_KEY or ""))

    key_slots: list[tuple[str, str, str]] = []
    for k in groq_keys:
        key_slots.append(("groq", k, "llama-3.1-8b-instant"))
    for k in g_keys:
        key_slots.append(("google", k, "gemini-3.5-flash-lite"))
    for k in or_keys:
        key_slots.append(("openrouter", k, "nvidia/nemotron-3.5-lightning:free"))

    if not key_slots:
        raise RuntimeError("No LLM API key configured (Groq_API_KEY / Google_API_KEY / OpenRouter_API_KEY).")

    def _call_provider(prompt: str, kind: str, api_key: str, model_name: str, t_s: float) -> str:
        if kind == "groq":
            r = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": model_name,
                    "messages": [{"role": "user", "content": prompt}],
                    "response_format": {"type": "json_object"},
                    "max_tokens": max_out_tokens,
                    "temperature": 0.4,
                },
                timeout=t_s,
            )
            r.raise_for_status()
            return (r.json()["choices"][0]["message"]["content"] or "").strip()
        if kind == "openrouter":
            r = requests.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": model_name,
                    "messages": [{"role": "user", "content": prompt}],
                    "response_format": {"type": "json_object"},
                    "max_tokens": max_out_tokens,
                    "temperature": 0.4,
                },
                timeout=t_s,
            )
            r.raise_for_status()
            return (r.json()["choices"][0]["message"]["content"] or "").strip()
        if genai is None:
            raise RuntimeError("google.genai SDK not available")
        g_client = genai.Client(api_key=api_key)
        g_cfg = None
        if genai_types is not None:
            try:
                g_cfg = genai_types.GenerateContentConfig(response_mime_type="application/json", temperature=0.4)
            except Exception:
                g_cfg = None
        resp = (
            g_client.models.generate_content(model=model_name, contents=prompt, config=g_cfg)
            if g_cfg is not None
            else g_client.models.generate_content(model=model_name, contents=prompt)
        )
        txt = (getattr(resp, "text", None) or "").strip()
        if not txt:
            raise ValueError("Empty Gemini response")
        return txt

    def _run_key_chain(prompt: str, preferred_idx: int, max_single: float = 16.0) -> str:
        n_s = len(key_slots)
        ordered = [key_slots[preferred_idx % n_s]] + [
            key_slots[i] for i in range(n_s) if i != (preferred_idx % n_s)
        ]
        last_err: Exception | None = None
        for idx_try, (kind, api_key, m_name) in enumerate(ordered):
            rem = _rem()
            if rem <= 1.5:
                break
            t_c = min(max_single, max(5.0, rem - 1.0)) if idx_try == 0 else min(11.0, max(4.0, rem - 1.0))
            try:
                out = _call_provider(prompt, kind, api_key, m_name, t_c)
                if out and out.strip():
                    return out.strip()
            except Exception as exc:
                last_err = exc
                continue
        raise RuntimeError(f"LLM providers failed: {last_err}")

    def _strip_chapter_from_question(txt: str) -> str:
        cleaned = re.sub(
            r"\b(?:according to|in|from|within|under|of)\s+(?:the\s+)?(?:chapter|ch\.?)\s*0*[1-6](?:\s+outline)?\b[:,-\s]*",
            " ",
            txt,
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(r"\b(?:chapter|ch\.?)\s*0*[1-6]\b", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\bشابتر\s*0*[1-6]\b", "", cleaned)
        cleaned = re.sub(r"\bsection\s+\d+(?:\.\d+)?\b", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s+([,?.!:])", r"\1", cleaned)
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,:-")
        if cleaned and cleaned[0].islower():
            cleaned = cleaned[0].upper() + cleaned[1:]
        return cleaned

    def _ensure_chapter_in_explanation(exp_txt: str, ans_txt: str, ch_lbl: str) -> str:
        base = (exp_txt or "").strip() or (ans_txt or "").strip()
        if not base:
            return f"[{ch_lbl}]"
        if re.search(rf"\b{re.escape(ch_lbl)}\b", base, flags=re.IGNORECASE):
            return base
        return f"[{ch_lbl}] {base}"

    def _norm_q(item: dict, allowed_chs: list[str], fallback_ch: str) -> dict | None:
        if not isinstance(item, dict):
            return None
        q_txt = _strip_chapter_from_question(_sanitize_quiz_text(str(item.get("question") or "").strip()))
        if len(q_txt) < 18:
            return None
        low_q = q_txt.lower()
        if any(bad in low_q for bad in (
            "which section number",
            "section number is dedicated",
            "chapter outline",
            "table of contents",
            "listed under section",
            "list the exact three",
        )):
            return None

        raw_ch = _sanitize_quiz_text(str(item.get("chapter") or "").strip())
        ch_match = re.search(r"(?:chapter|ch|شابتر)?\s*0*([1-6])", raw_ch, flags=re.IGNORECASE)
        chosen_ch = fallback_ch
        if ch_match:
            cand = f"Chapter {int(ch_match.group(1))}"
            if cand in allowed_chs:
                chosen_ch = cand

        q_tp = str(item.get("type") or ("mcq" if type_norm == "mcq" else "solve")).strip().lower()
        if q_tp not in {"mcq", "solve"}:
            q_tp = "mcq" if type_norm == "mcq" else "solve"

        raw_opts = item.get("options") if isinstance(item.get("options"), list) else []
        opts: list[str] = []
        seen_bodies: set[str] = set()
        for o in raw_opts:
            co = _strip_chapter_from_question(_sanitize_quiz_text(str(o).strip()))
            if not co:
                continue
            bkey = " ".join(re.sub(r"^[A-Da-d][\).:-]\s*", "", co).strip().lower().split())
            if not bkey or bkey in seen_bodies:
                continue
            seen_bodies.add(bkey)
            opts.append(co)

        ans = _sanitize_quiz_text(str(item.get("answer") or "").strip())
        exp_raw = _sanitize_quiz_text(str(item.get("explanation") or "").strip())
        if not ans and not exp_raw:
            return None

        if q_tp == "solve":
            opts = []
        else:
            if len(opts) < 4:
                return None

        exp_final = _ensure_chapter_in_explanation(exp_raw, ans, chosen_ch)

        return {
            "id": 0,
            "chapter": chosen_ch,
            "type": q_tp,
            "question": q_txt,
            "options": opts[:4] if q_tp == "mcq" else [],
            "answer": ans or exp_final,
            "explanation": exp_final,
        }

    def _run_batch(w_chs: list[str], w_n: int, start_id: int, key_idx: int, max_single: float = 9.5) -> list[dict]:
        try:
            if w_n <= 0 or _rem() <= 1.5:
                return []
            per_c = w_n // len(w_chs)
            rem_c = w_n % len(w_chs)
            plan_lines, mat_sections = [], []
            for idx_c, c_lbl in enumerate(w_chs):
                cnt_c = per_c + (1 if idx_c < rem_c else 0)
                if cnt_c > 0:
                    plan_lines.append(
                        f'- {c_lbl}: generate EXACTLY {cnt_c} questions with chapter="{c_lbl}" distributed evenly across the beginning, middle, and end of {c_lbl}\'s material.'
                    )
                mat_sections.append(f"--- {c_lbl} ---\n{(chapter_materials.get(c_lbl) or '')[:2200]}")

            prompt = (
                f"Generate EXACTLY {w_n} exam questions starting at id {start_id} strictly from each assigned chapter's own material.\n"
                "STRICT RULES:\n"
                "1. NEVER write 'Chapter X', 'Ch X', 'شابتر X', or section numbers inside 'question' or 'options'.\n"
                "2. Keep each chapter strictly isolated: do NOT bring concepts or terms from other chapters outside the assigned chapter's material.\n"
                "3. Spread the questions evenly across the full chapter (early concepts, middle mechanisms/protocols, and later topics/examples) rather than clustering on one part.\n"
                "4. Make questions challenging, clear, and substantive for the requested difficulty; avoid trivial definition/outline questions.\n"
                "5. In 'explanation', clearly explain why the answer is right / show concise step-by-step derivation, and note the source chapter reference.\n"
                + "\n".join(plan_lines)
                + f"\nDifficulty: {diff_norm}. {diff_guidance}\n"
                f"Type rule: {type_rule}\n"
                f"{lang_rule}\n"
                "=== ASSIGNED MATERIAL ===\n"
                + "\n\n".join(mat_sections)
                + "\nReturn ONLY valid JSON:\n"
                '{"questions": ['
                f'{{"id": {start_id}, "chapter": "{w_chs[0]}", "type": "mcq", "question": "...", "options": ["A) ...", "B) ...", "C) ...", "D) ..."], "answer": "A) ...", "explanation": "..."}},'
                f'{{"id": {start_id + 1}, "chapter": "{w_chs[0]}", "type": "solve", "question": "...", "options": [], "answer": "...", "explanation": "..."}}'
                ']}'
            )
            raw = _run_key_chain(prompt, preferred_idx=key_idx, max_single=max_single)
            parsed = _parse_quiz_json_safely(raw)
            items = parsed.get("questions") if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
            out: list[dict] = []
            if isinstance(items, list):
                for idx_i, it in enumerate(items):
                    if isinstance(it, dict):
                        fb_c = w_chs[idx_i % len(w_chs)]
                        nq = _norm_q(it, w_chs, fb_c)
                        if nq:
                            out.append(nq)
            return out
        except Exception:
            return []

    n_workers = 2 if q_count >= 20 else 1
    n_workers = min(n_workers, q_count)
    worker_tasks: list[tuple[list[str], int, int, int]] = []

    if n_workers == 1:
        worker_tasks.append((available_chapters, q_count, 1, 0))
    else:
        buckets: list[list[str]] = [[] for _ in range(n_workers)]
        for idx_c, c_lbl in enumerate(available_chapters):
            buckets[idx_c % n_workers].append(c_lbl)

        base_q = q_count // n_workers
        rem_q = q_count % n_workers
        cur_id = 1
        for wi in range(n_workers):
            cnt_w = base_q + (1 if wi < rem_q else 0)
            chs_w = buckets[wi] or available_chapters
            worker_tasks.append((chs_w, cnt_w, cur_id, wi))
            cur_id += cnt_w

    merged: list[dict] = []
    seen_q: set[str] = set()

    def _collect(items: list[dict]) -> None:
        for q in items:
            if len(merged) >= q_count:
                break
            qk = " ".join(q["question"].lower().split())
            if qk not in seen_q:
                seen_q.add(qk)
                merged.append(q)

    if len(worker_tasks) == 1:
        w_chs, w_n, sid, k_idx = worker_tasks[0]
        _collect(_run_batch(w_chs, w_n, sid, k_idx, max_single=18.0 if q_count >= 20 else 15.0))
    else:
        pool = ThreadPoolExecutor(max_workers=len(worker_tasks))
        try:
            futs = [pool.submit(_run_batch, w_chs, w_n, sid, k_idx, 18.0 if q_count >= 20 else 15.0) for w_chs, w_n, sid, k_idx in worker_tasks]
            wait_cap = max(12.0, _rem() - 4.0)
            try:
                for fut in as_completed(futs, timeout=wait_cap):
                    try:
                        _collect(fut.result(timeout=0.4))
                    except Exception:
                        pass
            except Exception:
                for fut in futs:
                    if fut.done():
                        try:
                            _collect(fut.result(timeout=0.2))
                        except Exception:
                            pass
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    topup_round = 0
    while len(merged) < q_count and _rem() >= 6.0 and topup_round < 1:
        topup_round += 1
        missing = q_count - len(merged)
        extra = _run_batch(available_chapters, missing, len(merged) + 1, topup_round, max_single=min(7.5, _rem() - 1.0))
        if not extra:
            break
        _collect(extra)

    if not merged:
        raise RuntimeError("Failed to generate quiz questions from course material.")

    random.shuffle(merged)
    for i, item in enumerate(merged, 1):
        item["id"] = i

    return {
        "count": len(merged),
        "difficulty": diff_norm,
        "question_type": type_norm,
        "chapters_mode": mode_norm,
        "chapters": available_chapters,
        "questions": merged,
    }


