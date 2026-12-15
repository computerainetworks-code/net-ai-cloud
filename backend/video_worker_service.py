import asyncio
import hashlib
import json
import os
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
    api_key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    model_name = (os.environ.get("GEMINI_MODEL") or "gemini-2.5-flash").strip()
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


def _target_slide_count(topic: str) -> int:
    t = (topic or "").lower()
    heavy_markers = [
        "vs", "versus", "compare", "comparison", "difference", "between",
        "مقارنة", "الفرق", "خطوات", "كيف", "subnet", "routing", "tcp", "udp",
        "dns", "dhcp", "osi", "arp", "nat", "ttl", "handshake", "congestion"
    ]
    score = sum(1 for m in heavy_markers if m in t) + (1 if len(t.split()) >= 4 else 0)
    if score >= 3:
        return 6
    if score >= 2:
        return 5
    return 4


def _sanitize_text(text: str) -> str:
    s = text or ""
    s = s.replace("—", " - ").replace("–", " - ").replace("•", "- ").replace("★", "").replace("✨", "")
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", s)
    s = re.sub(r"[^\u0600-\u06FF\u0750-\u077F\u08A0-\u08FFA-Za-z0-9\s.,:;!?()/\-+='\"%|]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _load_ar_font(size: int, bold: bool = False):
    candidates = [
        "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf" if bold else "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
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
        "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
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


def _topic_specific_slides(topic: str, is_ar: bool, target_n: int) -> List[dict[str, Any]]:
    clean_t = _strip_section_words(topic) or "Computer Networks Concept"
    low = clean_t.lower()
    if "udp" in low:
        base_slides = [
            {
                "heading": f"{clean_t}: Why Speed Over Reliability?",
                "bullets": [
                    "Connectionless transport without handshake delay",
                    "No retransmission overhead when packets drop",
                    "Ideal for real-time voice, live video, and DNS"
                ],
                "narration": (
                    "Imagine you are in a live voice call or a fast online game. If one packet arrives a fraction late "
                    "or gets dropped, waiting to retransmit it only makes the delay worse. That core trade-off is why "
                    "UDP exists: it sends datagrams directly without setting up a connection or guaranteeing delivery, "
                    "trading strict reliability for low latency and minimal overhead."
                ),
            },
            {
                "heading": "How UDP Works & When to Choose It",
                "bullets": [
                    "Lightweight header: source/dest port, length, checksum",
                    "Application handles ordering or loss if needed",
                    "Great fit for DNS queries, streaming, and VoIP"
                ],
                "narration": (
                    "Instead of tracking every byte and acknowledgement like TCP, UDP keeps its header tiny and hands "
                    "each message straight to the target port. If a packet is lost, UDP does not stall the stream; "
                    "the application itself decides whether to ignore the gap, interpolate, or retry at its own pace."
                ),
            },
        ]
    else:
        base_slides = [
            {
                "heading": f"{clean_t}: Core Idea & Purpose",
                "bullets": [
                    "Solves a real packet-delivery or network design problem",
                    "Focuses on how nodes exchange and interpret traffic",
                    "Balances simplicity, speed, and reliability"
                ],
                "narration": (
                    f"To really grasp {clean_t}, look at the problem it solves in everyday network traffic. "
                    f"Rather than memorizing definitions, focus on what happens to the data on the wire, "
                    f"why this mechanism is designed that way, and what trade-offs appear under real load."
                ),
            },
            {
                "heading": f"{clean_t}: Practical Behavior & Trade-Offs",
                "bullets": [
                    "Step-by-step behavior from sender to receiver",
                    "Key bottlenecks, edge cases, and failure modes",
                    "When this approach shines and when alternatives fit better"
                ],
                "narration": (
                    f"In practice, {clean_t} shapes how packets move across layers and devices. "
                    f"Understanding when it speeds things up versus when extra checks are needed helps you "
                    f"diagnose network behavior accurately and pick the right mechanism for the job."
                ),
            },
        ]

    enriched: List[dict[str, Any]] = []
    for idx, s in enumerate(base_slides[: max(2, min(target_n, len(base_slides)))], start=1):
        nar_en = _strip_section_words(s["narration"])
        ar_tr = _translate_to_arabic_strong(nar_en, clean_t)
        enriched.append({
            "heading": s["heading"],
            "bullets": s["bullets"],
            "narration": nar_en,
            "translation_ar": ar_tr,
        })
    return enriched


def _build_slides(topic: str, lang: str, context: str) -> List[dict[str, Any]]:
    is_ar = _has_arabic(topic) or _has_arabic(context) or (lang or "").lower().startswith("ar")
    target_n = _target_slide_count(topic)
    api_key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    model_name = (os.environ.get("GEMINI_MODEL") or "gemini-2.5-flash").strip()

    if api_key and genai is not None:
        lang_rule = (
            "اكتب الشرح باللغة العربية بأسلوب طبيعي وبسيط ومفهوم لشخص يريد استيعاب الفكرة بوضوح، بعيداً عن الفصحى الثقيلة أو الجفاف الأكاديمي. "
            "ممنوع نهائياً ذكر كلمات مثل: المقطع الأول، المقطع الثاني، المقطع الثالث، الشريحة، السلايد، أو الإشارة إلى بنية العرض. "
            "ابدأ مباشرة بشرح الفكرة ومثال عملي مبسط، مع الإبقاء على المصطلحات التقنية بالإنجليزية وشرح معناها ببساطة."
            if is_ar
            else "Write the explanation naturally, clearly, and conversationally for someone learning the concept from scratch. "
            "Never mention 'part 1', 'part 2', 'section', 'slide', or presentation structure. "
            "Explain the idea directly with clear, intuitive examples and accurate networking terms."
        )
        prompt = (
            f"{SCRIPT_SYSTEM_PROMPT}\n"
            f"اللغة المطلوبة: {lang_rule}\n"
            f"الموضوع المطلوب: {topic}\n"
            f"عدد المقاطع المطلوبة: {target_n} مقاطع تبدأ بمقدمة واضحة، ثم شرح وآلية وأمثلة، وتنتهي بخاتمة ممتازة.\n"
            "أعد مخرجات JSON صريحة فقط (بدون ```json) بالشكل التالي:\n"
            '{"title": "...", "lang": "' + ("ar" if is_ar else "en") + '", "slides": ['
            '{"segment_label": "المقطع 1 - مقدمة", "heading": "...", "bullets": ["...", "...", "..."], "narration": "..."}'
            "]}\n"
            f"المادة المرجعية إن وجدت:\n{(context or '')[:2500]}"
        )
        try:
            client = genai.Client(api_key=api_key)
            cfg = genai_types.GenerateContentConfig(temperature=0.3) if genai_types else None
            resp = client.models.generate_content(model=model_name, contents=prompt, config=cfg)
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", (resp.text or "").strip()).strip()
            parsed = json.loads(raw)
            raw_slides = parsed.get("slides") if isinstance(parsed, dict) else parsed
            if isinstance(raw_slides, list) and len(raw_slides) >= 2:
                out: List[dict[str, Any]] = []
                for i, item in enumerate(raw_slides[:target_n], start=1):
                    if not isinstance(item, dict):
                        continue
                    seg_lbl = _sanitize_text(str(item.get("segment_label") or (f"المقطع {i}" if is_ar else f"Segment {i}")))
                    heading = _sanitize_text(str(item.get("heading") or item.get("title") or topic))
                    bullets = [_sanitize_text(str(b)) for b in (item.get("bullets") or []) if _sanitize_text(str(b))][:4]
                    narration = _sanitize_text(str(item.get("narration") or " ".join(bullets) or heading))
                    if heading and narration:
                        out.append({
                            "segment_label": seg_lbl,
                            "heading": heading,
                            "bullets": bullets,
                            "narration": narration,
                        })
                if len(out) >= 2:
                    return out
        except Exception:
            pass

    return _topic_specific_slides(topic, is_ar, target_n)


def _render_slide_png(out_png: Path, topic: str, slide: dict[str, Any], idx: int, total: int) -> None:
    w, h = 1024, 576
    img = Image.new("RGB", (w, h), (15, 23, 42))
    draw = ImageDraw.Draw(img)

    draw.rectangle([0, 0, w, 6], fill=(16, 185, 129))
    draw.rounded_rectangle([24, 16, w - 24, h - 16], radius=14, fill=(24, 35, 56), outline=(51, 65, 85), width=2)

    seg_lbl = _sanitize_text(str(slide.get("segment_label") or f"المقطع {idx}"))
    _draw_line(draw, (48, 30), f"net.AI  |  {seg_lbl}  |  {_sanitize_text(topic)[:42]}", 15, (52, 211, 153), bold=True)
    draw.rounded_rectangle([w - 155, 24, w - 48, 52], radius=7, fill=(30, 41, 59), outline=(100, 116, 139), width=1)
    _draw_line(draw, (w - 140, 30), f"{idx} / {total}", 14, (241, 245, 249), bold=True)

    y = 68
    for line in _wrap_lines(draw, slide.get("heading") or slide.get("title") or topic, 24, w - 110, bold=True)[:2]:
        _draw_line(draw, (48, y), line, 24, (248, 250, 252), bold=True)
        y += 32

    y += 8
    draw.line([(48, y), (w - 48, y)], fill=(51, 65, 85), width=1)
    y += 16

    for b in (slide.get("bullets") or [])[:4]:
        clean_b = _sanitize_text(b)
        if "|" in clean_b:
            cols = [c.strip() for c in clean_b.split("|") if c.strip()][:3]
            draw.rounded_rectangle([48, y, w - 48, y + 34], radius=6, fill=(30, 41, 59), outline=(71, 85, 105), width=1)
            col_x = 60
            step_w = (w - 120) // max(1, len(cols))
            for col in cols:
                _draw_line(draw, (col_x, y + 7), col[:34], 15, (226, 232, 240), bold=True)
                col_x += step_w
            y += 40
        else:
            for line in _wrap_lines(draw, f"- {clean_b}", 18, w - 120, bold=False)[:2]:
                if y > h - 135:
                    break
                _draw_line(draw, (56, y), line, 18, (226, 232, 240), bold=False)
                y += 26
            y += 6

    draw.rounded_rectangle([48, h - 116, w - 48, h - 30], radius=10, fill=(15, 23, 42), outline=(52, 211, 153), width=1)
    cap_y = h - 104
    for line in _wrap_lines(draw, slide.get("narration") or "", 14, w - 120, bold=False)[:3]:
        _draw_line(draw, (62, cap_y), line, 14, (203, 213, 225), bold=False)
        cap_y += 22

    img.save(out_png, format="PNG", optimize=True)


async def _synth_slide_audio(narration: str, out_mp3: Path, is_ar: bool, tmp_dir: Path) -> None:
    ar_voice = os.environ.get("EDGE_TTS_AR_VOICE") or "ar-EG-SalmaNeural"
    en_voice = os.environ.get("EDGE_TTS_EN_VOICE") or "en-US-AndrewNeural"
    clean = _sanitize_text(narration)
    if not clean:
        clean = "شرح مبسّط للموضوع." if is_ar else "Clear overview of the topic."

    chosen_voice = en_voice
    rate = "-4%" if is_ar else "-10%"
    for voice_try in [en_voice, "en-US-JennyNeural", "en-GB-RyanNeural"]:
        try:
            comm = edge_tts.Communicate(text=clean, voice=voice_try, rate=rate)
            await asyncio.wait_for(comm.save(str(out_mp3)), timeout=35.0)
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
                "veryfast",
                "-crf",
                "22",
                "-pix_fmt",
                "yuv420p",
                "-r",
                "24",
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
                "libx264",
                "-crf",
                "22",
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

async def _generate_video_to_cache(topic: str, lang: str, context: str, out_mp4: Path) -> None:
    slides = await asyncio.to_thread(_build_slides, topic, lang, context)
    is_ar = _has_arabic(topic) or _has_arabic(context) or (lang or "").lower().startswith("ar")
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        ts_parts: List[Path] = []
        total = len(slides)
        for idx, slide in enumerate(slides, start=1):
            png_p = tmp_dir / f"slide_{idx:02d}.png"
            mp3_p = tmp_dir / f"slide_{idx:02d}.mp3"
            ts_p = tmp_dir / f"slide_{idx:02d}.ts"
            await asyncio.to_thread(_render_slide_png, png_p, topic, slide, idx, total)
            await _synth_slide_audio(slide.get("narration") or "", mp3_p, is_ar, tmp_dir)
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
        try:
            if not cache_path.exists():
                await _generate_video_to_cache(job["topic"], job["lang"], job["context"], cache_path)
            job["status"] = "completed"
            job["download_url"] = f"/video/file/{job['cache_key']}"
            job["subtitles_ar"] = [s.get("translation_ar", "") for s in slides if s.get("translation_ar")]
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
    model_name = (os.environ.get("GROQ_MERMAID_MODEL") or os.environ.get("GROQ_MODEL") or "llama-3.3-70b-versatile").strip()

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
    prompt: str = Field(default="", max_length=8000)
    message: str = Field(default="", max_length=8000)
    question: str = Field(default="", max_length=8000)
    history: list[dict[str, Any]] = Field(default_factory=list)
    lang: str = Field(default="ar")


def _call_groq_chat(messages: list[dict[str, str]], temperature: float = 0.2) -> str:
    groq_key = (os.environ.get("Groq_API_KEY") or os.environ.get("GROQ_API_KEY") or "").strip()
    if not groq_key:
        raise RuntimeError("Groq_API_KEY is missing in environment.")
    model_name = (os.environ.get("GROQ_CHAT_MODEL") or os.environ.get("GROQ_MODEL") or "llama-3.3-70b-versatile").strip()

    body = json.dumps({
        "model": model_name,
        "temperature": temperature,
        "messages": messages,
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
        with urllib.request.urlopen(req, timeout=35) as resp:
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
        raise RuntimeError("Empty response from Groq.")
    return content


@app.post("/ask")
async def ask_chat_endpoint(req: _AskChatReq) -> dict[str, Any]:
    user_q = (req.prompt or req.message or req.question or "").strip()
    if not user_q:
        raise HTTPException(status_code=400, detail="Empty prompt.")

    low_q = user_q.lower()
    explicit_diagram = any(k in low_q for k in ("مخطط", "ارسم", "رسم", "diagram", "mermaid", "draw", "chart", "topology"))
    direct_solve = any(k in low_q for k in ("حل لي", "حلها", "اعطني الحل", "الجواب النهائي", "solve directly", "give me the final answer"))

    sys_prompt = (
        "You are net.AI, a teaching assistant strictly for Computer Networks (NES 312).\n"
        "- If the user asks for a direct solution, answer clearly and accurately with exact numbers, IPs, CIDR/masks, and calculations.\n"
        "- Otherwise, use a helpful Socratic guiding style (1-2 focused guiding questions/steps) without giving away the entire answer immediately.\n"
        "- Include a ```mermaid ... ``` diagram ONLY when explicitly requested OR when a real network diagram (like TCP 3-way handshake, "
        "subnetting/IP path, routing, or protocol flow) genuinely clarifies the NES 312 explanation. Never add diagrams to every message.\n"
        "- When including numbers, IPs, subnets, ports, or Seq/Ack values from the user's question, preserve every number and IP accurately."
    )

    msgs: list[dict[str, str]] = [{"role": "system", "content": sys_prompt}]
    for item in (req.history or [])[-8:]:
        role = str(item.get("role") or "").strip().lower()
        txt = str(item.get("content") or item.get("text") or "").strip()
        if txt and role in ("user", "assistant"):
            msgs.append({"role": role, "content": txt[:2000]})

    mode_note = "User requested direct answer." if direct_solve else "Use Socratic guidance unless direct answer requested."
    diag_note = "User explicitly requested a diagram." if explicit_diagram else "Include a ```mermaid ... ``` block ONLY if genuinely helpful for NES 312."
    msgs.append({"role": "user", "content": f"{user_q}\n\n[{mode_note} {diag_note}]"})

    try:
        reply_text = await asyncio.to_thread(_call_groq_chat, msgs, 0.15)
        return {"reply": reply_text, "response": reply_text, "answer": reply_text}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))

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

@app.post("/quiz")
@app.post("/generate-quiz")
@app.post("/quiz/generate")
@app.post("/generate_quiz")
async def generate_quiz_endpoint(payload: dict[str, Any] = _Body(default={})) -> dict[str, Any]:
    count = int(payload.get("count") or 5)
    count = max(1, min(count, 30))
    difficulty = str(payload.get("difficulty") or "medium").lower()
    q_type = str(payload.get("question_type") or "mixed").lower()
    lang = str(payload.get("lang") or "en").lower()
    is_ar = lang.startswith("ar")

    chapters_raw = payload.get("chapters")
    allowed_chapters: set[int] | None = None
    if isinstance(chapters_raw, list) and chapters_raw:
        parsed = {int(x) for x in chapters_raw if str(x).isdigit()}
        if parsed:
            allowed_chapters = parsed

    questions: list[dict[str, Any]] = []
    cache_file = Path(__file__).resolve().parent / "quiz_bank_cache.json"
    if cache_file.exists():
        try:
            import json as _json
            raw_bank = _json.loads(cache_file.read_text(encoding="utf-8"))
            pool = raw_bank.get("questions", raw_bank) if isinstance(raw_bank, dict) else (raw_bank if isinstance(raw_bank, list) else [])
            for item in pool:
                if not isinstance(item, dict):
                    continue
                ch = item.get("chapter")
                if allowed_chapters is not None and ch is not None:
                    try:
                        if int(ch) not in allowed_chapters:
                            continue
                    except Exception:
                        pass
                item_type = str(item.get("type") or "mcq").lower()
                if q_type == "mcq" and item_type != "mcq":
                    continue
                if q_type == "solve" and item_type == "mcq":
                    continue
                questions.append(item)
                if len(questions) >= count:
                    break
        except Exception:
            pass

    fallback_topics = [
        ("TCP vs UDP", ["Connection-oriented & reliable", "Connectionless & lower overhead", "Uses MAC addresses only", "Works only at Layer 2"], "Connection-oriented & reliable", "TCP provides reliability, ordering, and flow control whereas UDP prioritizes low latency."),
        ("Subnetting / CIDR", ["Divides a network into smaller logical subnets", "Encrypts packets at Layer 7", "Translates domain names to IP", "Replaces ARP"], "Divides a network into smaller logical subnets", "Subnetting partitions IP address space efficiently across network segments."),
        ("DNS Resolution", ["Maps domain names to IP addresses", "Assigns physical Ethernet addresses", "Establishes TCP handshakes", "Monitors link congestion"], "Maps domain names to IP addresses", "DNS resolves human-readable hostnames into IP addresses."),
        ("Routing & TTL", ["Prevents infinite routing loops", "Increases bandwidth capacity", "Compresses HTTP headers", "Authenticates TLS certificates"], "Prevents infinite routing loops", "TTL is decremented at each hop and packets with TTL 0 are discarded."),
        ("ARP Protocol", ["Resolves an IPv4 address to a MAC address", "Routes packets across autonomous systems", "Provides reliable byte streams", "Allocates dynamic IPv6 prefixes"], "Resolves an IPv4 address to a MAC address", "ARP maps known IPv4 addresses to link-layer MAC addresses on a local subnet."),
    ]

    idx = 0
    while len(questions) < count:
        t_title, opts, ans, exp = fallback_topics[idx % len(fallback_topics)]
        if is_ar:
            questions.append({
                "id": len(questions) + 1,
                "type": "mcq",
                "difficulty": difficulty,
                "question": f"سؤال {len(questions) + 1} في شبكات الحاسوب ({t_title} — مستوى {difficulty}): ما الوظيفة الأساسية لهذا المفهوم؟",
                "options": opts,
                "answer": ans,
                "explanation": exp,
            })
        else:
            questions.append({
                "id": len(questions) + 1,
                "type": "mcq",
                "difficulty": difficulty,
                "question": f"Computer Networks Q{len(questions) + 1} ({t_title}, {difficulty}): Which statement best describes this concept?",
                "options": opts,
                "answer": ans,
                "explanation": exp,
            })
        idx += 1

    return {"questions": questions[:count]}
