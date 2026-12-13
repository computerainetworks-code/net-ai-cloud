
VALID_CHAPTERS = {1, 2, 3, 4, 5, 6}
_WORD_TO_NUM = {
    "one": 1, "first": 1,
    "two": 2, "second": 2,
    "three": 3, "third": 3,
    "four": 4, "fourth": 4,
    "five": 5, "fifth": 5,
    "six": 6, "sixth": 6,
}


import os
import requests
from dotenv import dotenv_values
from pinecone import Pinecone
try:
    from google import genai
    from google.genai import types as genai_types
except Exception:
    genai = None
    genai_types = None
from prompts import SYSTEM_PROMPT, build_rag_prompt
import re

_env_vals = dotenv_values(".env")


def _get_env_ci(*names: str):
    lower_map = {k.lower(): v for k, v in _env_vals.items() if v}
    for name in names:
        val = os.getenv(name)
        if val:
            return val
        if name.lower() in lower_map:
            return lower_map[name.lower()]
    return None


PINECONE_API_KEY = _get_env_ci("PINECONE_API_KEY")
INDEX_NAME = _get_env_ci("PINECONE_INDEX_NAME") or "netaiproj"
GOOGLE_API_KEY = _get_env_ci("Google_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY")
OPENROUTER_API_KEY = _get_env_ci("OpenRouter_API_KEY", "OPENROUTER_API_KEY")
GEMINI_MODEL = _get_env_ci("GEMINI_MODEL") or "gemini-3.5-flash-lite"


def _has_arabic(text: str) -> bool:
    return any(1536 <= ord(ch) <= 1791 for ch in text)


def _expand_query_for_pinecone(question: str) -> str:
    """يحوّل السؤال العربي أو العام إلى استعلام بحث إنجليزي غني يطابق ملفات المقرر في Pinecone."""
    q = question.strip()
    if _has_arabic(q) and GOOGLE_API_KEY:
        try:
            client = genai.Client(api_key=GOOGLE_API_KEY)
            resp = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=(
                    "Convert this student question into concise English search keywords for a "
                    "Computer Networking course vector database (syllabus, chapters, textbook, exams). "
                    "Output ONLY English keywords separated by spaces, no explanation:\n"
                    f"{q}"
                ),
            )
            if resp.text and resp.text.strip():
                return f"{resp.text.strip()} {q}"
        except Exception:
            pass
    return q


def _search_ids(host: str, headers: dict, query_text: str, top_k: int) -> list[str]:
    s_resp = requests.post(
        f"https://{host}/namespaces/__default__/documents/search",
        headers=headers,
        json={
            "score_by": [{"type": "text", "field": "chunk_text", "query": query_text}],
            "top_k": top_k,
        },
        timeout=30,
    )
    s_resp.raise_for_status()
    matches = s_resp.json().get("matches", [])
    return [m["_id"] for m in matches if m.get("_id")]


_AR_TO_EN_TERMS = {
    "مادة": "course overview syllabus",
    "السيلابس": "syllabus grading policy instructor",
    "سيلاس": "syllabus grading policy instructor",
    "دكتور": "instructor professor email syllabus",
    "مدرس": "instructor professor email syllabus",
    "علامات": "grading exams assignments project final",
    "توزيع": "grading policy weight percentage",
    "نقل": "transport layer TCP UDP",
    "طبقة النقل": "transport layer TCP UDP",
    "اتصال": "connection-oriented socket demultiplexing",
    "إعادة إرسال": "fast retransmit duplicate ACK timeout",
    "مؤقت": "timeout rdt3.0 retransmission",
    "توجيه": "routing forwarding table longest prefix matching",
    "راوتر": "router data plane control plane forwarding",
    "شبكة": "network layer IP datagram subnetting CIDR",
    "تجزئة": "fragmentation MTU IP datagram",
    "ازدحام": "congestion control window",
    "تدفق": "flow control receiver window",
}

_SYLLABUS_TRIGGERS = (
    "مادة", "كورس", "سيلاس", "سيلابس", "دكتور", "مدرس", "ايميل", "إيميل",
    "علامات", "توزيع", "مواعيد", "ساعات", "كتاب", "من انت", "عرفني"
)


def _expand_query_local(question: str) -> str:
    q = question.strip()
    extras = [en for ar, en in _AR_TO_EN_TERMS.items() if ar in q]
    return f"{q} {' '.join(extras)}" if extras else q


def _search_ids(host: str, headers: dict, query_text: str, top_k: int) -> list[str]:
    s_resp = requests.post(
        f"https://{host}/namespaces/__default__/documents/search",
        headers=headers,
        json={
            "score_by": [{"type": "text", "field": "chunk_text", "query": query_text}],
            "top_k": top_k,
        },
        timeout=30,
    )
    s_resp.raise_for_status()
    matches = s_resp.json().get("matches", [])
    return [m["_id"] for m in matches if m.get("_id")]


def _has_strong_coverage(query_text: str, texts: list[str]) -> bool:
    if not texts:
        return False
    combined = " ".join(texts).lower()
    tokens = [
        w.lower() for w in re.findall(r"[A-Za-z0-9_.-]{3,}", query_text)
    ]
    if not tokens:
        return len(combined.strip()) >= 250
    matched = sum(1 for t in set(tokens) if t in combined)
    return matched >= max(1, (len(set(tokens)) + 1) // 2)


def retrieve_context(query_text: str, top_k: int = 3) -> list[dict]:
    if not PINECONE_API_KEY:
        raise RuntimeError("PINECONE_API_KEY غير موجود في .env")

    pc = Pinecone(api_key=PINECONE_API_KEY)
    host = pc.describe_index(INDEX_NAME).host.replace("https://", "").rstrip("/")
    headers = {
        "Api-Key": PINECONE_API_KEY,
        "Content-Type": "application/json",
        "X-Pinecone-API-Version": "2026-07",
    }

    expanded_query = _expand_query_local(query_text)
    initial_k = max(2, min(top_k, 3))
    doc_ids = _search_ids(host, headers, expanded_query, initial_k)

    q_low = query_text.lower()
    if any(k in q_low or k in query_text for k in _SYLLABUS_TRIGGERS):
        syllabus_ids = _search_ids(
            host,
            headers,
            "NES_312_Syllabus Course Instructor Email Grading",
            1,
        )
        for doc_id in syllabus_ids:
            if "syllabus" in doc_id.lower() and doc_id not in doc_ids:
                doc_ids.insert(0, doc_id)
        doc_ids = doc_ids[:initial_k]

    if not doc_ids:
        return []

    def _fetch_docs(ids: list[str]) -> list[dict]:
        f_resp = requests.post(
            f"https://{host}/namespaces/__default__/documents/fetch",
            headers=headers,
            json={"ids": ids},
            timeout=30,
        )
        f_resp.raise_for_status()
        docs = f_resp.json().get("documents", {})
        out = []
        for did in ids:
            doc = docs.get(did) or {}
            fields = doc.get("fields") or doc
            text = fields.get("chunk_text", "")
            if text:
                out.append({"id": did, "chunk_text": text})
        return out

    results = _fetch_docs(doc_ids)

    # إذا وجدنا تغطية جيدة من البداية نكتفي ولا نبحث أكثر
    if _has_strong_coverage(query_text, [r["chunk_text"] for r in results]):
        return results

    # بحث إضافي محدود فقط عند عدم كفاية التغطية الأولية
    extra_ids = [
        i for i in _search_ids(host, headers, expanded_query, 5)
        if i not in doc_ids
    ][:2]
    if extra_ids:
        results.extend(_fetch_docs(extra_ids))

    return results


def format_context_blocks(chunks: list[dict]) -> str:
    if not chunks:
        return "[لم يتم العثور على مقاطع مطابقة في قاعدة البيانات]"
    blocks = []
    for idx, item in enumerate(chunks, start=1):
        blocks.append(f"[{idx}] المصدر: {item['id']}\n{item['chunk_text']}")
    return "\n\n---\n\n".join(blocks)


def generate_grounded_answer(
    question: str,
    context_text: str,
    math_text: str = "",
    response_language: str = "en",
) -> str:
    if GOOGLE_API_KEY and not GOOGLE_API_KEY.strip().startswith("AIza"):
        print(f"[WARN] Google_API_KEY does not start with AIza; will fallback if Gemini rejects it.")
    _lang = (response_language or "en").lower()
    _lang_directive = (
        "CRITICAL LANGUAGE INSTRUCTION: The user asked in English without requesting Arabic. "
        "You MUST write your entire response strictly in English (even if the reference materials are in another language)."
        if _lang == "en"
        else "تعليمات لغة صارمة: سؤال المستخدم يحتوي على عربية أو يطلب الشرح بالعربية. "
        "يجب أن تكون كامل إجابتك باللغة العربية الواضحة والدقيقة."
    )
    prompt = (
        f"{_lang_directive}\n\n"
        + build_rag_prompt(
            question=question,
            context=context_text,
            math_result=math_text,
        )
    )
    effective_sys_prompt = f"{_lang_directive}\n\n{SYSTEM_PROMPT}"

    from pathlib import Path
    _env_vals = {}
    for _ef in (Path(__file__).resolve().parent / ".env", Path(__file__).resolve().parent.parent / ".env"):
        if _ef.exists():
            try:
                for _rl in _ef.read_text(encoding="utf-8", errors="ignore").splitlines():
                    _s = _rl.strip()
                    if _s and not _s.startswith("#") and "=" in _s:
                        _k, _v = _s.split("=", 1)
                        _env_vals[_k.strip().lower()] = _v.strip().strip('"').strip("'")
            except Exception:
                pass

    def _get_k(*names):
        for nm in names:
            v = (os.getenv(nm) or "").strip()
            if v:
                return v
            vl = _env_vals.get(nm.lower(), "").strip()
            if vl:
                return vl
        return ""

    _g_key = _get_k("Google_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY")
    _groq_key = _get_k("Groq_API_KEY", "GROQ_API_KEY")
    _or_key = _get_k("OpenRouter_API_KEY", "OPENROUTER_API_KEY")
    _g_model = _get_k("GEMINI_MODEL") or (GEMINI_MODEL if isinstance(GEMINI_MODEL, str) and GEMINI_MODEL.strip() else "gemini-2.5-flash")

    if _g_key:
        try:
            if genai is not None:
                client = genai.Client(api_key=_g_key)
                resp = client.models.generate_content(
                    model=_g_model,
                    contents=prompt,
                    config={"system_instruction": effective_sys_prompt},
                )
                if resp is not None and getattr(resp, "text", None):
                    return resp.text
        except Exception:
            pass
        try:
            gr = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{_g_model}:generateContent",
                params={"key": _g_key},
                headers={"Content-Type": "application/json"},
                json={
                    "system_instruction": {"parts": [{"text": effective_sys_prompt}]},
                    "contents": [{"parts": [{"text": prompt}]}],
                },
                timeout=25,
            )
            if gr.status_code < 400:
                gdata = gr.json() or {}
                gcands = gdata.get("candidates") or []
                if gcands:
                    gparts = (((gcands[0] or {}).get("content") or {}).get("parts")) or []
                    gtxt = "".join(str(pt.get("text") or "") for pt in gparts if isinstance(pt, dict)).strip()
                    if gtxt:
                        return gtxt
        except Exception:
            pass

    if _groq_key:
        try:
            r = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {_groq_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": _get_k("GROQ_MODEL") or "llama-3.3-70b-versatile",
                    "messages": [
                        {"role": "system", "content": effective_sys_prompt},
                        {"role": "user", "content": prompt},
                    ],
                },
                timeout=25,
            )
            if r.status_code < 400:
                data = r.json() or {}
                msg = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content")
                if msg:
                    return msg
        except Exception:
            pass

    if _or_key:
        try:
            r = requests.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {_or_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": _get_k("OPENROUTER_MODEL") or "openrouter/free",
                    "messages": [
                        {"role": "system", "content": effective_sys_prompt},
                        {"role": "user", "content": prompt},
                    ],
                },
                timeout=25,
            )
            if r.status_code < 400:
                data = r.json() or {}
                msg = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content")
                if msg:
                    return msg
        except Exception:
            pass

    return "عذراً، تعذّر الحصول على رد من خدمة الذكاء الاصطناعي حالياً. يرجى المحاولة مرة أخرى."


import difflib


_WORD_TO_NUM = {
    "one": 1, "first": 1, "1st": 1, "واحد": 1, "الاول": 1, "الأول": 1,
    "two": 2, "second": 2, "2nd": 2, "اثنين": 2, "اثنان": 2, "الثاني": 2,
    "three": 3, "third": 3, "3rd": 3, "ثلاثة": 3, "ثلاث": 3, "الثالث": 3,
    "four": 4, "fourth": 4, "4th": 4, "اربعة": 4, "أربعة": 4, "الرابع": 4,
    "five": 5, "fifth": 5, "5th": 5, "خمسة": 5, "خمس": 5, "الخامس": 5,
    "six": 6, "sixth": 6, "6th": 6, "ستة": 6, "ست": 6, "السادس": 6,
}

_CHAPTER_ALIASES = {
    "chapter 1": 1, "ch 1": 1, "ch1": 1, "c1": 1, "chap 1": 1, "chap1": 1,
    "chpater 1": 1, "chpter 1": 1, "chptr 1": 1, "chapter1": 1, "شابتر 1": 1, "شابتر1": 1,
    "chapter 2": 2, "ch 2": 2, "ch2": 2, "c2": 2, "chap 2": 2, "chap2": 2,
    "chpater 2": 2, "chpter 2": 2, "chptr 2": 2, "chapter2": 2, "شابتر 2": 2, "شابتر2": 2,
    "chapter 3": 3, "ch 3": 3, "ch3": 3, "c3": 3, "chap 3": 3, "chap3": 3,
    "chpater 3": 3, "chpter 3": 3, "chptr 3": 3, "chapter3": 3, "شابتر 3": 3, "شابتر3": 3,
    "chapter 4": 4, "ch 4": 4, "ch4": 4, "c4": 4, "chap 4": 4, "chap4": 4,
    "chpater 4": 4, "chpter 4": 4, "chptr 4": 4, "chapter4": 4, "شابتر 4": 4, "شابتر4": 4,
    "chapter 5": 5, "ch 5": 5, "ch5": 5, "c5": 5, "chap 5": 5, "chap5": 5,
    "chpater 5": 5, "chpter 5": 5, "chptr 5": 5, "chapter5": 5, "شابتر 5": 5, "شابتر5": 5,
    "chapter 6": 6, "ch 6": 6, "ch6": 6, "c6": 6, "chap 6": 6, "chap6": 6,
    "chpater 6": 6, "chpter 6": 6, "chptr 6": 6, "chapter6": 6, "شابتر 6": 6, "شابتر6": 6,
}


VALID_CHAPTER_NUMS = {1, 2, 3, 4, 5, 6}
_NUM_WORDS = {
    "one": 1, "first": 1,
    "two": 2, "second": 2,
    "three": 3, "third": 3,
    "four": 4, "fourth": 4,
    "five": 5, "fifth": 5,
    "six": 6, "sixth": 6,
}

def _clean_chapter_typos(text: str) -> str:
    t = text.strip().lower()
    # تصحيح أي خطأ إملائي شائع لكلمة chapter (مثل chaoter, choter, chpater, chpter, chptr)
    t = re.sub(r"\bch[a-z]{2,8}\b", "chapter", t)
    return t

VALID_CHAPTER_NUMS = {1, 2, 3, 4, 5, 6}
_WORD_TO_NUM = {
    "one": 1, "first": 1,
    "two": 2, "second": 2,
    "three": 3, "third": 3,
    "four": 4, "fourth": 4,
    "five": 5, "fifth": 5,
    "six": 6, "sixth": 6,
}

def _normalize_chapter_wording(text: str) -> str:
    t = text.strip().lower()
    # تصحيح أي أخطاء مطبعية لكلمة chapter مثل chaoter, chpater, chpter, chptr
    t = re.sub(r"\bch[a-z]{2,8}\b", "chapter", t)
    return t

VALID_CHAPTER_NUMS = {1, 2, 3, 4, 5, 6}
_WORD_TO_NUM = {
    "one": 1, "first": 1,
    "two": 2, "second": 2,
    "three": 3, "third": 3,
    "four": 4, "fourth": 4,
    "five": 5, "fifth": 5,
    "six": 6, "sixth": 6,
}

def _normalize_chapter_wording(text: str) -> str:
    t = str(text or "").strip().lower()
    t = re.sub(r"\bch[a-z]{2,8}\b", "chapter", t)
    return t

def normalize_chapter_token(raw: str) -> int | None:
    if not raw or not str(raw).strip():
        return None
    s = _normalize_chapter_wording(str(raw))

    m_num = re.search(r"(?<!\w)(-?\d+)(?!\w)", s)
    if m_num:
        n = int(m_num.group(1))
        if n not in VALID_CHAPTER_NUMS:
            raise ValueError(f"INVALID_CHAPTER:{n}")
        return n

    m_att = re.search(r"(?:chapter|ch|chap|c|شابتر)\s*(-?\d+)", s)
    if m_att:
        n = int(m_att.group(1))
        if n not in VALID_CHAPTER_NUMS:
            raise ValueError(f"INVALID_CHAPTER:{n}")
        return n

    for word, n in _WORD_TO_NUM.items():
        if re.search(rf"\b{word}\b", s):
            return n

    for tok in re.findall(r"[a-z]+", s):
        if tok in {"chapter", "chapters", "ch", "chap", "c", "and"}:
            continue
        close = difflib.get_close_matches(tok, list(_WORD_TO_NUM.keys()), n=1, cutoff=0.82)
        if close:
            return _WORD_TO_NUM[close[0]]

    return None

def parse_chapters_strict(chapters_text: str) -> tuple[list[int], list[str]]:
    if not chapters_text or not str(chapters_text).strip():
        raise ValueError("MISSING_CHAPTER")

    norm_all = _normalize_chapter_wording(str(chapters_text))

    # استخراج جميع الرموز الممكنة للشابترات بالترتيب (أرقام متصلة أو منفصلة، أو كلمات)
    # بما في ذلك حالات مثل "chapter 3,chapter5" أو "1, 2, 3" أو "chapter 1 and chapter 4"
    token_pattern = re.compile(
        r"(?:chapter|ch|chap|c|شابتر)?\s*-?\d+|\b(?:one|two|three|four|five|six|first|second|third|fourth|fifth|sixth)\b",
        flags=re.IGNORECASE,
    )
    matches = [m.group(0).strip() for m in token_pattern.finditer(norm_all) if m.group(0).strip()]

    # إذا لم نجد أي رمز رقمي أو لفظي، نتحقق إن كان هناك نص غير فارغ لنرفع MISSING_CHAPTER
    if not matches:
        raise ValueError("MISSING_CHAPTER")

    nums: list[int] = []
    for tok in matches:
        n = normalize_chapter_token(tok)
        if n is None:
            raise ValueError("MISSING_CHAPTER")
        if n not in nums:
            nums.append(n)

    if not nums:
        raise ValueError("MISSING_CHAPTER")

    return nums, []

_CHAPTER_HINTS = {
    1: "computer networks internet edge core delay throughput protocol layered architecture",
    2: "application layer http dns smtp ftp socket programming peer to peer",
    3: "transport layer udp tcp reliable data transfer congestion control flow control",
    4: "network layer data plane router ip forwarding ip addressing subnetting nat icmp",
    5: "network layer control plane routing ospf bgp sdn link state distance vector",
    6: "link layer lan mac addressing arp ethernet switches vlan wifi",
}

def _doc_matches_chapters(doc, chapter_nums: list[int]) -> bool:
    if not chapter_nums:
        return True

    if isinstance(doc, dict):
        meta = doc.get("metadata") if isinstance(doc.get("metadata"), dict) else {}
        raw_parts = [
            doc.get("id"),
            doc.get("_id"),
            doc.get("doc_id"),
            doc.get("source"),
            meta.get("id"),
            meta.get("source"),
            meta.get("file_name"),
            meta.get("filename"),
            meta.get("chapter"),
            meta.get("title"),
        ]
        blob = " ".join(str(x) for x in raw_parts if x is not None).lower()
    else:
        blob = str(doc or "").lower()

    if not blob.strip():
        return False

    for ch in chapter_nums:
        patterns = [
            rf"(?:^|[^a-z0-9])chapter[\s_\-]*0*{ch}(?:[^0-9]|$)",
            rf"(?:^|[^a-z0-9])ch[\s_\-]*0*{ch}(?:[^0-9]|$)",
            rf"(?:^|[^a-z0-9])chap[\s_\-]*0*{ch}(?:[^0-9]|$)",
        ]
        if any(re.search(pat, blob) for pat in patterns):
            return True
    return False

def retrieve_context_by_chapters(query_text: str, chapter_nums: list[int], top_k: int = 12) -> list[dict]:
    if not chapter_nums:
        return retrieve_context(query_text, top_k=top_k)

    collected: dict[str, dict] = {}
    fallback_pool: dict[str, dict] = {}
    per_ch_k = max(5, min(12, (top_k // max(1, len(chapter_nums))) + 3))

    for ch in chapter_nums:
        hint = _CHAPTER_HINTS.get(ch, "")
        queries = [
            f"Chapter {ch} {query_text} {hint}".strip(),
            f"Chapter_{ch}.pdf {query_text} {hint}".strip(),
            f"Chapter {ch} {hint}".strip(),
        ]
        ch_matched = 0
        for q in queries:
            hits = retrieve_context(q, top_k=max(per_ch_k * 2, 12))
            for h in hits:
                if not isinstance(h, dict):
                    continue
                did = str(h.get("id") or h.get("_id") or id(h))
                if did not in fallback_pool:
                    fallback_pool[did] = h
                if _doc_matches_chapters(h, [ch]) and did not in collected:
                    collected[did] = h
                    ch_matched += 1
                    if ch_matched >= per_ch_k:
                        break
            if ch_matched >= per_ch_k:
                break

    target_total = max(top_k, len(chapter_nums) * 4)
    if len(collected) < target_total:
        for did, h in fallback_pool.items():
            if did not in collected:
                collected[did] = h
                if len(collected) >= target_total:
                    break

    return list(collected.values())[:target_total]
