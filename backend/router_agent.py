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
    fixed = re.sub(r",\s*([}\]])", r"\1", json_str)
    fixed = re.sub(r'\\(?![\\"/bfnrtu])', r'\\\\', fixed)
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
            three_chs = random.sample(chapters, 3)
            for ch in three_chs:
                alloc[ch] += 1
            for _ in range(5):
                ch = random.choice(chapters)
                alloc[ch] += 1
            return {ch: cnt for ch, cnt in alloc.items() if cnt > 0}

        if total_q == 30:
            for ch in chapters:
                alloc[ch] = 5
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
        base_per_ch = total_q // n_ch
        for ch in chapters:
            alloc[ch] = base_per_ch

    rem = total_q - sum(alloc.values())
    if rem > 0:
        w_sum = sum(weights.values()) or n_ch
        pool_chs = [ch for ch in chapters for _ in range(max(1, round((weights[ch] / w_sum) * 10)))]
        for _ in range(rem):
            ch = random.choice(pool_chs)
            alloc[ch] += 1

    return {ch: cnt for ch, cnt in alloc.items() if cnt > 0}


_BANK_CACHE_LOCK = threading.Lock()
_BANK_CACHE_MTIME: float | None = None
_BANK_CACHE_DATA: dict[str, list[dict]] = {}


def _load_bank_by_chapter() -> dict[str, list[dict]]:
    import json
    global _BANK_CACHE_MTIME, _BANK_CACHE_DATA

    bank_path = Path(__file__).resolve().parent / "quiz_bank_cache.json"
    if not bank_path.exists():
        return {}

    try:
        mtime = bank_path.stat().st_mtime
    except Exception:
        mtime = None

    with _BANK_CACHE_LOCK:
        if mtime is not None and mtime == _BANK_CACHE_MTIME and _BANK_CACHE_DATA:
            return {k: list(v) for k, v in _BANK_CACHE_DATA.items()}

        try:
            raw_data = json.loads(bank_path.read_text(encoding="utf-8"))
        except Exception:
            return {k: list(v) for k, v in _BANK_CACHE_DATA.items()}

        parsed_map: dict[str, list[dict]] = {}
        if isinstance(raw_data, dict):
            for k, v in raw_data.items():
                if not isinstance(v, list):
                    continue
                m = re.search(r"([1-6])", str(k))
                c_lbl = f"Chapter {int(m.group(1))}" if m else str(k).strip()
                parsed_map.setdefault(c_lbl, []).extend([x for x in v if isinstance(x, dict)])
        elif isinstance(raw_data, list):
            for x in raw_data:
                if not isinstance(x, dict):
                    continue
                m = re.search(r"([1-6])", str(x.get("chapter") or ""))
                c_lbl = f"Chapter {int(m.group(1))}" if m else "Chapter 1"
                parsed_map.setdefault(c_lbl, []).append(x)

        _BANK_CACHE_MTIME = mtime
        _BANK_CACHE_DATA = parsed_map
        return {k: list(v) for k, v in parsed_map.items()}


def generate_quiz(
    count: int = 5,
    difficulty: str = "medium",
    question_type: str = "mixed",
    chapters_mode: str = "all",
    chapters_text: str = "",
    lang: str = "en",
) -> dict:
    """يسحب أسئلة عشوائية من بنك الأسئلة حسب الشباتر والعدد، ويطلب من Groq إعادة صياغتها وتغيير أرقامها/أسلوبها/نوعها مع سقوط فوري للبنك عند الضغط."""
    import copy
    import os
    import random
    import re
    import time
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from pathlib import Path
    import requests
    import rag_service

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

    # حد زمني منضبط لتبقى الطلبات المتزامنة (5-10 أجهزة) ضمن نطاق زمني مقبول
    hard_cap = 16.0 if q_count <= 10 else (24.0 if q_count <= 20 else 32.0)
    max_out_tokens = 1400 if q_count <= 10 else (2000 if q_count <= 20 else 2400)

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

    _all_chs = [f"Chapter {n}" for n in selected_ch_nums]
    all_six_chs = [f"Chapter {n}" for n in range(1, 7)]

    lang_norm = "ar" if (lang or "").strip().lower().startswith("ar") else "en"
    lang_rule = (
        "Write ALL questions, options, answers, and explanations in clear Arabic with accurate English networking terms where needed."
        if lang_norm == "ar"
        else "Write ALL questions, options, answers, and explanations strictly in clear technical English."
    )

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

    def _ensure_chapter_in_explanation(exp_txt: str, ans_txt: str, ch_lbl: str) -> str:
        base = (exp_txt or ans_txt or "").strip()
        base = re.sub(r"(?:\s*\(\s*Chapter\s*[1-6]\s*\)){2,}$", lambda m: f" ({ch_lbl})", base, flags=re.IGNORECASE)
        if not base:
            return f"Refer to {ch_lbl} concepts."
        if re.search(rf"\b{re.escape(ch_lbl)}\b", base, flags=re.IGNORECASE):
            return base
        return f"{base} ({ch_lbl})"

    def _norm_q(item: dict, allowed_chs: list[str], fallback_ch: str, enforce_type: bool = False) -> dict | None:
        if not isinstance(item, dict):
            return None
        q_txt = _strip_chapter_from_question(_sanitize_quiz_text(str(item.get("question") or "").strip()))
        if len(q_txt) < 28 or len(q_txt.split()) < 6:
            return None
        low_q = q_txt.lower()
        if any(bad in low_q for bad in (
            "which section number",
            "section number is dedicated",
            "chapter outline",
            "table of contents",
            "listed under section",
            "list the exact three",
            "what does ip stand for",
            "what does tcp stand for",
            "what does udp stand for",
        )):
            return None

        raw_ch = _sanitize_quiz_text(str(item.get("chapter") or "").strip())
        ch_match = re.search(r"(?:chapter|ch|شابتر)?\s*0*([1-6])", raw_ch, flags=re.IGNORECASE)
        chosen_ch = fallback_ch
        if ch_match:
            cand = f"Chapter {int(ch_match.group(1))}"
            if cand in allowed_chs:
                chosen_ch = cand

        raw_tp = str(item.get("type") or "").strip().lower()
        if raw_tp not in {"mcq", "solve"}:
            raw_opts_check = item.get("options") if isinstance(item.get("options"), list) else []
            raw_tp = "mcq" if len(raw_opts_check) >= 4 else "solve"

        if enforce_type and type_norm in ("mcq", "solve") and raw_tp != type_norm:
            return None

        q_tp = raw_tp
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

        if len(exp_raw) > 500:
            exp_raw = exp_raw[:497].rsplit(" ", 1)[0].strip() + "..."
        if len(ans) > 360:
            ans = ans[:357].rsplit(" ", 1)[0].strip() + "..."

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

    bank_map = _load_bank_by_chapter()

    # 1) سحب أسئلة عشوائية من البنك حسب الشباتر والعدد المطلوب
    by_ch_strict: dict[str, list[dict]] = {ch: [] for ch in _all_chs}
    by_ch_any: dict[str, list[dict]] = {ch: [] for ch in _all_chs}
    for ch in _all_chs:
        for raw_q in bank_map.get(ch) or []:
            na = _norm_q(raw_q, _all_chs, ch, enforce_type=False)
            if na:
                by_ch_any[ch].append(na)
            ns = _norm_q(raw_q, _all_chs, ch, enforce_type=True)
            if ns:
                by_ch_strict[ch].append(ns)
        random.shuffle(by_ch_strict[ch])
        random.shuffle(by_ch_any[ch])

    ch_plan = _allocate_chapter_counts(
        _all_chs,
        q_count,
        ch_density={ch: max(1, len(by_ch_strict.get(ch) or by_ch_any.get(ch) or [])) for ch in _all_chs},
        is_all=(mode_norm == "all"),
    )

    picked_base: list[dict] = []
    seen_base: set[str] = set()

    def _add_base(q_obj: dict | None) -> bool:
        if not q_obj or len(picked_base) >= q_count:
            return False
        qk = " ".join(str(q_obj.get("question") or "").lower().split())
        if not qk or qk in seen_base:
            return False
        seen_base.add(qk)
        picked_base.append(copy.deepcopy(q_obj))
        return True

    for ch in _all_chs:
        want_c = int(ch_plan.get(ch, 0))
        added_c = 0
        for cand in by_ch_strict.get(ch, []):
            if added_c >= want_c or len(picked_base) >= q_count:
                break
            if _add_base(cand):
                added_c += 1
        if added_c < want_c:
            for cand in by_ch_any.get(ch, []):
                if added_c >= want_c or len(picked_base) >= q_count:
                    break
                if _add_base(cand):
                    added_c += 1

    if len(picked_base) < q_count:
        rest = []
        for ch in _all_chs:
            rest.extend(by_ch_strict.get(ch, []))
            rest.extend(by_ch_any.get(ch, []))
        random.shuffle(rest)
        for cand in rest:
            if len(picked_base) >= q_count:
                break
            _add_base(cand)

    if len(picked_base) < q_count:
        for ch in all_six_chs:
            if ch in _all_chs:
                continue
            for raw_q in bank_map.get(ch) or []:
                if len(picked_base) >= q_count:
                    break
                _add_base(_norm_q(raw_q, all_six_chs, ch, enforce_type=False))

    random.shuffle(picked_base)
    picked_base = picked_base[:q_count]

    # 2) إرسال الدفعات إلى Groq لإعادة الصياغة وتغيير الأرقام/الأسلوب/النوع دون اختراع مادة جديدة
    groq_keys = _split_keys(_env_ci("Groq_API_KEY", "GROQ_API_KEY", "GROQ_API_KEYS"))
    gemini_keys = _split_keys(_env_ci("Google_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY", "GEMINI_API_KEYS"))
    openrouter_keys = _split_keys(_env_ci("OpenRouter_API_KEY", "OPENROUTER_API_KEY"))

    groq_model = _env_ci("GROQ_MODEL") or "openai/gpt-oss-120b"
    gem_model = _env_ci("GEMINI_MODEL") or getattr(rag_service, "GEMINI_MODEL", None) or "gemini-2.5-flash"
    or_model = _env_ci("OPENROUTER_MODEL") or "openrouter/free"

    providers: list[tuple[str, str, str]] = []
    for k in groq_keys:
        providers.append(("groq", k, groq_model))
    for k in openrouter_keys:
        providers.append(("openrouter", k, or_model))
    for k in gemini_keys:
        providers.append(("gemini", k, gem_model))

    def _call_rephrase_provider(prov: str, api_key: str, mdl: str, prompt_txt: str, timeout_s: float) -> str:
        if prov == "groq":
            r = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": mdl or "openai/gpt-oss-120b",
                    "messages": [{"role": "user", "content": prompt_txt}],
                    "max_tokens": min(max_out_tokens, 2200),
                    "temperature": 0.65,
                },
                timeout=(3.0, timeout_s),
            )
            if r.status_code in (401, 402, 403, 404, 429):
                raise RuntimeError(f"Groq {r.status_code}")
            r.raise_for_status()
            return (((r.json() or {}).get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        if prov == "openrouter":
            r = requests.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": mdl or "openrouter/free",
                    "messages": [{"role": "user", "content": prompt_txt}],
                    "max_tokens": min(max_out_tokens, 2200),
                    "temperature": 0.65,
                },
                timeout=(3.0, timeout_s),
            )
            if r.status_code in (401, 402, 403, 404, 429):
                raise RuntimeError(f"OpenRouter {r.status_code}")
            r.raise_for_status()
            return (((r.json() or {}).get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        if prov == "gemini" and genai is not None:
            client = genai.Client(api_key=api_key, http_options={"timeout": int(max(1500, timeout_s * 1000))})
            cfg = genai_types.GenerateContentConfig(
                max_output_tokens=max_out_tokens,
                temperature=0.65,
                response_mime_type="application/json",
            ) if genai_types is not None else None
            resp = client.models.generate_content(model=mdl, contents=prompt_txt, config=cfg)
            return getattr(resp, "text", None) or ""
        return ""

    def _rephrase_chunk(chunk_items: list[dict], prov_idx: int) -> list[dict]:
        if not chunk_items or not providers or _rem() <= 2.0:
            return chunk_items

        type_policy = {
            "mcq": "Make all items 'mcq' with 4 distinct choices ('A) ...', 'B) ...', 'C) ...', 'D) ...').",
            "solve": "Make all items 'solve' with 'options': [] and clear step-by-step calculation/reasoning.",
            "mixed": "Keep the core principle of each item, changing numbers/phrasing/style and occasionally switching between 'solve' and 'mcq' (with 4 options) when natural.",
        }.get(type_norm, "Vary wording, numbers, and question framing while keeping the exact same principle.")

        compact_src = []
        for idx_s, q_s in enumerate(chunk_items):
            compact_src.append({
                "idx": idx_s,
                "chapter": q_s.get("chapter"),
                "type": q_s.get("type"),
                "question": q_s.get("question"),
                "options": q_s.get("options") or [],
                "answer": q_s.get("answer"),
            })

        import json
        prompt_txt = (
            "Rewrite each question below keeping the SAME networking concept/principle, but change numbers, values, phrasing, and question style "
            "(do NOT invent new syllabus topics; do NOT put 'Chapter X' or section numbers inside 'question' or 'options'; keep explanations concise).\n"
            f"Difficulty: {diff_norm}. {type_policy}\n"
            f"{lang_rule}\n"
            f"Items: {json.dumps(compact_src, ensure_ascii=False)}\n"
            'Return ONLY JSON: {"questions":[{"idx":0,"chapter":"Chapter 1","type":"mcq","question":"...","options":["A) ...","B) ...","C) ...","D) ..."],"answer":"...","explanation":"..."}]}'
        )

        ordered = providers[prov_idx % len(providers):] + providers[:prov_idx % len(providers)]
        for prov, api_key, mdl in ordered:
            rem_now = _rem()
            if rem_now <= 1.5:
                break
            t_call = max(2.0, min(9.0, rem_now - 0.8))
            if not _LLM_PROVIDER_SEMAPHORE.acquire(timeout=0.6):
                continue
            try:
                raw_txt = _call_rephrase_provider(prov, api_key, mdl, prompt_txt, t_call).strip()
                if not raw_txt:
                    continue
                parsed = _parse_quiz_json_safely(raw_txt)
                items = parsed.get("questions") if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
                if not isinstance(items, list) or not items:
                    continue

                out_chunk = [copy.deepcopy(x) for x in chunk_items]
                for pos_i, it in enumerate(items):
                    if not isinstance(it, dict):
                        continue
                    target_pos = it.get("idx")
                    if not isinstance(target_pos, int) or target_pos < 0 or target_pos >= len(out_chunk):
                        target_pos = pos_i if pos_i < len(out_chunk) else -1
                    if target_pos < 0:
                        continue
                    orig_ch = chunk_items[target_pos].get("chapter") or _all_chs[0]
                    nq = _norm_q(it, _all_chs, orig_ch, enforce_type=(type_norm in ("mcq", "solve")))
                    if nq:
                        out_chunk[target_pos] = nq
                return out_chunk
            except Exception:
                continue
            finally:
                _LLM_PROVIDER_SEMAPHORE.release()

        return chunk_items

    # تقسيم الأسئلة إلى دفعات متوازية صغيرة (مثلاً 6 أسئلة لكل دفعة) بسرعة مضبوطة
    chunk_sz = 6 if q_count >= 20 else 5
    chunks = [picked_base[i : i + chunk_sz] for i in range(0, len(picked_base), chunk_sz)]

    final_questions: list[dict] = []
    if len(chunks) == 1:
        final_questions.extend(_rephrase_chunk(chunks[0], random.randint(0, max(0, len(providers) - 1))))
    else:
        max_w = min(3, len(chunks))
        pool = ThreadPoolExecutor(max_workers=max_w)
        try:
            futs = {
                pool.submit(_rephrase_chunk, ch_items, idx_ch + random.randint(0, 2)): idx_ch
                for idx_ch, ch_items in enumerate(chunks)
            }
            results_by_idx: dict[int, list[dict]] = {idx_ch: ch_items for idx_ch, ch_items in enumerate(chunks)}
            try:
                for fut in as_completed(futs, timeout=max(4.0, _rem() - 0.8)):
                    idx_ch = futs[fut]
                    try:
                        updated_ch = fut.result(timeout=0.3)
                        if isinstance(updated_ch, list) and len(updated_ch) == len(chunks[idx_ch]):
                            results_by_idx[idx_ch] = updated_ch
                    except Exception:
                        pass
            except Exception:
                for fut, idx_ch in futs.items():
                    if fut.done():
                        try:
                            updated_ch = fut.result(timeout=0.2)
                            if isinstance(updated_ch, list) and len(updated_ch) == len(chunks[idx_ch]):
                                results_by_idx[idx_ch] = updated_ch
                        except Exception:
                            pass
            for idx_ch in range(len(chunks)):
                final_questions.extend(results_by_idx[idx_ch])
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    # تأكيد العدد الكامل وإزالة أي تكرار نادر مع الإكمال الفوري من البنك عند الحاجة
    deduped: list[dict] = []
    seen_final: set[str] = set()
    for q in final_questions:
        if len(deduped) >= q_count:
            break
        qk = " ".join(str(q.get("question") or "").lower().split())
        if qk and qk not in seen_final:
            seen_final.add(qk)
            deduped.append(copy.deepcopy(q))

    if len(deduped) < q_count:
        fallback_pool = []
        for ch in _all_chs + all_six_chs:
            for raw_q in bank_map.get(ch) or []:
                nq = _norm_q(raw_q, all_six_chs, ch if ch in all_six_chs else "Chapter 1", enforce_type=False)
                if nq:
                    fallback_pool.append(nq)
        random.shuffle(fallback_pool)
        for cand in fallback_pool:
            if len(deduped) >= q_count:
                break
            qk = " ".join(cand["question"].lower().split())
            if qk not in seen_final:
                seen_final.add(qk)
                deduped.append(copy.deepcopy(cand))

    random.shuffle(deduped)
    deduped = deduped[:q_count]
    for idx, item in enumerate(deduped, 1):
        item["id"] = idx

    return {
        "count": len(deduped),
        "difficulty": diff_norm,
        "question_type": type_norm,
        "chapters_mode": mode_norm,
        "chapters": _all_chs,
        "questions": deduped,
    }