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


def _topic_specific_slides(topic: str, lang_norm: str, target_n: int) -> List[dict[str, Any]]:
    t_low = (topic or "").lower()
    is_ttl = "ttl" in t_low or "time to live" in t_low or "عمر الحزمة" in t_low

    if is_ttl and lang_norm == "ar":
        slides = [
            {
                "heading": "ما هو TTL في شبكات الحاسوب؟",
                "bullets": [
                    "المعنى: Time To Live، عداد يحدد عمر الحزمة أو أقصى عدد قفزات (Hops)",
                    "الوظيفة: منع الحزم من الدوران للأبد في حلقات التوجيه (Routing Loops)",
                    "الوجود: حقل في ترويسة الحزمة (IP Header) وكذلك في سجلات DNS",
                ],
                "narration": "في شبكات الحاسوب، مصطلح TTL يعني Time To Live، وهو عداد يحدد أقصى عدد من الراوترات أو القفزات التي يمكن أن تمر بها الحزمة قبل التخلص منها. الهدف الأساسي منه هو حماية الشبكة من الحزم التائهة التي قد تدور إلى ما لا نهاية عند وجود خطأ في التوجيه.",
            },
            {
                "heading": "كيف يتناقص TTL أثناء انتقال الحزمة؟",
                "bullets": [
                    "المرسل يضبط قيمة ابتدائية مثل 64 أو 128",
                    "كل راوتر يمرر الحزمة يطرح 1 من TTL ويحدّث Checksum",
                    "إذا أصبح TTL صفراً قبل الوصول، يُسقط الراوتر الحزمة ويرسل Time Exceeded",
                ],
                "narration": "عندما يرسل جهاز حزمة عبر الشبكة، يضع فيها قيمة ابتدائية مثل 64 أو 128. وفي كل مرة يستقبل فيها راوتر هذه الحزمة ليوجهها، يطرح واحداً من قيمة TTL ويعيد حساب Checksum. وإذا وصلت القيمة إلى الصفر قبل الوصول للوجهة، يسقط الراوتر الحزمة ويرسل رسالة Time Exceeded للمرسل.",
            },
            {
                "heading": "قيم شائعة واستخدامات عملية في الشبكات",
                "bullets": [
                    "النظام | القيمة الابتدائية | الاستخدام التشخيصي",
                    "Linux و macOS | TTL = 64 | تقدير القفزات عبر أمر ping",
                    "Windows | TTL = 128 | تتبع المسار عبر traceroute",
                ],
                "narration": "من الناحية العملية، تختلف القيمة الابتدائية لـ TTL حسب نظام التشغيل، مثل 64 في لينكس وماك و128 في ويندوز. وعند استخدام أمر ping يمكنك طرح قيمة TTL الظاهرة من القيمة الابتدائية لمعرفة عدد القفزات تقريباً، كما تعتمد أداة traceroute على انتهاء TTL لاكتشاف مسار الحزم.",
            },
            {
                "heading": "TTL في DNS ونقاط المراجعة المهمة",
                "bullets": [
                    "في DNS: يحدد مدة بقاء السجل في الكاش بالثواني قبل إعادة الاستعلام",
                    "ينقص عند كل راوتر ولا ينقص لمجرد المرور في كابل بسيط",
                    "قيمة TTL منخفضة جداً قد تسبب إسقاط الحزم قبل وصولها للشبكات البعيدة",
                ],
                "narration": "يظهر مفهوم TTL أيضاً في نظام DNS حيث يحدد المدة التي يحتفظ فيها الخادم أو المتصفح بسجل العنوان في الكاش قبل طلب تحديثه. وتذكّر دائماً أن TTL ينقص عند كل راوتر، وأن اختيار قيمة مناسبة يوازن بين منع الحلقات ووصول الحزم للوجهات البعيدة.",
            },
        ]
        return slides[:target_n]

    if lang_norm == "ar":
        slides = [
            {
                "heading": f"مقدمة أكاديمية: {topic}",
                "bullets": [
                    "المفهوم الأساسي: تعريف دقيق للموضوع وما المشكلة التي يعالجها",
                    "الموقع المعماري: أين يظهر ضمن طبقات وبروتوكولات الشبكة",
                    "الأهمية العملية: كيف يؤثر على نقل البيانات واستقرار الشبكة",
                ],
                "narration": f"نبدأ بشرح أكاديمي واضح ومفصل لموضوع {topic}. سنتعرف على فكرته الأساسية، ومكانه في بنية الشبكات، ولماذا يعد مفهوماً مهماً في فهم عمل الشبكات.",
            },
            {
                "heading": "آلية العمل خطوة بخطوة",
                "bullets": [
                    "الخطوة 1: تجهيز البيانات أو الرسالة وتحديد الحقول والعناوين اللازمة",
                    "الخطوة 2: تمريرها عبر العقد أو البروتوكولات المسؤولة وفق القواعد",
                    "الخطوة 3: استقبالها والتحقق منها ومعالجتها في الطرف المستقبل",
                ],
                "narration": "لفهم آلية العمل بدقة، نتابع مسار البيانات خطوة بخطوة من لحظة تجهيزها عند المصدر، مروراً بعملية نقلها ومعالجتها عبر الشبكة، وحتى وصولها واستخدامها في الوجهة.",
            },
            {
                "heading": "مقارنة واضحة وحالات الاستخدام",
                "bullets": [
                    "المحور | السلوك الأساسي | الاعتبار العملي",
                    "الأداء والموثوقية | يتحدد حسب آلية التحكم | يعتمد على طبيعة التطبيق",
                    "الاستخدام | يطبّق في سيناريوهات محددة | راجع الشروط والقيود",
                ],
                "narration": "عند مقارنة الحالات أو الخيارات المرتبطة بالموضوع، نركز على الفروق الجوهرية في الأداء والموثوقية وكيفية اختيار الأنسب لكل سيناريو عملي.",
            },
            {
                "heading": "ملخص المراجعة والأسئلة الشائعة",
                "bullets": [
                    "ثبّت التعريف الأساسي والهدف الرئيسي قبل الانتقال للتفاصيل",
                    "اربط الخطوات النظرية بمثال عملي أو أداة شبكة حقيقية",
                    "انتبه للفروق الدقيقة التي غالباً ما تأتي في أسئلة الاختبارات",
                ],
                "narration": "وفي الختام، نلخص أهم النقاط التي تساعدك على استيعاب الموضوع ومراجعته بوضوح: ربط المفهوم بدوره الحقيقي في الشبكة والانتباه للتفاصيل الأساسية.",
            },
        ]
        return slides[:target_n]

    slides_en = [
        {
            "heading": f"Structured Overview: {topic}",
            "bullets": [
                "Core idea: clear definition and the problem it solves",
                "Protocol layer role: how it fits into network communication",
                "Practical impact: why it matters for performance and reliability",
            ],
            "narration": f"Let us walk through a clear, structured explanation of {topic}. We will cover what it means, how it works step by step, and its key practical considerations in computer networks.",
        },
        {
            "heading": "Step-by-Step Mechanism",
            "bullets": [
                "Step 1: sender prepares data, headers, or control information",
                "Step 2: network nodes or protocols forward and process it",
                "Step 3: receiver validates and handles the result",
            ],
            "narration": "In step-by-step operation, traffic is prepared at the source, moved through the network according to protocol rules, and validated and processed at the destination.",
        },
        {
            "heading": "Comparison & Key Trade-Offs",
            "bullets": [
                "Aspect | Core Behavior | Practical Note",
                "Reliability vs Speed | Balanced by protocol design | Depends on workload",
                "Diagnostics | Inspect headers and flow | Helps pinpoint issues",
            ],
            "narration": "When comparing trade-offs, pay attention to how design choices affect latency, reliability, and overhead under real network conditions.",
        },
        {
            "heading": "Summary & Exam Takeaways",
            "bullets": [
                "Summarize the main purpose in clear, plain words",
                "Connect concepts to real traffic and troubleshooting",
                "Watch out for common edge cases and misunderstandings",
            ],
            "narration": "To wrap up, keeping the core mechanism, trade-offs, and practical examples clear makes studying and reviewing much more effective.",
        },
    ]
    return slides_en[:target_n]


def _build_slides(topic: str, lang: str, context: str) -> List[dict[str, Any]]:
    lang_norm = "ar" if (lang or "").lower().startswith("ar") else "en"
    target_n = _target_slide_count(topic)
    api_key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    model_name = (os.environ.get("GEMINI_MODEL") or "gemini-2.5-flash").strip()

    if api_key and genai is not None:
        schema_prompt = (
            "You are an accurate, clear Computer Networks instructor.\n"
            f"Topic: {topic}\n"
            f"Language: {'Arabic (clear, academic yet easy to understand, accurate technical facts)' if lang_norm == 'ar' else 'English (clear, academic yet easy to understand, accurate technical facts)'}\n"
            f"Return a JSON object with keys: title, lang, slides.\n"
            f"Make 'slides' have {target_n} items matched to the topic's weight.\n"
            "Each item in 'slides' must have:\n"
            "- heading: clear slide title\n"
            "- bullets: 3 short clear bullet points (or 'Col1 | Col2 | Col3' for comparison tables)\n"
            "- narration: detailed spoken explanation (3-4 clear sentences, ~55-80 words) that teaches the concept accurately and completely.\n"
            "Do NOT use markdown fences or weird symbols.\n"
            f"Reference notes:\n{(context or '')[:2500]}"
        )
        try:
            client = genai.Client(api_key=api_key)
            cfg = genai_types.GenerateContentConfig(temperature=0.3) if genai_types else None
            resp = client.models.generate_content(model=model_name, contents=schema_prompt, config=cfg)
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", (resp.text or "").strip()).strip()
            parsed = json.loads(raw)
            raw_slides = parsed.get("slides") if isinstance(parsed, dict) else parsed
            if isinstance(raw_slides, list) and len(raw_slides) >= 2:
                out: List[dict[str, Any]] = []
                for item in raw_slides[:target_n]:
                    if not isinstance(item, dict):
                        continue
                    heading = _sanitize_text(str(item.get("heading") or item.get("title") or topic))
                    bullets = [_sanitize_text(str(b)) for b in (item.get("bullets") or []) if _sanitize_text(str(b))][:4]
                    narration = _sanitize_text(str(item.get("narration") or " ".join(bullets) or heading))
                    if heading and narration:
                        out.append({"heading": heading, "bullets": bullets, "narration": narration})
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

    y = 68
    for line in _wrap_lines(draw, slide.get("heading") or slide.get("title") or topic, 25, w - 110, bold=True)[:2]:
        _draw_line(draw, (48, y), line, 25, (248, 250, 252), bold=True)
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


async def _synth_slide_audio(narration: str, out_mp3: Path, lang_norm: str, tmp_dir: Path) -> None:
    ar_voice = os.environ.get("EDGE_TTS_AR_VOICE") or "ar-SA-HamedNeural"
    en_voice = os.environ.get("EDGE_TTS_EN_VOICE") or "en-US-AndrewNeural"
    clean = _sanitize_text(narration)
    if not clean:
        clean = "شرح مبسّط للموضوع." if lang_norm == "ar" else "Clear overview of the topic."

    chosen_voice = ar_voice if lang_norm == "ar" else en_voice
    rate = "-4%" if lang_norm == "ar" else "-10%"
    for voice_try in [chosen_voice, "ar-EG-SalmaNeural" if lang_norm == "ar" else "en-US-AriaNeural"]:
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
