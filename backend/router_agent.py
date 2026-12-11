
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
    """يولّد كويزاً منظماً من مادة شبكات الحاسوب بعدد دقيق وموزع على الشابترات مع معالجة JSON آمنة."""
    import json
    import re
    import requests
    from rag_service import (
        GOOGLE_API_KEY,
        OPENROUTER_API_KEY,
        GEMINI_MODEL,
        retrieve_context,
        format_context_blocks,
    )

    try:
        from google import genai
        from google.genai import types as genai_types
    except Exception:
        genai = None
        genai_types = None

    q_count = int(count or 5)
    if q_count not in (5, 10, 20, 30):
        q_count = max(1, min(q_count, 30))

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
        chapters_list = [f"Chapter {n}" for n in chapter_nums]
    else:
        mode_norm = "all"
        chapters_list = [f"Chapter {i}" for i in range(1, 7)]

    base_per_ch = q_count // len(chapters_list)
    remainder = q_count % len(chapters_list)
    per_chapter_targets = [
        f"{ch}: ~{base_per_ch + (1 if idx < remainder else 0)}"
        for idx, ch in enumerate(chapters_list)
    ]

    lang_norm = "ar" if (lang or "").strip().lower().startswith("ar") else "en"
    lang_rule = "Write ALL questions, options, answers, explanations, and step-by-step solution methods strictly in clear technical English."
    lang_rule = "Write ALL questions, options, answers, explanations, and step-by-step solution methods strictly in clear technical English."

    chapter_contexts: dict[str, str] = {}
    all_chunks_collected = []
    for ch_label in chapters_list:
        ch_q = f"{ch_label} computer networks"
        ch_chunks = retrieve_context(ch_q, top_k=8)
        # تفضيل المقاطع التي تنتمي فعلاً لنفس الشابتر إن وُجدت وسوم شابتر أو أرقام في النص
        ch_num_m = re.search(r"(\d+)", ch_label)
        ch_num_s = ch_num_m.group(1) if ch_num_m else ""
        filtered_chunks = []
        if ch_num_s and ch_chunks:
            for c in ch_chunks:
                c_str = str(c)
                has_other_ch = bool(re.search(rf"\b(?:chapter|ch)\s*0*(?!{ch_num_s}\b)[1-9]\d*\b", c_str, flags=re.IGNORECASE))
                matches_this_ch = bool(re.search(rf"\b(?:chapter|ch)\s*0*{ch_num_s}\b", c_str, flags=re.IGNORECASE))
                if matches_this_ch and not has_other_ch:
                    filtered_chunks.append(c)
                elif not has_other_ch:
                    filtered_chunks.append(c)
        chosen_chunks = filtered_chunks if filtered_chunks else ch_chunks
        if chosen_chunks:
            chapter_contexts[ch_label] = format_context_blocks(chosen_chunks)
            all_chunks_collected.extend(chosen_chunks)
        else:
            chapter_contexts[ch_label] = ""

    if mode_norm == "select" and not any(chapter_contexts.values()):
        raise ValueError(f"لا توجد مقاطع متوفرة للشابترات: {chapters_list}")

    context_txt = format_context_blocks(all_chunks_collected) if all_chunks_collected else _load_full_syllabus_text()[:6000]

    type_rule = {
        "mcq": "Every question MUST be multiple-choice (type: \"mcq\") with 4 distinct options (A, B, C, D).",
        "solve": "Every question MUST be problem-solving / short-answer (type: \"solve\") with options [].",
        "mixed": "Mix multiple-choice (type: \"mcq\", 4 options) and problem-solving (type: \"solve\", options []).",
    }[type_norm]

    def _get_env_key(*names: str) -> str:
        import os
        for name in names:
            val = (os.getenv(name) or "").strip()
            if val:
                return val
        return ""

    GROQ_MODELS = [
        "llama-3.3-70b-versatile",
        "llama-3.1-8b-instant",
    ]
    OPENROUTER_MODELS = [
        "google/gemini-2.5-flash",
        "qwen/qwen3-32b",
    ]
    GEMINI_MODELS = [
        m for m in [
            "gemini-3.5-flash",
            "gemini-2.5-flash",
            (GEMINI_MODEL or "").strip(),
        ] if m
    ]

    def _call_groq_model(prompt: str, api_key: str, model_name: str, timeout_s: float = 9.0) -> str:
        r = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model_name,
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"},
                "temperature": 0.3,
            },
            timeout=timeout_s,
        )
        r.raise_for_status()
        return (r.json()["choices"][0]["message"]["content"] or "").strip()

    def _call_openrouter_model(prompt: str, api_key: str, model_name: str, timeout_s: float = 9.0) -> str:
        r = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model_name,
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"},
                "temperature": 0.3,
            },
            timeout=timeout_s,
        )
        r.raise_for_status()
        return (r.json()["choices"][0]["message"]["content"] or "").strip()

    def _call_gemini_model(prompt: str, api_key: str, model_name: str) -> str:
        if genai is None:
            raise RuntimeError("google.genai SDK not available")
        g_client = genai.Client(api_key=api_key)
        g_cfg = None
        if genai_types is not None:
            try:
                g_cfg = genai_types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.3,
                )
            except Exception:
                g_cfg = None
        resp = (
            g_client.models.generate_content(model=model_name, contents=prompt, config=g_cfg)
            if g_cfg is not None
            else g_client.models.generate_content(model=model_name, contents=prompt)
        )
        txt_out = (getattr(resp, "text", None) or "").strip()
        if not txt_out:
            raise ValueError(f"Empty response from Gemini model {model_name}")
        return txt_out

    def _split_keys(raw_val: str) -> list[str]:
        if not raw_val:
            return []
        parts = [x.strip() for x in raw_val.replace("\n", ",").replace(";", ",").split(",")]
        return [x for x in parts if x]

    def _invoke_llm(prompt: str, preferred_slot: int = 0) -> str:
        import time

        deadline = time.monotonic() + 5.5
        groq_keys = _split_keys(_get_env_key("Groq_API_KEY", "GROQ_API_KEY"))
        or_keys = _split_keys(_get_env_key("OpenRouter_API_KEY", "OPENROUTER_API_KEY") or (OPENROUTER_API_KEY or ""))
        g_keys = _split_keys(_get_env_key("Google_API_KEY", "GOOGLE_API_KEY") or (GOOGLE_API_KEY or ""))

        provider_pools: list[tuple[str, str, list[str]]] = []
        for k in groq_keys:
            provider_pools.append(("groq", k, GROQ_MODELS))
        for k in or_keys:
            provider_pools.append(("openrouter", k, OPENROUTER_MODELS))
        for k in g_keys:
            provider_pools.append(("google", k, list(dict.fromkeys(GEMINI_MODELS))))

        if not provider_pools:
            raise RuntimeError("No LLM API key configured.")

        n_pools = len(provider_pools)
        start_idx = preferred_slot % n_pools
        ordered_pools = provider_pools[start_idx:] + provider_pools[:start_idx]

        last_err: Exception | None = None
        for round_idx in range(1):
            for kind, api_key, models in ordered_pools:
                rem_t = deadline - time.monotonic()
                if rem_t <= 1.2:
                    break
                if round_idx >= len(models):
                    continue
                m_name = models[round_idx]
                t_call = max(1.8, min(3.5, rem_t))
                try:
                    if kind == "groq":
                        out = _call_groq_model(prompt, api_key, m_name, timeout_s=t_call)
                    elif kind == "openrouter":
                        out = _call_openrouter_model(prompt, api_key, m_name, timeout_s=t_call)
                    else:
                        out = _call_gemini_model(prompt, api_key, m_name)
                    if out and out.strip():
                        return out.strip()
                except Exception as exc:
                    last_err = exc
                    continue
            if time.monotonic() >= deadline - 1.2:
                break

        raise RuntimeError(f"Fast multi-key quiz generation failed: {last_err}")

    all_chs = chapters_list if chapters_list else ["Chapter 1"]
    if len(all_chs) <= 2:
        key1_chapters = list(all_chs)
        key2_chapters = list(all_chs)
    elif len(all_chs) <= 4:
        mid_ch = max(1, len(all_chs) // 2)
        key1_chapters = all_chs[:mid_ch]
        key2_chapters = all_chs[mid_ch:]
    else:
        key1_chapters = all_chs[:3]
        key2_chapters = all_chs[3:6]
    if not key1_chapters:
        key1_chapters = list(all_chs)
    if not key2_chapters:
        key2_chapters = list(key1_chapters)

    def _call_llm_batch(
        batch_n: int,
        batch_chapters: list[str],
        start_index: int,
        slot_idx: int = 0,
        avoid_questions: list[str] | None = None,
    ) -> list[dict]:
        b_chs = batch_chapters if batch_chapters else ["Chapter 1"]
        assigned_per_q = [b_chs[i % len(b_chs)] for i in range(batch_n)]
        q_ch_map = ", ".join(
            f"q#{start_index + i}->{assigned_per_q[i]}" for i in range(batch_n)
        )
        angle_hint = ""
        if len(b_chs) <= 2:
            angle_hint = (
                "Since only 1-2 chapters are selected, vary question angles across definitions, "
                "protocol mechanics, numerical/analytical calculations, comparisons, and edge cases.\n"
            )
        avoid_block = ""
        if avoid_questions:
            sample_avoid = [q[:110] for q in avoid_questions[-24:]]
            avoid_block = (
                "Do NOT repeat or closely rephrase any of these previously generated questions:\n- "
                + "\n- ".join(sample_avoid)
                + "\n"
            )
        scoped_ctx_parts = []
        for ch_item in b_chs:
            c_txt = (chapter_contexts.get(ch_item) or "").strip()
            if c_txt:
                scoped_ctx_parts.append(f"[{ch_item} Context]\n{c_txt[:900]}")
        scoped_context = "\n\n".join(scoped_ctx_parts) if scoped_ctx_parts else context_txt[:1000]

        prompt = (
            f"You are a Computer Networks quiz generator.\n"
            f"Generate EXACTLY {batch_n} distinct, non-overlapping questions starting at id {start_index}.\n"
            f"Assign each question in this batch to its chapter: {q_ch_map}.\n"
            f"STRICT RULE: Every question MUST come strictly from the assigned chapter's own material/context. Do NOT pull topics from other chapters.\n"
            f"Keep questions clean, well-structured, and focused on the chapter's actual content. Keep explanations simple, clear, and concise without repeating text.\n"
            f"Difficulty: {diff_norm}. Question type rule: {type_rule}\n"
            f"{lang_rule}\n"
            f"{angle_hint}"
            f"{avoid_block}"
            "Ensure all JSON strings properly escape quotes and backslashes.\n"
            f"Chapter Context:\n{scoped_context[:1800]}\n\n"
            "Return ONLY a valid JSON object matching this exact schema:\n"
            '{"questions": [{"id": 1, "chapter": "Chapter 1", "type": "mcq", "question": _sanitize_quiz_text("...", "options": ["A) ...", "B) ...", "C) ...", "D) ..."], "answer": _sanitize_quiz_text("...", "explanation": _sanitize_quiz_text("concise technical explanation"}]}')
        raw_text = _invoke_llm(prompt, preferred_slot=slot_idx)
        parsed = _parse_quiz_json_safely(raw_text)
        questions = parsed.get("questions") if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
        if isinstance(questions, list) and questions:
            out_items: list[dict] = []
            for idx_q, q_obj in enumerate(questions):
                if isinstance(q_obj, dict):
                    q_copy = dict(q_obj)
                    if not str(q_copy.get("chapter") or "").strip():
                        q_copy["chapter"] = assigned_per_q[idx_q % len(assigned_per_q)]
                    out_items.append(q_copy)
            return out_items
        raise ValueError("Model returned empty quiz questions.")

    from concurrent.futures import ThreadPoolExecutor, as_completed

    batch_size = 10 if q_count >= 16 else (6 if q_count >= 8 else q_count)
    batch_specs: list[tuple[int, int, int, list[str]]] = []
    cur_start = 1
    rem_q = q_count
    batch_num = 0
    while rem_q > 0:
        b_n = min(batch_size, rem_q)
        slot_for_batch = batch_num % 2
        chs_for_batch = key1_chapters if slot_for_batch == 0 else key2_chapters
        batch_specs.append((b_n, cur_start, slot_for_batch, chs_for_batch))
        cur_start += b_n
        rem_q -= b_n
        batch_num += 1

    raw_merged: list[dict] = []
    if len(batch_specs) == 1:
        b_n0, s0_b, sl0, chs0 = batch_specs[0]
        raw_merged = _call_llm_batch(b_n0, chs0, s0_b, slot_idx=sl0)
    else:
        batch_results: dict[int, list[dict]] = {}
        import time as _t_mod
        import time as _t_mod
        _q_budget = 6.5 if q_count <= 5 else (9.0 if q_count <= 10 else 11.5)
        _quiz_start = _t_mod.monotonic()
        _quiz_deadline = _quiz_start + _q_budget
        _wait_timeout = max(4.0, _q_budget - 0.5)
        _quiz_deadline = _quiz_start + _q_budget
        pool = ThreadPoolExecutor(max_workers=min(4, len(batch_specs)))
        try:
            fut_map = {
                pool.submit(_call_llm_batch, b_n, chs_b, s_idx_b, sl_b, None): s_idx_b
                for b_n, s_idx_b, sl_b, chs_b in batch_specs
            }
            try:
                for fut in as_completed(fut_map, timeout=_wait_timeout):
                    s_idx_b = fut_map[fut]
                    try:
                        batch_results[s_idx_b] = fut.result(timeout=1.0)
                    except Exception:
                        batch_results[s_idx_b] = []
            except Exception:
                pass
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        for _, s_idx_b, _, _ in batch_specs:
            raw_merged.extend(batch_results.get(s_idx_b, []))

    collected: list[dict] = []
    seen_questions: set[str] = set()
    for item in raw_merged:
        if len(collected) >= q_count:
            break
        if not isinstance(item, dict):
            continue
        q_text = str(item.get("question") or "").strip()
        if len(q_text) < 6:
            continue
        norm_q = " ".join(q_text.lower().split())
        if norm_q in seen_questions:
            continue
        seen_questions.add(norm_q)
        q_type = str(item.get("type") or ("mcq" if type_norm == "mcq" else "solve")).strip().lower()
        if q_type not in {"mcq", "solve"}:
            q_type = "mcq" if type_norm == "mcq" else "solve"
        opts = item.get("options") if isinstance(item.get("options"), list) else []
        if q_type == "solve":
            opts = []
        assigned_ch = str(item.get("chapter") or chapters_list[len(collected) % len(chapters_list)]).strip()
    if "_quiz_deadline" not in locals():
        import time as _t_mod
        _fb_b = 8.0 if q_count <= 5 else (11.0 if q_count <= 10 else (14.0 if q_count <= 20 else 16.0))
        _quiz_deadline = _t_mod.monotonic() + _fb_b

    extra_rounds = 0
    while False:
        extra_rounds += 1
        remaining = q_count - len(collected)
        current_batch_n = min(10, remaining)
        try:
            batch_items = _call_llm_batch(current_batch_n, chapters_list, len(collected) + 1, slot_idx=2)
        except Exception:
            batch_items = []
        for item in batch_items:
            if len(collected) >= q_count:
                break
            if not isinstance(item, dict):
                continue
            q_text = str(item.get("question") or "").strip()
            if len(q_text) < 6:
                continue
            norm_q = " ".join(q_text.lower().split())
            if norm_q in seen_questions:
                continue
            seen_questions.add(norm_q)
            q_type = str(item.get("type") or ("mcq" if type_norm == "mcq" else "solve")).strip().lower()
            if q_type not in {"mcq", "solve"}:
                q_type = "mcq" if type_norm == "mcq" else "solve"
            opts = item.get("options") if isinstance(item.get("options"), list) else []
            if q_type == "solve":
                opts = []
            assigned_ch = str(item.get("chapter") or chapters_list[len(collected) % len(chapters_list)]).strip()
            collected.append({
                "id": len(collected) + 1,
                "chapter": assigned_ch,
                "type": q_type,
                "question": _sanitize_quiz_text(q_text),
                "options": opts,
                "answer": _sanitize_quiz_text(str(item.get("answer") or "").strip()),
                "explanation": _sanitize_quiz_text(str(item.get("explanation") or "").strip()),
            })

    ctx_lines = [ln.strip() for ln in (context_txt or "").splitlines() if len(ln.strip()) > 25]
    idx_fb = 0
    import re as _re_clean

    def _clean_line(raw: str) -> str:
        s = _re_clean.sub(r"https?://\S+|www\.\S+", " ", raw or "")
        s = _re_clean.sub(r"\b[\w\-.]+\.(?:pdf|pptx?|docx?|txt|md)(?:_p\d+)?(?:_c\d+)?\b", " ", s, flags=_re_clean.IGNORECASE)
        s = _re_clean.sub(r"(?:المصدر|Source)\s*[:：]\s*[^\n]+", " ", s, flags=_re_clean.IGNORECASE)
        s = _re_clean.sub(r"[♦•▪◆■□●○★☆►▸▶▼▲]+", " ", s)
        s = _re_clean.sub(r"\s+", " ", s).strip(" -–—:;,.?؟!\t\r\n")
        if len(s) < 35 or len(s) > 165:
            return ""
        low = s.lower()
        blocked = (
            "syllabus", "table of contents", "jordan university of science",
            "chapter 1 computer networks and the internet 1", "1.1.1 a nuts-and-bolts",
        )
        if any(b in low for b in blocked):
            return ""
        alpha = sum(ch.isalpha() for ch in s)
        digits = sum(ch.isdigit() for ch in s)
        if alpha < 25 or (digits / max(1, len(s))) > 0.18:
            return ""
        return s

    clean_notes: list[str] = []
    for ln in (context_txt or "").splitlines():
        cl = _clean_line(ln)
        if cl and cl not in clean_notes:
            clean_notes.append(cl)
        if len(clean_notes) >= 20:
            break

    technical_cases = [
        (
            "TCP Congestion Control & Window Dynamics",
            "A TCP Reno sender has MSS = 1460 bytes, RTT = 100 ms, and cwnd = 32 KB when it receives 3 duplicate ACKs. Explain how cwnd and ssthresh update upon fast recovery, how congestion avoidance behaves per RTT, and how frequent packet loss every 6 RTTs affects effective throughput.",
            [
                "A) ssthresh = 16 KB, cwnd enters fast recovery around ssthresh + 3*MSS then grows ~1 MSS/RTT in congestion avoidance; periodic loss caps window growth",
                "B) cwnd drops to 0 bytes permanently until a 10-second timeout expires and disables duplicate ACK detection",
                "C) cwnd doubles every RTT even after 3 duplicate ACKs while ssthresh is ignored",
                "D) Fast recovery converts TCP into an unacknowledged UDP stream with no sequence tracking",
            ],
            "A) ssthresh = 16 KB, cwnd enters fast recovery around ssthresh + 3*MSS then grows ~1 MSS/RTT in congestion avoidance; periodic loss caps window growth",
            "Step-by-step solution: 1) On triple duplicate ACK, multiplicative decrease sets ssthresh = max(2*MSS, cwnd/2) = 16 KB (from 32 KB). 2) Fast recovery inflates cwnd to ssthresh + 3*MSS (~20.38 KB) and adds 1 MSS per extra dup ACK, then resets cwnd = ssthresh upon new ACK. 3) During congestion avoidance, cwnd increases linearly (~1 MSS per RTT); frequent losses every 6 RTTs keep cwnd well below peak BDP.",
        ),
        (
            "CIDR Subnetting & Longest-Prefix Matching",
            "A router contains two forwarding entries: 192.168.16.0/20 -> Interface A and 192.168.22.0/23 -> Interface B. Determine which interface receives a packet addressed to 192.168.23.14, calculate usable hosts in a /27 subnet, and explain why longest-prefix matching is required.",
            [
                "A) Interface B (/23) wins via longest-prefix match (23 > 20 bits); a /27 subnet provides 30 usable host addresses (2^5 - 2)",
                "B) Interface A (/20) always wins because 16 < 22; a /27 subnet provides 32 usable host addresses",
                "C) Interface B (/23) wins only because 192.168.23.14 is outside /20; a /27 subnet provides 62 usable host addresses",
                "D) The packet is dropped because overlapping CIDR prefixes are invalid in routing tables",
            ],
            "A) Interface B (/23) wins via longest-prefix match (23 > 20 bits); a /27 subnet provides 30 usable host addresses (2^5 - 2)",
            "Step-by-step solution: 1) 192.168.22.0/23 spans 192.168.22.0–192.168.23.255, matching 192.168.23.14; 192.168.16.0/20 spans 192.168.16.0–192.168.31.255 and also matches. 2) Longest-prefix match selects /23 (23 bits > 20 bits) for more specific routing. 3) For /27, host bits = 32 - 27 = 5, giving 2^5 - 2 = 30 usable host IPs.",
        ),
        (
            "Packet Delay Components & Stop-and-Wait Utilization",
            "Consider a 10 Mbps point-to-point link with one-way propagation delay d_prop = 40 ms and 1250-byte frames (10,000 bits). Compute transmission delay, round-trip frame cycle time (ignoring ACK size and processing delay), and Stop-and-Wait link utilization.",
            [
                "A) d_trans = 1.0 ms, cycle = 81 ms, utilization U = 1 / (1 + 2*40/1) ≈ 0.0123 (1.23%)",
                "B) d_trans = 40.0 ms, cycle = 41 ms, utilization U = 40 / 41 ≈ 0.976 (97.6%)",
                "C) d_trans = 1.0 ms, cycle = 41 ms, utilization U = 1 / 41 ≈ 0.0244 (2.44%)",
                "D) d_trans = 10.0 ms, cycle = 90 ms, utilization U = 10 / 90 ≈ 0.111 (11.1%)",
            ],
            "A) d_trans = 1.0 ms, cycle = 81 ms, utilization U = 1 / (1 + 2*40/1) ≈ 0.0123 (1.23%)",
            "Step-by-step solution: 1) d_trans = L / R = 10,000 bits / (10 * 10^6 bps) = 1.0 ms. 2) With 2*d_prop = 80 ms round-trip propagation, total cycle time before the next frame starts is d_trans + 2*d_prop = 81 ms. 3) Utilization U = d_trans / (d_trans + 2*d_prop) = 1 / 81 ≈ 0.0123; pipelining is needed to raise utilization.",
        ),
        (
            "NAT Port Translation & Transport Demultiplexing",
            "A host at 10.0.0.15 behind a NAPT gateway (public IP 203.0.113.9) opens two concurrent TCP connections to 93.184.216.34:443 from local ports 51201 and 51202. Explain how the NAT table demultiplexes returning segments and maintains socket isolation.",
            [
                "A) NAT allocates distinct external ports (e.g., 60001 and 60002) on 203.0.113.9 and translates destination IP/port back on inbound packets",
                "B) NAT assigns two separate public IPv4 addresses from the server's subnet to the client host",
                "C) TCP demultiplexing ignores source and destination ports and uses only Ethernet frame length",
                "D) NAT merges both TCP byte streams into a single sequence number space without port mapping",
            ],
            "A) NAT allocates distinct external ports (e.g., 60001 and 60002) on 203.0.113.9 and translates destination IP/port back on inbound packets",
            "Step-by-step solution: 1) Outbound segments have distinct (10.0.0.15:51201) and (10.0.0.15:51202) endpoints. 2) NAPT maps each to a unique external port on 203.0.113.9 (e.g., :60001 and :60002) in its translation table. 3) Returning segments arrive at port 60001 or 60002 and are rewritten to the matching internal IP and port.",
        ),
        (
            "DNS Lookup & HTTP Connection RTT Overhead",
            "A client with a cold DNS cache resolves a hostname (1 RTT) and retrieves a small object over non-persistent HTTP/1.0 with a 1-RTT TCP handshake. Trace the RTT sequence before data transfer starts and explain how DNS caching and persistent connections reduce latency.",
            [
                "A) 1 RTT for DNS resolution + 1 RTT for TCP 3-way handshake = 2 RTTs before object fetch completes its handshake; caching and persistence amortize RTTs",
                "B) 0 RTTs because DNS responses are piggybacked inside the initial TCP SYN segment to the origin server",
                "C) 5 RTTs for every single image even when DNS is cached and HTTP keep-alive is enabled",
                "D) DNS resolution happens after the TCP FIN packet closes the connection",
            ],
            "A) 1 RTT for DNS resolution + 1 RTT for TCP 3-way handshake = 2 RTTs before object fetch completes its handshake; caching and persistence amortize RTTs",
            "Step-by-step solution: 1) The client first queries DNS to obtain the target IP address (1 RTT). 2) Only after IP resolution can the client initiate the TCP handshake (1 additional RTT, reaching 2 RTTs). 3) DNS caching avoids repeated lookups, while persistent HTTP connections reuse an open TCP connection across multiple requests.",
        ),
    ]

    idx_fb = 0
    while len(collected) < q_count:
        q_num = len(collected) + 1
        ch_fb = chapters_list[len(collected) % len(chapters_list)]
        q_type_fb = "mcq" if (type_norm == "mcq" or (type_norm == "mixed" and q_num % 2 == 1)) else "solve"
        case_topic, case_prompt, case_opts, case_ans, case_sol = technical_cases[idx_fb % len(technical_cases)]
        note_tag = f" [Ref: {clean_notes[idx_fb % len(clean_notes)][:105]}]" if clean_notes else ""
        idx_fb += 1

        if q_type_fb == "mcq":
            q_txt_fb = f"[{diff_norm.upper()} | {ch_fb} - {case_topic}] {case_prompt}{note_tag}"
            opts_fb = case_opts
            ans_fb = case_ans
            exp_fb = case_sol
        else:
            q_txt_fb = (
                f"[{diff_norm.upper()} | {ch_fb} - {case_topic}] {case_prompt}{note_tag} "
                "Show explicit steps and reasoning."
            )
            opts_fb = []
            ans_fb = case_ans
            exp_fb = case_sol

        collected.append({
            "id": q_num,
            "chapter": ch_fb,
            "type": q_type_fb,
            "question": _sanitize_quiz_text(q_txt_fb),
            "options": opts_fb,
            "answer": _sanitize_quiz_text(ans_fb),
            "explanation": _sanitize_quiz_text(exp_fb),
        })

    return {
        "course": "NES 312",
        "difficulty": diff_norm,
        "question_type": type_norm,
        "chapters": chapters_list,
        "count": len(collected),
        "questions": collected[:q_count],
    }
