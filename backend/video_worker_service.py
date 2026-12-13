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


class VideoRequest(BaseModel):
    topic: str
    lang: str = "ar"
    context: str = ""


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
        "dns", "dhcp", "osi", "arp", "nat", "ttl"
    ]
    score = sum(1 for m in heavy_markers if m in t) + (1 if len(t.split()) >= 4 else 0)
    if score >= 3:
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


def _topic_specific_slides(topic: str, lang_norm: str, target_n: int) -> List[dict[str, Any]]:
    t_low = (topic or "").lower()
    is_ttl = "ttl" in t_low or "time to live" in t_low or "عمر الحزمة" in t_low

    if is_ttl:
        if lang_norm == "ar":
            slides = [
                {
                    "title": "ما هو TTL في شبكات الحاسوب؟",
                    "summary": "اختصار لـ Time To Live، وهو عداد يحدد أقصى عدد من القفزات (Hops) أو المدة المسموح للحزمة بالبقاء في الشبكة.",
                    "bullets": [
                        "الهدف الأساسي: منع الحزم التائهة من الدوران إلى الأبد في حلقات توجيه (Routing Loops)",
                        "أين يوجد: حقل داخل ترويسة الحزمة (IP Header / DNS Record)",
                        "القيمة الافتراضية: غالباً 64 في Linux و 128 في Windows",
                    ],
                    "narration": "مصطلح TTL يعني Time To Live، وهو عداد يحدد عمر الحزمة أو عدد الراوترات التي يمكن أن تمر بها قبل إسقاطها. الهدف الرئيسي منه هو منع الحزم من الدوران بلا نهاية في الشبكة عند حدوث خطأ في التوجيه.",
                },
                {
                    "title": "كيف يعمل عداد TTL خطوة بخطوة؟",
                    "summary": "يتناقص قيمة TTL بمقدار واحد عند كل راوتر تمر به الحزمة حتى تصل إلى الوجهة أو تصبح صفراً.",
                    "bullets": [
                        "1. يضبط المرسل قيمة ابتدائية مثل 64 أو 128",
                        "2. كل راوتر يمرر الحزمة يطرح 1 من قيمة TTL ويعيد حساب Checksum",
                        "3. إذا وصل TTL إلى 0 قبل الوصول، يسقط الراوتر الحزمة ويرسل Time Exceeded",
                    ],
                    "narration": "عند إرسال الحزمة، يضع الجهاز المرسل قيمة ابتدائية مثل 64 أو 128. وفي كل مرة تمر الحزمة براوتر جديد، يطرح الراوتر واحداً من هذه القيمة. وإذا وصلت إلى الصفر قبل الوصول للهدف، يتم إسقاط الحزمة وإرسال إشعار بأن الوقت أو عدد القفزات انتهى.",
                },
                {
                    "title": "مقارنة سريعة: القيم والرسائل المرتبطة بـ TTL",
                    "summary": "فروقات عملية تفيدك في تشخيص الشبكة وفهم سلوك الأدوات مثل ping و traceroute.",
                    "bullets": [
                        "نظام التشغيل | القيمة الابتدائية الشائعة | الدلالة",
                        "Linux / macOS | TTL = 64 | عدد قفزات متوسط قياسي",
                        "Windows | TTL = 128 | قيمة افتراضية أعلى في ويندوز",
                    ],
                    "narration": "عملياً، تساعدك قيمة TTL في أمر ping على تقدير عدد القفزات التي قطعتها الحزمة، كما تعتمد أداة traceroute على إسقاط الحزم عند انتهاء TTL لمعرفة مسار الشبكة.",
                },
                {
                    "title": "الخلاصة ونقاط المراجعة السريعة",
                    "summary": "ملخص مركز لأهم ما يجب تذكره عن TTL في مادة الشبكات.",
                    "bullets": [
                        "يحمي الشبكة من الازدحام الناتج عن حلقات التوجيه غير المنتهية",
                        "ينقص بمقدار 1 عند كل راوتر وليس عند كل كابل فقط",
                        "في DNS يحدد مدة بقاء السجل في الكاش قبل إعادة الاستعلام",
                    ],
                    "narration": "باختصار، TTL أداة أمان واستقرار أساسية في الشبكات: يمنع دوران الحزم للأبد، وينقص عند كل راوتر، ويساعد في تتبع المسار وفهم الكاش.",
                },
            ]
            return slides[:target_n]

    if lang_norm == "ar":
        slides = [
            {
                "title": f"مقدمة شاملة: {topic}",
                "summary": f"شرح واضح ومباشر لمفهوم {topic} وأهميته في شبكات الحاسوب.",
                "bullets": [
                    "التعريف: ما هو المفهوم وما المشكلة التي يعالجها؟",
                    "الموقع: أين يعمل ضمن طبقات وبروتوكولات الشبكة؟",
                    "الأهمية: لماذا يحتاجه المهندس والمطور في الشبكات؟",
                ],
                "narration": f"نبدأ بشرح واضح ومفصل لموضوع {topic}. سنتعرف على فكرته الأساسية، وكيف يعمل في الشبكة، وأبرز النقاط التي تميزه.",
            },
            {
                "title": "آلية العمل والتفاصيل الأساسية",
                "summary": "خطوات واضحة توضح كيف يتم التعامل مع البيانات أو الطلبات.",
                "bullets": [
                    "المرحلة الأولى: تجهيز الرسالة أو البيانات وتحديد العناوين والخصائص",
                    "المرحلة الثانية: انتقالها عبر المسار أو البروتوكول المسؤول",
                    "المرحلة الثالثة: الاستقبال والتحقق والمعالجة في الطرف المقابل",
                ],
                "narration": "في آلية العمل، تمر البيانات بمراحل واضحة ومرتبة من لحظة إنشائها وحتى وصولها ومعالجتها في الوجهة الصحيحة.",
            },
            {
                "title": "مقارنة ونقاط عملية مهمة",
                "summary": "مقارنة منظمة توضح الجوانب العملية والاعتبارات المهمة أثناء التطبيق.",
                "bullets": [
                    "الجانب | الميزة الأساسية | ملاحظة عملية",
                    "الموثوقية والأداء | توازن واضح حسب طبيعة الحركة | يختلف باختلاف الحمل",
                    "الاستخدام الشائع | يظهر في سيناريوهات الشبكات الواقعية | راجع الشروط والحالات",
                ],
                "narration": "عند مقارنة الحالات أو التطبيقات المرتبطة بالموضوع، انتبه دائماً للفروق الجوهرية وكيف تؤثر على الأداء والموثوقية.",
            },
            {
                "title": "ملخص سريع للمراجعة",
                "summary": "أهم النقاط التي يُنصح بتثبيتها قبل الامتحان أو التطبيق العملي.",
                "bullets": [
                    "اربط المفهوم بدوره الحقيقي داخل حزم البيانات أو الطبقات",
                    "ميّز بين الوظيفة الأساسية والتفاصيل الإضافية",
                    "اختبر فهمك عبر أمثلة وأسئلة عملية قصيرة",
                ],
                "narration": "في الختام، ربط هذه النقاط ببعضها يجعل فهم الموضوع أسرع وتذكره أسهل وقت المراجعة.",
            },
        ]
        return slides[:target_n]

    slides_en = [
        {
            "title": f"Clear Guide: {topic}",
            "summary": f"A structured explanation of {topic} and how it operates in computer networks.",
            "bullets": [
                "Core concept: what it is and what network problem it solves",
                "Where it fits: its role across protocols and network layers",
                "Why it matters: practical impact on reliability and performance",
            ],
            "narration": f"Let us go through a clear and structured explanation of {topic}, covering how it works and why it is important in networking.",
        },
        {
            "title": "How It Works Step by Step",
            "summary": "How traffic, state, or messages are handled from source to destination.",
            "bullets": [
                "Step 1: prepare data, headers, or control fields at the sender",
                "Step 2: forward or process along the network path",
                "Step 3: receive, validate, and deliver at the destination",
            ],
            "narration": "Step by step, packets or messages move through defined stages so each node knows how to handle them accurately.",
        },
        {
            "title": "Key Comparison & Practical Notes",
            "summary": "Organized points highlighting key trade-offs and real-world behavior.",
            "bullets": [
                "Aspect | Key Behavior | Practical Note",
                "Speed vs Reliability | Clear design trade-off | Depends on traffic type",
                "Troubleshooting | Inspect headers, flow, and timing | Useful for diagnostics",
            ],
            "narration": "When comparing behaviors or trade-offs, focus on how each choice affects latency, reliability, and overhead.",
        },
        {
            "title": "Key Takeaways for Review",
            "summary": "Concise wrap-up points for quick study and exam prep.",
            "bullets": [
                "Keep the primary purpose clear in your own words",
                "Connect theory to concrete packet or protocol examples",
                "Review common edge cases and misconceptions",
            ],
            "narration": "To wrap up, keeping the core mechanism and practical trade-offs clear makes reviewing much more effective.",
        },
    ]
    return slides_en[:target_n]


def _build_slides(topic: str, lang: str, context: str) -> List[dict[str, Any]]:
    lang_norm = "ar" if (lang or "").lower().startswith("ar") else "en"
    target_n = _target_slide_count(topic)
    api_key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    model_name = (os.environ.get("GEMINI_MODEL") or "gemini-2.5-flash").strip()

    if api_key and genai is not None:
        prompt = (
            "You are a clear, thorough Computer Networks instructor.\n"
            f"Topic: {topic}\n"
            f"Language: {'Arabic (clear, organized, natural tone with clear technical terms)' if lang_norm == 'ar' else 'English (clear, organized, natural tone)'}\n"
            f"Create exactly {target_n} well-structured slides matched to the topic's weight (no weird symbols).\n"
            "Each slide object must have:\n"
            "- title: clear slide title\n"
            "- summary: 1-2 clear sentences\n"
            "- bullets: list of 3 clear bullet points (or 'Col1 | Col2 | Col3' for clean comparison rows)\n"
            "- narration: thorough spoken explanation (3-4 clear sentences, around 45-65 words) explaining the slide naturally.\n"
            "Return strictly valid JSON list without markdown fences.\n"
            f"Context:\n{(context or '')[:2500]}"
        )
        try:
            client = genai.Client(api_key=api_key)
            cfg = genai_types.GenerateContentConfig(temperature=0.35) if genai_types else None
            resp = client.models.generate_content(model=model_name, contents=prompt, config=cfg)
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", (resp.text or "").strip()).strip()
            parsed = json.loads(raw)
            if isinstance(parsed, list) and len(parsed) >= 2:
                out: List[dict[str, Any]] = []
                for item in parsed[:target_n]:
                    if not isinstance(item, dict):
                        continue
                    title = _sanitize_text(str(item.get("title") or topic))
                    summary = _sanitize_text(str(item.get("summary") or ""))
                    bullets = [_sanitize_text(str(b)) for b in (item.get("bullets") or []) if _sanitize_text(str(b))][:4]
                    narration = _sanitize_text(str(item.get("narration") or summary or " ".join(bullets) or title))
                    if title and narration:
                        out.append({"title": title, "summary": summary, "bullets": bullets, "narration": narration})
                if len(out) >= 2:
                    return out
        except Exception:
            pass

    return _topic_specific_slides(topic, lang_norm, target_n)


def _render_slide_png(out_png: Path, topic: str, slide: dict[str, Any], idx: int, total: int) -> None:
    w, h = 1024, 576
    img = Image.new("RGB", (w, h), (15, 23, 42))
    draw = ImageDraw.Draw(img)

    draw.rectangle([0, 0, w, 6], fill=(16, 185, 129))
    draw.rounded_rectangle([24, 16, w - 24, h - 16], radius=14, fill=(24, 35, 56), outline=(51, 65, 85), width=2)

    _draw_line(draw, (48, 30), f"net.AI  |  {_sanitize_text(topic)[:55]}", 15, (52, 211, 153), bold=True)
    draw.rounded_rectangle([w - 155, 24, w - 48, 52], radius=7, fill=(30, 41, 59), outline=(100, 116, 139), width=1)
    _draw_line(draw, (w - 140, 30), f"{idx} / {total}", 14, (241, 245, 249), bold=True)

    y = 66
    for line in _wrap_lines(draw, slide.get("title") or topic, 24, w - 110, bold=True)[:2]:
        _draw_line(draw, (48, y), line, 24, (248, 250, 252), bold=True)
        y += 30

    summary = _sanitize_text(slide.get("summary") or "")
    if summary:
        y += 4
        for line in _wrap_lines(draw, summary, 16, w - 110, bold=False)[:2]:
            _draw_line(draw, (48, y), line, 16, (148, 163, 184), bold=False)
            y += 23

    y += 8
    draw.line([(48, y), (w - 48, y)], fill=(51, 65, 85), width=1)
    y += 14

    for b in (slide.get("bullets") or [])[:4]:
        clean_b = _sanitize_text(b)
        if "|" in clean_b:
            cols = [c.strip() for c in clean_b.split("|") if c.strip()][:3]
            draw.rounded_rectangle([48, y, w - 48, y + 32], radius=6, fill=(30, 41, 59), outline=(71, 85, 105), width=1)
            col_x = 60
            step_w = (w - 120) // max(1, len(cols))
            for col in cols:
                _draw_line(draw, (col_x, y + 6), col[:34], 14, (226, 232, 240), bold=True)
                col_x += step_w
            y += 38
        else:
            for line in _wrap_lines(draw, f"- {clean_b}", 17, w - 120, bold=False)[:2]:
                if y > h - 132:
                    break
                _draw_line(draw, (56, y), line, 17, (226, 232, 240), bold=False)
                y += 25
            y += 5

    draw.rounded_rectangle([48, h - 114, w - 48, h - 30], radius=10, fill=(15, 23, 42), outline=(52, 211, 153), width=1)
    cap_y = h - 102
    for line in _wrap_lines(draw, slide.get("narration") or "", 14, w - 120, bold=False)[:3]:
        _draw_line(draw, (62, cap_y), line, 14, (203, 213, 225), bold=False)
        cap_y += 21

    img.save(out_png, format="PNG", optimize=True)


async def _synth_slide_audio(narration: str, out_mp3: Path, lang_norm: str, tmp_dir: Path) -> None:
    ar_voice = os.environ.get("EDGE_TTS_AR_VOICE") or "ar-SA-HamedNeural"
    en_voice = os.environ.get("EDGE_TTS_EN_VOICE") or "en-US-AndrewNeural"
    clean = _sanitize_text(narration)
    if not clean:
        clean = "شرح مبسّط للموضوع." if lang_norm == "ar" else "Clear overview of the topic."

    chosen_voice = ar_voice if lang_norm == "ar" else en_voice
    rate = "+0%" if lang_norm == "ar" else "-10%"
    for voice_try in [chosen_voice, "en-US-AriaNeural" if lang_norm == "en" else "ar-EG-SalmaNeural"]:
        try:
            comm = edge_tts.Communicate(text=clean, voice=voice_try, rate=rate)
            await asyncio.wait_for(comm.save(str(out_mp3)), timeout=30.0)
            if out_mp3.exists() and out_mp3.stat().st_size > 1024:
                return
        except Exception:
            continue

    fallback_sec = max(6.0, min(14.0, len(clean.split()) * 0.45))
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
    lang_norm = "ar" if (lang or "").lower().startswith("ar") else "en"
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        ts_parts: List[Path] = []
        total = len(slides)
        for idx, slide in enumerate(slides, start=1):
            png_p = tmp_dir / f"slide_{idx:02d}.png"
            mp3_p = tmp_dir / f"slide_{idx:02d}.mp3"
            ts_p = tmp_dir / f"slide_{idx:02d}.ts"
            await asyncio.to_thread(_render_slide_png, png_p, topic, slide, idx, total)
            await _synth_slide_audio(slide.get("narration") or "", mp3_p, lang_norm, tmp_dir)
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
