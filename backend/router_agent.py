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
        "question": question,
        "answer": answer,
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
    lang_rule = (
        "Write ALL question prompts, options, answers, and explanations strictly in clear Arabic."
        if lang_norm == "ar"
        else "Write ALL question prompts, options, answers, and explanations strictly in clear English."
    )

    query_str = f"NES 312 computer networks {', '.join(chapters_list)} {diff_norm} {type_norm}"
    if mode_norm == "select":
        chunks = retrieve_context(query_str, top_k=min(10, max(5, len(chapters_list) * 2)))
        if not chunks:
            raise ValueError(f"لا توجد مقاطع متوفرة للشابترات: {chapters_list}")
        context_txt = format_context_blocks(chunks)
    else:
        chunks = retrieve_context(query_str, top_k=10)
        context_txt = format_context_blocks(chunks) if chunks else _load_full_syllabus_text()[:6000]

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

        deadline = time.monotonic() + 7.5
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
        for round_idx in range(2):
            for kind, api_key, models in ordered_pools:
                rem_t = deadline - time.monotonic()
                if rem_t <= 1.2:
                    break
                if round_idx >= len(models):
                    continue
                m_name = models[round_idx]
                t_call = max(2.0, min(5.0, rem_t))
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
        prompt = (
            f"You are a Computer Networks (NES 312) quiz generator.\n"
            f"Generate EXACTLY {batch_n} distinct, non-overlapping questions starting at id {start_index}.\n"
            f"Assign each question in this batch to its chapter: {q_ch_map}.\n"
            f"Focus strictly on chapters: {b_chs}.\n"
            f"Difficulty: {diff_norm}. Question type rule: {type_rule}\n"
            f"{lang_rule}\n"
            f"{angle_hint}"
            f"{avoid_block}"
            "Ground every question strictly in the course context below.\n"
            "Ensure all JSON strings properly escape quotes and backslashes.\n"
            f"Course Context:\n{context_txt[:1000]}\n\n"
            "Return ONLY a valid JSON object matching this exact schema:\n"
            '{"questions": [{"id": 1, "chapter": "Chapter 1", "type": "mcq", "question": "...", "options": ["A) ...", "B) ...", "C) ...", "D) ..."], "answer": "...", "explanation": "concise technical explanation"}]}'
        )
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
        _q_budget = 8.0 if q_count <= 5 else (11.0 if q_count <= 10 else (14.0 if q_count <= 20 else 16.0))
        _quiz_start = _t_mod.monotonic()
        _quiz_deadline = _quiz_start + _q_budget
        _wait_timeout = max(4.0, _q_budget - 0.5)
        _quiz_deadline = _quiz_start + 11.5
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
    while len(collected) < q_count and _t_mod.monotonic() < (_quiz_deadline - 2.0) and extra_rounds < 1:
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
                "question": q_text,
                "options": opts,
                "answer": str(item.get("answer") or "").strip(),
                "explanation": str(item.get("explanation") or "").strip(),
            })

    ctx_lines = [ln.strip() for ln in (context_txt or "").splitlines() if len(ln.strip()) > 25]
    idx_fb = 0
    while len(collected) < q_count:
        q_num = len(collected) + 1
        ch_fb = chapters_list[len(collected) % len(chapters_list)]
        q_type_fb = "mcq" if (type_norm == "mcq" or (type_norm == "mixed" and q_num % 2 == 1)) else "solve"
        snippet = ctx_lines[idx_fb % len(ctx_lines)][:160] if ctx_lines else f"{ch_fb} core networking mechanisms and protocols"
        idx_fb += 1
        if lang_norm == "ar":
            q_txt_fb = (
                f"[{diff_norm.upper()}] في مادة شبكات الحاسوب ({ch_fb}): ما المبدأ أو الآلية الأهم المرتبطة بـ: {snippet}؟"
                if q_type_fb == "mcq"
                else f"[{diff_norm.upper()}] مسألة ({ch_fb}): اشرح آلية عمل وتطبيق المفهوم التالي مع ذكر مثال عملي: {snippet}"
            )
            opts_fb = [
                f"A) ضمان الموثوقية والتحكم بالتدفق/الازدحام ضمن {ch_fb}",
                f"B) إلغاء طبقات الشبكة واستخدام الإرسال العشوائي فقط",
                f"C) ربط العناوين الفيزيائية دون أي توجيه أو عنونة منطقية",
                f"D) إيقاف التشفير والتحقق من الأخطاء في جميع الإطارات",
            ] if q_type_fb == "mcq" else []
            ans_fb = opts_fb[0] if q_type_fb == "mcq" else f"تعتمد الآلية في {ch_fb} على معالجة البيانات والتحكم بالمسار/الموثوقية وفق سياق البروتوكول."
            exp_fb = f"توضيح مرتبط بـ {ch_fb} ومستوى الصعوبة {diff_norm} في مادة NES 312."
        else:
            q_txt_fb = (
                f"[{diff_norm.upper()}] In Computer Networks ({ch_fb}), which statement best characterizes: {snippet}?"
                if q_type_fb == "mcq"
                else f"[{diff_norm.upper()}] Problem ({ch_fb}): Analyze the operation and trade-offs of: {snippet}"
            )
            opts_fb = [
                f"A) Enforces reliable delivery, framing/routing, or flow/congestion control in {ch_fb}",
                f"B) Bypasses protocol layering and disables error/flow control completely",
                f"C) Uses static broadcast without addressing or state tracking",
                f"D) Replaces transport and network headers with raw physical pulses",
            ] if q_type_fb == "mcq" else []
            ans_fb = opts_fb[0] if q_type_fb == "mcq" else f"In {ch_fb}, the mechanism governs protocol state, addressing/delivery, and performance trade-offs."
            exp_fb = f"Grounded in {ch_fb} ({diff_norm} difficulty) for NES 312."

        collected.append({
            "id": q_num,
            "chapter": ch_fb,
            "type": q_type_fb,
            "question": q_txt_fb,
            "options": opts_fb,
            "answer": ans_fb,
            "explanation": exp_fb,
        })

    return {
        "course": "NES 312",
        "difficulty": diff_norm,
        "question_type": type_norm,
        "chapters": chapters_list,
        "count": len(collected),
        "questions": collected[:q_count],
    }
