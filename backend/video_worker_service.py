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


def _sanitize_text(text: str) -> str:
    cleaned = (text or "").replace("—", " - ").replace("–", " - ").replace("•", "-")
    cleaned = re.sub(r"\[[^\]]*\]", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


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


def _build_slides(topic: str, lang: str, context: str) -> List[dict[str, Any]]:
    lang_norm = "ar" if (lang or "").lower().startswith("ar") else "en"
    api_key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    model_name = (os.environ.get("GEMINI_MODEL") or "gemini-2.5-flash").strip()

    if api_key and genai is not None:
        prompt = (
            "You are a friendly tutor giving a clear, light overview of a Computer Networks topic.\n"
            f"Topic: {topic}\n"
            f"Language: {'Arabic (simple, natural, with brief English terms when helpful)' if lang_norm == 'ar' else 'English (simple and clear)'}\n"
            "Choose an appropriate number of slides between 4 and 6 based on the topic (4-5 for a single concept, up to 6 for a comparison).\n"
            "Focus on the big picture: what it is, how it works simply, key examples/comparison, and a quick takeaway.\n"
            "Return strictly valid JSON list (no markdown fences) of objects with keys: title, bullets (3 short points), narration (2-3 clear sentences).\n"
            f"Reference context:\n{(context or '')[:3000]}"
        )
        try:
            client = genai.Client(api_key=api_key)
            cfg = genai_types.GenerateContentConfig(temperature=0.35) if genai_types else None
            resp = client.models.generate_content(model=model_name, contents=prompt, config=cfg)
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", (resp.text or "").strip()).strip()
            parsed = json.loads(raw)
            if isinstance(parsed, list) and 3 <= len(parsed) <= 7:
                out: List[dict[str, Any]] = []
                for item in parsed[:6]:
                    if not isinstance(item, dict):
                        continue
                    title = _sanitize_text(str(item.get("title") or topic))
                    bullets = [_sanitize_text(str(b)) for b in (item.get("bullets") or []) if _sanitize_text(str(b))][:3]
                    narration = _sanitize_text(str(item.get("narration") or " ".join(bullets) or title))
                    if title and narration:
                        out.append({"title": title, "bullets": bullets, "narration": narration})
                if len(out) >= 3:
                    return out
        except Exception:
            pass

    if lang_norm == "ar":
        return [
            {
                "title": f"فكرة عامة: {topic}",
                "bullets": [
                    "ما هو المفهوم وما دوره الأساسي في الشبكات؟",
                    "كيف يربط بين الأجهزة أو التطبيقات ببساطة؟",
                    "متى نحتاجه في الاستخدام اليومي؟",
                ],
                "narration": f"خلينا ناخذ فكرة عامة وسريعة عن {topic}. الهدف هنا نفهم شو هو وكيف بيشتغل ببساطة بدون تعقيد.",
            },
            {
                "title": "كيف يعمل خطوة بخطوة",
                "bullets": [
                    "البيانات تتحرك بشكل منظم بين المرسل والمستقبل",
                    "كل جزء له وظيفة واضحة ضمن مسار الشبكة",
                    "التركيز على السهولة والوضوح قبل التفاصيل الدقيقة",
                ],
                "narration": "العملية بتبدأ لما نرسل أو نستقبل بيانات عبر الشبكة، وكل خطوة بتكمل الثانية حتى توصل الفكرة بوضوح.",
            },
            {
                "title": "مقارنة سريعة وخلاصة",
                "bullets": [
                    "نقطة القوة الأساسية في هذا الأسلوب",
                    "الفرق الجوهري مقارنة بالبدائل الأخرى",
                    "الخلاصة: اختر الأنسب حسب حاجة التطبيق",
                ],
                "narration": "وبشكل مختصر، فهم الفكرة العامة والمقارنة السريعة بيساعدك تميز متى تستخدم هذا المفهوم ومتى تختار غيره.",
            },
        ]

    return [
        {
            "title": f"Overview: {topic}",
            "bullets": [
                "Core idea and role in computer networks",
                "How communication flows simply",
                "Practical everyday context",
            ],
            "narration": f"Here is a light, clear overview of {topic}. We will focus on the big picture first without heavy jargon.",
        },
        {
            "title": "How It Works Simply",
            "bullets": [
                "Clear step-by-step flow between endpoints",
                "Key components working together",
                "Easy mental model for quick review",
            ],
            "narration": "Data moves through clear stages so you can see how the pieces fit together in practice.",
        },
        {
            "title": "Comparison & Takeaway",
            "bullets": [
                "Main strength of this approach",
                "Key contrast with alternatives",
                "Quick takeaway for exams and review",
            ],
            "narration": "As a quick takeaway, knowing the core trade-offs makes it easy to pick the right approach.",
        },
    ]


def _render_slide_png(out_png: Path, topic: str, slide: dict[str, Any], idx: int, total: int) -> None:
    w, h = 1280, 720
    img = Image.new("RGB", (w, h), (15, 23, 42))
    draw = ImageDraw.Draw(img)

    draw.rectangle([0, 0, w, 8], fill=(16, 185, 129))
    draw.rounded_rectangle([36, 24, w - 36, h - 24], radius=16, fill=(24, 35, 56), outline=(51, 65, 85), width=2)

    _draw_line(draw, (64, 44), f"net.AI  |  {topic}", 18, (52, 211, 153), bold=True)
    draw.rounded_rectangle([w - 185, 38, w - 64, 72], radius=8, fill=(30, 41, 59), outline=(100, 116, 139), width=1)
    _draw_line(draw, (w - 168, 45), f"Slide {idx} of {total}", 17, (241, 245, 249), bold=True)

    y = 90
    for line in _wrap_lines(draw, slide.get("title") or topic, 30, w - 150, bold=True)[:2]:
        _draw_line(draw, (64, y), line, 30, (248, 250, 252), bold=True)
        y += 40

    y += 10
    draw.line([(64, y), (w - 64, y)], fill=(51, 65, 85), width=2)
    y += 22

    for b in (slide.get("bullets") or [])[:4]:
        for line in _wrap_lines(draw, f"- {b}", 22, w - 165, bold=False):
            if y > h - 185:
                break
            _draw_line(draw, (76, y), line, 22, (226, 232, 240), bold=False)
            y += 32
        y += 8

    draw.rounded_rectangle([64, h - 156, w - 64, h - 46], radius=12, fill=(15, 23, 42), outline=(52, 211, 153), width=1)
    cap_y = h - 140
    for line in _wrap_lines(draw, slide.get("narration") or "", 18, w - 165, bold=False)[:3]:
        _draw_line(draw, (82, cap_y), line, 18, (203, 213, 225), bold=False)
        cap_y += 28

    img.save(out_png, format="PNG")


def _split_segments(text: str, lang_norm: str) -> List[tuple[str, str]]:
    clean = _sanitize_text(text)
    if lang_norm == "en":
        return [("en", clean)]
    tokens = re.findall(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF]+|[A-Za-z0-9_./+-]+|[^\u0600-\u06FF\u0750-\u077F\u08A0-\u08FFA-Za-z0-9_./+-]+", clean)
    segs: List[tuple[str, str]] = []
    cur_l: Optional[str] = None
    buf: List[str] = []
    for tok in tokens:
        t_l = "ar" if re.search(r"[\u0600-\u06FF]", tok) else ("en" if re.search(r"[A-Za-z]", tok) else (cur_l or "ar"))
        if cur_l is None:
            cur_l, buf = t_l, [tok]
        elif t_l == cur_l:
            buf.append(tok)
        else:
            merged = "".join(buf).strip()
            if re.search(r"[\u0600-\u06FFA-Za-z0-9]", merged):
                segs.append((cur_l, merged))
            cur_l, buf = t_l, [tok]
    if buf:
        merged = "".join(buf).strip()
        if re.search(r"[\u0600-\u06FFA-Za-z0-9]", merged):
            segs.append((cur_l or "ar", merged))
    return segs or [("ar", clean)]


async def _synth_slide_audio(narration: str, out_mp3: Path, lang_norm: str, tmp_dir: Path) -> None:
    ar_voice = os.environ.get("EDGE_TTS_AR_VOICE") or "ar-SA-HamedNeural"
    en_voice = os.environ.get("EDGE_TTS_EN_VOICE") or "en-US-AndrewNeural"
    parts = _split_segments(narration, lang_norm)
    generated: List[Path] = []
    for i, (s_lang, s_txt) in enumerate(parts):
        p_mp3 = tmp_dir / f"seg_{i:02d}.mp3"
        rate_arg = "-10%" if s_lang == "en" else "+0%"
        voice = en_voice if s_lang == "en" else ar_voice
        try:
            comm = edge_tts.Communicate(text=s_txt, voice=voice, rate=rate_arg)
            await asyncio.wait_for(comm.save(str(p_mp3)), timeout=25.0)
            if p_mp3.exists() and p_mp3.stat().st_size > 0:
                generated.append(p_mp3)
        except Exception:
            continue

    async with FFMPEG_LOCK:
        if not generated:
            await asyncio.to_thread(
                subprocess.run,
                ["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", "2.0", "-q:a", "9", str(out_mp3)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
        if len(generated) == 1:
            await asyncio.to_thread(subprocess.run, ["cp", str(generated[0]), str(out_mp3)], check=True)
            return
        lst = tmp_dir / "segs.txt"
        lst.write_text("\n".join(f"file '{f.as_posix()}'" for f in generated) + "\n", encoding="utf-8")
        await asyncio.to_thread(
            subprocess.run,
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out_mp3)],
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
                "-pix_fmt",
                "yuv420p",
                "-r",
                "15",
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
