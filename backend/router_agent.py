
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
    """يولّد كويزاً سريعاً ودقيقاً من مادة شبكات الحاسوب ملتزماً بشابتر كل سؤال دون خلط شباتر."""
    import json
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
        selected_ch_nums = chapter_nums
    else:
        mode_norm = "all"
        selected_ch_nums = [1, 2, 3, 4, 5, 6]

    chapters_list = [f"Chapter {n}" for n in selected_ch_nums]

    lang_norm = "ar" if (lang or "").strip().lower().startswith("ar") else "en"
    lang_rule = (
        "Write ALL questions, options, answers, and concise explanations in clear Arabic with accurate English networking terms where needed."
        if lang_norm == "ar"
        else "Write ALL questions, options, answers, and concise explanations strictly in clear technical English."
    )

    def _read_raw_chapter_text(ch_num: int, max_chars: int = 9000) -> str:
        raw_dir = Path(__file__).resolve().parent.parent / "database" / "raw_materials"
        if not raw_dir.exists():
            return ""
        matched_files = [
            f for f in sorted(raw_dir.glob("*"))
            if re.search(rf"chapter[_\s-]*0*{ch_num}(?!\d)", f.name, flags=re.IGNORECASE)
        ]
        chunks: list[str] = []
        for f in matched_files:
            suffix = f.suffix.lower()
            if suffix in (".txt", ".md"):
                try:
                    chunks.append(f.read_text(encoding="utf-8", errors="ignore")[:max_chars])
                except Exception:
                    pass
            elif suffix == ".pdf":
                try:
                    import pypdf
                    reader = pypdf.PdfReader(str(f))
                    buf = []
                    total = 0
                    for page in reader.pages:
                        pt = (page.extract_text() or "").strip()
                        if pt:
                            buf.append(pt)
                            total += len(pt)
                        if total >= max_chars:
                            break
                    if buf:
                        chunks.append("\n".join(buf)[:max_chars])
                except Exception:
                    pass
        return "\n\n".join(chunks)[:max_chars]

    def _build_strict_chapter_context(ch_num: int) -> str:
        ch_label = f"Chapter {ch_num}"
        matched_docs: list[dict] = []
        try:
            if hasattr(rag_service, "retrieve_context_by_chapters"):
                docs = rag_service.retrieve_context_by_chapters("concepts protocols calculations", [ch_num], top_k=10)
                for d in docs or []:
                    if not isinstance(d, dict):
                        continue
                    if hasattr(rag_service, "_doc_matches_chapters") and rag_service._doc_matches_chapters(d, [ch_num]):
                        matched_docs.append(d)
        except Exception:
            matched_docs = []

        ctx_parts: list[str] = []
        if matched_docs:
            ctx_parts.append(format_context_blocks(matched_docs[:6]))

        raw_txt = _read_raw_chapter_text(ch_num, max_chars=7000)
        if raw_txt.strip():
            cleaned_raw = re.sub(r"\n{3,}", "\n\n", raw_txt).strip()
            ctx_parts.append(f"[{ch_label} Reference Material]\n{cleaned_raw[:6500]}")

        combined = "\n\n".join(p for p in ctx_parts if p and p.strip())
        return combined[:8000]

    chapter_contexts: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=min(6, len(selected_ch_nums))) as ex_ctx:
        fut_ctx = {ex_ctx.submit(_build_strict_chapter_context, n): n for n in selected_ch_nums}
        for fut in as_completed(fut_ctx, timeout=12.0):
            n = fut_ctx[fut]
            try:
                chapter_contexts[f"Chapter {n}"] = fut.result(timeout=8.0) or ""
            except Exception:
                chapter_contexts[f"Chapter {n}"] = ""

    for n in selected_ch_nums:
        chapter_contexts.setdefault(f"Chapter {n}", "")

    if mode_norm == "select" and not any(chapter_contexts.values()):
        raise ValueError(f"لا توجد مادة متوفرة للشابترات المحددة: {chapters_list}")

    diff_guidance = {
        "easy": "Focus on clear foundational concepts, protocol roles, and direct analytical checks within this specific chapter.",
        "medium": "Require real numerical calculation or multi-step protocol reasoning (delays, RTT/BDP, TCP cwnd/ssthresh, subnetting/CIDR/prefix matching, link/MAC/switching/error control, application protocols) strictly from THIS chapter. No one-line textbook trivia.",
        "hard": "Require multi-step quantitative problem solving, edge cases, protocol state/timing trade-offs, and deep technical reasoning strictly from THIS chapter.",
    }[diff_norm]

    type_rule = {
        "mcq": 'Every question MUST be multiple-choice (type: "mcq") with 4 distinct options ("A) ...", "B) ...", "C) ...", "D) ...") and no duplicate option meanings.',
        "solve": 'Every question MUST be a numerical calculation or multi-step problem-solving question (type: "solve") with "options": [] and exact step-by-step numbers in "answer" and "explanation".',
        "mixed": 'Split roughly 50/50 between "mcq" (4 distinct options: "A) ...", "B) ...", "C) ...", "D) ...") and "solve" ("options": [], concrete calculation or multi-step reasoning with "options": []). Never duplicate option meanings.',
    }[type_norm]

    GROQ_MODELS = ["llama-3.3-70b-versatile", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"]
    OPENROUTER_MODELS = [
        "meta-llama/llama-3.3-70b-instruct:free",
        "nvidia/nemotron-3.5-lightning:free",
        "meta/muse-ember-1.1:free",
    ]
    GEMINI_MODELS = ["gemini-2.5-flash", "gemini-flash-lite-latest", "gemini-2.5-flash-lite"]

    def _get_env_key(*names: str) -> str:
        for name in names:
            val = (os.getenv(name) or "").strip()
            if val:
                return val
        return ""

    def _split_keys(raw_val: str) -> list[str]:
        if not raw_val:
            return []
        parts = [x.strip() for x in raw_val.replace("\n", ",").replace(";", ",").split(",")]
        return [x for x in parts if x]

    def _call_groq_model(prompt: str, api_key: str, model_name: str, timeout_s: float = 14.0) -> str:
        r = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model_name,
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"},
                "max_tokens": 8192,
                "temperature": 0.25,
            },
            timeout=timeout_s,
        )
        r.raise_for_status()
        return (r.json()["choices"][0]["message"]["content"] or "").strip()

    def _call_openrouter_model(prompt: str, api_key: str, model_name: str, timeout_s: float = 16.0) -> str:
        r = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model_name,
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"},
                "max_tokens": 8192,
                "temperature": 0.25,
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
                g_cfg = genai_types.GenerateContentConfig(response_mime_type="application/json", temperature=0.25)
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

    groq_keys = _split_keys(_get_env_key("Groq_API_KEY", "GROQ_API_KEY"))
    or_keys = _split_keys(_get_env_key("OpenRouter_API_KEY", "OPENROUTER_API_KEY") or (OPENROUTER_API_KEY or ""))
    g_keys = _split_keys(_get_env_key("Google_API_KEY", "GOOGLE_API_KEY") or (GOOGLE_API_KEY or ""))

    provider_pools: list[tuple[str, str, list[str]]] = []
    for k in groq_keys:
        provider_pools.append(("groq", k, GROQ_MODELS))
    for k in g_keys:
        provider_pools.append(("google", k, list(dict.fromkeys(GEMINI_MODELS))))
    for k in or_keys:
        provider_pools.append(("openrouter", k, OPENROUTER_MODELS))

    if not provider_pools:
        raise RuntimeError("No LLM API key configured (Groq_API_KEY / Google_API_KEY / OpenRouter_API_KEY).")

    def _invoke_llm_for_chapter(prompt: str, preferred_slot: int = 0, budget_s: float = 28.0) -> str:
        deadline = time.monotonic() + budget_s
        n_pools = len(provider_pools)
        start_idx = preferred_slot % n_pools
        ordered_pools = provider_pools[start_idx:] + provider_pools[:start_idx]
        last_err: Exception | None = None

        for kind, api_key, models in ordered_pools:
            for m_name in models:
                rem_t = deadline - time.monotonic()
                if rem_t <= 1.5:
                    break
                t_call = max(4.0, min(18.0, rem_t))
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
        raise RuntimeError(f"LLM generation failed: {last_err}")

    def _call_single_chapter_batch(ch_label: str, batch_n: int, start_index: int, slot_idx: int) -> list[dict]:
        ch_mat = (chapter_contexts.get(ch_label) or "").strip()
        if not ch_mat:
            raise ValueError(f"Empty material for {ch_label}")

        prompt = (
            f"You are an expert Computer Networks professor creating high-rigor exam questions for {ch_label} ONLY.\n"
            f"Generate EXACTLY {batch_n} distinct, high-quality questions starting at id {start_index}.\n"
            f"ABSOLUTE CHAPTER ISOLATION: Every single question MUST be based strictly on {ch_label}'s own material below. "
            f"Do NOT bring concepts, protocols, formulas, or examples from any other chapter.\n"
            f"Do NOT mention 'In {ch_label}' or 'According to the material' awkwardly; write clean, direct, self-contained questions.\n"
            f"Verify that 'answer' and 'explanation' are mathematically and logically consistent with zero contradictions.\n"
            f"Difficulty: {diff_norm}. {diff_guidance}\n"
            f"Question type rule: {type_rule}\n"
            f"{lang_rule}\n"
            f"=== {ch_label} MATERIAL ONLY ===\n"
            f"{ch_mat[:5500]}\n"
            f"=== END OF {ch_label} MATERIAL ===\n\n"
            "Return ONLY valid JSON with this exact structure:\n"
            '{"questions": ['
            f'{{"id": {start_index}, "chapter": "{ch_label}", "type": "mcq", "question": "...", "options": ["A) ...", "B) ...", "C) ...", "D) ..."], "answer": "A) ...", "explanation": "..."}},'
            f'{{"id": {start_index + 1}, "chapter": "{ch_label}", "type": "solve", "question": "...", "options": [], "answer": "...", "explanation": "..."}}'
            ']}'
        )

        raw_text = _invoke_llm_for_chapter(prompt, preferred_slot=slot_idx, budget_s=32.0)
        parsed = _parse_quiz_json_safely(raw_text)
        questions = parsed.get("questions") if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
        out_items: list[dict] = []
        if isinstance(questions, list):
            for q_obj in questions:
                if isinstance(q_obj, dict):
                    q_copy = dict(q_obj)
                    q_copy["chapter"] = ch_label
                    out_items.append(q_copy)
        if not out_items:
            raise ValueError(f"Empty questions returned for {ch_label}")
        return out_items

    def _normalize_item(item: dict, q_num: int, forced_ch: str) -> dict | None:
        if not isinstance(item, dict):
            return None
        q_text = _sanitize_quiz_text(str(item.get("question") or "").strip())
        if len(q_text) < 8:
            return None

        q_type = str(item.get("type") or ("mcq" if type_norm == "mcq" else "solve")).strip().lower()
        if q_type not in {"mcq", "solve"}:
            q_type = "mcq" if type_norm == "mcq" else "solve"

        raw_opts = item.get("options") if isinstance(item.get("options"), list) else []
        opts: list[str] = []
        seen_opt_bodies: set[str] = set()
        for o in raw_opts:
            clean_o = _sanitize_quiz_text(str(o).strip())
            if not clean_o:
                continue
            body_key = re.sub(r"^[A-Da-d][\).:\-]\s*", "", clean_o).strip().lower()
            body_key = " ".join(body_key.split())
            if not body_key or body_key in seen_opt_bodies:
                continue
            seen_opt_bodies.add(body_key)
            opts.append(clean_o)

        if q_type == "solve":
            opts = []
        elif len(opts) < 4:
            return None

        ans = _sanitize_quiz_text(str(item.get("answer") or "").strip())
        exp = _sanitize_quiz_text(str(item.get("explanation") or "").strip())
        if not ans and not exp:
            return None

        exp_parts = [p.strip() for p in re.split(r"(?<=[.!?؟])\s+", exp) if p.strip()]
        dedup_exp: list[str] = []
        for ep in exp_parts:
            if ep.lower() not in {x.lower() for x in dedup_exp}:
                dedup_exp.append(ep)
        exp_clean = " ".join(dedup_exp) if dedup_exp else ans

        return {
            "id": q_num,
            "chapter": forced_ch,
            "type": q_type,
            "question": q_text,
            "options": opts[:4] if q_type == "mcq" else [],
            "answer": ans or exp_clean,
            "explanation": exp_clean or ans,
        }

    active_chapters = [ch for ch in chapters_list if (chapter_contexts.get(ch) or "").strip()]
    if not active_chapters:
        raise ValueError("No valid chapter context could be loaded.")

    per_ch_counts: dict[str, int] = {ch: 0 for ch in active_chapters}
    ch_cycle = active_chapters[:]
    random.shuffle(ch_cycle)
    for idx in range(q_count):
        target_ch = ch_cycle[idx % len(ch_cycle)]
        per_ch_counts[target_ch] += 1

    batch_tasks: list[tuple[str, int, int, int]] = []
    cur_q_idx = 1
    slot_counter = 0
    max_per_batch = 6 if q_count >= 20 else 5

    for ch in active_chapters:
        rem = per_ch_counts[ch]
        while rem > 0:
            b_n = min(max_per_batch, rem)
            batch_tasks.append((ch, b_n, cur_q_idx, slot_counter))
            cur_q_idx += b_n
            rem -= b_n
            slot_counter += 1

    collected_by_ch: dict[str, list[dict]] = {ch: [] for ch in active_chapters}
    seen_questions: set[str] = set()

    workers = min(6, max(1, len(batch_tasks)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        fut_to_task = {
            pool.submit(_call_single_chapter_batch, ch_lbl, b_n, s_idx, sl_idx): (ch_lbl, b_n, sl_idx)
            for ch_lbl, b_n, s_idx, sl_idx in batch_tasks
        }
        for fut in as_completed(fut_to_task, timeout=45.0):
            ch_lbl, _, _ = fut_to_task[fut]
            try:
                raw_items = fut.result(timeout=35.0)
            except Exception:
                continue
            for raw_q in raw_items:
                if len(collected_by_ch[ch_lbl]) >= per_ch_counts[ch_lbl]:
                    break
                norm = _normalize_item(raw_q, 0, ch_lbl)
                if not norm:
                    continue
                q_key = " ".join(norm["question"].lower().split())
                if q_key in seen_questions:
                    continue
                seen_questions.add(q_key)
                collected_by_ch[ch_lbl].append(norm)

    retry_round = 0
    while sum(len(v) for v in collected_by_ch.values()) < q_count and retry_round < 3:
        retry_round += 1
        deficit_tasks: list[tuple[str, int, int, int]] = []
        for ch in active_chapters:
            missing = per_ch_counts[ch] - len(collected_by_ch[ch])
            if missing > 0:
                deficit_tasks.append((ch, min(6, missing), 1, slot_counter + retry_round))
                slot_counter += 1
        if not deficit_tasks:
            break

        with ThreadPoolExecutor(max_workers=min(4, len(deficit_tasks))) as pool:
            futs = {
                pool.submit(_call_single_chapter_batch, ch_lbl, b_n, s_idx, sl_idx): ch_lbl
                for ch_lbl, b_n, s_idx, sl_idx in deficit_tasks
            }
            for fut in as_completed(futs, timeout=35.0):
                ch_lbl = futs[fut]
                try:
                    extra_items = fut.result(timeout=30.0)
                except Exception:
                    continue
                for raw_q in extra_items:
                    if len(collected_by_ch[ch_lbl]) >= per_ch_counts[ch_lbl]:
                        break
                    norm = _normalize_item(raw_q, 0, ch_lbl)
                    if not norm:
                        continue
                    q_key = " ".join(norm["question"].lower().split())
                    if q_key in seen_questions:
                        continue
                    seen_questions.add(q_key)
                    collected_by_ch[ch_lbl].append(norm)

    final_questions: list[dict] = []
    for ch in active_chapters:
        final_questions.extend(collected_by_ch[ch][: per_ch_counts[ch]])

    if len(final_questions) < q_count:
        for ch in active_chapters:
            needed_more = q_count - len(final_questions)
            if needed_more <= 0:
                break
            try:
                extra_raw = _call_single_chapter_batch(
                    ch, min(5, needed_more), len(final_questions) + 1, slot_counter + len(final_questions)
                )
                for raw_q in extra_raw:
                    if len(final_questions) >= q_count:
                        break
                    norm = _normalize_item(raw_q, 0, ch)
                    if not norm:
                        continue
                    q_key = " ".join(norm["question"].lower().split())
                    if q_key in seen_questions:
                        continue
                    seen_questions.add(q_key)
                    final_questions.append(norm)
            except Exception:
                continue

    for idx, item in enumerate(final_questions, 1):
        item["id"] = idx

    if not final_questions:
        raise RuntimeError("Failed to generate valid chapter-isolated quiz questions from the configured LLM providers.")

    return {
        "count": len(final_questions),
        "difficulty": diff_norm,
        "question_type": type_norm,
        "chapters_mode": mode_norm,
        "chapters": selected_ch_nums,
        "questions": final_questions,
    }

