from __future__ import annotations

async def _synthesize_narration_audio(text: str, out_mp3: Path, voice: str = "ar-SA-HamedNeural") -> None:
    try:
        import edge_tts
        communicate = edge_tts.Communicate(text=text, voice=voice)
        await communicate.save(str(out_mp3))
        if out_mp3.exists() and out_mp3.stat().st_size > 0:
            return
    except Exception:
        pass
    from gtts import gTTS
    lang = "ar" if any("\u0600" <= ch <= "\u06ff" for ch in text) else "en"
    gTTS(text=text, lang=lang).save(str(out_mp3))


import asyncio
import json
import os
import re
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any, List, Optional

import edge_tts
from dotenv import dotenv_values
from PIL import Image, ImageDraw, ImageFont

try:
    from google import genai
    from google.genai import types as genai_types
except Exception:
    genai = None
    genai_types = None

try:
    from pinecone import Pinecone
except Exception:
    Pinecone = None


BASE_DIR = Path(__file__).resolve().parent
GENERATED_DIR = BASE_DIR / "generated_videos"
GENERATED_DIR.mkdir(parents=True, exist_ok=True)

_ENV = dotenv_values(str(BASE_DIR / ".env"))


def _env(name: str) -> str:
    v = (os.getenv(name) or _ENV.get(name) or "").strip()
    return v


def _slugify(text: str) -> str:
    cleaned = re.sub(r"[^\w\u0600-\u06FF\s-]", "", text.strip())
    cleaned = re.sub(r"[-\s]+", "_", cleaned).strip("_")
    return (cleaned[:45] or "topic_video").lower()


def _retrieve_slide_context(topic: str, top_k: int = 5) -> str:
    api_key = _env("PINECONE_API_KEY")
    index_name = _env("PINECONE_INDEX") or _env("PINECONE_INDEX_NAME") or "net-ai"
    if not api_key or Pinecone is None:
        return ""
    try:
        pc = Pinecone(api_key=api_key)
        index = pc.Index(index_name)
        gemini_key = _env("GEMINI_API_KEY") or _env("GOOGLE_API_KEY")
        if not gemini_key or genai is None:
            return ""
        client = genai.Client(api_key=gemini_key)
        emb_model = _env("EMBEDDING_MODEL") or "text-embedding-004"
        emb_resp = client.models.embed_content(model=emb_model, contents=topic)
        vec = emb_resp.embeddings[0].values
        res = index.query(vector=vec, top_k=top_k, include_metadata=True)
        chunks: List[str] = []
        for match in (res.get("matches") or []):
            meta = match.get("metadata") or {}
            txt = str(meta.get("text") or meta.get("content") or meta.get("chunk") or "").strip()
            if txt:
                chunks.append(txt)
        return "\n---\n".join(chunks[:top_k])
    except Exception:
        return ""


INVALID_TOPIC_TOKEN = "[[INVALID_TOPIC]]"


class InvalidTopicError(ValueError):
    pass


def _is_valid_video_topic_with_gemini(topic: str, context: str = "") -> bool:
    cleaned = (topic or "").strip()
    if len(cleaned) < 2:
        return False
    gemini_key = _env("GEMINI_API_KEY") or _env("GOOGLE_API_KEY")
    model_name = _env("GEMINI_MODEL") or "gemini-2.5-flash"
    if not gemini_key or genai is None:
        return True
    check_prompt = (
        "You are a strict input validator for a Computer Networks (NES 312) educational video generator.\n"
        "Decide whether the user's input is a meaningful topic, concept, or question suitable for a networking study video.\n"
        "If the input is gibberish, random keyboard mashing, meaningless noise, or completely useless/empty for a study video, "
        f"reply with ONLY the exact token: {INVALID_TOPIC_TOKEN}\n"
        "Otherwise, reply with ONLY: VALID\n\n"
        f"User input: {cleaned}"
    )
    try:
        client = genai.Client(api_key=gemini_key)
        cfg = genai_types.GenerateContentConfig(temperature=0.0) if genai_types else None
        resp = client.models.generate_content(model=model_name, contents=check_prompt, config=cfg)
        out = (resp.text or "").strip()
        if INVALID_TOPIC_TOKEN in out:
            return False
        return True
    except Exception:
        return True


def _build_slides_with_gemini(topic: str, lang: str, context: str) -> List[dict[str, Any]]:
    if not _is_valid_video_topic_with_gemini(topic, context):
        raise InvalidTopicError(INVALID_TOPIC_TOKEN)
    lang_norm = "ar" if (lang or "").lower().startswith("ar") else "en"
    gemini_key = _env("GEMINI_API_KEY") or _env("GOOGLE_API_KEY")
    model_name = _env("GEMINI_MODEL") or "gemini-2.5-flash"

    if lang_norm == "ar":
        lang_instruction = (
            "Write explanations in clear, natural Arabic. "
            "Whenever you mention technical networking or computing terms (such as Packet, Frame, Subnet Mask, Routing, Congestion Window, Throughput, RTT, etc.), "
            "provide the English term along with its Arabic translation (for example: Packet (حزمة), Subnet Mask (قناع الشبكة الفرعية)), "
            "unless the user explicitly asks for a different language or style."
        )
    else:
        lang_instruction = (
            "Write the video script and narration in clear English, "
            "unless the user explicitly requests another language or format."
        )

    prompt = (
        f"You are an expert educational video scriptwriter for Computer Networks (NES 312).\n"
        f"Your output will be used to generate a structured educational video with slides and voice narration for the request:\n{topic}\n\n"
        f"Dynamic Video Script Rules:\n"
        f"1. Step 0 to Step 100 completeness: If the request involves a problem, calculation, protocol flow, or worked example, walk through every single step from Step 0 (givens, definitions, and setup) to Step 100 (final result and verification) without skipping steps or leaving gaps.\n"
        f"2. Examples & clarity: Include clear worked examples and concrete values whenever helpful so a student can follow and solve independently.\n"
        f"3. Respect explicit user instructions: If the user explicitly asks for a specific format, depth, or language in their prompt, follow that explicit instruction faithfully.\n"
        f"4. Language rule: {lang_instruction}\n"
        f"5. Slide structure: Produce 4 to 6 well-paced slides tailored to the topic's complexity so each slide is clean, readable, and easy to narrate.\n"
        f"6. Course context grounding: Use the course context below as primary reference and complete standard NES 312 networking concepts clearly where needed for a complete step-by-step explanation.\n\n"
        f"Return strictly valid JSON (no markdown fences) as a JSON list of slide objects, each with:\n"
        f'  - "title": clear slide title\n'
        f'  - "bullets": list of 2 to 4 concise, well-formatted slide points or steps\n'
        f'  - "narration": clear, smooth spoken narration script for this slide (3-5 sentences, complete and self-contained)\n\n'
        f"Course Slide Context:\n{context[:6000] if context else 'Standard NES 312 Computer Networks concepts.'}"
    )

    if gemini_key and genai is not None:
        try:
            client = genai.Client(api_key=gemini_key)
            cfg = genai_types.GenerateContentConfig(temperature=0.35) if genai_types else None
            resp = client.models.generate_content(model=model_name, contents=prompt, config=cfg)
            raw = (resp.text or "").strip()
            raw = re.sub(r"^```(?:json)?\s*", "", raw)
            raw = re.sub(r"\s*```$", "", raw).strip()
            parsed = json.loads(raw)
            if isinstance(parsed, list) and parsed:
                cleaned_slides = []
                for item in parsed[:6]:
                    if not isinstance(item, dict):
                        continue
                    title = str(item.get("title") or topic).strip()
                    bullets = [str(b).strip() for b in (item.get("bullets") or []) if str(b).strip()][:5]
                    narration = str(item.get("narration") or " ".join(bullets) or title).strip()
                    cleaned_slides.append({"title": title, "bullets": bullets, "narration": narration})
                if cleaned_slides:
                    return cleaned_slides
        except Exception:
            pass

    if lang_norm == "ar":
        return [
            {
                "title": f"الخطوة 0 — مدخل شامل إلى: {topic}",
                "bullets": [
                    f"تحديد الهدف والمفاهيم الأساسية ({topic} / Topic Overview)",
                    "تجهيز المعطيات والمصطلحات قبل البدء بالحل",
                ],
                "narration": f"نبدأ من الخطوة صفر لشرح موضوع {topic} بشكل متدرج ومرتب، مع توضيح المفاهيم الأساسية والمصطلحات التقنية المرتبطة به.",
            },
            {
                "title": "الخطوات التفصيلية وآلية العمل",
                "bullets": [
                    "تطبيق القواعد والخطوات بالترتيب من البداية للنهاية",
                    "متابعة كل خطوة دون اختصار أو قفز",
                ],
                "narration": "نستعرض الآن خطوات العمل أو الحل خطوة بخطوة بوضوح، بحيث يتمكن الطالب من تتبع كل مرحلة وفهم سببها.",
            },
            {
                "title": "مثال تطبيقي محلول بالكامل",
                "bullets": [
                    "عرض مثال عملي خطوة بخطوة مع القيم والنتائج",
                    "التحقق من صحة النتيجة النهائية",
                ],
                "narration": "ننتقل إلى مثال تطبيقي يوضح كيفية تطبيق الخطوات عملياً وصولاً إلى النتيجة النهائية والتحقق منها.",
            },
            {
                "title": "الخلاصة ونقاط المراجعة (الخطوة 100)",
                "bullets": [
                    "مراجعة النتيجة النهائية وأهم الملاحظات",
                    "الربط مع مسائل وتمارين مادة الشبكات NES 312",
                ],
                "narration": "في ختام الشرح نلخص أهم النقاط والنتائج النهائية لتثبيت الفهم والاستعداد لحل مسائل إضافية.",
            },
        ]

    return [
        {
            "title": f"Step 0 — Overview & Setup: {topic}",
            "bullets": [
                f"Define core concepts and problem scope for {topic}",
                "Identify given parameters and key rules",
            ],
            "narration": f"We start at step zero for {topic}, setting up the core definitions, given values, and key rules needed before working through the details.",
        },
        {
            "title": "Step-by-Step Procedure & Mechanics",
            "bullets": [
                "Follow each step sequentially from start to finish",
                "Show intermediate calculations and reasoning clearly",
            ],
            "narration": "Next, we walk through each step in order without skipping intermediate reasoning, showing how each value or rule is applied.",
        },
        {
            "title": "Complete Worked Example",
            "bullets": [
                "Apply the full procedure to a concrete example",
                "Verify the final result step by step",
            ],
            "narration": "Here is a complete worked example demonstrating how to carry out every step and verify the final answer.",
        },
        {
            "title": "Step 100 — Summary & Key Takeaways",
            "bullets": [
                "Review final result and core principles",
                "Apply patterns to NES 312 exam problems",
            ],
            "narration": "Finally, we summarize the key takeaways and final result so you can solve similar networking problems with confidence.",
        },
    ]

def _load_font(size: int, bold: bool = False):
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


def _shape_arabic_if_needed(text: str) -> str:
    return text


def _wrap_lines(draw: ImageDraw.ImageDraw, text: str, font: Any, max_w: int) -> List[str]:
    words = text.split()
    if not words:
        return []
    lines: List[str] = []
    cur = words[0]
    for w in words[1:]:
        cand = f"{cur} {w}"
        bbox = draw.textbbox((0, 0), cand, font=font)
        if (bbox[2] - bbox[0]) <= max_w:
            cur = cand
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines


def _render_slide(
    out_png: Path,
    topic: str,
    title: str,
    bullets: List[str],
    narration: str,
    idx: int,
    total: int,
) -> None:
    w, h = 1280, 720
    img = Image.new("RGB", (w, h), (15, 23, 42))
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle([42, 42, w - 42, h - 42], radius=22, fill=(24, 34, 52), outline=(34, 197, 94), width=2)

    hdr_font = _load_font(20, bold=True)
    title_font = _load_font(38, bold=True)
    bullet_font = _load_font(26, bold=False)
    cap_font = _load_font(20, bold=False)

    draw.text((76, 68), f"net.AI • {topic}", fill=(74, 222, 128), font=hdr_font)
    draw.text((w - 170, 68), f"{idx}/{total}", fill=(148, 163, 184), font=hdr_font)

    y = 122
    for line in _wrap_lines(draw, title, title_font, w - 160):
        draw.text((76, y), line, fill=(248, 250, 252), font=title_font)
        y += 48

    y += 10
    draw.line([(76, y), (w - 76, y)], fill=(51, 65, 85), width=2)
    y += 24

    for b in bullets[:4]:
        for line in _wrap_lines(draw, f"• {b}", bullet_font, w - 180):
            if y > h - 185:
                break
            draw.text((88, y), line, fill=(226, 232, 240), font=bullet_font)
            y += 38
        y += 10

    # شريط الشرح السفلي
    draw.rounded_rectangle([76, h - 155, w - 76, h - 66], radius=14, fill=(15, 23, 42), outline=(71, 85, 105), width=1)
    cap_y = h - 142
    for line in _wrap_lines(draw, narration, cap_font, w - 180)[:2]:
        draw.text((94, cap_y), line, fill=(203, 213, 225), font=cap_font)
        cap_y += 28

    img.save(out_png, format="PNG")


def _split_bilingual_segments(text: str, preferred_lang: str) -> List[tuple[str, str]]:
    """Splits text into chunks tagged ('ar', chunk) or ('en', chunk) for cleaner bilingual TTS."""
    tokens = re.findall(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF]+|[A-Za-z0-9_./+-]+|[^\u0600-\u06FF\u0750-\u077F\u08A0-\u08FFA-Za-z0-9_./+-]+", text)
    segments: List[tuple[str, str]] = []
    cur_lang: Optional[str] = None
    cur_buf: List[str] = []

    for tok in tokens:
        if re.search(r"[\u0600-\u06FF]", tok):
            tok_lang = "ar"
        elif re.search(r"[A-Za-z]", tok):
            tok_lang = "en"
        else:
            tok_lang = cur_lang or preferred_lang

        if cur_lang is None:
            cur_lang = tok_lang
            cur_buf = [tok]
        elif tok_lang == cur_lang:
            cur_buf.append(tok)
        else:
            merged = "".join(cur_buf).strip()
            if re.search(r"[\u0600-\u06FFA-Za-z0-9]", merged):
                segments.append((cur_lang, merged))
            cur_lang = tok_lang
            cur_buf = [tok]

    if cur_buf:
        merged = "".join(cur_buf).strip()
        if re.search(r"[\u0600-\u06FFA-Za-z0-9]", merged):
            segments.append((cur_lang or preferred_lang, merged))

    return segments or [(preferred_lang, text)]


async def _synth_narration_to_mp3(narration: str, out_mp3: Path, preferred_lang: str, tmp_dir: Path) -> None:
    ar_voice = _env("EDGE_TTS_AR_VOICE") or "ar-SA-HamedNeural"
    en_voice = _env("EDGE_TTS_EN_VOICE") or "en-US-AndrewNeural"

    parts = _split_bilingual_segments(narration, preferred_lang)
    part_files: List[Path] = []
    for idx, (seg_lang, seg_text) in enumerate(parts):
        voice = en_voice if seg_lang == "en" else ar_voice
        p_mp3 = tmp_dir / f"part_{idx:02d}.mp3"
        try:
            comm = edge_tts.Communicate(text=seg_text, voice=voice)
            await comm.save(str(p_mp3))
            if p_mp3.exists() and p_mp3.stat().st_size > 0:
                part_files.append(p_mp3)
        except Exception:
            continue

    if not part_files:
        # إنشاء ملف صوتي صامت احتياطي إذا تعذر الاتصال بخدمة TTS
        subprocess.run(
            ["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", "2.5", "-q:a", "9", str(out_mp3)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return

    if len(part_files) == 1:
        subprocess.run(["cp", str(part_files[0]), str(out_mp3)], check=True)
        return

    concat_txt = tmp_dir / "audio_concat.txt"
    concat_txt.write_text("\n".join(f"file '{f.as_posix()}'" for f in part_files) + "\n", encoding="utf-8")
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_txt),
            "-c:a",
            "libmp3lame",
            "-b:a",
            "128k",
            str(out_mp3),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _probe_duration(media_path: Path) -> float:
    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return max(1.2, float((res.stdout or "2.5").strip()))


async def generate_topic_video(topic: str, lang: str = "ar") -> dict[str, Any]:
    topic_clean = topic.strip()
    lang_norm = "ar" if (lang or "").lower().startswith("ar") else "en"
    context = _retrieve_slide_context(topic_clean, top_k=5)
    slides = _build_slides_with_gemini(topic_clean, lang_norm, context)

    file_id = f"{_slugify(topic_clean)}_{uuid.uuid4().hex[:8]}"
    filename = f"{file_id}.mp4"
    final_path = GENERATED_DIR / filename

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        seg_paths: List[Path] = []

        for i, sl in enumerate(slides, start=1):
            title = str(sl.get("title") or topic_clean)
            bullets = list(sl.get("bullets") or [])
            narration = str(sl.get("narration") or title)

            png_path = tmp_path / f"slide_{i:02d}.png"
            mp3_path = tmp_path / f"voice_{i:02d}.mp3"
            seg_path = tmp_path / f"seg_{i:02d}.mp4"

            _render_slide(png_path, topic_clean, title, bullets, narration, i, len(slides))
            await _synth_narration_to_mp3(narration, mp3_path, lang_norm, tmp_path)
            dur = _probe_duration(mp3_path) + 0.35

            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-loop",
                    "1",
                    "-i",
                    str(png_path),
                    "-i",
                    str(mp3_path),
                    "-t",
                    f"{dur:.2f}",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "128k",
                    "-shortest",
                    str(seg_path),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            seg_paths.append(seg_path)

        concat_list = tmp_path / "segments.txt"
        concat_list.write_text("\n".join(f"file '{p.as_posix()}'" for p in seg_paths) + "\n", encoding="utf-8")
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_list),
                "-c",
                "copy",
                str(final_path),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    return {
        "id": file_id,
        "topic": topic_clean,
        "filename": filename,
        "url_path": f"/generated_videos/{filename}",
        "slides_count": len(slides),
        "grounded_in_slides": bool(context.strip()),
    }
