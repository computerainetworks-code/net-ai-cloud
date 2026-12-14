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
from pydantic import BaseModel

try:
    from google import genai
    from google.genai import types as genai_types
except Exception:
    genai = None  # type: ignore
    genai_types = None  # type: ignore

app = FastAPI(title="net.AI Dedicated Video Worker")

CACHE_DIR = Path(os.environ.get("VIDEO_CACHE_DIR", "/tmp/net_ai_video_cache"))
CACHE_DIR.mkdir(parents=True, exist_ok=True)
SERVICE_SECRET = (os.environ.get("VIDEO_SERVICE_SECRET") or "").strip()

JOBS: Dict[str, Dict[str, Any]] = {}
JOB_QUEUE: asyncio.Queue[str] = asyncio.Queue()
FFMPEG_LOCK = asyncio.Lock()
WORKER_TASK: Optional[asyncio.Task[None]] = None

SCRIPT_SYSTEM_PROMPT = """أنت مساعد أكاديمي متخصص في صياغة سكربتات شرح تعليمية عالية الجودة ومهيأة للتوليد الآلي للفيديو محلياً باستخدام مكتبات جاهزة (مثل TTS ومكتبات إنشاء الشرائح/الفيديو).

التزم بالقواعد التالية بدقة صارمة:
1. الالتزام الصارم بالمادة المطلوبة: اعتمد في الشرح على المادة العلمية/المنهج المطلوب فقط، ولا تخرج عنها أو تضف معلومات خارج نطاقها. إذا لم يكن للسؤال إجابة ضمن المادة المحددة أو كانت المعلومة غير موجودة فيها، وضح ذلك بوضوح دون اختلاق معلومات.
2. قوة الشرح وشموليته: قدم شرحاً قوياً، وافياً، ومتسلسلاً منطقياً يغطي الفكرة الأساسية، والآلية أو الخطوات، والأمثلة إن وجدت داخل المادة، مع الحفاظ على دقة المصطلحات والوضوح.
3. قاعدة اللغة والمصطلحات: إذا احتوى السؤال على أي جزء باللغة العربية، فاكتب السكربت كاملاً باللغة العربية. أبقِ المصطلحات التقنية أو العلمية بالإنجليزية كما هي، متبوعة بترجمتها العربية وشرح مبسط وواضح لها.
4. جاهزية السكربت لتوليد الفيديو محلياً: قسّم السكربت إلى مقاطع/شرائح مرقمة (المقطع 1، المقطع 2...) بحيث يحتوي كل مقطع على:
   - narration (النص المنطوق): جمل واضحة، مترابطة، وسهلة النطق لمحركات TTS، مع تجنب الرموز الخاصة غير المقروءة أو الإيموجي أو الاختصارات الغامضة التي تربك النطق.
   - heading و bullets (المحتوى المرئي / نص الشريحة): نقاط مختصرة ومباشرة مناسبة للعرض على الشاشة."""


class VideoRequest(BaseModel):
    topic: str
    lang: str = "ar"
    context: str = ""


def _normalize_key(topic: str, lang: str) -> str:
    clean_topic = re.sub(r"\s+", " ", (topic or "").strip().lower())
    clean_lang = "ar" if (lang or "").lower().startswith("ar") else "en"
    raw = f"{clean_lang}::{clean_topic}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _has_arabic(text: str) -> bool:
    return bool(re.search(r"[\u0600-\u06FF]", text or ""))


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
    if score >= 1:
        return 4
    return 3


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
    t_low = (topic or "").lower()
    is_ttl = "ttl" in t_low or "time to live" in t_low or "عمر الحزمة" in t_low

    if is_ttl and is_ar:
        slides = [
            {
                "segment_label": "المقطع 1",
                "heading": "المقطع 1: مفهوم Time To Live (TTL - عمر الحزمة)",
                "bullets": [
                    "Time To Live (TTL - عمر الحزمة): عداد يحدد أقصى عدد قفزات أو مدة بقاء الحزمة",
                    "Routing Loops (حلقات التوجيه): يمنع الحزم من الدوران بلا نهاية في الشبكة",
                    "IP Header (ترويسة الحزمة) و DNS Record (سجل نظام أسماء النطاقات)",
                ],
                "narration": "المقطع الأول. في شبكات الحاسوب، مصطلح Time To Live أو عمر الحزمة هو عداد يحدد أقصى عدد من القفزات عبر الموجهات أو مدة بقاء البيانات قبل إسقاطها. الفكرة الأساسية هنا هي منع حلقات التوجيه غير المنتهية التي قد تستهلك موارد الشبكة عند حدوث خطأ في المسار.",
            },
            {
                "segment_label": "المقطع 2",
                "heading": "المقطع 2: آلية عمل TTL خطوة بخطوة",
                "bullets": [
                    "المرسل يحدد قيمة ابتدائية مثل 64 أو 128",
                    "كل Router (موجه) يطرح 1 من TTL عند تمرير الحزمة",
                    "إذا وصل TTL إلى صفر، يُسقط الموجه الحزمة ويرسل Time Exceeded (انقضاء الوقت)",
                ],
                "narration": "المقطع الثاني. عند إرسال الحزمة من الجهاز المصدر، يتم ضبط قيمة ابتدائية مثل 64 أو 128. وفي كل مرة يستقبل فيها موجه هذه الحزمة ليوجهها نحو الوجهة، يطرح واحداً من قيمة TTL. وإذا وصلت القيمة إلى الصفر قبل بلوغ الوجهة، يسقط الموجه الحزمة ويرسل رسالة Time Exceeded أو انقضاء الوقت.",
            },
            {
                "segment_label": "المقطع 3",
                "heading": "المقطع 3: أمثلة عملية وقيم شائعة",
                "bullets": [
                    "النظام | القيمة الابتدائية | الاستخدام العملي",
                    "Linux و macOS | TTL = 64 | تقدير عدد القفزات في أمر ping",
                    "Windows | TTL = 128 | تتبع المسار عبر traceroute",
                ],
                "narration": "المقطع الثالث. كمثال عملي، تختلف القيمة الابتدائية لـ TTL باختلاف أنظمة التشغيل، حيث يبدأ Linux غالباً عند 64 و Windows عند 128. وعند تنفيذ أمر ping يمكنك طرح القيمة الظاهرة من القيمة الابتدائية لمعرفة عدد القفزات تقريباً، بينما تعتمد أداة traceroute على انتهاء TTL لكشف مسار الشبكة.",
            },
            {
                "segment_label": "المقطع 4",
                "heading": "المقطع 4: دور TTL في DNS ونقاط المراجعة",
                "bullets": [
                    "في DNS Cache (ذاكرة التخزين المؤقت لنظام النطاقات): يحدد مدة بقاء السجل بالثواني",
                    "ينقص العداد عند كل موجه وليس لمجرد المرور في كابل مباشر",
                    "موازنة القيمة تمنع إسقاط الحزم المبكر وتسرّع اكتشاف الأعطال",
                ],
                "narration": "المقطع الرابع. يظهر مفهوم TTL أيضاً في نظام DNS حيث يحدد المدة بالثواني التي يحتفظ فيها الخادم أو الجهاز بالسجل قبل طلب تحديثه. وكخلاصة مراجعة، تذكّر أن TTL ينقص عند كل موجه ويساعد في استقرار الشبكة وتشخيص الأعطال.",
            },
        ]
        return slides[:target_n]

    if is_ar:
        slides = [
            {
                "segment_label": "المقطع 1",
                "heading": f"المقطع 1: الفكرة الأساسية لـ {topic}",
                "bullets": [
                    "التعريف والمفهوم الأساسي ودوره في شبكات الحاسوب",
                    "الموقع ضمن طبقات وبروتوكولات الشبكة",
                    "المشكلة العملية التي يعالجها أثناء نقل البيانات",
                ],
                "narration": f"المقطع الأول. نبدأ بشرح منظم لموضوع {topic}. نتعرف أولاً على الفكرة الأساسية للمفهوم، وموقعه في بنية شبكات الحاسوب، ولماذا نحتاج إليه أثناء نقل البيانات.",
            },
            {
                "segment_label": "المقطع 2",
                "heading": "المقطع 2: آلية العمل والخطوات",
                "bullets": [
                    "الخطوة الأولى: تجهيز البيانات أو الرسالة وتحديد الحقول والعناوين",
                    "الخطوة الثانية: انتقالها ومعالجتها عبر العقد أو البروتوكولات",
                    "الخطوة الثالثة: وصولها والتحقق منها في الطرف المستقبل",
                ],
                "narration": "المقطع الثاني. في آلية العمل، تمر البيانات بمراحل متسلسلة: يبدأ المصدر بتجهيزها، ثم تتولاها العقد أو البروتوكولات وفق القواعد المحددة، وأخيراً تصل إلى الوجهة وتتم معالجتها بالشكل الصحيح.",
            },
            {
                "segment_label": "المقطع 3",
                "heading": "المقطع 3: مقارنة وأمثلة تطبيقية",
                "bullets": [
                    "الجانب | السلوك الأساسي | الملاحظة التطبيقية",
                    "الأداء والموثوقية | يتحدد حسب آلية التحكم | يعتمد على طبيعة الحركة",
                    "التطبيق العملي | يظهر في سيناريوهات الشبكة الفعلية | راجع الشروط والحالات",
                ],
                "narration": "المقطع الثالث. عند مقارنة الجوانب العملية أو الحالات المرتبطة بالموضوع، نركز على الفروق الواضحة في الأداء والموثوقية وكيف يظهر ذلك في سيناريوهات الشبكات الفعلية.",
            },
            {
                "segment_label": "المقطع 4",
                "heading": "المقطع 4: الخلاصة ونقاط المراجعة",
                "bullets": [
                    "تثبيت التعريف والهدف الأساسي للمفهوم",
                    "ربط الخطوات النظرية بالأمثلة العملية",
                    "الانتباه للفروق الدقيقة في الأسئلة والاختبارات",
                ],
                "narration": "المقطع الرابع. في الختام، ربط المفهوم بآلية عمله وأمثلته التطبيقية يسهّل فهم المادة واسترجاعها بدقة وقت المراجعة.",
            },
        ]
        return slides[:target_n]

    slides_en = [
        {
            "segment_label": "Segment 1",
            "heading": f"Segment 1: Core Concept of {topic}",
            "bullets": [
                "Clear definition and purpose in computer networks",
                "Where it fits across protocols and network layers",
                "Key problem it solves during data transmission",
            ],
            "narration": f"Segment one. We begin with a structured overview of {topic}, covering its core purpose, its role in network communication, and why it matters.",
        },
        {
            "segment_label": "Segment 2",
            "heading": "Segment 2: Step-by-Step Mechanism",
            "bullets": [
                "Step 1: source prepares data, headers, or control fields",
                "Step 2: network nodes or protocols forward and process it",
                "Step 3: destination validates and delivers it cleanly",
            ],
            "narration": "Segment two. Step by step, data is prepared at the sender, forwarded or processed along the network path, and validated at the receiver.",
        },
        {
            "segment_label": "Segment 3",
            "heading": "Segment 3: Comparison & Practical Examples",
            "bullets": [
                "Aspect | Behavior | Practical Note",
                "Reliability vs Speed | Balanced by design | Depends on traffic",
                "Real Usage | Seen in network scenarios | Check constraints",
            ],
            "narration": "Segment three. Comparing key aspects and practical examples helps clarify trade-offs in reliability, speed, and real network usage.",
        },
        {
            "segment_label": "Segment 4",
            "heading": "Segment 4: Summary & Key Takeaways",
            "bullets": [
                "Keep the main definition and goal clear",
                "Connect theory to concrete network examples",
                "Review common edge cases before exams",
            ],
            "narration": "Segment four. To wrap up, keeping the core mechanism, practical examples, and trade-offs clear makes review straightforward.",
        },
    ]
    return slides_en[:target_n]


def _build_slides(topic: str, lang: str, context: str) -> List[dict[str, Any]]:
    is_ar = _has_arabic(topic) or _has_arabic(context) or (lang or "").lower().startswith("ar")
    target_n = _target_slide_count(topic)
    api_key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    model_name = (os.environ.get("GEMINI_MODEL") or "gemini-2.5-flash").strip()

    if api_key and genai is not None:
        lang_rule = (
            "السكربت كاملاً باللغة العربية، مع إبقاء المصطلحات التقنية أو العلمية بالإنجليزية كما هي متبوعة بترجمتها العربية وشرح مبسط وواضح لها."
            if is_ar
            else "Write the script clearly in English with accurate networking terminology."
        )
        prompt = (
            f"{SCRIPT_SYSTEM_PROMPT}\n"
            f"اللغة المطلوبة: {lang_rule}\n"
            f"الموضوع المطلوب: {topic}\n"
            f"عدد المقاطع المطلوبة: {target_n} مقاطع منظمة حسب ثقل الموضوع.\n"
            "أعد مخرجات JSON صريحة فقط (بدون ```json) بالشكل التالي:\n"
            '{"title": "...", "lang": "' + ("ar" if is_ar else "en") + '", "slides": ['
            '{"segment_label": "المقطع 1", "heading": "...", "bullets": ["...", "...", "..."], "narration": "..."}'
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
    _draw_line(draw, (48, 30), f"net.AI  |  {seg_lbl}  |  {_sanitize_text(topic)[:45]}", 15, (52, 211, 153), bold=True)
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
    ar_voice = os.environ.get("EDGE_TTS_AR_VOICE") or "ar-SA-HamedNeural"
    en_voice = os.environ.get("EDGE_TTS_EN_VOICE") or "en-US-AndrewNeural"
    clean = _sanitize_text(narration)
    if not clean:
        clean = "شرح مبسّط للموضوع." if is_ar else "Clear overview of the topic."

    chosen_voice = ar_voice if is_ar else en_voice
    rate = "-4%" if is_ar else "-10%"
    for voice_try in [chosen_voice, "ar-EG-SalmaNeural" if is_ar else "en-US-AriaNeural"]:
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
                "-tune",
                "stillimage",
                "-preset",
                "ultrafast",
                "-crf",
                "28",
                "-pix_fmt",
                "yuv420p",
                "-r",
                "8",
                "-c:a",
                "aac",
                "-b:a",
                "96k",
                "-shortest",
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
    if not topic:
        raise HTTPException(status_code=400, detail="Topic is required")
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
