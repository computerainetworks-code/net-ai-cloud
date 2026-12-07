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

def generate_quiz(
    count: int = 5,
    difficulty: str = "medium",
    question_type: str = "mixed",
    chapters_mode: str = "all",
    chapters_text: str = "",
    lang: str = "en",
) -> dict:
    """يولّد كويزاً منظماً من مادة شبكات الحاسوب بعدد دقيق (5، 10، 20، 30) وموزع على الشباتر."""
    import json
    import re
    import requests
    from rag_service import (
        GOOGLE_API_KEY,
        OPENROUTER_API_KEY,
        GEMINI_MODEL,
        retrieve_context,
        retrieve_context_by_chapters,
        parse_chapters_strict,
        format_context_blocks,
    )
    try:
        from google import genai
    except Exception:
        genai = None
    allowed_counts = {5, 10, 20, 30}
    q_count = count if count in allowed_counts else max(1, min(int(count or 5), 30))
    diff_norm = (difficulty or "medium").strip().lower()
    if diff_norm not in {"easy", "medium", "hard"}:
        diff_norm = "medium"
    type_norm = (question_type or "mixed").strip().lower()
    if type_norm not in {"mcq", "solve", "mixed"}:
        type_norm = "mixed"
    mode_norm = (chapters_mode or "all").strip().lower()
    chapter_nums: list[int] = []
    if mode_norm == "select":
        chapter_nums, _ = parse_chapters_strict(chapters_text or "")
        if not chapter_nums:
            raise ValueError("MISSING_CHAPTER")
    effective_chapters = chapter_nums if chapter_nums else [1, 2, 3, 4, 5, 6]
    chapters_list = [f"Chapter {n}" for n in effective_chapters]
    per_chapter_targets: list[str] = []
    n_ch = len(chapters_list)
    base, rem = divmod(q_count, n_ch)
    for idx, ch in enumerate(chapters_list):
        c_num = base + (1 if idx < rem else 0)
        per_chapter_targets.append(f"{ch}: {c_num}")
    query_str = (
        f"Computer Networks NES 312 {' '.join(chapters_list)} "
        "definitions protocols mechanisms formulas numerical examples"
    )
    if chapter_nums:
        chunks = retrieve_context_by_chapters(
            query_text=query_str,
            chapter_nums=chapter_nums,
            top_k=max(12, len(chapter_nums) * 8),
        )
        if not chunks:
            raise ValueError(f"لا توجد مقاطع متوفرة للشابترات: {chapters_list}")
        context_txt = format_context_blocks(chunks)
    else:
        chunks = retrieve_context(query_str, top_k=10)
        context_txt = format_context_blocks(chunks) if chunks else _load_full_syllabus_text()[:6000]
    type_rule = {
        "mcq": "Every question MUST be multiple-choice (type: mcq) with 4 options (A, B, C, D).",
        "solve": "Every question MUST be problem-solving / short-answer (type: solve) with options [].",
        "mixed": "Mix multiple-choice (type: mcq, 4 options) and problem-solving (type: solve, options []).",
    }[type_norm]
    def _call_llm_batch(batch_n: int, batch_chapters: list[str], start_index: int) -> list[dict]:
        ch_hint = ", ".join(batch_chapters)
        prompt = (
            f"You are a Computer Networks (NES 312) quiz generator.\n"
            f"Generate EXACTLY {batch_n} questions.\n"
            f"Difficulty: {diff_norm}. Question type rule: {type_rule}\n"
            f"Allowed chapters for this batch: {batch_chapters} (spread across {ch_hint}).\n"
            f"Overall quiz distribution across {q_count} questions: " + ", ".join(per_chapter_targets) + ".\n"
            "Write ALL question prompts, options, answers, and explanations strictly in clear English.\n"
            "Ground every question strictly in the course context below.\n"
            f"Course Context:\n{context_txt[:9000]}\n\n"
            "Return ONLY valid JSON without markdown fences:\n"
            '{"questions": [{"id": 1, "chapter": "Chapter 1", "type": "mcq", "question": "...", "options": ["A) ...", "B) ...", "C) ...", "D) ..."], "answer": "...", "explanation": "..."}]}'
        )
        raw_text = ""
        if GOOGLE_API_KEY and genai is not None:
            client = genai.Client(api_key=GOOGLE_API_KEY)
            resp = client.models.generate_content(model=GEMINI_MODEL, contents=prompt)
            raw_text = (resp.text or "").strip()
        elif OPENROUTER_API_KEY:
            r = requests.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={"Authorization": f"Bearer {OPENROUTER_API_KEY}", "Content-Type": "application/json"},
                json={"model": "google/gemini-2.5-flash-lite", "messages": [{"role": "user", "content": prompt}]},
                timeout=60,
            )
            r.raise_for_status()
            raw_text = r.json()["choices"][0]["message"]["content"].strip()
        else:
            raise RuntimeError("No LLM API key configured.")
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.MULTILINE).strip()
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        json_str = match.group(0) if match else cleaned
        parsed = json.loads(json_str)
        raw_qs = parsed.get("questions") if isinstance(parsed, dict) else []
        return [x for x in raw_qs if isinstance(x, dict)] if isinstance(raw_qs, list) else []
    collected: list[dict] = []
    batch_size = 5
    attempts = 0
    max_attempts = max(4, (q_count // batch_size) * 3 + 2)
    while len(collected) < q_count and attempts < max_attempts:
        attempts += 1
        needed = min(batch_size, q_count - len(collected))
        offset = len(collected)
        batch_chs = [chapters_list[(offset + k) % len(chapters_list)] for k in range(needed)]
        uniq_batch_chs = list(dict.fromkeys(batch_chs))
        items = _call_llm_batch(needed, uniq_batch_chs, offset + 1)
        for item in items:
            if len(collected) >= q_count:
                break
            q_type = str(item.get("type", "mcq")).lower()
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
