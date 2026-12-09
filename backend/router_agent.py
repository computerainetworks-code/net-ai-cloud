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

    def _call_groq(prompt: str, api_key: str, timeout_s: float = 18.0) -> str:
        r = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": "llama-3.3-70b-versatile",
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"},
                "temperature": 0.3,
            },
            timeout=timeout_s,
        )
        r.raise_for_status()
        return (r.json()["choices"][0]["message"]["content"] or "").strip()

    def _call_openrouter(prompt: str, api_key: str, timeout_s: float = 18.0) -> str:
        r = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": "google/gemini-2.5-flash",
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"},
            },
            timeout=timeout_s,
        )
        r.raise_for_status()
        return (r.json()["choices"][0]["message"]["content"] or "").strip()

    def _invoke_llm(prompt: str) -> str:
        import time

        groq_key = _get_env_key("Groq_API_KEY", "GROQ_API_KEY")
        openrouter_key = _get_env_key("OpenRouter_API_KEY", "OPENROUTER_API_KEY") or (OPENROUTER_API_KEY or "").strip()
        google_key = _get_env_key("Google_API_KEY", "GOOGLE_API_KEY") or (GOOGLE_API_KEY or "").strip()

        gemini_client = None
        gemini_config = None
        if google_key and genai is not None:
            gemini_client = genai.Client(api_key=google_key)
            if genai_types is not None:
                try:
                    gemini_config = genai_types.GenerateContentConfig(
                        response_mime_type="application/json",
                        temperature=0.3,
                    )
                except Exception:
                    gemini_config = None

        targets: list[tuple[str, str]] = []
        if groq_key:
            targets.append(("groq", groq_key))
        if openrouter_key:
            targets.append(("openrouter", openrouter_key))
        if gemini_client is not None:
            for m in [GEMINI_MODEL, "gemini-3.8-flash", "gemini-3.5-flash"]:
                if m and ("gemini", m) not in targets:
                    targets.append(("gemini", m))

        if not targets:
            raise RuntimeError("No LLM API key configured.")

        deadline = time.monotonic() + 75.0
        last_err: Exception | None = None
        idx = 0

        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0.5:
                break
            per_call_timeout = min(18.0, max(5.0, remaining))
            kind, credential_or_model = targets[idx % len(targets)]
            idx += 1

            try:
                if kind == "groq":
                    text = _call_groq(prompt, credential_or_model, timeout_s=per_call_timeout)
                elif kind == "openrouter":
                    text = _call_openrouter(prompt, credential_or_model, timeout_s=per_call_timeout)
                else:
                    if gemini_config is not None:
                        resp = gemini_client.models.generate_content(
                            model=credential_or_model,
                            contents=prompt,
                            config=gemini_config,
                        )
                    else:
                        resp = gemini_client.models.generate_content(
                            model=credential_or_model,
                            contents=prompt,
                        )
                    text = (resp.text or "").strip()

                if text:
                    return text
                last_err = ValueError(f"Empty response from {kind}")
            except Exception as exc:
                last_err = exc
                rem_after = deadline - time.monotonic()
                if rem_after <= 0.5:
                    break
                time.sleep(min(0.25, rem_after))

        if last_err is not None:
            raise last_err
        raise RuntimeError("Timed out while rotating across providers.")

    def _call_llm_batch(batch_n: int, batch_chapters: list[str], start_index: int) -> list[dict]:
        ch_hint = ", ".join(batch_chapters)
        prompt = (
            f"You are a Computer Networks (NES 312) quiz generator.\n"
            f"Generate EXACTLY {batch_n} questions starting at id {start_index}.\n"
            f"Difficulty: {diff_norm}. Question type rule: {type_rule}\n"
            f"Allowed chapters for this batch: {batch_chapters} (spread across {ch_hint}).\n"
            f"Overall quiz distribution across {q_count} questions: " + ", ".join(per_chapter_targets) + ".\n"
            f"{lang_rule}\n"
            "Ground every question strictly in the course context below.\n"
            "Ensure all JSON strings properly escape quotes and backslashes.\n"
            f"Course Context:\n{context_txt[:8500]}\n\n"
            "Return ONLY a valid JSON object matching this exact schema:\n"
            '{"questions": [{"id": 1, "chapter": "Chapter 1", "type": "mcq", "question": "...", "options": ["A) ...", "B) ...", "C) ...", "D) ..."], "answer": "...", "explanation": "..."}]}'
        )
        last_err = None
        for attempt in range(2):
            current_prompt = prompt if attempt == 0 else (
                prompt + "\nIMPORTANT: Output strictly valid, syntactically complete JSON only."
            )
            raw_text = _invoke_llm(current_prompt)
            try:
                parsed = _parse_quiz_json_safely(raw_text)
                questions = parsed.get("questions") if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
                if isinstance(questions, list) and questions:
                    return questions
                last_err = ValueError("Model returned empty quiz questions.")
            except Exception as exc:
                last_err = exc
        raise ValueError(f"Failed to parse quiz JSON from model: {last_err}")

    collected: list[dict] = []
    batch_size = 10
    while len(collected) < q_count:
        remaining = q_count - len(collected)
        current_batch_n = min(batch_size, remaining)
        batch_items = _call_llm_batch(current_batch_n, chapters_list, len(collected) + 1)
        for item in batch_items:
            if len(collected) >= q_count:
                break
            if not isinstance(item, dict):
                continue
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
                "question": str(item.get("question") or "").strip(),
                "options": [str(o).strip() for o in opts],
                "answer": str(item.get("answer") or "").strip(),
                "explanation": str(item.get("explanation") or "").strip(),
            })

    if not collected:
        raise ValueError("Model returned empty quiz questions.")

    return {
        "count": len(collected),
        "difficulty": diff_norm,
        "question_type": type_norm,
        "chapters_mode": mode_norm,
        "chapters": chapter_nums if mode_norm == "select" else chapters_list,
        "questions": collected,
    }
