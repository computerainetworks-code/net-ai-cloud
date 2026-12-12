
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
    """يولّد كويزاً سريعاً (حوالي 12-20 ثانية لـ 30 سؤالاً) ملتزماً بشابتر كل سؤال وبجودة قوية."""
    import os
    import re
    import time
    from concurrent.futures import ThreadPoolExecutor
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

    t_start = time.monotonic()
    total_budget = 18.5

    def _rem() -> float:
        return max(0.0, total_budget - (time.monotonic() - t_start))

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

    def _fetch_ch_context(ch_num: int) -> str:
        if _rem() < 11.0:
            return ""
        try:
            if hasattr(rag_service, "retrieve_context"):
                hint = ""
                if hasattr(rag_service, "_CHAPTER_HINTS"):
                    hint = str(rag_service._CHAPTER_HINTS.get(ch_num) or "")
                docs = rag_service.retrieve_context(f"Chapter {ch_num} {hint}".strip(), top_k=3)
                matched = []
                for d in docs or []:
                    if not isinstance(d, dict):
                        continue
                    if hasattr(rag_service, "_doc_matches_chapters"):
                        if rag_service._doc_matches_chapters(d, [ch_num]):
                            matched.append(d)
                    else:
                        matched.append(d)
                if matched:
                    return format_context_blocks(matched[:2])[:1800]
        except Exception:
            pass
        return ""

    chapter_contexts: dict[str, str] = {}
    ctx_pool = ThreadPoolExecutor(max_workers=min(6, max(1, len(selected_ch_nums))))
    try:
        f_ctx = {ctx_pool.submit(_fetch_ch_context, n): n for n in selected_ch_nums}
        for fut, n in f_ctx.items():
            try:
                chapter_contexts[f"Chapter {n}"] = fut.result(timeout=min(4.5, max(0.5, _rem() * 0.3))) or ""
            except Exception:
                chapter_contexts[f"Chapter {n}"] = ""
    finally:
        ctx_pool.shutdown(wait=False, cancel_futures=True)

    # لأي شابتر لم يرجع له مقطع من Pinecone، نضع اسم الشابتر وتلميحه فقط دون تعطيل
    for n in selected_ch_nums:
        lbl = f"Chapter {n}"
        if not chapter_contexts.get(lbl):
            hint = ""
            if hasattr(rag_service, "_CHAPTER_HINTS"):
                hint = str(rag_service._CHAPTER_HINTS.get(n) or "")
            chapter_contexts[lbl] = f"{lbl} computer networks topics: {hint}"

    diff_guidance = {
        "easy": "Clear foundational concepts and protocol roles strictly within this chapter.",
        "medium": "Numerical calculations (delays, RTT, BDP, subnetting, throughput) or multi-step protocol reasoning strictly from THIS chapter. Avoid one-line definitions.",
        "hard": "Challenging multi-step quantitative calculations, protocol state/timing edge cases, and technical trade-offs strictly from THIS chapter. Ensure 100% protocol accuracy (e.g., 3 duplicate ACKs for fast retransmit in TCP Reno).",
    }[diff_norm]

    type_rule = {
        "mcq": 'Every question MUST be type "mcq" with 4 distinct options ("A) ...", "B) ...", "C) ...", "D) ...").',
        "solve": 'Every question MUST be type "solve" with "options": [] and concise step-by-step calculation/reasoning in "answer" and "explanation".',
        "mixed": 'Roughly half "mcq" (4 distinct options) and half "solve" ("options": [], numerical/analytical problem with "options": []).',
    }[type_norm]

    GROQ_MODELS = ["llama-3.3-70b-versatile", "openai/gpt-oss-20b"]
    GEMINI_MODELS = ["gemini-2.5-flash-lite", "gemini-flash-lite-latest"]
    OPENROUTER_MODELS = ["nvidia/nemotron-3.5-lightning:free", "meta-llama/llama-3.3-70b-instruct:free"]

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

    def _call_groq(prompt: str, api_key: str, model_name: str, timeout_s: float) -> str:
        r = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model_name,
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"},
                "max_tokens": 2500,
                "temperature": 0.25,
            },
            timeout=timeout_s,
        )
        r.raise_for_status()
        return (r.json()["choices"][0]["message"]["content"] or "").strip()

    def _call_openrouter(prompt: str, api_key: str, model_name: str, timeout_s: float) -> str:
        r = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model_name,
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"},
                "max_tokens": 2500,
                "temperature": 0.25,
            },
            timeout=timeout_s,
        )
        r.raise_for_status()
        return (r.json()["choices"][0]["message"]["content"] or "").strip()

    def _call_gemini(prompt: str, api_key: str, model_name: str) -> str:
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
        txt = (getattr(resp, "text", None) or "").strip()
        if not txt:
            raise ValueError("Empty Gemini response")
        return txt

    groq_keys = _split_keys(_get_env_key("Groq_API_KEY", "GROQ_API_KEY"))
    g_keys = _split_keys(_get_env_key("Google_API_KEY", "GOOGLE_API_KEY") or (GOOGLE_API_KEY or ""))
    or_keys = _split_keys(_get_env_key("OpenRouter_API_KEY", "OPENROUTER_API_KEY") or (OPENROUTER_API_KEY or ""))

    pools: list[tuple[str, str, list[str]]] = []
    for k in groq_keys:
        pools.append(("groq", k, GROQ_MODELS))
    for k in g_keys:
        pools.append(("google", k, list(dict.fromkeys(GEMINI_MODELS))))
    for k in or_keys:
        pools.append(("openrouter", k, OPENROUTER_MODELS))

    if not pools:
        raise RuntimeError("No LLM API key configured.")

    def _run_llm(prompt: str, slot: int) -> str:
        n_p = len(pools)
        ordered = pools[(slot % n_p):] + pools[:(slot % n_p)]
        last_err: Exception | None = None
        for kind, api_key, models in ordered:
            for m_name in models:
                rem = _rem()
                if rem <= 1.2:
                    break
                t_c = max(2.5, min(6.5, rem - 0.5))
                try:
                    if kind == "groq":
                        out = _call_groq(prompt, api_key, m_name, timeout_s=t_c)
                    elif kind == "openrouter":
                        out = _call_openrouter(prompt, api_key, m_name, timeout_s=t_c)
                    else:
                        out = _call_gemini(prompt, api_key, m_name)
                    if out and out.strip():
                        return out.strip()
                except Exception as exc:
                    last_err = exc
                    continue
        raise RuntimeError(f"LLM failed: {last_err}")

    def _gen_for_chapter(ch_label: str, n_q: int, start_id: int, slot: int) -> list[dict]:
        if _rem() <= 1.5 or n_q <= 0:
            return []
        mat = (chapter_contexts.get(ch_label) or ch_label)[:1600]
        prompt = (
            f"Generate EXACTLY {n_q} strong Computer Networks questions for {ch_label} ONLY, starting at id {start_id}.\n"
            f"STRICT RULE: Every question MUST be strictly from {ch_label} concepts/calculations below. Do NOT mix other chapters.\n"
            f"Difficulty: {diff_norm}. {diff_guidance}\n"
            f"Type rule: {type_rule}\n"
            f"{lang_rule}\n"
            f"Material ({ch_label}):\n{mat}\n"
            "Return ONLY valid JSON:\n"
            '{"questions": ['
            f'{{"id": {start_id}, "chapter": "{ch_label}", "type": "mcq", "question": "...", "options": ["A) ...", "B) ...", "C) ...", "D) ..."], "answer": "A) ...", "explanation": "..."}},'
            f'{{"id": {start_id + 1}, "chapter": "{ch_label}", "type": "solve", "question": "...", "options": [], "answer": "...", "explanation": "..."}}'
            ']}'
        )
        raw = _run_llm(prompt, slot=slot)
        parsed = _parse_quiz_json_safely(raw)
        items = parsed.get("questions") if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
        out: list[dict] = []
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict):
                    cp = dict(it)
                    cp["chapter"] = ch_label
                    out.append(cp)
        return out

    def _norm_q(item: dict, q_num: int, forced_ch: str) -> dict | None:
        if not isinstance(item, dict):
            return None
        q_txt = _sanitize_quiz_text(str(item.get("question") or "").strip())
        if len(q_txt) < 8:
            return None
        q_tp = str(item.get("type") or ("mcq" if type_norm == "mcq" else "solve")).strip().lower()
        if q_tp not in {"mcq", "solve"}:
            q_tp = "mcq" if type_norm == "mcq" else "solve"

        raw_opts = item.get("options") if isinstance(item.get("options"), list) else []
        opts: list[str] = []
        seen_bodies: set[str] = set()
        for o in raw_opts:
            co = _sanitize_quiz_text(str(o).strip())
            if not co:
                continue
            bkey = " ".join(re.sub(r"^[A-Da-d][\).:\-]\s*", "", co).strip().lower().split())
            if not bkey or bkey in seen_bodies:
                continue
            seen_bodies.add(bkey)
            opts.append(co)

        if q_tp == "solve":
            opts = []
        elif len(opts) < 4:
            return None

        ans = _sanitize_quiz_text(str(item.get("answer") or "").strip())
        exp = _sanitize_quiz_text(str(item.get("explanation") or "").strip())
        if not ans and not exp:
            return None

        return {
            "id": q_num,
            "chapter": forced_ch,
            "type": q_tp,
            "question": q_txt,
            "options": opts[:4] if q_tp == "mcq" else [],
            "answer": ans or exp,
            "explanation": exp or ans,
        }

    # توزيع متوازن على الشابترات: مثلاً 30 سؤالاً على 6 شباتر = 5 أسئلة لكل شابتر
    tasks: list[tuple[str, int, int, int]] = []
    base_n = q_count // len(chapters_list)
    rem_n = q_count % len(chapters_list)
    cur_id = 1
    for idx_ch, ch_lbl in enumerate(chapters_list):
        n_for_ch = base_n + (1 if idx_ch < rem_n else 0)
        if n_for_ch <= 0:
            continue
        # إذا كان عدد الأسئلة لشابتر واحد أكبر من 6 نقسمه إلى دفعات بحجم 5-6 لسرعة عالية
        sub_rem = n_for_ch
        sub_slot = idx_ch
        while sub_rem > 0:
            b_size = min(6, sub_rem)
            tasks.append((ch_lbl, b_size, cur_id, sub_slot))
            cur_id += b_size
            sub_rem -= b_size
            sub_slot += 1

    by_chapter: dict[str, list[dict]] = {c: [] for c in chapters_list}
    seen_q: set[str] = set()

    ex = ThreadPoolExecutor(max_workers=min(6, max(1, len(tasks))))
    try:
        futs = {ex.submit(_gen_for_chapter, ch_l, bn, sid, sl): (ch_l, bn) for ch_l, bn, sid, sl in tasks}
        for fut, (ch_l, bn) in futs.items():
            rem_wait = _rem()
            if rem_wait <= 0.5:
                break
            try:
                raw_list = fut.result(timeout=min(12.0, rem_wait))
            except Exception:
                continue
            for rq in raw_list:
                if len(by_chapter[ch_l]) >= (base_n + (1 if chapters_list.index(ch_l) < rem_n else 0)) and mode_norm == "all":
                    break
                nq = _norm_q(rq, 0, ch_l)
                if not nq:
                    continue
                qk = " ".join(nq["question"].lower().split())
                if qk in seen_q:
                    continue
                seen_q.add(qk)
                by_chapter[ch_l].append(nq)
    finally:
        ex.shutdown(wait=False, cancel_futures=True)

    final_qs: list[dict] = []
    for ch_l in chapters_list:
        final_qs.extend(by_chapter[ch_l])

    final_qs = final_qs[:q_count]
    for i, item in enumerate(final_qs, 1):
        item["id"] = i

    if not final_qs:
        raise RuntimeError("Failed to generate quiz questions within time budget.")

    return {
        "count": len(final_qs),
        "difficulty": diff_norm,
        "question_type": type_norm,
        "chapters_mode": mode_norm,
        "chapters": selected_ch_nums,
        "questions": final_qs,
    }


