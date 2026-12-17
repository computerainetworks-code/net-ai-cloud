import asyncio
import hashlib
import json
import os
import urllib.error
import urllib.request
import random
import re
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import edge_tts
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel, Field

try:
    from google import genai
    from google.genai import types as genai_types
except Exception:
    genai = None  # type: ignore
    genai_types = None  # type: ignore


import re as _re_sub

def _strip_section_words(text: str) -> str:
    if not text:
        return ""
    patterns = [
        r"(?i)\b(segment|part|slide|chapter|section)\s*(one|two|three|four|five|\d+)\b[:,\-–—]*",
        r"(المقطع|الشريحة|الجزء|القسم)\s*(الأول|الثاني|الثالث|الرابع|الخامس|1|2|3|4|5|١|٢|٣|٤|٥)\s*[:,\-–—]*",
        r"(?i)\b(introduction|mechanism|examples?\s*&?\s*trade-?offs?|conclusion)\s*[:,\-–—]+",
        r"(المقدمة|آلية العمل|أمثلة ومقارنة|أمثلة عملية|خاتمة|الختام)\s*[:,\-–—]+",
    ]
    out = text
    for pat in patterns:
        out = _re_sub.sub(pat, "", out)
    out = _re_sub.sub(r"\s+", " ", out).strip(" -–—:,.")
    return out

def _translate_to_arabic_strong(en_text: str, topic: str) -> str:
    t = _strip_section_words(en_text)
    if not t:
        return f"شرح عملي لفكرة {topic} في شبكات الحاسوب وكيفية عملها."
    # Try free/local or google translate endpoint if available, with clean technical fallback
    try:
        import urllib.request, urllib.parse, json as _j
        q = urllib.parse.quote(t[:1200])
        url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=ar&dt=t&q={q}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=6) as r:
            data = _j.loads(r.read().decode("utf-8", errors="ignore"))
            if isinstance(data, list) and data and isinstance(data[0], list):
                ar = "".join(seg[0] for seg in data[0] if isinstance(seg, list) and seg and seg[0]).strip()
                ar = _strip_section_words(ar)
                if ar:
                    return ar
    except Exception:
        pass
    low = topic.lower()
    if "udp" in low:
        return (
            "بروتوكول UDP يرسل البيانات بسرعة ومن دون انتظار تأكيد استلام أو إعادة إرسال للبيانات المفقودة؛ "
            "لذلك يناسب البث المباشر والألعاب وDNS عندما تكون السرعة أهم من ضمان وصول كل حزمة."
        )
    return (
        f"في هذا الشرح نوضح الفكرة الحقيقية وراء {topic} في شبكات الحاسوب، "
        "ولماذا نختاره في مواقف معينة وكيف يؤثر على الأداء والموثوقية."
    )

app = FastAPI(title="net.AI Dedicated Video Worker")

CACHE_DIR = Path(os.environ.get("VIDEO_CACHE_DIR", "/tmp/net_ai_video_cache"))
CACHE_DIR.mkdir(parents=True, exist_ok=True)
SERVICE_SECRET = (os.environ.get("VIDEO_SERVICE_SECRET") or "").strip()

JOBS: Dict[str, Dict[str, Any]] = {}
JOB_QUEUE: asyncio.Queue[str] = asyncio.Queue()
FFMPEG_LOCK = asyncio.Lock()
WORKER_TASK: Optional[asyncio.Task[None]] = None

SCRIPT_SYSTEM_PROMPT = """أنت مدرّس شبكات حاسوب تشرح بأسلوب إنساني طبيعي، محترم، ومباشر لطالب جامعي يعرف الأساسيات العامة لكنه يريد أن يفهم الفكرة الأساسية بوضوح وعمق معقول.

قواعد الشرح واللغة والصوت:
1. ركّز على الفكرة الأساسية أولاً وكيف تشتغل فعلياً في الواقع، ثم اربطها بأمثلة واضحة من شبكات الحاسوب.
2. لا تستخدم عربية فصحى متكلفة أو صياغات رسمية ثقيلة، ولا تشرح بأسلوب استهبال أو تبسيط مبالغ فيه كأنك تخاطب طفلاً في الصف الأول؛ اجعل الشرح طبيعياً وواضحاً ومناسباً لطالب يريد الفهم الحقيقي دون حشو أو تعقيد زائد.
3. إذا ذكرت مصطلحاً إنجليزياً، اذكره ببساطة واشرح معناه ووظيفته في الجملة دون إغراق الطالب بمصطلحات غامضة بلا فائدة.
4. اكتب الكلام المنطوق (narration) كأنه شرح صوتي سلس ومرتب من مقدمة للفكرة، ثم شرح للآلية والمثال، ثم خلاصة مفيدة، بدون ذكر عبارات مثل "المقطع الأول" أو "المقطع الثاني" أو "الشريحة رقم كذا"."""

class VideoRequest(BaseModel):
    topic: str
    lang: str = "ar"
    context: str = ""


class TopicEvaluationError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _has_arabic(text: str) -> bool:
    return bool(re.search(r"[\u0600-\u06FF]", text or ""))


def _evaluate_topic_with_ai(topic: str, is_ar: bool) -> None:
    clean = re.sub(r"\s+", " ", (topic or "").strip())
    if not clean:
        raise TopicEvaluationError(
            "المدخل فارغ؛ يرجى إدخال موضوع أو سؤال صحيح في شبكات الحاسوب."
            if is_ar
            else "Input is empty; please enter a valid computer networks topic or question."
        )

    incomplete_patterns = [
        r"^(الفرق|فرق|مقارنة|قارن|شرح|اشرح|ما هو|ما هي|كيف|ليه|لماذا|تعريف)\s*$",
        r"^(the difference|difference between|compare|explain|what is|how does)\s*$",
    ]
    for pat in incomplete_patterns:
        if re.match(pat, clean, flags=re.IGNORECASE):
            raise TopicEvaluationError(
                f"السؤال '{clean}' ناقص؛ يرجى تحديد الموضوع أو العناصر المطلوب شرحها أو مقارنتها."
                if is_ar
                else f"'{clean}' is incomplete; please specify the exact topic or items to compare."
            )

    words = [w for w in clean.split(" ") if w]
    valid_tokens = 0
    for w in words:
        tok = re.sub(r"[^\u0600-\u06FFa-zA-Z0-9-]", "", w)
        if len(tok) < 2:
            continue
        if re.search(r"(.)\1{2,}", tok) or re.search(r"(.{2,3})\1+", tok):
            continue
        if re.fullmatch(r"[a-zA-Z0-9-]+", tok):
            if len(tok) >= 4 and not re.search(r"[aeiouAEIOU]", tok):
                continue
            if len(tok) > 18:
                continue
            valid_tokens += 1
            continue
        if re.fullmatch(r"[\u0600-\u06FF]+", tok):
            if len(tok) > 8:
                continue
            valid_tokens += 1

    if valid_tokens == 0:
        raise TopicEvaluationError(
            "المدخل غير مفهوم أو عشوائي؛ يرجى إدخال موضوع أو سؤال واضح في شبكات الحاسوب."
            if is_ar
            else "Unclear or random input; please enter a clear topic or question in Computer Networks."
        )

    # فحص ذكي عبر Gemini لتحديد: هل هو سؤال/موضوع حقيقي ومفهوم وضمن مادة شبكات الحاسوب؟
    api_key = _get_gemini_api_key()
    model_name = (os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash").strip()
    if api_key and genai is not None:
        try:
            client = genai.Client(api_key=api_key)
            cfg = genai_types.GenerateContentConfig(temperature=0.0) if genai_types else None
            lang_label = "Arabic" if is_ar else "English"
            prompt = (
                "You are a strict validator for an educational video generator dedicated exclusively to Computer Networks (NES 312).\n"
                "Evaluate the user's input for video generation:\n"
                "1) Is it a real, coherent, complete question or topic (NOT random characters/gibberish, NOT an incomplete/vague fragment)?\n"
                "2) Is it genuinely related to Computer Networks (TCP/IP, OSI, routing, switching, DNS, HTTP/HTTPS, DHCP, ARP, subnetting, CIDR, NAT, sockets, congestion/flow control, wireless/MAC, network security/firewalls/VPN, etc.)?\n\n"
                f"User input: {clean}\n\n"
                "Respond with ONLY one of these two formats:\n"
                "- If BOTH (1) and (2) are true: ALLOW\n"
                f"- If EITHER is false: REJECT: <concise reason in {lang_label} explaining whether it is unclear/random, incomplete/vague, or outside Computer Networks>"
            )
            resp = client.models.generate_content(model=model_name, contents=prompt, config=cfg)
            verdict = (getattr(resp, "text", None) or "").strip()
            upper_v = verdict.upper()
            if upper_v.startswith("REJECT"):
                reason = verdict.split(":", 1)[1].strip() if ":" in verdict else ""
                if not reason:
                    reason = (
                        "المدخل غير واضح أو خارج مادة شبكات الحاسوب؛ يرجى إدخال موضوع شبكات واضح."
                        if is_ar
                        else "Input is unclear or outside Computer Networks; please enter a clear networking topic."
                    )
                raise TopicEvaluationError(reason)
            if upper_v.startswith("ALLOW"):
                return
        except TopicEvaluationError:
            raise
        except Exception:
            # في حال تعذر الاتصال بـ Gemini مؤقتاً نكمل دون تعطيل المستخدم
            return



def _normalize_key(topic: str, lang: str) -> str:
    clean_topic = re.sub(r"\s+", " ", (topic or "").strip().lower())
    clean_lang = "ar" if (lang or "").lower().startswith("ar") else "en"
    raw = f"{clean_lang}::{clean_topic}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _sanitize_text(text: str) -> str:
    s = text or ""
    s = s.replace("—", " - ").replace("–", " - ").replace("•", "- ").replace("★", "").replace("✨", "")
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", s)
    s = re.sub(r"[^\u0600-\u06FF\u0750-\u077F\u08A0-\u08FFA-Za-z0-9\s.,:;!?()/\-+='\"%\|]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _strip_section_words(text: str) -> str:
    s = _sanitize_text(text)
    s = re.sub(r"(?i)\b(segment|part|slide|chapter|section)\s*(one|two|three|four|five|\d+)\b[:\-,–—]*", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _load_ar_font(size: int, bold: bool = False):
    candidates = [
        "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf" if bold else "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for p in candidates:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _load_en_font(size: int, bold: bool = False):
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ]
    for p in candidates:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _shape_ar(text: str) -> str:
    s = text.strip()
    if not s:
        return ""
    try:
        import arabic_reshaper  # type: ignore
        from bidi.algorithm import get_display  # type: ignore
        return get_display(arabic_reshaper.reshape(s))
    except Exception:
        return s


def _draw_line(draw: ImageDraw.ImageDraw, xy: tuple[int, int], text: str, size: int, fill: tuple[int, int, int], bold: bool = False) -> None:
    clean = _sanitize_text(text)
    if not clean:
        return
    ar_font = _load_ar_font(size, bold=bold)
    en_font = _load_en_font(size, bold=bold)
    tokens = re.findall(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF]+|[A-Za-z0-9_./:+-]+|\s+|.", clean)
    runs: List[tuple[str, str]] = []
    for tok in tokens:
        if re.search(r"[\u0600-\u06FF]", tok):
            kind = "ar"
        elif re.fullmatch(r"\s+", tok):
            kind = runs[-1][0] if runs else "en"
        else:
            kind = "en"
        if runs and runs[-1][0] == kind:
            runs[-1] = (kind, runs[-1][1] + tok)
        else:
            runs.append((kind, tok))

    x, y = xy
    for kind, chunk in runs:
        if not chunk:
            continue
        disp = _shape_ar(chunk) if kind == "ar" else chunk
        font = ar_font if kind == "ar" else en_font
        draw.text((x, y), disp, fill=fill, font=font)
        bbox = draw.textbbox((x, y), disp, font=font)
        x = max(x + 4, bbox[2] + 2)


def _wrap_lines(draw: ImageDraw.ImageDraw, text: str, size: int, max_w: int, bold: bool = False) -> List[str]:
    clean = _sanitize_text(text)
    words = clean.split()
    if not words:
        return []
    ar_font = _load_ar_font(size, bold=bold)
    en_font = _load_en_font(size, bold=bold)

    def _w(s: str) -> int:
        f = ar_font if re.search(r"[\u0600-\u06FF]", s) else en_font
        b = draw.textbbox((0, 0), s, font=f)
        return b[2] - b[0]

    lines: List[str] = []
    cur = words[0]
    for w in words[1:]:
        cand = f"{cur} {w}"
        if _w(cand) <= max_w:
            cur = cand
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines


def _target_slide_count(topic: str) -> int:
    t = (topic or "").lower()
    multi_markers = [
        "vs", "versus", "compare", "comparison", "difference", "between",
        "مقارنة", "الفرق", "بين", "خطوات", "مسألة", "calculate"
    ]
    has_tcp = "tcp" in t
    has_udp = "udp" in t
    multi_hits = sum(1 for m in multi_markers if f" {m} " in f" {t} " or m in t)
    if (has_tcp and has_udp) or multi_hits >= 2:
        return 4
    if multi_hits == 1 or len(t.split()) >= 7:
        return 3
    return 2


def _get_gemini_api_key() -> str:
    env_path = Path(__file__).resolve().parent / ".env"
    if env_path.exists():
        try:
            for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                k_clean = k.strip()
                v_clean = v.strip().strip('"').strip("'")
                if k_clean and v_clean and k_clean not in os.environ:
                    os.environ[k_clean] = v_clean
        except Exception:
            pass

    for k, v in os.environ.items():
        kl = (k or "").strip().lower()
        val = (v or "").strip()
        if val and (kl.startswith("google_api_key") or kl.startswith("gemini_api_key")):
            return val
    return ""


def _topic_specific_slides(topic: str, is_ar: bool, target_n: int) -> List[dict[str, Any]]:
    clean_t = _strip_section_words(topic) or "Computer Networks Concept"
    low = clean_t.lower()
    if "udp" in low:
        base_slides = [
            {
                "segment_label": "Core Concept",
                "heading": f"{clean_t}: Why Low Overhead Matters",
                "bullets": [
                    "Step 1: Identify need for low latency without connection setup",
                    "Step 2: Skip retransmission waits when real-time packets drop",
                    "Step 3: Match UDP to VoIP, live video, and DNS queries"
                ],
                "narration": (
                    "In real-time voice calls, live streaming, and DNS lookups, waiting for retransmissions adds delay. "
                    "UDP sends datagrams directly without a connection handshake, trading guaranteed delivery for speed and low overhead."
                ),
            },
            {
                "segment_label": "Protocol & Trade-Offs",
                "heading": f"{clean_t}: Header & Application Role",
                "bullets": [
                    "Step 1: Use minimal header (ports, length, checksum)",
                    "Step 2: Hand ordering or loss handling to the application",
                    "Step 3: Compare against TCP when reliability is mandatory"
                ],
                "narration": (
                    "UDP uses a compact header with source and destination ports, length, and checksum. "
                    "Because reliability is not enforced at the transport layer, the application decides how to handle missing or out-of-order datagrams."
                ),
            },
        ]
    else:
        base_slides = [
            {
                "segment_label": "Problem & Core Idea",
                "heading": f"{clean_t}: Core Mechanism & Goal",
                "bullets": [
                    "Step 1: Define the network problem and given parameters",
                    "Step 2: Identify the governing protocol or formula",
                    "Step 3: Connect mechanism behavior to end-to-end performance"
                ],
                "narration": (
                    f"Let us break down {clean_t} step by step from core networking principles. "
                    f"First, identify what each parameter or layer mechanism does, and then trace how it affects packet flow and performance."
                ),
            },
            {
                "segment_label": "Step-by-Step Solution",
                "heading": f"{clean_t}: Step-by-Step Reasoning",
                "bullets": [
                    "Step 1: Convert units consistently (bits vs bytes, ms vs sec)",
                    "Step 2: Apply the core rule cleanly without skipping steps",
                    "Step 3: Verify the final result against bottlenecks and trade-offs"
                ],
                "narration": (
                    f"Next, apply {clean_t} systematically: check unit conversions first, evaluate each stage in order, "
                    f"and verify that the final answer makes physical and protocol sense."
                ),
            },
        ]

    enriched: List[dict[str, Any]] = []
    for s in base_slides[: max(2, min(target_n, len(base_slides)))]:
        nar_en = _strip_section_words(s["narration"])
        enriched.append({
            "segment_label": s["segment_label"],
            "heading": s["heading"],
            "bullets": s["bullets"],
            "narration": nar_en,
        })
    return enriched


def _build_slides(topic: str, lang: str, context: str) -> List[dict[str, Any]]:
    target_n = _target_slide_count(topic)
    api_key = _get_gemini_api_key()

    if api_key and genai is not None:
        prompt = (
            f"{SCRIPT_SYSTEM_PROMPT}\n"
            "Always write spoken narration in clear, natural English for NES 312 Computer Networks. "
            "Never mention 'part 1', 'part 2', 'section', 'slide', or presentation structure. "
            "Stay strictly within NES 312 Computer Networks concepts; never bring in outside topics. Explain clearly and thoroughly at an intermediate student level (neither overly trivial nor overly dense). Write a substantial, well-paced English narration per slide (around 45-65 words per slide) so single-topic explanations run about 1.5 to 2 minutes and multi-concept or comparison topics run longer naturally. Stay strictly within NES 312 Computer Networks concepts; never bring in outside topics. Explain clearly and thoroughly at an intermediate student level (neither overly trivial nor overly dense). Write a substantial, well-paced English narration per slide (around 45-65 words per slide) so single-topic explanations run about 1.5 to 2 minutes and multi-concept or comparison topics run longer naturally. If the topic is a problem, calculation, or protocol flow, include clear numbered solution/reasoning steps in bullets.\n"
            f"Topic: {topic}\n"
            f"Target slides: {target_n}\n"
            "Return ONLY valid JSON (no markdown fences) in this exact schema:\n"
            '{"title": "...", "lang": "en", "slides": ['
            '{"segment_label": "...", "heading": "...", "bullets": ["Step 1: ...", "Step 2: ...", "Step 3: ..."], "narration": "..."}'
            ']}\n'
            f"Reference context if any:\n{(context or '')[:2200]}"
        )
        for m_try in ("gemini-flash-lite-latest", "gemini-3.5-flash-lite", os.environ.get("GEMINI_MODEL") or "gemini-flash-lite-latest"):
            try:
                client = genai.Client(api_key=api_key)
                cfg = genai_types.GenerateContentConfig(temperature=0.35) if genai_types else None
                resp = client.models.generate_content(model=m_try, contents=prompt, config=cfg)
                raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", (resp.text or "").strip()).strip()
                parsed = json.loads(raw)
                raw_slides = parsed.get("slides") if isinstance(parsed, dict) else parsed
                if isinstance(raw_slides, list) and len(raw_slides) >= 2:
                    out: List[dict[str, Any]] = []
                    for i, item in enumerate(raw_slides[:target_n], start=1):
                        if not isinstance(item, dict):
                            continue
                        seg_lbl = _sanitize_text(str(item.get("segment_label") or f"Step {i}"))
                        heading = _sanitize_text(str(item.get("heading") or item.get("title") or topic))
                        bullets = [_sanitize_text(str(b)) for b in (item.get("bullets") or []) if _sanitize_text(str(b))][:4]
                        narration = _sanitize_text(str(item.get("narration") or " ".join(bullets) or heading))
                        if heading and narration:
                            out.append({
                                "segment_label": seg_lbl,
                                "heading": heading,
                                "bullets": bullets or ["Step 1: Identify key parameters", "Step 2: Apply core NES 312 rule"],
                                "narration": narration,
                            })
                    if len(out) >= 2:
                        return out
            except Exception:
                continue

    return _topic_specific_slides(topic, False, target_n)


def _render_slide_png(out_png: Path, topic: str, slide: dict[str, Any], idx: int, total: int) -> None:
    w, h = 1280, 720
    img = Image.new("RGB", (w, h), (17, 24, 39))
    draw = ImageDraw.Draw(img)

    draw.rectangle([0, 0, w, 8], fill=(16, 185, 129))
    draw.rounded_rectangle([32, 24, w - 32, h - 24], radius=18, fill=(30, 41, 59), outline=(71, 85, 105), width=2)

    seg_lbl = _sanitize_text(str(slide.get("segment_label") or f"Step {idx}"))
    _draw_line(draw, (60, 42), f"net.AI  |  {seg_lbl}  |  {_sanitize_text(topic)[:55]}", 17, (52, 211, 153), bold=True)

    draw.rounded_rectangle([w - 175, 36, w - 56, 70], radius=8, fill=(15, 23, 42), outline=(16, 185, 129), width=2)
    _draw_line(draw, (w - 156, 43), f"Slide {idx} / {total}", 16, (248, 250, 252), bold=True)

    y = 88
    for line in _wrap_lines(draw, slide.get("heading") or topic, 28, w - 130, bold=True)[:2]:
        _draw_line(draw, (60, y), line, 28, (248, 250, 252), bold=True)
        y += 38

    y += 10
    draw.line([(60, y), (w - 60, y)], fill=(71, 85, 105), width=2)
    y += 22

    draw.rounded_rectangle([60, y, w - 60, h - 148], radius=12, fill=(15, 23, 42), outline=(51, 65, 85), width=1)
    by = y + 18
    for b in (slide.get("bullets") or [])[:4]:
        clean_b = _sanitize_text(b)
        for line in _wrap_lines(draw, f"- {clean_b}", 21, w - 160, bold=False)[:2]:
            if by > h - 175:
                break
            _draw_line(draw, (82, by), line, 21, (226, 232, 240), bold=False)
            by += 32
        by += 8

    draw.rounded_rectangle([60, h - 130, w - 60, h - 42], radius=12, fill=(22, 101, 52), outline=(52, 211, 153), width=1)
    cap_y = h - 116
    for line in _wrap_lines(draw, slide.get("narration") or "", 16, w - 150, bold=False)[:3]:
        _draw_line(draw, (80, cap_y), line, 16, (240, 253, 244), bold=False)
        cap_y += 24

    img.save(out_png, format="PNG", optimize=True)


async def _probe_audio_duration_sec(mp3_path: Path, fallback_text: str) -> float:
    try:
        proc = await asyncio.to_thread(
            subprocess.run,
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(mp3_path),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        val = float((proc.stdout or "").strip())
        if val > 0.5:
            return val
    except Exception:
        pass
    words = max(4, len((fallback_text or "").split()))
    return max(4.0, words * 0.45)


async def _translate_chunks_to_arabic(chunks_en: List[str], topic: str) -> List[str]:
    clean_chunks = [_sanitize_text(c) for c in chunks_en if _sanitize_text(c)]
    if not clean_chunks:
        return []
    api_key = _get_gemini_api_key()
    if api_key and genai is not None:
        prompt = (
            "Translate each English subtitle line below into clear, natural, accurate Arabic for a Computer Networks (NES 312) student. "
            "Keep technical acronyms like TCP, UDP, IP, RTT, ACK, MSS, cwnd, DNS, HTTP clear. "
            "Return ONLY a JSON array of Arabic strings with the exact same length and order.\n"
            f"Topic context: {topic}\n"
            f"Lines: {json.dumps(clean_chunks, ensure_ascii=False)}"
        )
        for m_try in ("gemini-flash-lite-latest", "gemini-3.5-flash-lite"):
            try:
                client = genai.Client(api_key=api_key)
                cfg = genai_types.GenerateContentConfig(temperature=0.2) if genai_types else None
                resp = await asyncio.to_thread(client.models.generate_content, model=m_try, contents=prompt, config=cfg)
                raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", (resp.text or "").strip()).strip()
                arr = json.loads(raw)
                if isinstance(arr, list) and len(arr) == len(clean_chunks):
                    out_ar = [_sanitize_text(str(x)) for x in arr]
                    if all(out_ar):
                        return out_ar
            except Exception:
                continue
    return [f"ترجمة: {c}" for c in clean_chunks]


async def _build_synced_ar_subtitles(slides_with_durations: List[tuple[dict[str, Any], float]], topic: str) -> List[dict[str, Any]]:
    per_slide_sents: List[tuple[int, float, float, List[str]]] = []
    all_sents: List[str] = []
    cursor_sec = 0.0
    for slide_idx, (slide, dur) in enumerate(slides_with_durations, start=1):
        nar = _sanitize_text(str(slide.get("narration") or ""))
        sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", nar) if s.strip()]
        if not sents:
            sents = [nar or topic]
        per_slide_sents.append((slide_idx, cursor_sec, dur, sents))
        all_sents.extend(sents)
        cursor_sec += dur

    all_ar = await _translate_chunks_to_arabic(all_sents, topic)
    ar_ptr = 0
    entries: List[dict[str, Any]] = []
    for slide_idx, start_base, dur, sents in per_slide_sents:
        total_words = sum(max(1, len(s.split())) for s in sents)
        local_cursor = start_base
        for sent in sents:
            w_cnt = max(1, len(sent.split()))
            seg_dur = max(1.2, dur * (w_cnt / max(1, total_words)))
            start_s = round(local_cursor, 2)
            end_s = round(min(start_base + dur, local_cursor + seg_dur), 2)
            if end_s <= start_s:
                end_s = round(start_s + 1.2, 2)
            ar_txt = all_ar[ar_ptr] if ar_ptr < len(all_ar) else sent
            ar_ptr += 1
            entries.append({
                "index": len(entries) + 1,
                "slide": slide_idx,
                "start_sec": start_s,
                "end_sec": end_s,
                "text_en": sent,
                "text_ar": ar_txt,
            })
            local_cursor = end_s
    return entries


async def _synth_slide_audio(narration: str, out_mp3: Path, is_ar: bool, tmp_dir: Path) -> None:
    en_voice = os.environ.get("EDGE_TTS_EN_VOICE") or "en-US-AndrewNeural"
    clean = _sanitize_text(narration)
    if not clean:
        clean = "Clear step-by-step explanation of the networking concept."

    rate = "-8%"
    for voice_try in [en_voice, "en-US-JennyNeural", "en-GB-RyanNeural"]:
        try:
            comm = edge_tts.Communicate(text=clean, voice=voice_try, rate=rate)
            await asyncio.wait_for(comm.save(str(out_mp3)), timeout=12.0)
            if out_mp3.exists() and out_mp3.stat().st_size > 2048:
                return
        except Exception:
            continue

    fallback_sec = max(8.0, min(16.0, len(clean.split()) * 0.45))
    async with FFMPEG_LOCK:
        await asyncio.to_thread(
            subprocess.run,
            ["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", f"{fallback_sec:.1f}", "-q:a", "9", str(out_mp3)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


async def _encode_slide_clip(png_path: Path, mp3_path: Path, out_ts: Path) -> None:
    out_mp4 = out_ts.with_suffix(".mp4")
    async with FFMPEG_LOCK:
        await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg",
                "-y",
                "-loop",
                "1",
                "-i",
                str(png_path),
                "-i",
                str(mp3_path),
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-crf",
                "27",
                "-pix_fmt",
                "yuv420p",
                "-r",
                "12",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-ar",
                "44100",
                "-shortest",
                "-movflags",
                "+faststart",
                str(out_mp4),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if out_ts.suffix == ".mp4":
            return
        await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg",
                "-y",
                "-i",
                str(out_mp4),
                "-c:v",
                "copy",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-bsf:v",
                "h264_mp4toannexb",
                "-f",
                "mpegts",
                str(out_ts),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


async def _generate_video_to_cache(topic: str, lang: str, context: str, out_mp4: Path) -> List[dict[str, Any]]:
    slides = await asyncio.to_thread(_build_slides, topic, lang, context)
    slides_with_dur: List[tuple[dict[str, Any], float]] = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        ts_parts: List[Path] = []
        total = len(slides)
        for idx, slide in enumerate(slides, start=1):
            png_p = tmp_dir / f"slide_{idx:02d}.png"
            mp3_p = tmp_dir / f"slide_{idx:02d}.mp3"
            ts_p = tmp_dir / f"slide_{idx:02d}.ts"
            await asyncio.to_thread(_render_slide_png, png_p, topic, slide, idx, total)
            await _synth_slide_audio(slide.get("narration") or "", mp3_p, False, tmp_dir)
            dur_s = await _probe_audio_duration_sec(mp3_p, slide.get("narration") or "")
            slides_with_dur.append((slide, dur_s))
            await _encode_slide_clip(png_p, mp3_p, ts_p)
            ts_parts.append(ts_p)
            png_p.unlink(missing_ok=True)
            mp3_p.unlink(missing_ok=True)

        concat_input = "concat:" + "|".join(p.as_posix() for p in ts_parts)
        async with FFMPEG_LOCK:
            await asyncio.to_thread(
                subprocess.run,
                ["ffmpeg", "-y", "-i", concat_input, "-c", "copy", "-movflags", "+faststart", str(out_mp4)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        subs_ar = await _build_synced_ar_subtitles(slides_with_dur, topic)
        try:
            out_mp4.with_suffix(".subs_ar.json").write_text(
                json.dumps(subs_ar, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass
        return subs_ar


async def _single_worker_loop() -> None:
    while True:
        job_id = await JOB_QUEUE.get()
        job = JOBS.get(job_id)
        if not job:
            JOB_QUEUE.task_done()
            continue
        job["status"] = "processing"
        job["updated_at"] = time.time()
        cache_path: Path = job["cache_path"]
        subs_file = cache_path.with_suffix(".subs_ar.json")
        try:
            if not cache_path.exists():
                subs_ar = await _generate_video_to_cache(job["topic"], job["lang"], job["context"], cache_path)
            else:
                if subs_file.exists():
                    subs_ar = json.loads(subs_file.read_text(encoding="utf-8"))
                else:
                    slides_tmp = await asyncio.to_thread(_build_slides, job["topic"], job["lang"], job["context"])
                    subs_ar = await _build_synced_ar_subtitles([(s, 10.0) for s in slides_tmp], job["topic"])
            job["status"] = "completed"
            job["download_url"] = f"/video/file/{job['cache_key']}"
            job["subtitles_ar"] = subs_ar
        except Exception as exc:
            job["status"] = "failed"
            job["error"] = str(exc)[:300]
        finally:
            job["updated_at"] = time.time()
            JOB_QUEUE.task_done()


@app.on_event("startup")
async def on_startup() -> None:
    global WORKER_TASK
    if WORKER_TASK is None or WORKER_TASK.done():
        WORKER_TASK = asyncio.create_task(_single_worker_loop())


def _check_auth(x_video_secret: Optional[str]) -> None:
    if SERVICE_SECRET and (x_video_secret or "").strip() != SERVICE_SECRET:
        raise HTTPException(status_code=401, detail="Unauthorized")


@app.get("/")
async def root() -> dict[str, Any]:
    return {"service": "net.AI Dedicated Video Worker", "ok": True}


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "queue_size": JOB_QUEUE.qsize(), "cached_videos": len(list(CACHE_DIR.glob("*.mp4")))}


@app.post("/video/jobs")
async def create_video_job(req: VideoRequest, x_video_secret: Optional[str] = Header(default=None)) -> dict[str, Any]:
    _check_auth(x_video_secret)
    topic = (req.topic or "").strip()
    is_ar = _has_arabic(topic) or _has_arabic(req.context or "") or (req.lang or "").lower().startswith("ar")
    try:
        await asyncio.to_thread(_evaluate_topic_with_ai, topic, is_ar)
    except TopicEvaluationError as err:
        raise HTTPException(status_code=400, detail=err.reason)

    cache_key = _normalize_key(topic, req.lang)
    cache_path = CACHE_DIR / f"{cache_key}.mp4"
    if cache_path.exists() and cache_path.stat().st_size > 0:
        return {"status": "completed", "cached": True, "cache_key": cache_key, "download_url": f"/video/file/{cache_key}"}

    job_id = uuid.uuid4().hex[:12]
    JOBS[job_id] = {
        "job_id": job_id,
        "cache_key": cache_key,
        "cache_path": cache_path,
        "topic": topic,
        "lang": req.lang,
        "context": req.context,
        "status": "queued",
        "created_at": time.time(),
        "updated_at": time.time(),
    }
    await JOB_QUEUE.put(job_id)
    return {"status": "queued", "cached": False, "job_id": job_id, "cache_key": cache_key, "queue_position": JOB_QUEUE.qsize()}


@app.get("/video/jobs/{job_id}")
async def get_video_job(job_id: str, x_video_secret: Optional[str] = Header(default=None)) -> dict[str, Any]:
    _check_auth(x_video_secret)
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return {k: v for k, v in job.items() if k != "cache_path"}


@app.get("/video/file/{cache_key}")
async def get_cached_video(cache_key: str) -> FileResponse:
    safe_key = re.sub(r"[^a-zA-Z0-9_-]", "", cache_key or "")
    file_path = CACHE_DIR / f"{safe_key}.mp4"
    if not safe_key or not file_path.exists():
        raise HTTPException(status_code=404, detail="Video not found")
    return FileResponse(path=str(file_path), media_type="video/mp4", filename=f"{safe_key}.mp4")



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

    m = re.search(r"```mermaid\s*([\s\S]*?)```", content, re.IGNORECASE)
    inner = (m.group(1) if m else content).replace("```mermaid", "").replace("```", "").strip()
    return f"```mermaid\n{inner}\n```"


@app.post("/diagram/mermaid")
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


def _ordered_chat_gemini_keys() -> list[str]:
    ordered: list[str] = []
    for name in (
        "Google_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY",
        "Google_API_KEY2", "GOOGLE_API_KEY2", "GEMINI_API_KEY2",
        "Google_API_KEY3", "GOOGLE_API_KEY3", "GEMINI_API_KEY3",
    ):
        v = str(os.environ.get(name) or "").strip().strip('"').strip("'")
        if v and v not in ordered:
            ordered.append(v)
    try:
        from ai_keys_manager import get_active_gemini_keys  # type: ignore
        for k in (get_active_gemini_keys() or []):
            ks = str(k or "").strip()
            if ks and ks not in ordered:
                ordered.append(ks)
    except Exception:
        pass
    return ordered


def _ordered_quiz_gemini_keys() -> list[str]:
    ordered: list[str] = []
    for name in ("Google_API_KEY2", "GOOGLE_API_KEY2", "GEMINI_API_KEY2", "Google_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY"):
        v = str(os.environ.get(name) or "").strip().strip('"').strip("'")
        if v and v not in ordered:
            ordered.append(v)
    return ordered


def _ordered_voice_gemini_keys() -> list[str]:
    ordered: list[str] = []
    for name in (
        "Google_API_KEY3", "GOOGLE_API_KEY3", "GEMINI_API_KEY3",
        "Google_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY",
        "Google_API_KEY2", "GOOGLE_API_KEY2", "GEMINI_API_KEY2",
    ):
        v = str(os.environ.get(name) or "").strip().strip('"').strip("'")
        if v and v not in ordered:
            ordered.append(v)
    return ordered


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
                with urllib.request.urlopen(req_obj, timeout=7) as resp:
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
                with urllib.request.urlopen(req_obj, timeout=11) as resp:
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

    api_key = os.environ.get("PINECONE_API_KEY", "").strip()
    index_name = os.environ.get("PINECONE_INDEX_NAME", "").strip()
    if api_key and index_name and query.strip():
        try:
            from pinecone import Pinecone  # type: ignore
            pc = Pinecone(api_key=api_key)
            idx = pc.Index(index_name)
            # Query via inference embedding if supported by index/client
            try:
                emb = pc.inference.embed(
                    model="llama-text-embed-v2",
                    inputs=[query[:800]],
                    parameters={"input_type": "query"},
                )
                vec = emb[0]["values"] if emb and len(emb) > 0 else None
                if vec:
                    res = idx.query(vector=vec, top_k=3, include_metadata=True)
                    matches = getattr(res, "matches", None) or (res.get("matches") if isinstance(res, dict) else []) or []
                    for m in matches:
                        meta = getattr(m, "metadata", None) or (m.get("metadata") if isinstance(m, dict) else {}) or {}
                        txt = str(meta.get("text") or meta.get("chunk") or meta.get("content") or "").strip()
                        if txt:
                            parts.append(txt[:900])
            except Exception:
                pass
        except Exception:
            pass

    combined = "\n---\n".join(p for p in parts if p)
    return combined[:3500]


def _extract_mermaid_block(text: str) -> str:
    m = re.search(r"```mermaid\s*(.*?)```", text or "", flags=re.DOTALL | re.IGNORECASE)
    return m.group(1).strip() if m else ""



@app.post("/ask")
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

    sys_prompt = (
        "You are net.AI, a strict teaching assistant exclusively for Computer Networks (NES 312).\n"
        "- STRICT SCOPE RULE: Answer ONLY topics belonging to Computer Networks (NES 312). "
        "If a question is outside Computer Networks (NES 312), politely decline answering from outside the course material.\n"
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


# --- Compatibility & Quiz routes ---
from typing import Optional as _Opt
from fastapi import Body as _Body

class _CompatVideoReq(BaseModel):
    topic: str
    lang: str = "en"
    context: _Opt[str] = None

@app.post("/generate-video")
async def compat_generate_video(req: _CompatVideoReq, x_video_secret: _Opt[str] = Header(default=None)) -> dict[str, Any]:
    res = await create_video_job(VideoRequest(topic=req.topic, lang=req.lang, context=req.context), x_video_secret)
    out = dict(res)
    if out.get("download_url"):
        out["video_url"] = out["download_url"]
    return out

@app.get("/video-status/{job_id}")
async def compat_video_status(job_id: str, x_video_secret: _Opt[str] = Header(default=None)) -> dict[str, Any]:
    job = await get_video_job(job_id, x_video_secret)
    out = dict(job)
    if out.get("status") == "completed" and out.get("cache_key") and not out.get("download_url"):
        out["download_url"] = f"/video/file/{out['cache_key']}"
    if out.get("download_url"):
        out["video_url"] = out["download_url"]
    return out

_NES312_CHAPTER_TOPICS: dict[int, str] = {
    1: "Chapter 1 - Computer Networks & Internet: network edge/core, circuit vs packet switching, delay (transmission/propagation/queuing/processing), throughput, protocol layers & encapsulation.",
    2: "Chapter 2 - Application Layer: HTTP/1.1/2/3, persistent vs non-persistent connections, DNS hierarchy/iterative vs recursive queries/records, socket programming.",
    3: "Chapter 3 - Transport Layer: multiplexing/demultiplexing, UDP checksum/header, TCP reliability, Seq/Ack numbers, RTT & timeout estimation, flow control, congestion control (AIMD/slow start/fast recovery).",
    4: "Chapter 4 - Network Layer (Data Plane): IPv4 header/fragmentation, CIDR/subnetting/VLSM, longest-prefix matching forwarding table, IPv6 addressing/transition, NAT.",
    5: "Chapter 5 - Network Layer (Control Plane & Routing): Link-State (Dijkstra/OSPF), Distance-Vector (Bellman-Ford/RIP/count-to-infinity), intra-AS vs inter-AS routing (BGP), SDN control/data plane.",
    6: "Chapter 6 - Link Layer & LANs: error detection/CRC, multiple access (ALOHA/CSMA/CD/CSMA/CA/TDMA/FDMA), ARP, Ethernet frames, switches vs routers, VLANs.",
}


def _build_nes312_chapter_slots(count: int, chapters_pool: list[int]) -> list[int]:
    pool = chapters_pool if chapters_pool else [1, 2, 3, 4, 5, 6]
    rng = random.Random()
    shuffled = list(pool)
    rng.shuffle(shuffled)

    if count == 5 and len(shuffled) >= 5:
        slots = list(shuffled[:5])
        rng.shuffle(slots)
        return slots

    if count == 10:
        # 1 from each of the 6 chapters + 4 distributed across chapters
        slots = list(shuffled[:6])
        while len(slots) < 10:
            slots.append(rng.choice(shuffled))
        rng.shuffle(slots)
        return slots[:10]

    if count == 20:
        # 2 from each of the 6 chapters + 8 distributed across chapters
        slots = []
        for ch in shuffled[:6]:
            slots.extend([ch, ch])
        while len(slots) < 20:
            slots.append(rng.choice(shuffled))
        rng.shuffle(slots)
        return slots[:20]

    if count == 30:
        # 5 from each of the 6 chapters = 30
        slots = []
        for ch in shuffled[:6]:
            slots.extend([ch] * 5)
        rng.shuffle(slots)
        return slots[:30]

    slots = []
    for ch in shuffled:
        if len(slots) < count:
            slots.append(ch)
    while len(slots) < count:
        slots.append(rng.choice(shuffled))
    rng.shuffle(slots)
    return slots[:count]


def _extract_quiz_questions_robust(raw_text: str) -> list[dict[str, Any]]:
    if not raw_text or not isinstance(raw_text, str):
        return []
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict) and isinstance(parsed.get("questions"), list):
            return [x for x in parsed["questions"] if isinstance(x, dict) and x.get("question")]
        if isinstance(parsed, list):
            return [x for x in parsed if isinstance(x, dict) and x.get("question")]
    except Exception:
        pass

    # Salvage complete JSON objects inside the output even if truncated at the end
    objects: list[dict[str, Any]] = []
    start_idx: int | None = None
    depth = 0
    in_str = False
    escape = False
    for idx, ch in enumerate(cleaned):
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start_idx = idx
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start_idx is not None:
                    snippet = cleaned[start_idx : idx + 1]
                    try:
                        obj = json.loads(snippet)
                        if isinstance(obj, dict) and obj.get("question"):
                            objects.append(obj)
                    except Exception:
                        pass
                    start_idx = None
    return objects




@app.post("/transcribe")
async def transcribe_audio_endpoint(payload: dict[str, Any] = _Body(default={})) -> dict[str, Any]:
    import base64 as _b64
    import json as _json
    import urllib.request as _ur

    data = payload if isinstance(payload, dict) else {}
    b64_str = str(data.get("audio_base64") or "").strip()
    lang = str(data.get("lang") or "ar").strip().lower()
    mime_type = str(data.get("mime_type") or "audio/wav").strip() or "audio/wav"

    if not b64_str:
        return {"text": "", "error": "empty audio_base64"}

    if "," in b64_str and b64_str.lower().startswith("data:"):
        header_part, b64_str = b64_str.split(",", 1)
        b64_str = b64_str.strip()
        if ";base64" in header_part and ":" in header_part:
            parsed_mime = header_part.split(":", 1)[1].split(";", 1)[0].strip()
            if parsed_mime:
                mime_type = parsed_mime

    try:
        audio_bytes = _b64.b64decode(b64_str, validate=False)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid base64 audio: {exc}")

    if len(audio_bytes) < 200:
        return {"text": ""}

    encoded_audio = _b64.b64encode(audio_bytes).decode("ascii")
    is_ar = lang.startswith("ar")
    lang_hint = (
        "Transcribe the spoken audio accurately in Arabic (preserving any English technical terms like TCP, UDP, IP, DNS, HTTP, router, packet, email as spoken). "
        "Do NOT translate into another language and do NOT add commentary or filler."
        if is_ar
        else "Transcribe the spoken audio accurately in English (preserving any Arabic words or technical terms if spoken). "
        "Do NOT translate and do NOT add commentary or filler."
    )

    keys = _ordered_voice_gemini_keys()
    if not keys:
        return {"text": "", "error": "No Gemini API key configured for voice transcription"}

    models = ("gemini-3.5-flash-lite", "gemini-flash-lite-latest", "gemini-2.5-flash")
    for api_key in keys:
        for model_name in models:
            try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
                req_body = _json.dumps({
                    "contents": [
                        {
                            "role": "user",
                            "parts": [
                                {"text": lang_hint},
                                {"inlineData": {"mimeType": mime_type, "data": encoded_audio}},
                            ],
                        }
                    ],
                    "generationConfig": {
                        "temperature": 0.1,
                        "maxOutputTokens": 512,
                    },
                }).encode("utf-8")

                req = _ur.Request(
                    url,
                    data=req_body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with _ur.urlopen(req, timeout=12) as resp:
                    body = _json.loads(resp.read().decode("utf-8", errors="ignore"))
                    cands = body.get("candidates") or []
                    if cands:
                        parts = ((cands[0].get("content") or {}).get("parts") or [])
                        transcript = " ".join(
                            str(p.get("text") or "").strip()
                            for p in parts
                            if isinstance(p, dict) and str(p.get("text") or "").strip()
                        ).strip()
                        if transcript:
                            # إزالة أي علامات اقتباس محيطة إن وجدت
                            if len(transcript) >= 2 and transcript[0] == transcript[-1] and transcript[0] in ('"', "'"):
                                transcript = transcript[1:-1].strip()
                            return {"text": transcript, "provider": "gemini", "model": model_name}
            except Exception:
                continue

    return {"text": "", "error": "Voice transcription failed across configured Gemini keys"}

@app.post("/quiz")
@app.post("/generate-quiz")
@app.post("/quiz/generate")
@app.post("/generate_quiz")
async def generate_quiz_endpoint(payload: dict[str, Any] = _Body(default={})) -> dict[str, Any]:
    import json as _json
    import random as _rnd
    import urllib.request as _ur

    data = payload if isinstance(payload, dict) else {}
    raw_count = data.get("count", data.get("num_questions", data.get("limit", 10)))
    try:
        count = max(1, min(40, int(raw_count or 10)))
    except Exception:
        count = 10

    diff_raw = str(data.get("difficulty") or "veryfast").strip().lower()
    if diff_raw not in ("easy", "veryfast", "hard"):
        diff_raw = "veryfast"

    q_type_raw = str(data.get("question_type") or data.get("type") or "mixed").strip().lower()
    if q_type_raw not in ("mcq", "solve", "mixed"):
        q_type_raw = "mixed"

    raw_chapters = data.get("chapters")
    chapters_list: list[int] | None = None
    if isinstance(raw_chapters, list) and raw_chapters:
        parsed_chs = []
        for c in raw_chapters:
            try:
                ci = int(c)
                if 1 <= ci <= 6 and ci not in parsed_chs:
                    parsed_chs.append(ci)
            except Exception:
                continue
        if parsed_chs:
            chapters_list = parsed_chs
    elif isinstance(raw_chapters, (int, str)):
        nums = [int(x) for x in re.findall(r"\d+", str(raw_chapters)) if 1 <= int(x) <= 6]
        if nums:
            chapters_list = nums

    try:
        from quiz_bank_adaptor import select_bank_sample, _light_fallback_adjust  # type: ignore

        pool = select_bank_sample(count=max(count * 3, 24), chapters=chapters_list)
        if chapters_list:
            strict_ch = [q for q in pool if int(q.get("chapter") or 0) in chapters_list]
            if strict_ch:
                pool = strict_ch
        if q_type_raw in ("mcq", "solve") and pool:
            strict_type = [q for q in pool if str(q.get("type") or "").strip().lower() == q_type_raw]
            if strict_type:
                pool = strict_type

        weird_markers = (
            "token ring", "frame relay", "x.25", "atm ", "sonet", "sdh",
            "figure ", "shown in the figure", "from the diagram", "in the picture",
            "spoofing", "poisoning", "obscure", "trivially"
        )
        core_markers = (
            "delay", "throughput", "rtt", "pipeline", "tcp", "udp", "congestion",
            "flow control", "cwnd", "ssthresh", "ack", "ip", "subnet", "cidr",
            "routing", "forwarding", "dns", "http", "dhcp", "arp", "mac", "ethernet",
            "switch", "router", "packet", "datagram", "bandwidth", "queue"
        )

        def _core_score(item: dict[str, Any]) -> int:
            q_txt = str(item.get("question") or "").lower()
            score = 0
            if any(w in q_txt for w in weird_markers):
                score -= 10
            if any(c in q_txt for c in core_markers):
                score += 3
            if 45 <= len(q_txt) <= 450:
                score += 1
            return score

        _rnd.shuffle(pool)
        pool_sorted = sorted(pool, key=_core_score, reverse=True)
        chosen = pool_sorted[:count] if pool_sorted else []

        compact = [
            {
                "chapter": int(q.get("chapter") or (chapters_list[0] if chapters_list else 1)),
                "type": str(q.get("type") or "mcq").strip().lower(),
                "question": str(q.get("question") or "")[:200],
                "options": q.get("options") if isinstance(q.get("options"), list) else [],
                "answer": str(q.get("answer") or "")[:150],
                "explanation": str(q.get("explanation") or "")[:150],
            }
            for q in chosen
        ]

        target_chapters = chapters_list if chapters_list else [1, 2, 3, 4, 5, 6]

        # تجميع عينات لكل فصل مطلوب لضمان تغطية شباتر مثل 5 و6 عند طلب كل الشباتر أو فصول محددة
        per_ch_items: list[dict[str, Any]] = []
        for ch in target_chapters:
            ch_sample = select_bank_sample(count=max(20, (count // max(1, len(target_chapters))) * 3), chapters=[ch])
            for q in ch_sample:
                if isinstance(q, dict) and str(q.get("question") or "").strip():
                    q_copy = dict(q)
                    q_copy["chapter"] = ch
                    per_ch_items.append(q_copy)

        full_bank = select_bank_sample(count=250, chapters=chapters_list)
        source_candidates: list[dict[str, Any]] = []
        seen_seed: set[str] = set()

        for q in (per_ch_items + (pool_sorted if pool_sorted else []) + full_bank):
            if not isinstance(q, dict):
                continue
            q_txt = str(q.get("question") or "").strip()
            if not q_txt:
                continue
            key = q_txt.lower()
            if key not in seen_seed:
                seen_seed.add(key)
                source_candidates.append(dict(q))

        if not source_candidates:
            source_candidates = [
                {
                    "chapter": target_chapters[0],
                    "type": "mcq" if q_type_raw != "solve" else "solve",
                    "question": "In NES 312 Computer Networks, how does packet delay behave when link utilization approaches 1?",
                    "options": ["Increases sharply due to queueing", "Drops to zero", "Remains constant regardless of traffic", "Eliminates propagation delay"],
                    "answer": "Increases sharply due to queueing",
                    "explanation": "As traffic intensity approaches 1, queueing delay grows significantly.",
                }
            ]

        def _normalize_q(raw_item: dict[str, Any], q_idx: int, forced_chapter: int | None = None) -> dict[str, Any]:
            if forced_chapter is not None:
                ch_int = forced_chapter
            else:
                ch_raw = raw_item.get("chapter", target_chapters[(q_idx - 1) % len(target_chapters)])
                try:
                    ch_m = re.findall(r"\d+", str(ch_raw))
                    ch_int = int(ch_m[0]) if ch_m else target_chapters[(q_idx - 1) % len(target_chapters)]
                    if chapters_list and ch_int not in chapters_list:
                        ch_int = target_chapters[(q_idx - 1) % len(target_chapters)]
                    elif not (1 <= ch_int <= 6):
                        ch_int = target_chapters[(q_idx - 1) % len(target_chapters)]
                except Exception:
                    ch_int = target_chapters[(q_idx - 1) % len(target_chapters)]

            qt = str(raw_item.get("type") or ("mcq" if raw_item.get("options") else "solve")).strip().lower()
            if q_type_raw in ("mcq", "solve"):
                qt = q_type_raw
            elif q_type_raw == "mixed":
                qt = "solve" if (q_idx % 3 == 0) else "mcq"
            elif qt not in ("mcq", "solve"):
                qt = "mcq"

            q_text = str(raw_item.get("question") or "").strip()
            opts_raw = raw_item.get("options") if isinstance(raw_item.get("options"), list) else []
            opts = [str(o).strip() for o in opts_raw if str(o).strip()]
            ans_text = str(raw_item.get("answer") or "").strip()
            exp_text = str(raw_item.get("explanation") or "").strip()

            if qt == "mcq":
                if len(opts) < 4:
                    base_opts = opts[:]
                    fallback_opts = [
                        ans_text or "Queueing delay increases nonlinearly",
                        "Transmission delay is always zero",
                        "Propagation delay depends only on packet size",
                        "TCP congestion window never decreases on loss",
                    ]
                    for fo in fallback_opts:
                        if fo and fo not in base_opts:
                            base_opts.append(fo)
                        if len(base_opts) == 4:
                            break
                    opts = base_opts[:4]
                if not ans_text or ans_text not in opts:
                    ans_text = opts[0]
            else:
                opts = []
                if not ans_text:
                    ans_text = "Compute step-by-step using the relevant NES 312 protocol/delay relation."

            if not exp_text:
                exp_text = f"Derived from NES 312 Chapter {ch_int} principles ({qt.upper()})."

            return {
                "id": q_idx,
                "chapter": ch_int,
                "type": qt,
                "difficulty": diff_raw,
                "question": q_text,
                "options": opts,
                "answer": ans_text,
                "explanation": exp_text,
            }

        def _synthesize_harder_variants(seed_items: list[dict[str, Any]], needed: int, start_id: int = 1) -> list[dict[str, Any]]:
            adjusted_seeds = _light_fallback_adjust(seed_items, difficulty=diff_raw)
            out: list[dict[str, Any]] = []
            seen_q: set[str] = set()
            variant_prefixes_hard = [
                "Challenging Case (Same/Harder Level): ",
                "Edge-Case Analysis (Same/Harder Level): ",
                "Multi-Factor Evaluation (Same/Harder Level): ",
                "Bottleneck & Trade-off Check (Same/Harder Level): ",
            ]
            variant_prefixes_std = [
                "Variant (Same or Harder Level): ",
                "Applied Check (Same or Harder Level): ",
                "Protocol Scenario (Same or Harder Level): ",
            ]
            prefixes = variant_prefixes_hard if diff_raw == "hard" else variant_prefixes_std

            round_num = 0
            while len(out) < needed:
                for idx_c, ch_target in enumerate(target_chapters):
                    if len(out) >= needed:
                        break
                    ch_pool = [q for q in adjusted_seeds if int(q.get("chapter") or 0) == ch_target]
                    pool_use = ch_pool if ch_pool else adjusted_seeds
                    base_q = pool_use[(round_num + idx_c) % len(pool_use)]
                    base_text = str(base_q.get("question") or "").strip()
                    if not base_text:
                        continue
                    if round_num == 0 and len(out) < len(adjusted_seeds):
                        cand_text = base_text
                    else:
                        pfx = prefixes[(round_num + idx_c) % len(prefixes)]
                        cand_text = f"{pfx}{base_text} [Ch.{ch_target} #{round_num + 1}]"
                    norm_key = cand_text.lower()
                    if norm_key in seen_q:
                        cand_text = f"{cand_text} (Set {len(out) + 1})"
                        norm_key = cand_text.lower()
                    seen_q.add(norm_key)
                    cloned = dict(base_q)
                    cloned["question"] = cand_text
                    out.append(_normalize_q(cloned, start_id + len(out), forced_chapter=ch_target))
                round_num += 1
                if round_num > 30:
                    break
            return out[:needed]

        prompt = (
            f"Using the provided NES 312 Computer Networks bank questions as reference, create EXACTLY {count} distinct questions.\n"
            f"Difficulty rule ({diff_raw}): Keep difficulty AT LEAST equal to or HARDER than the reference questions (never easier/shallower). "
            f"If difficulty is 'hard', make them challenging exam questions with multi-step reasoning, formulas, edge cases, and bottlenecks.\n"
            f"Allowed chapters: {target_chapters}. Distribute questions across ALL allowed chapters evenly (including chapters 5 and 6 whenever present).\n"
            f"Type rule ({q_type_raw}): mcq=4 options; solve=calculation/problem-solving with options []; mixed=mix mcq and solve.\n"
            f"Return ONLY a valid JSON array of EXACTLY {count} objects with keys: chapter, type, question, options, answer, explanation.\n"
            f"Reference items: {_json.dumps(compact, ensure_ascii=False)}"
        )

        generated: list[dict[str, Any]] = []
        for g_key in _ordered_quiz_gemini_keys():
            if len(generated) >= count:
                break
            for m_name in ("gemini-flash-lite-latest", "gemini-3.5-flash-lite"):
                try:
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{m_name}:generateContent?key={g_key}"
                    req_obj = _ur.Request(
                        url,
                        data=_json.dumps({
                            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                            "generationConfig": {"temperature": 0.55, "maxOutputTokens": max(2400, count * 140)},
                        }).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with _ur.urlopen(req_obj, timeout=8) as resp:
                        body = _json.loads(resp.read().decode("utf-8", errors="ignore"))
                        cands = body.get("candidates") or []
                        if cands:
                            parts = ((cands[0].get("content") or {}).get("parts") or [])
                            txt = "\n".join([str(p.get("text") or "") for p in parts if isinstance(p, dict)]).strip()
                            parsed = _extract_quiz_questions_robust(txt)
                            if parsed:
                                generated = [p for p in parsed if isinstance(p, dict) and str(p.get("question") or "").strip()]
                                if len(generated) >= count:
                                    break
                except Exception:
                    continue

        out_q: list[dict[str, Any]] = []
        for i, item in enumerate(generated[:count], start=1):
            forced_ch = target_chapters[(i - 1) % len(target_chapters)]
            out_q.append(_normalize_q(item, i, forced_chapter=forced_ch))

        if len(out_q) < count:
            missing = count - len(out_q)
            extra_items = _synthesize_harder_variants(source_candidates, missing, start_id=len(out_q) + 1)
            for ex in extra_items:
                if len(out_q) >= count:
                    break
                forced_ch = target_chapters[len(out_q) % len(target_chapters)]
                out_q.append(_normalize_q(ex, len(out_q) + 1, forced_chapter=forced_ch))

        out_q = out_q[:count]
        for idx, q_obj in enumerate(out_q, start=1):
            q_obj["id"] = idx
            q_obj["difficulty"] = diff_raw

        return {
            "ok": True,
            "source": "nes312_bank_same_or_harder_exact",
            "difficulty": diff_raw,
            "question_type": q_type_raw,
            "count": len(out_q),
            "questions": out_q,
            "quiz": out_q,
        }
    except Exception as exc:
        return {"ok": False, "source": "quiz_error", "detail": str(exc), "questions": [], "quiz": []}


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


# === QUIZ_BANK_LOCAL_API_HOOK ===
import sys as _sys_qhook
from pathlib import Path as _Path_qhook
from typing import Any as _Any_qhook, Dict as _Dict_qhook, List as _List_qhook, Optional as _Optional_qhook

_BACKEND_HOOK_DIR = _Path_qhook(__file__).resolve().parent
if str(_BACKEND_HOOK_DIR) not in _sys_qhook.path:
    _sys_qhook.path.insert(0, str(_BACKEND_HOOK_DIR))

from quiz_bank_adaptor import generate_quiz_from_bank as _generate_quiz_from_bank  # type: ignore

def serve_local_bank_quiz(
    count: int = 10,
    difficulty: str = "hard",
    chapters: _Optional_qhook[_List_qhook[int]] = None,
    seed: _Optional_qhook[int] = None,
) -> _Dict_qhook[str, _Any_qhook]:
    items = _generate_quiz_from_bank(
        count=max(1, int(count or 10)),
        difficulty=(difficulty or "hard").strip().lower(),
        chapters=chapters,
        seed=seed,
    )
    return {
        "ok": True,
        "source": "quiz_bank_cache_local",
        "difficulty": (difficulty or "hard").strip().lower(),
        "count": len(items),
        "questions": items,
        "quiz": items,
    }
