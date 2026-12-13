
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

from __future__ import annotations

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


def _build_slides_with_gemini(topic: str, lang: str, context: str) -> List[dict[str, Any]]:
    lang_norm = "ar" if (lang or "").lower().startswith("ar") else "en"
    gemini_key = _env("GEMINI_API_KEY") or _env("GOOGLE_API_KEY")
    model_name = _env("GEMINI_MODEL") or "gemini-2.5-flash"

    prompt = (
        f"You are an educational assistant for Computer Networks (NES 312).\n"
        f"Create a concise 4-slide educational video script about: {topic}\n"
        f"Target language: {'Arabic (clear educational Arabic with technical English terms)' if lang_norm == 'ar' else 'English'}.\n"
        f"STRICT RULE: Rely ONLY on the provided course slide context below. Do NOT invent outside facts not supported by the context.\n"
        f"Return strictly valid JSON (no markdown fences) as a list of 4 objects, each with:\n"
        f'  - "title": short slide title\n'
        f'  - "bullets": list of 2 to 3 short key points (max 10 words each)\n'
        f'  - "narration": clear spoken explanation (2-3 sentences)\n\n'
        f"Course Slide Context:\n{context[:6000] if context else 'No extra chunks returned; stay strictly within standard NES 312 slide concepts for this topic without fabricating external details.'}"
    )

    if gemini_key and genai is not None:
        try:
            client = genai.Client(api_key=gemini_key)
            cfg = genai_types.GenerateContentConfig(temperature=0.2) if genai_types else None
            resp = client.models.generate_content(model=model_name, contents=prompt, config=cfg)
            raw = (resp.text or "").strip()
            raw = re.sub(r"^```(?:json)?\s*", "", raw)
            raw = re.sub(r"\s*```$", "", raw).strip()
            parsed = json.loads(raw)
            if isinstance(parsed, list) and parsed:
                cleaned_slides = []
                for item in parsed[:5]:
                    if not isinstance(item, dict):
                        continue
                    title = str(item.get("title") or topic).strip()
                    bullets = [str(b).strip() for b in (item.get("bullets") or []) if str(b).strip()][:4]
                    narration = str(item.get("narration") or " ".join(bullets) or title).strip()
                    cleaned_slides.append({"title": title, "bullets": bullets, "narration": narration})
                if cleaned_slides:
                    return cleaned_slides
        except Exception:
            pass

    if lang_norm == "ar":
        return [
            {
                "title": f"مقدمة حول: {topic}",
                "bullets": ["مفهوم أساسي في مادة الشبكات NES 312", "مبني على محتوى السلايدات المعتمدة"],
                "narration": f"في هذا الفيديو نستعرض شرحاً لموضوع {topic} استناداً إلى محتوى سلايدات مادة الشبكات.",
            },
            {
                "title": "النقاط الجوهرية من السلايدات",
                "bullets": ["الآلية والمبدأ التشغيلي", "الدور داخل طبقات الشبكة"],
                "narration": "نركز هنا على المبادئ الأساسية وآلية العمل كما وردت في شرائح المحاضرة.",
            },
            {
                "title": "مقارنة واستخدامات عملية",
                "bullets": ["متى يُستخدم وكيف يتصرف", "اعتبارات الأداء والموثوقية"],
                "narration": "توضح هذه الشريحة الفروقات العملية والاعتبارات الأساسية المرتبطة بالموضوع.",
            },
            {
                "title": "ملخص سريع للمراجعة",
                "bullets": ["مراجعة أهم المصطلحات", "الربط مع مسائل وامتحانات NES 312"],
                "narration": "بهذا نكون قد لخصنا أبرز نقاط الموضوع للمراجعة السريعة من السلايدات.",
            },
        ]

    return [
        {
            "title": f"Overview: {topic}",
            "bullets": ["Core NES 312 networking concept", "Grounded in lecture slide material"],
            "narration": f"This short lecture video explains {topic} based on the NES 312 course slides.",
        },
        {
            "title": "Key Concepts from Slides",
            "bullets": ["Core operation and mechanics", "Role in network communication"],
            "narration": "Here are the essential concepts and mechanisms covered in the course slides.",
        },
        {
            "title": "Behavior & Practical Trade-offs",
            "bullets": ["How it operates in practice", "Reliability and performance aspects"],
            "narration": "This slide highlights key operational behavior and trade-offs from the lecture notes.",
        },
        {
            "title": "Quick Study Summary",
            "bullets": ["Review core definitions", "Connect to NES 312 problems"],
            "narration": "This wraps up the key slide points for quick review.",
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
