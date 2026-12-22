import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_KEY_COOLDOWNS: Dict[str, float] = {}
_GEMINI_RR_INDEX: int = 0
_GROQ_RR_INDEX: int = 0

# كاش مؤقت لقائمة الموديلات المتاحة فعلياً من كل مزود (صالح لمدة ساعة)
_MODEL_CACHE: Dict[str, Tuple[float, List[str]]] = {}
_CACHE_TTL_SECONDS: int = 3600


def _load_dotenv_keys() -> None:
    env_path = Path(__file__).resolve().parent / ".env"
    if not env_path.exists():
        return
    try:
        for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and v and not os.environ.get(k):
                os.environ[k] = v
    except Exception:
        pass


_load_dotenv_keys()


def _discover_keys(prefixes: Tuple[str, ...]) -> List[str]:
    found: List[str] = []
    all_env_keys = sorted(os.environ.keys(), reverse=True)
    for k in all_env_keys:
        if any(k.upper().startswith(p.upper()) for p in prefixes):
            val = (os.environ.get(k) or "").strip()
            if val and val not in found:
                found.append(val)
    return found


def get_active_gemini_keys() -> List[str]:
    global _GEMINI_RR_INDEX
    all_keys = _discover_keys(("GOOGLE_API_KEY", "GEMINI_API_KEY"))
    if not all_keys:
        return []
    now = time.time()
    active = [k for k in all_keys if _KEY_COOLDOWNS.get(k, 0) <= now] or all_keys
    if len(active) > 1:
        shift = _GEMINI_RR_INDEX % len(active)
        _GEMINI_RR_INDEX += 1
        active = active[shift:] + active[:shift]
    return active


def get_active_groq_keys() -> List[str]:
    global _GROQ_RR_INDEX
    all_keys = _discover_keys(("GROQ_API_KEY",))
    if not all_keys:
        return []
    now = time.time()
    active = [k for k in all_keys if _KEY_COOLDOWNS.get(k, 0) <= now] or all_keys
    if len(active) > 1:
        shift = _GROQ_RR_INDEX % len(active)
        _GROQ_RR_INDEX += 1
        active = active[shift:] + active[:shift]
    return active


def _mark_key_cooldown(api_key: str, seconds: int = 60) -> None:
    _KEY_COOLDOWNS[api_key] = time.time() + seconds


def _version_tuple(model_name: str) -> Tuple[int, ...]:
    nums = re.findall(r"\d+", model_name)
    return tuple(int(n) for n in nums) if nums else (0,)


def get_available_gemini_models(api_key: str) -> List[str]:
    """يجلب أحدث موديلات Gemini النصية المتاحة فعلياً للمفتاح مع كاش لمدة ساعة."""
    cache_key = f"gemini:{api_key[:10]}"
    now = time.time()
    cached = _MODEL_CACHE.get(cache_key)
    if cached and (now - cached[0]) < _CACHE_TTL_SECONDS and cached[1]:
        return cached[1]

    discovered: List[str] = []
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}"
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=25) as r:
            data = json.loads(r.read().decode("utf-8", errors="ignore"))
        for item in data.get("models", []) or []:
            if not isinstance(item, dict):
                continue
            methods = item.get("supportedGenerationMethods") or []
            if methods and "generateContent" not in methods:
                continue
            raw_name = str(item.get("name") or "")
            name = raw_name.replace("models/", "").strip()
            low = name.lower()
            if not name or not low.startswith("gemini"):
                continue
            if any(bad in low for bad in ("embedding", "imagen", "veo", "aqa", "tts", "live")):
                continue
            discovered.append(name)
    except Exception:
        discovered = []

    env_model = (os.environ.get("GEMINI_MODEL") or "").strip()
    if discovered:
        # ترتيب الأحدث أولاً مع تفضيل Flash للسرعة والاستقرار
        discovered.sort(
            key=lambda m: (
                1 if "flash" in m.lower() else 0,
                _version_tuple(m),
                m,
            ),
            reverse=True,
        )
        ordered = list(dict.fromkeys(([env_model] if env_model else []) + discovered))
    else:
        ordered = list(dict.fromkeys(([env_model] if env_model else []) + [
            "gemini-flash-lite-latest",
            "gemini-2.0-flash",
            "gemini-1.5-flash",
        ]))

    _MODEL_CACHE[cache_key] = (now, ordered)
    return ordered


def get_available_groq_models(api_key: str) -> List[str]:
    """يجلب أحدث موديلات Groq المتاحة فعلياً للمفتاح مع كاش لمدة ساعة."""
    cache_key = f"groq:{api_key[:10]}"
    now = time.time()
    cached = _MODEL_CACHE.get(cache_key)
    if cached and (now - cached[0]) < _CACHE_TTL_SECONDS and cached[1]:
        return cached[1]

    discovered: List[str] = []
    try:
        req = urllib.request.Request(
            "https://api.groq.com/openai/v1/models",
            headers={"Authorization": f"Bearer {api_key}"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=25) as r:
            data = json.loads(r.read().decode("utf-8", errors="ignore"))
        for item in data.get("data", []) or []:
            if not isinstance(item, dict):
                continue
            mid = str(item.get("id") or "").strip()
            low = mid.lower()
            if not mid:
                continue
            if any(skip in low for skip in ("whisper", "guard", "tts", "audio")):
                continue
            discovered.append(mid)
    except Exception:
        discovered = []

    preferred = [
        "llama-3.3-70b-versatile",
        "llama-3.1-8b-instant",
        "gemma2-9b-it",
    ]
    if discovered:
        discovered.sort(key=lambda m: (_version_tuple(m), m), reverse=True)
        present_preferred = [m for m in preferred if m in discovered]
        ordered = list(dict.fromkeys(present_preferred + discovered))
    else:
        ordered = preferred

    _MODEL_CACHE[cache_key] = (now, ordered)
    return ordered


def call_gemini_fast(
    prompt: str,
    system_instruction: Optional[str] = None,
    temperature: float = 0.3,
    models: Optional[List[str]] = None,
) -> Tuple[str, str]:
    keys = get_active_gemini_keys()
    if not keys:
        raise RuntimeError("No Google/Gemini API keys found in environment.")

    errors: List[str] = []

    try:
        from google import genai
        from google.genai import types as genai_types
    except Exception:
        genai = None
        genai_types = None

    for api_key in keys:
        model_list = models or get_available_gemini_models(api_key)
        for model_name in model_list:
            if not model_name:
                continue
            try:
                if genai is not None:
                    client = genai.Client(api_key=api_key)
                    cfg_kwargs = {"temperature": temperature}
                    if system_instruction and genai_types is not None:
                        cfg_kwargs["system_instruction"] = system_instruction
                    cfg = genai_types.GenerateContentConfig(**cfg_kwargs) if genai_types else None
                    resp = client.models.generate_content(model=model_name, contents=prompt, config=cfg)
                    text = (getattr(resp, "text", None) or "").strip()
                    if text:
                        return text, f"gemini:{model_name}"
                else:
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
                    body: dict = {
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {"temperature": temperature},
                    }
                    if system_instruction:
                        body["systemInstruction"] = {"parts": [{"text": system_instruction}]}
                    req = urllib.request.Request(
                        url,
                        data=json.dumps(body).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=25) as r:
                        data = json.loads(r.read().decode("utf-8", errors="ignore"))
                    parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                    text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
                    if text:
                        return text, f"gemini_rest:{model_name}"

            except urllib.error.HTTPError as http_err:
                errors.append(f"{model_name}(HTTP {http_err.code})")
                if http_err.code == 429:
                    _mark_key_cooldown(api_key, 65)
                    break
                if http_err.code == 403:
                    _mark_key_cooldown(api_key, 300)
                    break
                # إذا كان 404 أو 400 (مثلاً موديل غير متاح لهذا المفتاح)، جرّب الموديل التالي مباشرة
                continue
            except Exception as exc:
                err_str = str(exc)
                errors.append(f"{model_name}({err_str[:60]})")
                if "429" in err_str or "quota" in err_str.lower() or "exhausted" in err_str.lower():
                    _mark_key_cooldown(api_key, 65)
                    break
                continue

    raise RuntimeError("All Gemini keys/models failed: " + " | ".join(errors[-3:]))


def call_groq_fallback(
    prompt: str,
    system_instruction: Optional[str] = None,
    temperature: float = 0.3,
    model: Optional[str] = None,
) -> Tuple[str, str]:
    keys = get_active_groq_keys()
    if not keys:
        raise RuntimeError("No Groq API keys found.")

    errors: List[str] = []
    messages = []
    if system_instruction:
        messages.append({"role": "system", "content": system_instruction[:600]})
    messages.append({"role": "user", "content": prompt})

    for key in keys:
        model_candidates = ([model] if model else []) + get_available_groq_models(key)
        model_candidates = list(dict.fromkeys(m for m in model_candidates if m))
        for m_name in model_candidates:
            try:
                req = urllib.request.Request(
                    "https://api.groq.com/openai/v1/chat/completions",
                    data=json.dumps({
                        "model": m_name,
                        "messages": messages,
                        "temperature": temperature,
                        "max_tokens": 800,
                    }).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {key}",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=25) as r:
                    data = json.loads(r.read().decode("utf-8", errors="ignore"))
                content = (data.get("choices", [{}])[0].get("message", {}).get("content", "") or "").strip()
                if content:
                    return content, f"groq:{m_name}"
            except urllib.error.HTTPError as http_err:
                errors.append(f"{m_name}(HTTP {http_err.code})")
                if http_err.code == 429:
                    _mark_key_cooldown(key, 65)
                    break
                continue
            except Exception as exc:
                errors.append(f"{m_name}({str(exc)[:50]})")
                continue

    raise RuntimeError("All Groq keys/models failed: " + " | ".join(errors[-2:]))


def generate_text_with_fallback(
    prompt: str,
    system_instruction: Optional[str] = None,
    temperature: float = 0.3,
) -> Tuple[str, str]:
    try:
        return call_gemini_fast(
            prompt=prompt,
            system_instruction=system_instruction,
            temperature=temperature,
        )
    except Exception as gemini_err:
        try:
            return call_groq_fallback(
                prompt=prompt,
                system_instruction=system_instruction,
                temperature=temperature,
            )
        except Exception as groq_err:
            raise RuntimeError(f"All providers failed. Gemini: [{gemini_err}] | Groq: [{groq_err}]")

import random as _rand


def _tweak_question_variation(q_item: dict, idx: int, difficulty: str = "medium") -> dict:
    """يغيّر الصياغة أو الأرقام/الخيارات بشكل خفيف ليبقى السؤال بنفس الفكرة أو أصعب بدون تكرار حرفي."""
    item = dict(q_item)
    q_text = str(item.get("question") or item.get("prompt") or "").strip()
    if not q_text:
        return item

    diff_l = (difficulty or "medium").lower().strip()
    if diff_l == "hard" and "challenge" not in q_text.lower() and "edge case" not in q_text.lower():
        q_text = f"{q_text} (Consider edge cases and multi-hop or bottleneck effects)"
    elif diff_l == "medium" and idx % 2 == 1:
        q_text = f"In a practical network scenario, {q_text[0].lower() + q_text[1:]}" if q_text[0].isupper() else q_text

    # تغيير أي أرقام بسيطة في السؤال بمقدار مضاعف/إزاحة طفيفة لتنويع الأرقام
    def _shift_num(m):
        val = int(m.group(0))
        if 1 <= val <= 6:
            return str(val)
        if val in (8, 16, 24, 32):
            return str(val)
        delta = _rand.choice([-2, 2, 4, 8])
        new_v = val + delta
        return str(new_v if new_v > 0 else val)

    # لا نغيّر أرقام الشابتر أو البورتات الشهيرة عشوائياً؛ نكتفي بتنويع الصياغة وخيارات الترتيب
    options = item.get("options") or item.get("choices")
    if isinstance(options, list) and len(options) > 1:
        ans = item.get("answer") or item.get("correct_answer")
        shuffled = list(options)
        _rand.shuffle(shuffled)
        if "options" in item:
            item["options"] = shuffled
        if "choices" in item:
            item["choices"] = shuffled
        if ans is not None:
            item["answer"] = ans

    item["question"] = q_text
    item["difficulty"] = diff_l if diff_l in ("easy", "medium", "hard") else "medium"
    item["adapted_from_bank"] = True
    return item


def build_quiz_from_bank_fallback(
    bank_items: list,
    count: int = 5,
    difficulty: str = "medium",
    chapters: Optional[list] = None,
) -> list:
    """
    يبني قائمة أسئلة من البنك العشوائي حسب العدد المطلوب (5/10/20/30) والفصول،
    مع إعادة صياغة وتنويع لتكون بنفس المستوى أو أصعب وتعمل دائماً كخط أمان.
    """
    target_n = max(1, int(count or 5))
    valid_pool = [dict(x) for x in (bank_items or []) if isinstance(x, dict)]
    if not valid_pool:
        return []

    if chapters:
        ch_set = {int(c) for c in chapters if str(c).isdigit()}
        filtered = [x for x in valid_pool if int(x.get("chapter") or 0) in ch_set]
        if filtered:
            valid_pool = filtered

    _rand.shuffle(valid_pool)
    selected: list = []
    while len(selected) < target_n:
        for raw_q in valid_pool:
            if len(selected) >= target_n:
                break
            varied = _tweak_question_variation(raw_q, len(selected), difficulty=difficulty)
            varied["id"] = len(selected) + 1
            selected.append(varied)

    return selected

import random as _quiz_rand
import threading as _quiz_threading

_QUIZ_LOCK = _quiz_threading.Lock()
_SERVER_QUIZ_POOL: List[dict] = []
_SERVER_QUIZ_LOADED_AT: float = 0.0
_SERVER_QUIZ_CACHE_TTL: int = 1800  # 30 دقيقة كاش سريع على السيرفر

_FALLBACK_NES312_BANK: List[dict] = [
    {
        "id": 1,
        "chapter": 1,
        "type": "mcq",
        "difficulty": "medium",
        "question": "In packet-switched networks, if a link has transmission rate R = 10 Mbps and packet size L = 1250 bytes, what is the transmission delay?",
        "options": ["1.0 ms", "10.0 ms", "0.1 ms", "125.0 ms"],
        "answer": "1.0 ms",
        "explanation": "Transmission delay d_trans = L / R = (1250 * 8 bits) / (10 * 10^6 bps) = 10000 / 10^7 s = 1.0 ms.",
    },
    {
        "id": 2,
        "chapter": 1,
        "type": "mcq",
        "difficulty": "medium",
        "question": "Which component of end-to-end delay increases when packets arrive at a router faster than the outgoing link can forward them?",
        "options": ["Queuing delay", "Propagation delay", "Processing delay at end host", "Modulation delay"],
        "answer": "Queuing delay",
        "explanation": "Queuing delay varies with traffic intensity and congestion at router buffers.",
    },
    {
        "id": 3,
        "chapter": 2,
        "type": "mcq",
        "difficulty": "medium",
        "question": "Which application-layer protocol is connection-oriented and primarily used for reliable file transfer?",
        "options": ["FTP (over TCP)", "DNS (over UDP)", "DHCP", "SNMP traps"],
        "answer": "FTP (over TCP)",
        "explanation": "FTP relies on TCP for reliable, ordered delivery of control and data streams.",
    },
    {
        "id": 4,
        "chapter": 3,
        "type": "mcq",
        "difficulty": "hard",
        "question": "What happens to TCP congestion window (cwnd) upon detecting a triple duplicate ACK in standard Reno/NewReno?",
        "options": [
            "ssthresh is set to half of current cwnd and fast recovery/halving is applied",
            "cwnd resets immediately to 1 MSS and re-enters slow start",
            "cwnd doubles exponentially until timeout",
            "Flow control window rwnd is forced to zero",
        ],
        "answer": "ssthresh is set to half of current cwnd and fast recovery/halving is applied",
        "explanation": "Triple duplicate ACK indicates packet loss without full timeout; TCP halves cwnd/ssthresh rather than dropping all the way to 1 MSS.",
    },
    {
        "id": 5,
        "chapter": 3,
        "type": "mcq",
        "difficulty": "medium",
        "question": "Why does UDP have lower header overhead and no connection setup delay compared to TCP?",
        "options": [
            "It provides best-effort delivery without connection state, acknowledgments, or retransmission timers",
            "It encrypts every datagram automatically at the transport layer",
            "It reserves dedicated bandwidth along the path before sending",
            "It guarantees in-order delivery across all routers",
        ],
        "answer": "It provides best-effort delivery without connection state, acknowledgments, or retransmission timers",
        "explanation": "UDP is stateless and connectionless, making it faster and lighter for real-time or query traffic.",
    },
    {
        "id": 6,
        "chapter": 4,
        "type": "mcq",
        "difficulty": "hard",
        "question": "Given block 192.168.10.0/24, how many usable host IP addresses does a /27 subnet provide?",
        "options": ["30", "32", "62", "14"],
        "answer": "30",
        "explanation": "A /27 subnet leaves 5 host bits: 2^5 = 32 total addresses, minus network and broadcast addresses = 30 usable hosts.",
    },
    {
        "id": 7,
        "chapter": 4,
        "type": "mcq",
        "difficulty": "medium",
        "question": "What is the primary purpose of the TTL (Time-To-Live) field in an IPv4 header?",
        "options": [
            "Prevent packets from looping infinitely in routing loops",
            "Encrypt the IP payload end-to-end",
            "Negotiate maximum segment size with the receiver",
            "Resolve MAC addresses from IP addresses",
        ],
        "answer": "Prevent packets from looping infinitely in routing loops",
        "explanation": "Each router decrements TTL by 1 and drops the packet with an ICMP Time Exceeded message if TTL reaches 0.",
    },
    {
        "id": 8,
        "chapter": 5,
        "type": "mcq",
        "difficulty": "medium",
        "question": "Which protocol resolves a known IPv4 address on a local Ethernet subnet to its corresponding link-layer MAC address?",
        "options": ["ARP", "DNS", "OSPF", "BGP"],
        "answer": "ARP",
        "explanation": "Address Resolution Protocol (ARP) maps IPv4 addresses to 48-bit MAC addresses within a broadcast domain.",
    },
]


def _load_bank_items_from_disk() -> List[dict]:
    base_dir = Path(__file__).resolve().parent
    project_root = base_dir.parent
    candidate_files = [
        base_dir / "quiz_bank_cache.json",
        project_root / "database" / "quiz_bank.json",
    ]
    items: List[dict] = []
    for fpath in candidate_files:
        try:
            if not fpath.exists() or fpath.stat().st_size == 0:
                continue
            raw = json.loads(fpath.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(raw, dict):
                arr = raw.get("questions") or raw.get("items") or raw.get("bank") or []
            elif isinstance(raw, list):
                arr = raw
            else:
                arr = []
            for entry in arr:
                if isinstance(entry, dict) and str(entry.get("question") or "").strip():
                    items.append(dict(entry))
        except Exception:
            continue

    if not items:
        items = [dict(x) for x in _FALLBACK_NES312_BANK]
    return items


def get_server_quiz_pool(force_reload: bool = False) -> List[dict]:
    """يحفظ ويحدّث بنك الأسئلة في كاش السيرفر لخدمة عدة أجهزة بسرعة وأمان."""
    global _SERVER_QUIZ_POOL, _SERVER_QUIZ_LOADED_AT
    now = time.time()
    with _QUIZ_LOCK:
        if (
            not force_reload
            and _SERVER_QUIZ_POOL
            and (now - _SERVER_QUIZ_LOADED_AT) < _SERVER_QUIZ_CACHE_TTL
        ):
            return [dict(x) for x in _SERVER_QUIZ_POOL]

        loaded = _load_bank_items_from_disk()
        _SERVER_QUIZ_POOL = loaded
        _SERVER_QUIZ_LOADED_AT = now
        return [dict(x) for x in _SERVER_QUIZ_POOL]


def save_server_quiz_cache(new_questions: List[dict]) -> None:
    """يحدّث كاش السيرفر وملف quiz_bank_cache.json بالأسئلة الجديدة."""
    global _SERVER_QUIZ_POOL, _SERVER_QUIZ_LOADED_AT
    clean_new = [dict(x) for x in (new_questions or []) if isinstance(x, dict) and str(x.get("question") or "").strip()]
    if not clean_new:
        return
    with _QUIZ_LOCK:
        existing = _SERVER_QUIZ_POOL or _load_bank_items_from_disk()
        seen_q = {str(x.get("question") or "").strip().lower() for x in existing}
        merged = list(existing)
        for item in clean_new:
            ql = str(item.get("question") or "").strip().lower()
            if ql not in seen_q:
                seen_q.add(ql)
                merged.append(item)
        _SERVER_QUIZ_POOL = merged[-250:]
        _SERVER_QUIZ_LOADED_AT = time.time()
        try:
            cache_path = Path(__file__).resolve().parent / "quiz_bank_cache.json"
            cache_path.write_text(
                json.dumps({"questions": _SERVER_QUIZ_POOL, "updated_at": int(_SERVER_QUIZ_LOADED_AT)}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass


def _vary_question_item(q_item: dict, idx: int, difficulty: str = "medium", q_type: str = "mixed") -> dict:
    """ينوّع السؤال والأرقام والصياغة والخيارات ويجعله بنفس المستوى أو أصعب."""
    item = dict(q_item)
    diff = (difficulty or "medium").strip().lower()
    if diff not in ("easy", "medium", "hard"):
        diff = "medium"

    q_text = str(item.get("question") or "").strip()

    # تنويع الأرقام غير المرتبطة برقم الشابتر إذا وُجدت أرقام كبيرة مثل Mbps أو bytes أو ms
    def _mutate_number(match):
        num_str = match.group(0)
        try:
            val = int(num_str)
        except ValueError:
            return num_str
        # عدم تغيير أرقام الشابتر (1..6) أو البورتات/الأقنعة الشائعة
        if val in (1, 2, 3, 4, 5, 6, 8, 16, 24, 27, 32, 80, 443, 53, 21):
            return num_str
        if val >= 10:
            delta = _quiz_rand.choice([-5, 5, 10, -10])
            new_val = val + delta
            if new_val > 0:
                return str(new_val)
        return num_str

    mutated_q = re.sub(r"\b\d+\b", _mutate_number, q_text)

    prefixes_by_diff = {
        "easy": [
            "Direct concept check: ",
            "Quick recall question: ",
        ],
        "medium": [
            "Scenario-based question: ",
            "Analyze the network behavior: ",
        ],
        "hard": [
            "Advanced challenge (consider bottlenecks, edge cases, and protocol trade-offs): ",
            "Deep analysis question: ",
        ],
    }
    pool_prefix = prefixes_by_diff.get(diff, prefixes_by_diff["medium"])
    chosen_prefix = pool_prefix[idx % len(pool_prefix)]
    if not mutated_q.startswith(tuple(p for lst in prefixes_by_diff.values() for p in lst)):
        mutated_q = f"{chosen_prefix}{mutated_q}"

    options = item.get("options")
    if isinstance(options, list) and len(options) > 1:
        shuffled_opts = list(options)
        _quiz_rand.shuffle(shuffled_opts)
        item["options"] = shuffled_opts

    t_norm = (q_type or "mixed").strip().lower()
    if t_norm == "solve":
        item["type"] = "solve"
    elif t_norm == "mcq":
        item["type"] = "mcq"
    else:
        item["type"] = item.get("type") or ("solve" if idx % 4 == 3 else "mcq")

    item["question"] = mutated_q
    item["difficulty"] = diff
    item["from_server_cache"] = True
    return item


def generate_persistent_quiz(
    count: int = 5,
    difficulty: str = "medium",
    question_type: str = "mixed",
    chapters: Optional[List[int]] = None,
) -> List[dict]:
    """
    يولّد دائماً العدد المطلوب من الأسئلة (5 / 10 / 20 / 30 ...) من كاش السيرفر وبنك الأسئلة
    مع التكييف حسب المستوى والصياغة والفصول ليبقى شغالاً دائماً تحت أي ضغط.
    """
    target_count = max(1, min(50, int(count or 5)))
    pool = get_server_quiz_pool()

    if chapters:
        ch_set = {int(c) for c in chapters if str(c).isdigit()}
        matched = [q for q in pool if int(q.get("chapter") or 0) in ch_set]
        if matched:
            pool = matched

    _quiz_rand.shuffle(pool)
    results: List[dict] = []
    seen_texts = set()

    while len(results) < target_count:
        for base_q in pool:
            if len(results) >= target_count:
                break
            varied = _vary_question_item(
                base_q,
                idx=len(results),
                difficulty=difficulty,
                q_type=question_type,
            )
            q_key = f"{varied.get('question','')}_{len(results)}"
            if q_key in seen_texts:
                continue
            seen_texts.add(q_key)
            varied["id"] = len(results) + 1
            if chapters:
                ch_list = [int(c) for c in chapters if str(c).isdigit()]
                if ch_list:
                    varied["chapter"] = ch_list[len(results) % len(ch_list)]
            results.append(varied)

    return results


# --- LOCAL_QUIZ_BANK_ONLY_GUARD ---
import json as _json_bank
import random as _rand_bank
from pathlib import Path as _Path_bank

def _load_local_quiz_bank_questions(chapter=None, difficulty=None, q_type=None, limit=10):
    bank_path = _Path_bank(__file__).resolve().parent / "quiz_bank_cache.json"
    if not bank_path.exists():
        return []
    try:
        raw = _json_bank.loads(bank_path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return []
    items = raw.get("questions", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    pool = [q for q in items if isinstance(q, dict) and q.get("question") and q.get("answer")]

    if chapter is not None and str(chapter).strip().lower() not in ("", "all", "0", "none"):
        try:
            ch_num = int(str(chapter).replace("Chapter", "").replace("ch", "").strip())
            matched_ch = [q for q in pool if int(q.get("chapter") or 0) == ch_num]
            if matched_ch:
                pool = matched_ch
        except Exception:
            pass

    if difficulty and str(difficulty).strip().lower() not in ("", "all", "any"):
        diff_l = str(difficulty).strip().lower()
        matched_d = [q for q in pool if str(q.get("difficulty") or "").strip().lower() == diff_l]
        if matched_d:
            pool = matched_d

    if q_type and str(q_type).strip().lower() not in ("", "all", "any", "mixed"):
        type_l = str(q_type).strip().lower()
        matched_t = [q for q in pool if str(q.get("type") or "").strip().lower() == type_l]
        if matched_t:
            pool = matched_t

    _rand_bank.shuffle(pool)
    return pool[: max(1, int(limit or 10))]


def _role_ordered_keys(keys: list[str], role: str = "chat") -> list[str]:
    clean = [k.strip() for k in (keys or []) if isinstance(k, str) and k.strip()]
    if len(clean) <= 1:
        return clean
    role_map = {"video": 0, "chat": 1, "quiz": 2, "voice": 3}
    idx = role_map.get((role or "chat").lower(), 0) % len(clean)
    return clean[idx:] + clean[:idx]
