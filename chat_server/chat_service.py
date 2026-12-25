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

import video_catalog

import diagram_engine
import material_search
try:
    import network_math_tool as _mt
except Exception:  # optional
    _mt = None

from common_keys import _ordered_chat_gemini_keys, _ordered_quiz_gemini_keys, _ordered_voice_gemini_keys  # noqa: F401

class _MermaidDiagramReq(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=6000)
    explanation: str = Field(default="", max_length=8000)
    explicit_request: bool = Field(default=False)
    lang: str = Field(default="ar")



def _build_requested_diagram(user_q: str, low_q: str) -> str:
    if not any(k in low_q for k in ("diagram", "mermaid", "tcp", "handshake", "مخطط", "رسم", "تسلسل")):
        return ""
    try:
        import diagram_engine
        if hasattr(diagram_engine, "pick_template") and hasattr(diagram_engine, "template_code"):
            tpl = diagram_engine.pick_template(user_q)
            if tpl:
                code = diagram_engine.template_code(tpl)
                if code:
                    return code
    except Exception:
        pass
    if "tcp" in low_q or "handshake" in low_q:
        return "sequenceDiagram\n    Client->>Server: SYN\n    Server-->>Client: SYN-ACK\n    Client->>Server: ACK"
    return ""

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
    _tpl = diagram_engine.pick_template(req.prompt)
    if _tpl:  # verified diagram: no LLM call needed
        return {"needed": True, "mermaid": diagram_engine.template_code(_tpl)}
    if not _needs_nes312_diagram(req.prompt, req.explanation, req.explicit_request):
        return {"needed": False, "mermaid": ""}
    try:
        mermaid_block = await asyncio.to_thread(_generate_mermaid_via_groq, req.prompt, req.explanation, req.lang)
        tpl = diagram_engine.pick_template(req.prompt)
        if tpl:
            mermaid_block = diagram_engine.template_code(tpl)
        else:
            mermaid_block = _sanitize_mermaid_code(mermaid_block)
        return {"needed": bool(mermaid_block), "mermaid": mermaid_block}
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


# ---------------------------------------------------------------------------
# Calculator tools (network_math_tool.py): Gemini function calling. The LLM reads the numbers out of the
# question, the CODE does the arithmetic, so subnetting / delays / CRC / Dijkstra answers are exact.
# ---------------------------------------------------------------------------
_TOOL_DECLS = [{"function_declarations": [
    {"name": "calculate_subnet",
     "description": "Exact subnet/CIDR facts: network, broadcast, mask, wildcard, total and usable hosts, first/last host.",
     "parameters": {"type": "object", "properties": {"ip_cidr": {"type": "string", "description": "e.g. 192.168.1.37/26"}}, "required": ["ip_cidr"]}},
    {"name": "calculate_delays",
     "description": "Transmission, propagation and total nodal delay. Convert units first: bits, bits per second, meters, seconds.",
     "parameters": {"type": "object", "properties": {
         "packet_size_bits": {"type": "number"}, "bandwidth_bps": {"type": "number"}, "distance_meters": {"type": "number"},
         "propagation_speed_mps": {"type": "number", "description": "default 200000000"},
         "processing_delay_s": {"type": "number"}, "queuing_delay_s": {"type": "number"}},
         "required": ["packet_size_bits", "bandwidth_bps", "distance_meters"]}},
    {"name": "calculate_crc",
     "description": "CRC remainder and transmitted frame for data bits and generator bits.",
     "parameters": {"type": "object", "properties": {"data_bits": {"type": "string"}, "generator_bits": {"type": "string"}}, "required": ["data_bits", "generator_bits"]}},
    {"name": "shortest_path",
     "description": "Dijkstra least-cost path and the cost to every node. edges is a comma list of undirected links, e.g. 'u-v:2,u-x:1,x-v:3'.",
     "parameters": {"type": "object", "properties": {"edges": {"type": "string"}, "start": {"type": "string"}, "end": {"type": "string"}}, "required": ["edges", "start", "end"]}},
]}]

_CALC_HINT = re.compile(
    r"subnet|cidr|netmask|\bmask\b|/\d{1,2}\b|\bhosts?\b|crc|generator|dijkstra|shortest|least[- ]cost|link[- ]state|delay|bandwidth|"
    r"propagation|transmission|\bbps\b|mbps|gbps|\bkm\b|شبكة فرعية|سب ?نت|قناع|تأخير|تاخير|اقصر|أقصر|مسار|كم هوست|عدد الهوستات|احسب|حساب",
    re.I)


def _wants_tools(text: str) -> bool:
    return bool(re.search(r"\d", text or "")) and bool(_CALC_HINT.search(text or ""))


def _dijkstra_table(edges: str, start: str, end: str) -> dict:
    import heapq
    graph: dict = {}
    for a, b, w in re.findall(r"([A-Za-z0-9_]+)\s*[-–—>]+\s*([A-Za-z0-9_]+)\s*[:=,]\s*(\d+(?:\.\d+)?)", edges or ""):
        graph.setdefault(a, []).append((b, float(w)))
        graph.setdefault(b, []).append((a, float(w)))
    if start not in graph or not graph:
        return {"error": f"start node {start!r} not found in edges"}
    dist, prev, pq, done = {start: 0.0}, {}, [(0.0, start)], set()
    while pq:
        d, u = heapq.heappop(pq)
        if u in done:
            continue
        done.add(u)
        for v, w in graph.get(u, []):
            if d + w < dist.get(v, float("inf")):
                dist[v], prev[v] = d + w, u
                heapq.heappush(pq, (d + w, v))
    path, n = [], end
    while n is not None and n in dist:
        path.append(n)
        n = prev.get(n)
    path.reverse()
    return {"start": start, "end": end, "path": path if path and path[0] == start else [],
            "total_cost": dist.get(end), "cost_to_each_node": {k: dist[k] for k in sorted(dist)},
            "previous_hop": prev}


def _run_tool(name: str, args: dict) -> dict:
    try:
        if _mt is None:
            return {"error": "calculator unavailable"}
        if name == "calculate_subnet":
            return _mt.calculate_subnet(str(args.get("ip_cidr") or ""))
        if name == "calculate_delays":
            return _mt.calculate_delays(
                float(args["packet_size_bits"]), float(args["bandwidth_bps"]), float(args["distance_meters"]),
                float(args.get("propagation_speed_mps") or 2e8), float(args.get("processing_delay_s") or 0.0),
                float(args.get("queuing_delay_s") or 0.0))
        if name == "calculate_crc":
            d, g = re.sub(r"[^01]", "", str(args.get("data_bits") or "")), re.sub(r"[^01]", "", str(args.get("generator_bits") or ""))
            if not d or len(g) < 2 or g[0] != "1":
                return {"error": "data and generator must be binary strings; generator must start with 1"}
            return _mt.calculate_crc(d, g)
        if name == "shortest_path":
            return _dijkstra_table(str(args.get("edges") or ""), str(args.get("start") or ""), str(args.get("end") or ""))
    except Exception as exc:
        return {"error": str(exc)[:160]}
    return {"error": f"unknown tool {name}"}



def _call_gemini_chat(
    messages: list[dict[str, Any]],
    system_instruction: str,
    image_parts: list[dict[str, str]] | None = None,
    use_tools: bool = False,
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

    def _post(url: str, payload: dict) -> dict:
        req_obj = urllib.request.Request(url, data=_json.dumps(payload).encode("utf-8"),
                                         headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req_obj, timeout=20) as resp:
            return _json.loads(resp.read().decode("utf-8", errors="ignore"))

    for api_key in keys:
        for model_name in models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
            convo = list(contents)
            tools_on = use_tools
            try:
                for _round in range(5):
                    payload = {
                        "system_instruction": {"parts": [{"text": system_instruction}]},
                        "contents": convo,
                        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 900},
                    }
                    if tools_on:
                        payload["tools"] = _TOOL_DECLS
                    try:
                        body = _post(url, payload)
                    except urllib.error.HTTPError as he:
                        if tools_on and he.code == 400:      # this model does not accept tools: retry plain
                            tools_on = False
                            continue
                        raise
                    cands = body.get("candidates") or []
                    parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
                    calls = [p for p in parts if isinstance(p, dict) and p.get("functionCall")]
                    if calls and tools_on:
                        convo.append({"role": "model", "parts": calls})
                        convo.append({"role": "user", "parts": [
                            {"functionResponse": {"name": c["functionCall"].get("name"),
                                                  "response": {"result": _run_tool(str(c["functionCall"].get("name")), c["functionCall"].get("args") or {})}}}
                            for c in calls]})
                        continue
                    texts = [str(p.get("text") or "").strip() for p in parts if isinstance(p, dict) and p.get("text")]
                    joined = "\n".join(t for t in texts if t).strip()
                    if joined:
                        return joined
                    break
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
                with urllib.request.urlopen(req_obj, timeout=20) as resp:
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
    return material_search.build_context(query, explicit_ctx)


def _sanitize_mermaid_code(raw_code: str) -> str:
    m = re.search(r"```mermaid\s*([\s\S]*?)```", raw_code or "", re.IGNORECASE)
    code = diagram_engine.normalize(m.group(1) if m else raw_code)
    return code if diagram_engine.is_drawable(code) else ""


def _extract_mermaid_block(text: str) -> str:
    m = re.search(r"```mermaid\s*(.*?)```", text or "", flags=re.DOTALL | re.IGNORECASE)
    return _sanitize_mermaid_code(m.group(1)) if m else ""



_SYS_PROMPT = (
    "You are net.AI, the teaching assistant of the Computer Networks course NES 312 (JUST). "
    "LANGUAGE RULE: Always match the language of the CURRENT user question (English -> English, Arabic -> Arabic/Levantine), switching back and forth every turn as the user switches, UNLESS the user explicitly requests a specific reply language (e.g., asking in Arabic for an English explanation or in English for Arabic). Keep English technical terms in English.\n"
    "STRICT ARABIC INTRO RULE: If the user question contains Arabic, DO NOT write English bullets, English 3-step summaries, or English sentences before/above any diagram. Write the entire intro and explanation in Arabic/Levantine (keep only short protocol labels like SYN, SYN-ACK, ACK, TCP).\n"
    "- SOURCE RULE: answer ONLY from the block [NES 312 Course Material] that comes with the question (official syllabus + slides/book chunks). "
    "If it contains the answer (instructor name/email, grading, textbook, schedule, protocol details, formulas, examples ...) you MUST answer it fully, "
    "combining several chunks if needed. Never say a topic is outside the course when the material contains it.\n"
    "- If the material really does not contain what was asked, say briefly (in the user's language) that it is not covered in the NES 312 material available to you, "
    "and do NOT answer from outside knowledge. Never mention Pinecone, chunks, vectors or the word 'context'.\n"
    "- SOCRATIC STYLE: for concept or problem questions give a short, direct answer taken from the material (2-4 sentences, or the first step of the solution) "
    "and then ask exactly ONE short guiding question that moves the student to the next step. "
    "Course-information questions (instructor, email, grading, schedule, textbook, project date) and pure definitions are answered directly with no guiding question. "
    "If the student asks for the full solution or the final answer, give every step with exact numbers.\n"
    "- CALCULATIONS: use the calculator tools (calculate_subnet, calculate_delays, calculate_crc, shortest_path) for any subnet, delay, CRC or least-cost-path numbers; "
    "read the numbers from the question, convert units first, and base the answer on the tool output only. A '[Verified calculation]' block is also exact.\n"
    "- When an image is provided, inspect all text, IPs, masks, arrows and labels carefully before answering.\n"
    "- DIAGRAMS: the app already attaches verified diagrams for the standard figures (handshake, DNS, DHCP, ARP, GBN/SR, CSMA/CD, layers, delays, TCP congestion ...). "
    "Write your own ```mermaid block only if the user asks for a diagram that is not one of those: a SHORT stage diagram of 4 to 6 steps, one chain from top to bottom, "
    "lines like `flowchart TD` then `A[Step one] --> B[Step two]`, or a `sequenceDiagram` with `participant Name` lines and `A ->> B: text` / `B -->> A: text`. "
    "IDs letters/digits only; no loops, no branches, no style, subgraph, note, alt; use only numbers and facts from the question or the material. "
    "After any diagram you draw, add a short numbered explanation, one line per step, for a student reading the diagram for the first time."
)


_SYS_PROMPT += (
    "\n- LISTED IS NOT EXPLAINED: if the material only names a section or topic (table of contents, outline, syllabus, heading) "
    "and gives no actual explanation of it, apologise briefly, say it is listed but not explained in the course material you have, "
    "and STOP. Do not explain it from your own knowledge and do not substitute another section. "
    "This overrides the Socratic style."
)


def _verified_calcs(text: str) -> str:
    """Exact results from network_math_tool for CIDR/subnet questions (never trust the LLM with bit math)."""
    if _mt is None:
        return ""
    out = []
    for cidr in list(dict.fromkeys(re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}/\d{1,2}\b", text or "")))[:3]:
        r = _mt.calculate_subnet(cidr)
        if "error" not in r:
            out.append(f"CIDR {cidr}: network {r['network_address']}, broadcast {r['broadcast_address']}, mask {r['subnet_mask']}, "
                       f"total addresses {r['total_addresses']}, usable hosts {r['usable_hosts_count']}, "
                       f"first host {r['first_usable_host']}, last host {r['last_usable_host']}")
    return "[Verified calculation]\n" + "\n".join(out) if out else ""


def _is_arabic(text: str) -> bool:
    return any("\u0600" <= ch <= "\u06ff" for ch in (text or ""))


_GREETING_RX = re.compile(
    r"^\s*(?:مرحبا|مرحباً|مرحبتين|مرحبا بك|اهلا|أهلا|أهلاً|اهلين|أهلين|هلا|هلا والله|هاي|هلو|سلام|السلام عليكم(?: ورحمة الله(?: وبركاته)?)?|"
    r"صباح الخير|مساء الخير|hi|hello|hey|good (?:morning|evening|afternoon)|salam)(?:\s+(?:وسهلا|وسهلاً|بك|يا|نت|net(?:\.?ai)?|بوت))*\s*[!.؟?،,\u061f]*\s*$",
    re.I)


def _greeting_reply(text: str) -> str:
    if not _GREETING_RX.match(text or ""):
        return ""
    if _is_arabic(text):
        return "أهلاً بك، أنا Net.AI مساعد مادة NES 312، كيف يمكنني مساعدتك اليوم؟"
    return "Hello, I'm Net.AI, the assistant for the NES 312 course. How can I help you today?"



@router.post("/ask")
async def ask_chat_endpoint(req: _AskChatReq) -> dict[str, Any]:
    extra_data = req.model_dump() if hasattr(req, "model_dump") else {}
    user_q = (
        str(req.prompt or "") or str(req.message or "") or str(req.question or "") or str(req.text or "")
        or str(extra_data.get("query") or extra_data.get("input") or "")
    ).strip()

    img_parts = _extract_image_parts(req)
    if not user_q and not img_parts:
        raise HTTPException(status_code=400, detail="Empty prompt and no image provided.")
    if not user_q and img_parts:
        user_q = "Analyze this network diagram or question strictly within Computer Networks (NES 312)."

    hello = "" if img_parts else _greeting_reply(user_q)
    if hello:
        return {"ok": True, "reply": hello, "response": hello, "answer": hello, "mermaid": "", "has_diagram": False, "provider": "greeting"}

    low_q = user_q.lower()
    arabic = _is_arabic(user_q)
    explicit_diagram = diagram_engine.is_explicit(user_q)
    direct_solve = any(k in low_q for k in ("حل لي", "حلها", "اعطني الحل", "الجواب النهائي", "solve directly", "give me the final answer"))

    msgs: list[dict[str, Any]] = []
    raw_hist = req.history if isinstance(req.history, list) else []
    for item in raw_hist[-6:]:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or item.get("sender") or "").strip().lower()
        txt = str(item.get("content") or item.get("text") or item.get("message") or "").strip()
        if txt:
            msgs.append({"role": "assistant" if role in ("assistant", "model", "bot", "ai") else "user", "content": txt[:1500]})

    # ---- pre-recorded videos (never generated): explicit request -> cards; repeated section -> offer
    shown_ids = [str(x) for x in (extra_data.get("shown_video_ids") or []) if str(x).strip()][:400]
    past_user = [str(i.get("content") or i.get("text") or "") for i in raw_hist[-14:]
                 if isinstance(i, dict) and str(i.get("role") or i.get("sender") or "").lower() in ("user", "human")]
    vid = video_catalog.decide(user_q, past_user, shown_ids)
    video_offer = None
    if vid and vid["mode"] in ("show", "replay", "missing"):
        vids = vid["videos"]
        if vid["mode"] == "missing" or not vids:
            req_sec = vid.get("requested_section") or vid.get("requested_video") or ""
            if arabic:
                msg = (
                    f"بعتذر منك، ما في فيديو متوفر للسكشن/الفيديو ({req_sec}) حالياً — إما لأنه مش داخل ضمن الفيديوهات المعتمدة أو ملغي/ما إله شرح فيديو. "
                    "إذا حابب أقول لك شو الفيديوهات المتوفرة فعلاً اسألني."
                    if req_sec else
                    "بعتذر منك، ما في فيديو متوفر لهذا القسم حالياً (قد يكون غير مشمول بالفيديوهات أو ملغي). إذا حابب أقول لك شو الفيديوهات المتوفرة فعلاً اسألني."
                )
            else:
                msg = (
                    f"Sorry, there is no available video for ({req_sec}) — it may not have a video lecture or may be excluded. "
                    "Ask if you want the list of available videos."
                    if req_sec else
                    "Sorry, there is no available video for this section (it may be excluded or lack a video)."
                )
        elif vid["mode"] == "replay":
            msg = ("هاد الفيديو عرضته لك قبل هيك، وهيّو مرة ثانية:" if arabic
                   else "You have seen this video before; here it is again:")
        else:
            sec = vids[0]["section"]
            ch = vids[0]["chapter"]
            if len(vids) > 1:
                msg = (f"هاي فيديوهات شابتر {ch}، سكشن {sec} ({len(vids)} أجزاء):" if arabic
                       else f"Videos for chapter {ch}, section {sec} ({len(vids)} parts):")
            else:
                msg = (f"هاد فيديو شابتر {ch}، سكشن {sec}:" if arabic else f"Video for chapter {ch}, section {sec}:")
        extra_mermaid = ""
        if vid["mode"] != "missing" and any(k in low_q for k in ("diagram", "mermaid", "مخطط", "رسم")):
            tpl = diagram_engine.pick_template(user_q)
            if tpl: extra_mermaid = diagram_engine.template_code(tpl)
        if not extra_mermaid:
            extra_mermaid = _build_requested_diagram(user_q, low_q)
        return {"ok": True, "reply": msg, "response": msg, "answer": msg, "mermaid": extra_mermaid, "has_diagram": bool(extra_mermaid),
                "provider": "video", "videos": vids if vid["mode"] != "missing" else [], "video_mode": vid["mode"]}
    if vid and vid["mode"] == "offer":
        video_offer = {"videos": vid["videos"]}

    # retrieval (blocking network calls) off the event loop; verified calculations are instant
    slide_ctx = await asyncio.to_thread(
        _retrieve_nes312_context, user_q, str(extra_data.get("context") or extra_data.get("slide_context") or "")
    )
    calc_block = _verified_calcs(user_q)

    if not slide_ctx.strip() and not img_parts and not calc_block:
        if material_search.LAST_ERROR:
            msg = ("تعذّر الوصول إلى قاعدة مادة NES 312 حالياً، حاول مرة ثانية بعد قليل." if arabic
                   else "I couldn't reach the NES 312 course database right now. Please try again in a moment.")
            prov = "retrieval_error"
        else:
            msg = ("عذراً، هذا الموضوع غير موجود ضمن محتوى مادة NES 312 المتوفر لدي، لذا لا أستطيع الإجابة عنه." if arabic
                   else "Sorry, this isn't covered in the NES 312 course material available to me, so I can't answer it.")
            prov = "course_guard"
        return {"ok": True, "reply": msg, "response": msg, "answer": msg, "mermaid": "", "has_diagram": False, "provider": prov}

    mode_note = "User requested a direct answer." if direct_solve else "Use Socratic guidance unless a direct answer was requested."
    diag_note = "The user explicitly asked for a diagram." if explicit_diagram else "Do not draw a diagram unless it is clearly needed."
    ctx_block = ("\n\n[NES 312 Course Material]:\n" + slide_ctx) if slide_ctx else ""
    if calc_block:
        ctx_block += "\n\n" + calc_block
    msgs.append({"role": "user", "content": f"{user_q}{ctx_block}\n\n[{mode_note} {diag_note}]"})

    def _pack(text: str, provider: str) -> dict[str, Any]:
        final, code = diagram_engine.finalize_reply(user_q, text, arabic)
        return {"ok": True, "reply": final, "response": final, "answer": final, "mermaid": code,
                "has_diagram": bool(code), "provider": provider, "video_offer": video_offer}

    errors: list[str] = []
    try:
        reply_text = await asyncio.to_thread(_call_gemini_chat, msgs, _SYS_PROMPT, img_parts, _wants_tools(user_q))
        if reply_text and str(reply_text).strip():
            return _pack(str(reply_text).strip(), "gemini")
    except Exception as gem_exc:
        errors.append(f"gemini: {gem_exc}")
        print("[ASK_CHAT_GEMINI_ERR]", errors[-1])

    try:
        groq_msgs: list[dict[str, str]] = [{"role": "system", "content": _SYS_PROMPT}]
        for m in msgs:
            r, t = str(m.get("role") or "user"), str(m.get("content") or "").strip()
            if t:
                groq_msgs.append({"role": "assistant" if r == "model" else r, "content": t})
        if img_parts:
            groq_msgs[-1]["content"] += "\n[Note: Images were attached; answer strictly within NES 312.]"
        fallback_reply = await asyncio.to_thread(_call_groq_chat, groq_msgs, 0.15)
        if fallback_reply and str(fallback_reply).strip():
            return _pack(str(fallback_reply).strip(), "groq")
    except Exception as groq_exc:
        errors.append(f"groq: {groq_exc}")
        print("[ASK_CHAT_GROQ_ERR]", errors[-1])

    safe_msg = f"AI provider error: {(' | '.join(errors[-2:]) if errors else 'No active provider key succeeded')[:260]}"
    return {"ok": False, "degraded": True, "reply": safe_msg, "response": safe_msg, "answer": safe_msg,
            "provider": "none", "errors": errors}
