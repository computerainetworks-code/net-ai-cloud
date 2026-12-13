import traceback
import threading

_LLM_PROVIDER_SEMAPHORE = threading.BoundedSemaphore(value=2)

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


def _close_open_strings_and_brackets(s: str) -> str:
    out: list[str] = []
    in_str = False
    esc = False
    stack: list[str] = []
    for ch in s:
        if esc:
            out.append(ch)
            esc = False
            continue
        if in_str:
            if ch == "\\":
                out.append(ch)
                esc = True
            elif ch == '"':
                out.append(ch)
                in_str = False
            elif ch == "\n":
                out.append("\\n")
            elif ch == "\r":
                out.append("\\r")
            elif ch == "\t":
                out.append("\\t")
            else:
                out.append(ch)
        else:
            if ch == '"':
                out.append(ch)
                in_str = True
            elif ch in "{[":
                out.append(ch)
                stack.append("}" if ch == "{" else "]")
            elif ch in "}]":
                if stack and stack[-1] == ch:
                    out.append(ch)
                    stack.pop()
                elif not stack:
                    out.append(ch)
            else:
                out.append(ch)
    if in_str:
        out.append('"')
    while stack:
        out.append(stack.pop())
    joined = "".join(out)
    return re.sub(r",\s*([}\]])", r"\1", joined)


def _parse_quiz_json_safely(raw_text: str):
    import json
    block = _extract_json_block(raw_text)
    try:
        return json.loads(block)
    except json.JSONDecodeError:
        pass

    repaired = _close_open_strings_and_brackets(_repair_common_json_issues(block))
    try:
        return json.loads(repaired)
    except json.JSONDecodeError:
        pass

    # استخراج الكائنات المكتملة {...} داخل مصفوفة questions كحل احتياطي عند الاقتطاع
    q_arr_idx = block.find('"questions"')
    sub = block[q_arr_idx:] if q_arr_idx != -1 else block
    objs: list[dict] = []
    depth = 0
    in_s = False
    es = False
    obj_start = -1
    for i, ch in enumerate(sub):
        if es:
            es = False
            continue
        if in_s:
            if ch == "\\":
                es = True
            elif ch == '"':
                in_s = False
        else:
            if ch == '"':
                in_s = True
            elif ch == "{":
                if depth == 0:
                    obj_start = i
                depth += 1
            elif ch == "}":
                if depth > 0:
                    depth -= 1
                    if depth == 0 and obj_start != -1:
                        cand = _close_open_strings_and_brackets(_repair_common_json_issues(sub[obj_start : i + 1]))
                        try:
                            parsed_obj = json.loads(cand)
                            if isinstance(parsed_obj, dict) and "question" in parsed_obj:
                                objs.append(parsed_obj)
                        except Exception:
                            pass
                        obj_start = -1
    if objs:
        return {"questions": objs}
    # استخراج احتياطي للأسئلة إذا كان النص شبه-JSON أو منقطعاً بشدة
    q_matches = list(re.finditer(r'"question"\s*:\s*"((?:\\.|[^"\\])*)"', raw_text))
    if q_matches:
        recovered = []
        for idx_m, m_q in enumerate(q_matches):
            seg_start = m_q.start()
            seg_end = q_matches[idx_m + 1].start() if idx_m + 1 < len(q_matches) else len(raw_text)
            seg = raw_text[max(0, seg_start - 120):seg_end]

            def _unq(val: str) -> str:
                try:
                    return bytes(val, "utf-8").decode("unicode_escape")
                except Exception:
                    return val.replace('\\"', '"').replace("\\n", " ")

            q_str = _unq(m_q.group(1)).strip()
            m_ans = re.search(r'"answer"\s*:\s*"((?:\\.|[^"\\])*)"', seg)
            m_exp = re.search(r'"explanation"\s*:\s*"((?:\\.|[^"\\])*)"', seg)
            m_ch = re.search(r'"chapter"\s*:\s*"((?:\\.|[^"\\])*)"', seg)
            m_tp = re.search(r'"type"\s*:\s*"((?:\\.|[^"\\])*)"', seg)
            opts_found = [
                _unq(mo.group(1)).strip()
                for mo in re.finditer(r'"(?:A|B|C|D)[\).:-][^"]*"', seg)
            ]
            if not opts_found:
                m_opts_arr = re.search(r'"options"\s*:\s*\[(.*?)\]', seg, flags=re.DOTALL)
                if m_opts_arr:
                    opts_found = [
                        _unq(mo.group(1)).strip()
                        for mo in re.finditer(r'"((?:\\.|[^"\\])*)"', m_opts_arr.group(1))
                    ]

            ans_str = _unq(m_ans.group(1)).strip() if m_ans else ""
            exp_str = _unq(m_exp.group(1)).strip() if m_exp else ans_str
            ch_str = _unq(m_ch.group(1)).strip() if m_ch else "Chapter 1"
            tp_str = (_unq(m_tp.group(1)).strip().lower() if m_tp else ("mcq" if len(opts_found) >= 4 else "solve"))
            if q_str and (ans_str or exp_str):
                recovered.append({
                    "chapter": ch_str,
                    "type": tp_str,
                    "question": q_str,
                    "options": opts_found[:4] if tp_str == "mcq" else [],
                    "answer": ans_str or exp_str,
                    "explanation": exp_str or ans_str,
                })
        if recovered:
            return {"questions": recovered}

    raise ValueError("Unable to parse quiz JSON response.")

def _allocate_chapter_counts(chapters: list[str], total_q: int, ch_density: dict[str, int] | None = None, is_all: bool = True) -> dict[str, int]:
    import random

    if not chapters or total_q <= 0:
        return {}
    n_ch = len(chapters)
    weights = {ch: max(1, int((ch_density or {}).get(ch, 1))) for ch in chapters}
    alloc = {ch: 0 for ch in chapters}

    if is_all and n_ch == 6:
        if total_q == 5:
            picked = random.sample(chapters, 5)
            for ch in picked:
                alloc[ch] = 1
            return {ch: cnt for ch, cnt in alloc.items() if cnt > 0}

        if total_q == 10:
            for ch in chapters:
                alloc[ch] = 1
            extra_four = random.sample(chapters, 4)
            for ch in extra_four:
                alloc[ch] += 1
            return {ch: cnt for ch, cnt in alloc.items() if cnt > 0}

        if total_q == 20:
            for ch in chapters:
                alloc[ch] = 2
            # 8 أسئلة متبقية: 3 شباتر تأخذ +1 لتصل إلى 3، والـ 5 الباقية تُوزّع عشوائياً
            three_chs = random.sample(chapters, 3)
            for ch in three_chs:
                alloc[ch] += 1
            for _ in range(5):
                ch = random.choice(chapters)
                alloc[ch] += 1
            return {ch: cnt for ch, cnt in alloc.items() if cnt > 0}

        if total_q == 30:
            w_sum = sum(weights.values()) or n_ch
            # حد أدنى 1 لكل شابتر لضمان التغطية، ثم توزيع الباقي حسب كثافة المادة
            for ch in chapters:
                alloc[ch] = 1
            rem = total_q - n_ch
            exact = {ch: (rem * weights[ch]) / w_sum for ch in chapters}
            remainders = []
            used = 0
            for ch in chapters:
                add_cnt = int(exact[ch])
                alloc[ch] += add_cnt
                used += add_cnt
                remainders.append((exact[ch] - add_cnt, random.random(), ch))
            leftover = rem - used
            remainders.sort(key=lambda t: (-t[0], t[1]))
            for i in range(max(0, leftover)):
                alloc[remainders[i % len(remainders)][2]] += 1
            return {ch: cnt for ch, cnt in alloc.items() if cnt > 0}

    if is_all:
        if total_q <= 5:
            ordered = random.sample(chapters, min(total_q, n_ch))
            for ch in ordered:
                alloc[ch] = 1
        elif total_q < 20:
            base_per_ch = 1 if total_q >= n_ch else 0
            for ch in chapters:
                alloc[ch] = base_per_ch
        else:
            base_per_ch = total_q // n_ch
            for ch in chapters:
                alloc[ch] = base_per_ch
    else:
        if total_q >= n_ch:
            for ch in chapters:
                alloc[ch] = 1

    rem = total_q - sum(alloc.values())
    if rem > 0:
        w_sum = sum(weights.values()) or n_ch
        pool_chs = [ch for ch in chapters for _ in range(max(1, round((weights[ch] / w_sum) * 10)))]
        for _ in range(rem):
            ch = random.choice(pool_chs)
            alloc[ch] += 1

    return {ch: cnt for ch, cnt in alloc.items() if cnt > 0}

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
            hard_cap = 16.0
        elif q_count <= 20:
            hard_cap = 26.0
        else:
            hard_cap = 46.0

        max_out_tokens = 1800 if q_count <= 10 else (3000 if q_count <= 20 else 4400)

        def _rem() -> float:
            return max(0.0, hard_cap - (time.monotonic() - t_start))

        _dotenv_map: dict[str, str] = {}
        for _ec in (Path(__file__).resolve().parent / ".env", Path(__file__).resolve().parent.parent / ".env"):
            if _ec.exists():
                try:
                    for _rl in _ec.read_text(encoding="utf-8", errors="ignore").splitlines():
                        _s = _rl.strip()
                        if not _s or _s.startswith("#") or "=" not in _s:
                            continue
                        _k, _v = _s.split("=", 1)
                        _kc = _k.strip().strip('"').strip("'")
                        _vc = _v.strip().strip('"').strip("'")
                        if _kc and _vc:
                            _dotenv_map[_kc.lower()] = _vc
                except Exception:
                    pass

        def _env_ci(*names: str) -> str:
            env_lower = {k.lower(): (v or "").strip() for k, v in os.environ.items() if (v or "").strip()}
            for name in names:
                val = (os.getenv(name) or "").strip()
                if val:
                    return val
                nl = name.lower()
                if env_lower.get(nl):
                    return env_lower[nl]
                if _dotenv_map.get(nl):
                    return _dotenv_map[nl]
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

        def _docs_to_text(docs: object, max_chars: int = 2400) -> tuple[str, list[str]]:
            if isinstance(docs, str):
                txt = docs.strip()
                segs = [s.strip() for s in txt.split("\n\n") if s.strip()]
                return txt[:max_chars], segs
            if not isinstance(docs, list):
                return "", []
            segs: list[str] = []
            seen: set[str] = set()
            for d in docs:
                if not isinstance(d, dict):
                    continue
                did = str(d.get("id") or d.get("_id") or "").strip()
                txt = " ".join(str(d.get("chunk_text") or "").split()).strip()
                if not txt:
                    continue
                k = did or txt[:80]
                if k in seen:
                    continue
                seen.add(k)
                segs.append(txt)
            joined = "\n\n".join(segs)[:max_chars]
            return joined, segs

        chapter_chunks: dict[str, list[str]] = {}
        chapter_materials: dict[str, str] = {}
        for ch_num in selected_ch_nums:
            c_lbl = f"Chapter {ch_num}"
            try:
                chapter_query = (
                    f"{c_lbl}: core concepts, architectures, protocols, algorithms, formulas, "
                    f"trade-offs, and numerical problems across all sections"
                )
                chapter_retriever = getattr(rag_service, "retrieve_context_by_chapters", None)
                if callable(chapter_retriever):
                    docs_c = chapter_retriever(
                        query_text=chapter_query,
                        chapter_nums=[ch_num],
                        top_k=6 if q_count >= 20 else 4,
                    )
                else:
                    docs_c = retrieve_context(chapter_query, top_k=6 if q_count >= 20 else 4)
                ch_txt, ch_segs = _docs_to_text(docs_c, max_chars=3600 if q_count >= 20 else 2400)
                if ch_txt:
                    chapter_materials[c_lbl] = ch_txt
                    chapter_chunks[c_lbl] = ch_segs
            except Exception:
                pass
        if not chapter_materials:
            try:
                docs_fb = retrieve_context(
                    query_text="Computer networks protocols routing transport link physical application layers",
                    top_k=8,
                )
                fb_txt, fb_segs = _docs_to_text(docs_fb, max_chars=2400)
            except Exception:
                fb_txt, fb_segs = "", []
            if fb_txt:
                for ch_num in selected_ch_nums:
                    c_lbl = f"Chapter {ch_num}"
                    if c_lbl not in chapter_materials:
                        hint_txt = str(hints_map.get(ch_num) or "").strip()
                        chapter_materials[c_lbl] = f"{c_lbl} topics: {hint_txt}\n{fb_txt[:1200]}"
                        chapter_chunks[c_lbl] = fb_segs
        t_start = time.monotonic()

        def _strip_chapter_from_question(txt: str) -> str:
            if not txt:
                return ""
            cleaned = re.sub(
                r"\b(?:chapter|ch|chap)\s*0*[1-6](?:\s*[:\-–—.,)]|\b)",
                "",
                txt,
                flags=re.IGNORECASE,
            )
            cleaned = re.sub(r"شابتر\s*0*[1-6](?:\s*[:\-–—.,)]|\b)", "", cleaned, flags=re.IGNORECASE)
            cleaned = re.sub(r"\bsection\s*\d+(?:\.\d+)*\b", "", cleaned, flags=re.IGNORECASE)
            cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -–—:,")
            return cleaned.strip()

        
        def _load_quiz_seed_examples(ch_lbl: str, limit: int = 4) -> str:
            """يقرأ أمثلة مرجعية من quiz_bank_cache.json لنفس الشابتر لتوجيه التوليد بنفس المبدأ وتغيير المعطيات."""
            import json, random
            bank_path = Path(__file__).resolve().parent / "quiz_bank_cache.json"
            if not bank_path.exists():
                return ""
            try:
                data = json.loads(bank_path.read_text(encoding="utf-8"))
                qs = data.get(ch_lbl) if isinstance(data, dict) else []
                if not isinstance(qs, list) or not qs:
                    return ""
                picked = random.sample(qs, min(limit, len(qs)))
                lines = []
                for idx, item in enumerate(picked, 1):
                    if not isinstance(item, dict):
                        continue
                    q_str = str(item.get("question") or "").strip()
                    tp_str = str(item.get("type") or "mcq").strip()
                    ans_str = str(item.get("answer") or "").strip()
                    if q_str:
                        lines.append(f"Seed {idx} [{tp_str}]: {q_str} | Key: {ans_str}")
                return "\n".join(lines)
            except Exception:
                return ""

        def _ensure_chapter_in_explanation(exp_txt: str, ans_txt: str, ch_lbl: str) -> str:
            base = (exp_txt or ans_txt or "").strip()
            base = re.sub(r"(?:\s*\(\s*Chapter\s*[1-6]\s*\)){2,}$", lambda m: f" ({ch_lbl})", base, flags=re.IGNORECASE)
            if not base:
                return f"Refer to {ch_lbl} concepts."
            if re.search(rf"\b{re.escape(ch_lbl)}\b", base, flags=re.IGNORECASE):
                return base
            return f"{base} ({ch_lbl})"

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
                stripped_lbl = re.sub(r"^[A-Da-d][\).:-]\s*", "", co).strip().lower()
                bkey = " ".join(re.sub(r"[^a-z0-9\u0600-\u06ff]+", " ", stripped_lbl).split())
                if not bkey or bkey in seen_bodies:
                    continue
                seen_bodies.add(bkey)
                opts.append(co)

            ans = _sanitize_quiz_text(str(item.get("answer") or "").strip())
            exp_raw = _sanitize_quiz_text(str(item.get("explanation") or "").strip())
            if not ans and not exp_raw:
                return None
            combined_ae = f"{ans} {exp_raw}".lower()
            if any(bad_exp in combined_ae for bad_exp in (
                "let's re-evaluate",
                "let's reconsider",
                "re-calculation",
                "there might be a misunderstanding",
                "assuming there's a typo",
                "assuming the question implies",
                "without further context or specific formulas",
                "not directly calculable",
                "potential discrepancy",
                "discrepancy in the question",
                "does not match the options",
            )):
                return None
            if len(exp_raw) > 750:
                exp_raw = exp_raw[:747].rsplit(" ", 1)[0].strip() + "..."
            if len(ans) > 550:
                ans = ans[:547].rsplit(" ", 1)[0].strip() + "..."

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

        def _run_key_chain(prompt_text: str, preferred_idx: int = 0, max_single: float = 25.0) -> str:
            for _ec in (Path(__file__).resolve().parent / ".env", Path(__file__).resolve().parent.parent / ".env"):
                if _ec.exists():
                    try:
                        for _rl in _ec.read_text(encoding="utf-8", errors="ignore").splitlines():
                            _s = _rl.strip()
                            if not _s or _s.startswith("#") or "=" not in _s:
                                continue
                            _k, _v = _s.split("=", 1)
                            _kc = _k.strip().strip('"').strip("'")
                            _vc = _v.strip().strip('"').strip("'")
                            if _kc and _vc:
                                _dotenv_map[_kc.lower()] = _vc
                                os.environ.setdefault(_kc, _vc)
                    except Exception:
                        pass
            gemini_keys = _split_keys(_env_ci("Google_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY", "GEMINI_API_KEYS"))
            groq_keys = _split_keys(_env_ci("GROQ_API_KEY", "GROQ_API_KEYS"))
            gem_model = _env_ci("GEMINI_MODEL") or getattr(rag_service, "GEMINI_MODEL", None) or "gemini-3.5-flash-lite"
            groq_model = _env_ci("GROQ_MODEL") or "openai/gpt-oss-120b"

            # أولوية Groq للكويزات للسرعة ثم Gemini كبديل ومكمّل
            providers: list[tuple[str, str, str]] = []
            for k in groq_keys:
                providers.append(("groq", k, groq_model))
            for k in gemini_keys:
                providers.append(("gemini", k, gem_model))

            if not providers:
                raise RuntimeError("No LLM API keys found in environment.")

            start_i = preferred_idx % len(providers)
            ordered = providers[start_i:] + providers[:start_i]
            last_err: Exception | None = None

            for prov, api_key, mdl in ordered:
                rem_now = _rem()
                if rem_now <= 0.5:
                    break
                per_call_timeout = max(1.0, min(max_single, rem_now - 0.5))
                if not _LLM_PROVIDER_SEMAPHORE.acquire(timeout=min(2.0, max(0.1, rem_now - 0.2))):
                    last_err = TimeoutError("LLM concurrency limit is busy; retry the job.")
                    continue
                try:
                    if prov == "groq":
                        r = requests.post(
                            "https://api.groq.com/openai/v1/chat/completions",
                            headers={
                                "Authorization": f"Bearer {api_key}",
                                "Content-Type": "application/json",
                            },
                            json={
                                "model": mdl or "openai/gpt-oss-120b",
                                "messages": [{"role": "user", "content": prompt_text}],
                                "max_tokens": min(max_out_tokens, 3200),
                                "temperature": 0.35,
                            },
                            timeout=(min(5.0, max(1.0, per_call_timeout)), max(2.0, per_call_timeout)),
                        )
                        if r.status_code in (401, 402, 403, 404, 429):
                            detail = (r.text or "")[:500]
                            last_err = RuntimeError(
                                f"Groq {r.status_code} for model {mdl}: {detail}"
                            )
                            if r.status_code == 429:
                                retry_after = r.headers.get("retry-after", "")
                                try:
                                    wait_s = min(float(retry_after), max(0.0, _rem() - 1.0))
                                except (TypeError, ValueError):
                                    wait_s = min(1.0, max(0.0, _rem() - 1.0))
                                if wait_s > 0:
                                    time.sleep(wait_s)
                            continue
                        r.raise_for_status()
                        txt = (((r.json() or {}).get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                        if txt.strip():
                            return txt.strip()
                        last_err = RuntimeError(f"Groq returned an empty response for model {mdl}.")
                    elif prov == "gemini" and genai is not None:
                        client = genai.Client(
                            api_key=api_key,
                            http_options={"timeout": int(max(1000, per_call_timeout * 1000))},
                        )
                        cfg = None
                        if genai_types is not None:
                            try:
                                cfg = genai_types.GenerateContentConfig(
                                    max_output_tokens=max_out_tokens,
                                    temperature=0.35,
                                    response_mime_type="application/json",
                                )
                            except Exception:
                                cfg = None
                        resp = client.models.generate_content(
                            model=mdl,
                            contents=prompt_text,
                            config=cfg,
                        )
                        txt = (getattr(resp, "text", None) or "").strip()
                        if txt:
                            return txt
                        last_err = RuntimeError(f"Gemini returned an empty response for model {mdl}.")
                except Exception as exc:
                    last_err = exc
                    continue
                finally:
                    _LLM_PROVIDER_SEMAPHORE.release()

            if last_err is not None:
                raise last_err
            raise RuntimeError("All LLM providers failed or timed out.")

        def _run_batch(w_chs: list[str], w_n: int, start_id: int, key_idx: int, max_single: float = 22.0) -> list[dict]:
            try:
                if w_n <= 0 or _rem() <= 0.5 or not w_chs:
                    return []
                per_c = w_n // len(w_chs)
                rem_c = w_n % len(w_chs)
                short_exp_instruction = "Keep 'explanation' concise (max 1-2 short sentences, direct steps/reason only, no verbose elaboration)."
                strict_q_rule = r"""Strict quality rules: Generate genuine analytical, multi-step, or calculation computer networking questions grounded in the assigned chapter. NEVER ask about section numbers/titles (e.g. "Section 2.1") or trivial surface definitions. Match each question's chapter strictly to its assigned chapter. Keep explanation concise (1-2 short sentences max)."""
                diff_guidance = {
                    "easy": "Focus on foundational concepts, definitions, and direct protocol behavior.",
                    "medium": "Focus on mechanisms, protocol comparisons, trade-offs, and standard calculations.",
                    "hard": "Focus on multi-step protocol interactions, edge cases, performance trade-offs, and derivations.",
                }.get(diff_norm, "Focus on mechanisms, protocol comparisons, and calculations.")
                type_rule = {
                    "mcq": "Every question MUST be multiple-choice ('type': 'mcq') with 4 distinct options ('A) ...', 'B) ...', 'C) ...', 'D) ...').",
                    "solve": "Every question MUST be a problem-solving/analytical question ('type': 'solve') with 'options': [].",
                    "mixed": "Balance multiple-choice ('mcq', 4 options) and analytical/problem-solving ('solve', 'options': []) questions (roughly half 'mcq' and half 'solve' when count >= 4).",
                }.get(type_norm, "Mix 'mcq' and 'solve' questions.")
                plan_lines, mat_sections = [], []
                for idx_c, c_lbl in enumerate(w_chs):
                    cnt_c = per_c + (1 if idx_c < rem_c else 0)
                    if cnt_c > 0:
                        hint_c = str(hints_map.get(int(c_lbl.split()[-1]), "") or "").strip()
                        plan_lines.append(
                            f'- {c_lbl} ({hint_c}): generate EXACTLY {cnt_c} questions with chapter="{c_lbl}" covering the chapter as a whole across its core ideas, mechanisms, and problems.'
                        )
                    mat_sections.append(f"--- {c_lbl} ---\n{(chapter_materials.get(c_lbl) or '')[:1400]}")
                    seed_txt = _load_quiz_seed_examples(c_lbl, limit=3)
                    if seed_txt:
                        mat_sections.append(f"--- {c_lbl} SEED PATTERNS (change numbers/scenario/framing, keep same chapter principles) ---\n{seed_txt}")

                prompt = (
                    f"Generate EXACTLY {w_n} exam questions starting at id {start_id} strictly from each assigned chapter's own material.\n"
                    "STRICT RULES:\n"
                    "1. NEVER write 'Chapter X', 'Ch X', 'شابتر X', or section numbers inside 'question' or 'options'.\n"
                    "2. Keep each chapter strictly isolated: every question MUST belong solely to its assigned chapter's core networking ideas and must NOT mix concepts from other chapters.\n"
                    "3. Cover diverse subtopics across the assigned chapter as a whole (architectures, protocols, trade-offs, edge cases, and calculations) in random order without repeating the exact same formula/idea; do NOT rely on minor/decorative diagram labels or trivial image trivia.\n"
                    "4. Make questions genuinely challenging and exam-worthy for the requested difficulty; avoid trivial definitions or outline questions.\n"
                    "5. Strict Question-Answer alignment: 'answer' must directly and completely answer what 'question' asks using the exact numbers/assumptions given in 'question' (no missing parameters, no contradictions, no guessing/re-calculating mid-explanation).\n"
                    "5. Ensure every question strictly matches its assigned chapter's topic and NEVER outputs duplicate options.\n"
                    "6. In 'explanation', give a concise, direct, self-consistent explanation (max 3-4 sentences, no hedging or internal self-correction) and note the source chapter reference.\n"
                    + "\n".join(plan_lines)
                    + f"\nDifficulty: {diff_norm}. {strict_q_rule} {diff_guidance}\n"
                    f"Type rule: {type_rule} {short_exp_instruction}\n"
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
            except ValueError as j_exc:
                # إعادة المحاولة بدفعة أصغر إذا كان الرد طويلاً أو غير مكتمل كـ JSON
                if w_n > 6 and _rem() >= 4.0:
                    try:
                        mini_n = min(6, w_n)
                        mini_prompt = prompt.replace(f"Generate EXACTLY {w_n} exam questions", f"Generate EXACTLY {mini_n} exam questions", 1)
                        raw2 = _run_key_chain(mini_prompt, preferred_idx=(key_idx + 1), max_single=min(8.0, max(3.0, _rem() - 0.8)))
                        parsed2 = _parse_quiz_json_safely(raw2)
                        items2 = parsed2.get("questions") if isinstance(parsed2, dict) else (parsed2 if isinstance(parsed2, list) else [])
                        out2: list[dict] = []
                        if isinstance(items2, list):
                            for idx_i, it in enumerate(items2):
                                if isinstance(it, dict):
                                    nq = _norm_q(it, w_chs, w_chs[idx_i % len(w_chs)])
                                    if nq:
                                        out2.append(nq)
                        if out2:
                            return out2
                    except Exception:
                        pass
                print(f"[_run_batch err] {type(j_exc).__name__}: {j_exc}")
                return []
            except Exception as exc:
                print(f"[_run_batch err] {type(exc).__name__}: {exc}")
                return []

        _all_chs = [f"Chapter {n}" for n in selected_ch_nums]
        ch_density = {ch: max(1, len(chapter_materials.get(ch, ""))) for ch in _all_chs}
        ch_plan = _allocate_chapter_counts(_all_chs, q_count, ch_density=ch_density, is_all=(mode_norm == "all"))
        worker_tasks: list[tuple[list[str], int, int, int]] = []

        if mode_norm == "all" and len(_all_chs) == 6 and q_count >= 20:
            cur_id = 1
            half_q = q_count // 2
            chunks_n = [half_q, q_count - half_q]
            for wi, cn in enumerate(chunks_n):
                sub_chs = _all_chs[:3] if wi == 0 else _all_chs[3:]
                worker_tasks.append((sub_chs, cn, cur_id, wi))
                cur_id += cn
        elif mode_norm == "all" and len(_all_chs) == 6 and q_count >= 12:
            cur_id = 1
            for wi, c_lbl in enumerate(_all_chs):
                cnt_c = int(ch_plan.get(c_lbl, max(1, q_count // 6)))
                if cnt_c > 0:
                    worker_tasks.append(([c_lbl], cnt_c, cur_id, wi))
                    cur_id += cnt_c
        else:
            n_workers = 4 if q_count >= 20 else (2 if q_count >= 10 else 1)
            n_workers = min(n_workers, q_count)
            if n_workers == 1:
                worker_tasks.append((_all_chs, q_count, 1, 0))
            else:
                base_q = q_count // n_workers
                rem_q = q_count % n_workers
                cur_id = 1
                for wi in range(n_workers):
                    cnt_w = base_q + (1 if wi < rem_q else 0)
                    worker_tasks.append((_all_chs, cnt_w, cur_id, wi))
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
            pool = ThreadPoolExecutor(max_workers=min(2, len(worker_tasks)))
            try:
                futs = [pool.submit(_run_batch, w_chs, w_n, sid, k_idx, 24.0 if q_count >= 20 else 18.0) for w_chs, w_n, sid, k_idx in worker_tasks]
                wait_cap = max(8.0, _rem() - 2.0)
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
        while len(merged) < q_count and _rem() >= 4.0 and topup_round < 5:
            topup_round += 1
            missing = q_count - len(merged)
            counts_now = {c: sum(1 for x in merged if x.get("chapter") == c) for c in _all_chs}
            low_chs = sorted(_all_chs, key=lambda c: (counts_now[c], c))[:3]
            extra = _run_batch(
                low_chs,
                min(missing, 5),
                len(merged) + 1,
                topup_round,
                max_single=min(20.0, max(6.0, _rem() - 1.0)),
            )
            if not extra:
                continue
            _collect(extra)

        if not merged:
            _topup_guard = 0
            while len(merged) < q_count and _rem() > 3.0 and _topup_guard < 3:
                _topup_guard += 1
                _need = q_count - len(merged)
                _batch_need = min(_need, 15)
                _extra = _run_batch(
                    _all_chs or ["Chapter 1"],
                    _batch_need,
                    len(merged) + 1,
                    _topup_guard,
                    max_single=18.0,
                )
                if not _extra:
                    break
                _collect(_extra)
            if not merged:
                raise RuntimeError("Failed to generate quiz questions from course material.")

        random.shuffle(merged)
        for i, item in enumerate(merged, 1):
            item["id"] = i

        # تدقيق وتصحيح الأسئلة المجمّعة لضمان الصياغة والترابط والشابتر
        if merged and q_count < 20 and _rem() >= 6.0:
            try:
                import json as _json
                compact_qs = [
                    {
                        "id": item.get("id"),
                        "chapter": item.get("chapter"),
                        "type": item.get("type"),
                        "question": item.get("question"),
                        "options": item.get("options", []),
                        "answer": item.get("answer"),
                        "explanation": item.get("explanation"),
                    }
                    for item in merged[: min(len(merged), 30)]
                ]
                audit_prompt = (
                    "You are a strict Computer Networking exam editor and auditor.\n"
                    "Audit and fix EVERY item in the JSON array below so that:\n"
                    "1) Wording and spelling are clean, clear, and free of truncated text or random symbols.\n"
                    "2) Topic strictly matches the item's 'chapter' (no cross-chapter drift or trivial diagram trivia).\n"
                    "3) 'answer' and 'explanation' directly answer the exact 'question' with consistent numbers/logic and zero self-contradiction or hedging.\n"
                    "4) For 'mcq', keep 4 distinct options and ensure 'answer' matches the right option; for 'solve', keep 'options': [] and a clear, concise solution.\n"
                    "Return ONLY a valid JSON object: {\"questions\": [ ... ]}\n\n"
                    + _json.dumps(compact_qs, ensure_ascii=False)
                )
                aud_raw = _run_key_chain(audit_prompt, preferred_idx=1, max_single=min(9.0, max(3.0, _rem() - 1.0)))
                aud_parsed = _parse_quiz_json_safely(aud_raw)
                aud_items = aud_parsed.get("questions") if isinstance(aud_parsed, dict) else (aud_parsed if isinstance(aud_parsed, list) else [])
                if isinstance(aud_items, list) and aud_items:
                    fixed_list = []
                    for idx_a, raw_a in enumerate(aud_items, start=1):
                        if not isinstance(raw_a, dict):
                            continue
                        ch_a = str(raw_a.get("chapter") or (merged[idx_a - 1].get("chapter") if idx_a - 1 < len(merged) else "Chapter 1"))
                        norm_a = _norm_q(raw_a, [ch_a], ch_a)
                        if norm_a is not None:
                            fixed_list.append(norm_a)
                    if len(fixed_list) >= max(1, int(len(merged) * 0.85)):
                        for idx_f, f_item in enumerate(fixed_list, 1):
                            f_item["id"] = idx_f
                        merged = fixed_list
            except Exception:
                pass

        return {
            "count": len(merged),
            "difficulty": diff_norm,
            "question_type": type_norm,
            "chapters_mode": mode_norm,
            "chapters": _all_chs,
            "questions": merged,
        }

