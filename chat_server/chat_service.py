import asyncio
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body as _Body, HTTPException
from pydantic import BaseModel, Field

router = APIRouter()

COURSE_SYLLABUS_FACT = (
    "Course: NES 312 - Data Communications and Computer Networks (Jordan University of Science and Technology - JUST).\n"
    "Instructor: Dr. Mohammad Al-Rousan | Email: alrousan@just.edu.jo\n"
    "Textbook: Computer Networking: A Top-Down Approach (Kurose & Ross).\n"
    "Chapters covered: Ch1 (Intro), Ch2 (Application Layer), Ch3 (Transport Layer), "
    "Ch4 (Network Layer - Data Plane), Ch5 (Network Layer - Control Plane), Ch6 (Link Layer & LANs).\n"
)


from common_keys import _ordered_chat_gemini_keys, _ordered_quiz_gemini_keys, _ordered_voice_gemini_keys  # noqa: F401

class _MermaidDiagramReq(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=6000)
    explanation: str = Field(default="", max_length=8000)
    explicit_request: bool = Field(default=False)
    lang: str = Field(default="ar")


def _needs_nes312_diagram(prompt: str, explanation: str, explicit_request: bool) -> bool:
    if explicit_request:
        return True
    combined = f"{prompt} {explanation}".lower()
    explicit_kw = ("diagram", "mermaid", "draw", "chart", "topology", "مخطط", "ارسم", "رسم")
    if any(k in combined for k in explicit_kw):
        return True
    concept_kw = (
        "handshake", "3-way", "three-way", "subnet", "cidr", "mask", "routing",
        "router", "switch", "ospf", "bgp", "rip", "arp", "dns", "dhcp", "nat",
        "osi", "tcp/ip", "seq", "ack", "window", "congestion", "checksum",
        "توجيه", "راوتر", "سويتش", "طبقة", "طبقات", "قناع", "شبكة فرعية", "تسلسل"
    )
    return any(k in combined for k in concept_kw)


def _generate_mermaid_via_groq(prompt: str, explanation: str, lang: str) -> str:
    groq_key = (os.environ.get("Groq_API_KEY") or os.environ.get("GROQ_API_KEY") or "").strip()
    if not groq_key:
        raise RuntimeError("Groq_API_KEY is missing in environment.")
    model_name = (os.environ.get("GROQ_MERMAID_MODEL") or os.environ.get("GROQ_MODEL") or "qwen/qwen3.8-27b").strip()

    sys_msg = (
        "You are a Computer Networks (NES 312) diagram generator using Groq.\n"
        "Output ONLY a single ```mermaid ... ``` block (no prose before or after).\n"
        "CRITICAL RULES:\n"
        "1) Stay strictly within Computer Networks (NES 312) concepts.\n"
        "2) Preserve EVERY number, IPv4/IPv6 address, CIDR prefix (/24, /26, etc.), subnet mask, port, "
        "Seq/Ack number, delay, and metric from the user's question/explanation with 100% accuracy. "
        "Never invent or replace numbers/IPs when specific values are given.\n"
        "3) Use valid sequenceDiagram or flowchart TB/LR syntax with clean labels."
    )
    user_msg = (
        f"Language: {lang}\n"
        f"User question / request:\n{prompt.strip()}\n\n"
        f"Explanation context:\n{explanation.strip()}"
    )

    body = json.dumps({
        "model": model_name,
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": user_msg},
        ],
    }).encode("utf-8")

    req = urllib.request.Request(
        "https://api.groq.com/openai/v1/chat/completions",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {groq_key}",
            "User-Agent": "Mozilla/5.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace") if e.fp else str(e)
        raise RuntimeError(f"Groq HTTP {e.code}: {detail[:300]}") from e

    parsed = json.loads(raw)
    content = (
        parsed.get("choices", [{}])[0]
        .get("message", {})
        .get("content", "")
        .strip()
    )
    if not content:
        raise RuntimeError("Empty Mermaid response from Groq.")

    inner = _sanitize_mermaid_code(content)
    return f"```mermaid\n{inner}\n```"


@router.post("/diagram/mermaid")
async def generate_mermaid_endpoint(req: _MermaidDiagramReq) -> dict[str, Any]:
    if not _needs_nes312_diagram(req.prompt, req.explanation, req.explicit_request):
        return {"needed": False, "mermaid": ""}
    try:
        mermaid_block = await asyncio.to_thread(_generate_mermaid_via_groq, req.prompt, req.explanation, req.lang)
        return {"needed": True, "mermaid": mermaid_block}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


class _AskChatReq(BaseModel):
    model_config = {"extra": "allow"}
    prompt: Any = Field(default="")
    message: Any = Field(default="")
    question: Any = Field(default="")
    text: Any = Field(default="")
    history: Any = Field(default_factory=list)
    lang: Any = Field(default="en")
    image_base64: Any = Field(default="")
    image_mime_type: Any = Field(default="image/jpeg")
    images: Any = Field(default_factory=list)


def _extract_image_parts(req: Any) -> list[dict[str, str]]:
    parts: list[dict[str, str]] = []
    def _clean_b64(raw: str) -> str:
        s = str(raw or "").strip()
        if "," in s and s.lower().startswith("data:"):
            s = s.split(",", 1)[1].strip()
        return s

    single_b64 = _clean_b64(getattr(req, "image_base64", "") or "")
    single_mime = str(getattr(req, "image_mime_type", "") or "image/jpeg").strip() or "image/jpeg"
    if single_b64:
        parts.append({"data": single_b64, "mime_type": single_mime})

    imgs = getattr(req, "images", None)
    if isinstance(imgs, list):
        for item in imgs:
            if isinstance(item, dict):
                b = _clean_b64(item.get("data") or item.get("base64") or item.get("image_base64") or "")
                m = str(item.get("mime_type") or item.get("mime") or "image/jpeg").strip() or "image/jpeg"
                if b:
                    parts.append({"data": b, "mime_type": m})
            elif isinstance(item, str):
                b = _clean_b64(item)
                if b:
                    parts.append({"data": b, "mime_type": "image/jpeg"})
    return parts


def _call_gemini_chat(
    messages: list[dict[str, Any]],
    system_instruction: str,
    image_parts: list[dict[str, str]] | None = None,
) -> str:
    import urllib.request
    import urllib.error
    import json as _json

    keys = _ordered_chat_gemini_keys()
    if not keys:
        raise RuntimeError("No Gemini/Google API keys found for chat.")

    primary_model = (
        os.environ.get("GEMINI_CHAT_MODEL")
        or os.environ.get("GEMINI_MODEL")
        or "gemini-flash-lite-latest"
    ).strip()

    models: list[str] = []
    for m in (primary_model, "gemini-3.5-flash-lite"):
        if m and m not in models:
            models.append(m)

    contents: list[dict[str, Any]] = []
    for m in messages:
        role = str(m.get("role") or "user").strip().lower()
        txt = str(m.get("content") or "").strip()
        if not txt:
            continue
        gem_role = "model" if role in ("assistant", "model") else "user"
        contents.append({"role": gem_role, "parts": [{"text": txt}]})

    if image_parts:
        extra_parts: list[dict[str, Any]] = []
        for img in image_parts:
            b64 = str(img.get("data") or "").strip()
            mime = str(img.get("mime_type") or "image/jpeg").strip() or "image/jpeg"
            if b64:
                extra_parts.append({"inline_data": {"mime_type": mime, "data": b64}})
        if extra_parts:
            if contents and contents[-1]["role"] == "user":
                contents[-1]["parts"].extend(extra_parts)
            else:
                contents.append({"role": "user", "parts": extra_parts})

    if not contents:
        contents = [{"role": "user", "parts": [{"text": "Answer strictly within Computer Networks (NES 312)."}]}]

    last_err: Exception | None = None

    for api_key in keys:
        for model_name in models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
            payload = {
                "system_instruction": {"parts": [{"text": system_instruction}]},
                "contents": contents,
                "generationConfig": {"temperature": 0.2, "maxOutputTokens": 900},
            }
            req_obj = urllib.request.Request(
                url,
                data=_json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req_obj, timeout=25) as resp:
                    body = _json.loads(resp.read().decode("utf-8", errors="ignore"))
                    cands = body.get("candidates") or []
                    if cands:
                        parts = ((cands[0].get("content") or {}).get("parts") or [])
                        texts = [str(p.get("text") or "").strip() for p in parts if isinstance(p, dict) and p.get("text")]
                        joined = "\n".join([t for t in texts if t]).strip()
                        if joined:
                            return joined
            except urllib.error.HTTPError as he:
                err_txt = ""
                try:
                    err_txt = he.read().decode("utf-8", errors="ignore")[:160]
                except Exception:
                    pass
                last_err = RuntimeError(f"Gemini HTTP {he.code} ({model_name}): {err_txt}")
                continue
            except Exception as exc:
                last_err = exc
                continue

    raise (last_err or RuntimeError("All chat Gemini keys/models failed."))


def _call_groq_chat(
    messages: list[dict[str, Any]],
    temperature: float = 0.2,
    max_tokens: int = 1100,
) -> str:
    keys: list[str] = []
    try:
        from ai_keys_manager import get_active_groq_keys  # type: ignore
        for k in (get_active_groq_keys() or []):
            ks = str(k or "").strip()
            if ks and ks not in keys:
                keys.append(ks)
    except Exception:
        pass
    for k_name, v in os.environ.items():
        if k_name.upper().startswith("GROQ_API_KEY"):
            for part in str(v or "").replace(",", " ").split():
                p = part.strip().strip('"').strip("'")
                if p and p not in keys:
                    keys.append(p)
    if not keys:
        raise RuntimeError("No GROQ_API_KEY found.")

    norm_msgs: list[dict[str, str]] = []
    for m in messages:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user").strip().lower()
        if role not in ("system", "user", "assistant"):
            role = "assistant" if role in ("model", "bot", "ai") else "user"
        txt = str(m.get("content") or "").strip()
        if txt:
            norm_msgs.append({"role": role, "content": txt})

    import urllib.request
    import urllib.error
    import json as _json

    url = "https://api.groq.com/openai/v1/chat/completions"
    last_err: Exception | None = None
    for api_key in keys:
        for model_name in ("llama-3.3-70b-versatile", "llama-3.1-8b-instant"):
            payload = {
                "model": model_name,
                "messages": norm_msgs,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
            req_obj = urllib.request.Request(
                url,
                data=_json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req_obj, timeout=25) as resp:
                    body = _json.loads(resp.read().decode("utf-8", errors="ignore"))
                    choices = body.get("choices") or []
                    if choices:
                        txt = str(((choices[0].get("message") or {}).get("content")) or "").strip()
                        if txt:
                            return txt
            except urllib.error.HTTPError as he:
                last_err = RuntimeError(f"Groq HTTP {he.code} ({model_name})")
                if he.code == 404:
                    continue
                break
            except Exception as exc:
                last_err = exc
                break
    raise (last_err or RuntimeError("All Groq keys failed."))


def _retrieve_nes312_context(query: str, explicit_ctx: str = "") -> str:
    parts: list[str] = []
    if explicit_ctx and explicit_ctx.strip():
        parts.append(explicit_ctx.strip()[:2500])

    q = (query or "").strip()
    q_low = q.lower()

    api_key = os.environ.get("PINECONE_API_KEY", "").strip()
    index_name = (os.environ.get("PINECONE_INDEX_NAME") or "netaiproj").strip()
    namespace = (os.environ.get("PINECONE_NAMESPACE") or "__default__").strip()

    if api_key and index_name and q:
        try:
            import urllib.request
            import json as _json
            from pinecone import Pinecone  # type: ignore

            pc = Pinecone(api_key=api_key)
            desc = pc.describe_index(index_name)
            host = getattr(desc, "host", None) or (desc.get("host") if isinstance(desc, dict) else "")
            if host:
                if not str(host).startswith("http"):
                    host = f"https://{host}"

                queries_to_run: list[str] = [q[:800]]
                if any(w in q_low for w in ("doctor", "dr", "instructor", "professor", "lecturer", "email", "mail", "syllabus", "course", "nes 312", "grading", "office", "project", "دكتور", "مدرس", "أستاذ", "بريد", "إيميل", "ايميل", "سيلبس", "المادة", "علامات", "توزيع", "ساعات", "مكتبية", "مشاريع", "مشروع")):
                    queries_to_run.extend([
                        "NES 312 syllabus Dr. Mohammad Al-Rousan alrousan@just.edu.jo E3L2 course overview",
                        "NES 312 grading distribution exams projects office hours policies",
                    ])
                if any(w in q_low for w in ("chapter", "ch", "book", "question", "quiz", "slide", "شابتر", "فصل", "كتاب", "سؤال", "أسئلة", "اسئلة", "سلايد", "سلايدات")):
                    queries_to_run.extend([
                        f"NES 312 Computer Networks textbook Kurose Ross {q[:400]}",
                        f"NES 312 lecture slides practice questions {q[:300]}",
                    ])

                seen: set[str] = set()
                url = f"{host}/namespaces/{namespace}/documents/search"
                for sq in queries_to_run:
                    payload = _json.dumps({
                        "top_k": 10,
                        "include_fields": ["chunk_text", "text", "content", "title"],
                        "score_by": [
                            {"type": "embed", "field": "chunk_text", "query": sq}
                        ],
                    }).encode("utf-8")
                    req = urllib.request.Request(
                        url,
                        data=payload,
                        method="POST",
                        headers={
                            "Content-Type": "application/json",
                            "Api-Key": api_key,
                            "X-Pinecone-API-Version": "2026-07",
                        },
                    )
                    with urllib.request.urlopen(req, timeout=12) as resp:
                        data = _json.loads(resp.read().decode("utf-8", errors="ignore"))
                    matches = data.get("matches") or data.get("documents") or data.get("results") or []
                    for m in matches:
                        if not isinstance(m, dict):
                            continue
                        txt = str(m.get("chunk_text") or m.get("text") or m.get("content") or "").strip()
                        title_s = str(m.get("title") or m.get("_id") or "").strip()
                        combined_txt = f"[{title_s}] {txt}" if title_s and title_s.lower() not in txt.lower() else txt
                        key = combined_txt[:220].lower()
                        if combined_txt and key not in seen:
                            seen.add(key)
                            parts.append(combined_txt[:1300])
        except Exception:
            pass

    if any(w in q_low for w in ("doctor", "dr", "instructor", "professor", "lecturer", "email", "mail", "syllabus", "course", "nes 312", "grading", "office", "project", "دكتور", "مدرس", "أستاذ", "بريد", "إيميل", "ايميل", "سيلبس", "المادة", "علامات", "توزيع", "ساعات", "مكتبية", "مشاريع", "مشروع")):
        official_info = "[NES 312 Official Info] Instructor: Dr. Mohammad Al-Rousan, Email: alrousan@just.edu.jo, Office: E3L2, Course: NES 312 (Computer Networks)."
        parts.insert(0, official_info)

    # Prioritize syllabus/course chunks first so textbook/chapter chunks don't truncate them out
    syllabus_parts = [x for x in parts if x and any(k in x.lower() for k in ("syllabus", "alrousan", "e3l2", "grading", "office hours", "سيلبس", "علامات", "مشاريع"))]
    other_parts = [x for x in parts if x and x not in syllabus_parts]
    ordered = (syllabus_parts + other_parts)
    merged, total = [], 0
    for item in ordered:
        trimmed = item[:1100]
        if total + len(trimmed) > 7600:
            break
        merged.append(trimmed)
        total += len(trimmed) + 5
    return "\n---\n".join(merged)

def _sanitize_mermaid_code(raw_code: str) -> str:
    txt = (raw_code or "").strip()
    m = re.search(r"```mermaid\s*([\s\S]*?)```", txt, re.IGNORECASE)
    if m:
        txt = m.group(1).strip()
    txt = txt.replace("```mermaid", "").replace("```", "").strip()

    lines = [ln.rstrip() for ln in txt.splitlines() if ln.strip()]
    valid_starters = (
        "flowchart ", "flowchart	", "graph ", "graph	",
        "sequencediagram", "statediagram", "classdiagram", "erdiagram"
    )

    start_idx = 0
    for i, ln in enumerate(lines):
        low = ln.strip().lower()
        if low.startswith(valid_starters) or low in ("flowchart", "graph", "sequencediagram"):
            start_idx = i
            break

    cleaned_lines = lines[start_idx:] if lines else ["flowchart TB", "    A[Client] --> B[Server]"]
    first_low = cleaned_lines[0].strip().lower()
    if not (first_low.startswith(valid_starters) or first_low in ("flowchart", "graph", "sequencediagram")):
        cleaned_lines.insert(0, "flowchart TB")

    final_lines: list[str] = []
    is_seq = cleaned_lines[0].strip().lower().startswith("sequencediagram")
    for idx, ln in enumerate(cleaned_lines):
        s = ln.strip()
        if idx == 0:
            final_lines.append(s)
            continue
        if is_seq:
            if ":" in s and not s.startswith(("participant ", "actor ", "autonumber", "note ", "loop ", "alt ", "else ", "opt ", "end", "activate ", "deactivate ")):
                left, right = s.split(":", 1)
                left_clean = re.sub(r"\s*-x\s*", "->>", left.strip())
                left_clean = re.sub(r"\s*--x\s*", "-->>", left_clean)
                right_clean = right.strip().replace('"', "'")
                final_lines.append(f"    {left_clean}: {right_clean}")
            else:
                final_lines.append(f"    {s}")
        else:
            # Avoid unescaped double quotes inside node labels breaking Mermaid parsers
            s_fixed = re.sub(r'\[([^\]]*)\]', lambda match: "[" + match.group(1).replace('"', "'") + "]", s)
            final_lines.append(f"    {s_fixed}")

    return "\n".join(final_lines).strip()


def _extract_mermaid_block(text: str) -> str:
    m = re.search(r"```mermaid\s*(.*?)```", text or "", flags=re.DOTALL | re.IGNORECASE)
    return _sanitize_mermaid_code(m.group(1)) if m else ""



@router.post("/ask")
async def ask_chat_endpoint(req: _AskChatReq) -> dict[str, Any]:
    extra_data = req.model_dump() if hasattr(req, "model_dump") else {}
    user_q = (
        str(req.prompt or "")
        or str(req.message or "")
        or str(req.question or "")
        or str(req.text or "")
        or str(extra_data.get("query") or extra_data.get("input") or "")
    ).strip()

    img_parts = _extract_image_parts(req)
    if not user_q and not img_parts:
        raise HTTPException(status_code=400, detail="Empty prompt and no image provided.")
    if not user_q and img_parts:
        user_q = "Analyze this network diagram or question strictly within Computer Networks (NES 312)."

    low_q = user_q.lower()
    explicit_diagram = any(
        k in low_q
        for k in ("مخطط", "ارسم", "رسم", "diagram", "mermaid", "draw", "chart", "topology", "handshake")
    )
    direct_solve = any(
        k in low_q
        for k in ("حل لي", "حلها", "اعطني الحل", "الجواب النهائي", "solve directly", "give me the final answer")
    )

    # Ensure syllabus & instructor fact is always present

    _syllabus_pin = COURSE_SYLLABUS_FACT.strip()

    sys_prompt = (
        "You are net.AI, a strict teaching assistant exclusively for Computer Networks (NES 312) grounded in Pinecone course material.\n"
        f"[VERIFIED COURSE SYLLABUS CARD]\n{_syllabus_pin}\n"
        "- STRICT PINECONE & COURSE MATERIAL RULE: Rely ONLY on the retrieved Pinecone course context, the verified syllabus card above, and Computer Networks (NES 312) material. "
        "For syllabus/instructor/grading/office-hours/project/textbook questions, ALWAYS present every fact found in the context or syllabus card first, and ONLY explicitly state which specific sub-item (e.g. exact office hours or weight breakdown) is not present in the retrieved chunks—never issue a blanket 'not available' refusal when course info is present. "
        "If the topic is genuinely outside Computer Networks (NES 312), state that clearly in the user's language, and never mention Pinecone or vector indexes.\n"
        "- If the user asks for a direct solution, answer clearly and accurately with exact numbers, IPs, CIDR/masks, and calculations.\n"
        "- Otherwise, use a helpful Socratic guiding style (1-2 focused guiding questions/steps) without giving away the entire answer immediately.\n"
        "- When an image is provided, inspect all text, IPs, masks, arrows, and labels carefully before answering.\n"
        "- Include a ```mermaid ... ``` diagram ONLY when explicitly requested OR when a real network diagram genuinely clarifies the NES 312 explanation.\n""- When generating a diagram: (1) Use ONLY the exact numbers and facts from the question or NES 312 slide context without inventing extra numbers. (2) NEVER use rect, rgb(...), autonumber, alt, loop, or actor; declare ONLY participant Client and participant Server (never add a third participant or hyphenated name like Server- or Client-). Use clean arrows (->>, -->>, -x) and blank lines between steps."
    )

    msgs: list[dict[str, Any]] = []
    raw_hist = req.history if isinstance(req.history, list) else []
    for item in raw_hist[-8:]:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or item.get("sender") or "").strip().lower()
        txt = str(item.get("content") or item.get("text") or item.get("message") or "").strip()
        if not txt:
            continue
        norm_role = "assistant" if role in ("assistant", "model", "bot", "ai") else "user"
        msgs.append({"role": norm_role, "content": txt[:2000]})

    mode_note = "User requested direct answer." if direct_solve else "Use Socratic guidance unless direct answer requested."
    diag_note = "User explicitly requested a diagram." if explicit_diagram else "Include a ```mermaid ... ``` block ONLY if genuinely helpful for NES 312."
    slide_ctx = _retrieve_nes312_context(user_q, str(extra_data.get("context") or extra_data.get("slide_context") or ""))
    q_low_guard = user_q.lower()
    is_syllabus_or_course_q = any(k in q_low_guard for k in (
        "syllabus", "course", "instructor", "professor", "lecturer", "doctor", "dr.", "email", "e-mail",
        "office hours", "grading", "textbook", "nes 312", "nes312",
        "سيلبس", "منهاج", "دكتور", "مدرس", "أستاذ", "بريد", "إيميل", "ايميل", "المادة", "معلومات المادة",
        "الساعات المكتبية", "توزيع العلامات", "الكتاب المقرر", "الشباتر"
    ))
    if not slide_ctx.strip() and not img_parts and not is_syllabus_or_course_q:
        no_ctx_msg = "عذراً، هذا الموضوع خارج نطاق مادة NES 312 أو غير متوفر ضمن محتوى المادة المعتمد، لذا لا يمكنني الإجابة عنه."
        return {"ok": True, "reply": no_ctx_msg, "response": no_ctx_msg, "answer": no_ctx_msg, "mermaid": "", "has_diagram": False, "provider": "pinecone_guard"}

    ctx_block = f"\n\n[NES 312 Slide / Problem Context]:\n{slide_ctx}" if slide_ctx else ""
    msgs.append({"role": "user", "content": f"{user_q}{ctx_block}\n\n[{mode_note} {diag_note}]"})

    errors: list[str] = []

    try:
        reply_text = await asyncio.to_thread(_call_gemini_chat, msgs, sys_prompt, img_parts)
        if reply_text and str(reply_text).strip():
            clean_reply = str(reply_text).strip()
            m_code = _extract_mermaid_block(clean_reply)
            return {"ok": True, "reply": clean_reply, "response": clean_reply, "answer": clean_reply, "mermaid": m_code, "has_diagram": bool(m_code), "provider": "gemini"}
    except Exception as gem_exc:
        err_s = f"gemini: {gem_exc}"
        errors.append(err_s)
        print("[ASK_CHAT_GEMINI_ERR]", err_s)

    try:
        groq_msgs: list[dict[str, str]] = [{"role": "system", "content": sys_prompt}]
        for m in msgs:
            r = str(m.get("role") or "user")
            t = str(m.get("content") or "").strip()
            if t:
                groq_msgs.append({"role": "assistant" if r == "model" else r, "content": t})
        if img_parts:
            groq_msgs[-1]["content"] += "\n[Note: Images were attached; answer strictly within NES 312.]"
        fallback_reply = await asyncio.to_thread(_call_groq_chat, groq_msgs, 0.15)
        if fallback_reply and str(fallback_reply).strip():
            clean_reply = str(fallback_reply).strip()
            return {"ok": True, "reply": clean_reply, "response": clean_reply, "answer": clean_reply, "provider": "groq"}
    except Exception as groq_exc:
        err_s = f"groq: {groq_exc}"
        errors.append(err_s)
        print("[ASK_CHAT_GROQ_ERR]", err_s)

    short_reason = " | ".join(errors[-2:]) if errors else "No active provider key succeeded"
    safe_msg = f"AI provider error: {short_reason[:260]}"
    return {
        "ok": False,
        "degraded": True,
        "reply": safe_msg,
        "response": safe_msg,
        "answer": safe_msg,
        "provider": "none",
        "errors": errors,
    }



# Mermaid strict rule: always use `flowchart TD` or `sequenceDiagram`, short alphanumeric node IDs like A[Start] --> B[End], avoid special characters or unquoted parentheses inside labels.
