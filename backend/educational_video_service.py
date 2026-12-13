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
            "Write rich, clear Arabic explanations mixed naturally with technical English terms and their Arabic translations "
            "(for example: Transmission Control Protocol (بروتوكول التحكم بالنقل - TCP), User Datagram Protocol (بروتوكول مخطط بيانات المستخدم - UDP), "
            "Connection-Oriented (موجه بالاتصال), Connectionless (غير موجه بالاتصال), Packet (حزمة), Segment (مقطع), Congestion Control (التحكم بالازدحام)). "
            "Never output English-only narration when the request contains Arabic."
        )
    else:
        lang_instruction = (
            "Write clear, detailed English explanations with accurate networking terminology and worked examples."
        )

    prompt = (
        f"You are an expert Computer Networks (NES 312) instructor creating a detailed, thorough educational video.\n"
        f"Topic / Request: {topic}\n\n"
        f"Instructions:\n"
        f"1. Explain thoroughly from Step 0 (foundations, definitions, and context) through detailed steps and concrete examples up to Step 100 (complete synthesis and comparison).\n"
        f"2. Do NOT write superficial or overly short summaries. Explain how mechanisms work, why they differ, and give concrete real-world examples (such as file transfer/web browsing vs. live streaming/gaming/DNS when comparing TCP and UDP).\n"
        f"3. Language rule: {lang_instruction}\n"
        f"4. Produce 6 structured slides so each slide covers a clear stage with rich bullet points and a thorough, natural spoken narration (4-6 clear sentences per slide).\n"
        f"5. Ground in NES 312 course context when available and complete standard networking concepts accurately.\n\n"
        f"Return strictly valid JSON (no markdown fences) as a list of 6 objects, each with:\n"
        f'  - "title": clear slide title\n'
        f'  - "bullets": list of 3 to 4 informative bullet points with key terms and concrete details\n'
        f'  - "narration": thorough spoken script for this slide (4-6 sentences)\n\n'
        f"Course Context:\n{context[:6000] if context else 'Standard NES 312 Computer Networks concepts.'}"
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
                "title": f"الخطوة 0 — مدخل تفصيلي إلى: {topic}",
                "bullets": [
                    "طبقة النقل (Transport Layer) ودورها بين التطبيقات والشبكة",
                    "المصطلحات الأساسية: Packet (حزمة)، Segment (مقطع)، Port (منفذ)",
                    "لماذا نحتاج إلى فهم آلية عمل البروتوكولات بدقة؟",
                ],
                "narration": (
                    f"نبدأ من الخطوة صفر لشرح موضوع {topic} بالتفصيل داخل مادة شبكات الحاسوب (Computer Networks). "
                    "في طبقة النقل (Transport Layer)، تتواصل التطبيقات عبر المنافذ (Ports) وتُقسّم البيانات إلى مقاطع (Segments) أو حزم (Packets). "
                    "فهم الأساس النظري والمصطلحات التقنية مثل Reliability (الموثوقية) و Latency (زمن التأخير) هو حجر الأساس قبل المقارنة العملية."
                ),
            },
            {
                "title": "الخطوة 20 — بروتوكول TCP وآلية عمله",
                "bullets": [
                    "TCP: Transmission Control Protocol (بروتوكول التحكم بالنقل)",
                    "موجه بالاتصال (Connection-Oriented) عبر Three-Way Handshake",
                    "يضمن وصول البيانات كاملة وبالترتيب الصحيح مع إعادة الإرسال",
                ],
                "narration": (
                    "ننتقل إلى بروتوكول TCP وهو اختصار Transmission Control Protocol (بروتوكول التحكم بالنقل). "
                    "يُعد TCP بروتوكولاً موجهاً بالاتصال (Connection-Oriented) لأنه ينشئ جلسة اتصال أولاً قبل إرسال البيانات. "
                    "يوفر TCP ضماناً كاملاً لوصول المقاطع (Segments) دون فقدان أو تبديل ترتيب، كما يتحكم بالازدحام (Congestion Control) وتدفق البيانات (Flow Control)."
                ),
            },
            {
                "title": "الخطوة 40 — بروتوكول UDP وآلية عمله",
                "bullets": [
                    "UDP: User Datagram Protocol (بروتوكول مخطط بيانات المستخدم)",
                    "غير موجه بالاتصال (Connectionless) وسريع جداً بأقل Header",
                    "لا يضمن الوصول أو الترتيب لكنه يقلل التأخير (Low Latency)",
                ],
                "narration": (
                    "أما بروتوكول UDP فهو اختصار User Datagram Protocol (بروتوكول مخطط بيانات المستخدم). "
                    "يعمل UDP بنمط غير موجه بالاتصال (Connectionless) حيث يرسل البيانات مباشرة دون انتظار تأكيد استلام أو إنشاء اتصال مسبق. "
                    "بفضل ترويسة (Header) أصغر وعدم انتظار إعادة الإرسال، يتميز UDP بسرعة عالية وزمن تأخير (Latency) منخفض جداً."
                ),
            },
            {
                "title": "الخطوة 65 — مقارنة جوهرية بين TCP و UDP",
                "bullets": [
                    "الموثوقية والترتيب: مضمون في TCP مقابل غير مضمون في UDP",
                    "السرعة والتأخير: أبطأ نسبياً في TCP مقابل أسرع بكثير في UDP",
                    "حجم الترويسة (Header Overhead): أكبر في TCP وأخف في UDP",
                ],
                "narration": (
                    "عند مقارنة TCP مقابل UDP نجد مفاضلة واضحة بين الموثوقية (Reliability) والسرعة (Speed). "
                    "بروتوكول TCP يتحقق من الاستلام ويعيد إرسال المفقود ويحافظ على ترتيب البيانات، بينما يكتفي UDP بفحص سلامة أساسي (Checksum) دون تأكيد وصول. "
                    "لذلك يكون TCP أنسب للبيانات الحساسة التي لا تقبل النقص، بينما يكون UDP أنسب للبيانات الحساسة للوقت."
                ),
            },
            {
                "title": "الخطوة 85 — أمثلة عملية وتطبيقات واقعية",
                "bullets": [
                    "أمثلة TCP: تصفح الويب (HTTP/HTTPS)، نقل الملفات (FTP)، البريد (SMTP)",
                    "أمثلة UDP: البث المباشر (Live Streaming)، الألعاب التفاعلية، DNS و VoIP",
                    "في البث المباشر، فوات إطار بسيط أفضل من توقف الفيديو بالكامل",
                ],
                "narration": (
                    "لنأخذ أمثلة تطبيقية واضحة: عند تحميل ملف أو فتح صفحة ويب أو إرسال بريد إلكتروني نحتاج TCP حتى لا ينقص أي بايت من الملف. "
                    "أما في مكالمات الصوت والفيديو المباشرة أو الألعاب التفاعلية أو استعلامات DNS، فإن تأخر الحزم أخطر من فقدان حزمة صغيرة، وهنا يتفوق UDP. "
                    "بهذا يتضح كيف يخدم كل بروتوكول سيناريو مختلفاً في الشبكات."
                ),
            },
            {
                "title": "الخطوة 100 — الخلاصة الشاملة للمراجعة",
                "bullets": [
                    "TCP = موثوقية + ترتيب + تحكم بالازدحام (Connection-Oriented)",
                    "UDP = سرعة + زمن تأخير منخفض + بساطة (Connectionless)",
                    "اختيار البروتوكول يعتمد على طبيعة التطبيق ومتطلباته",
                ],
                "narration": (
                    "وصلنا إلى الخطوة مئة والختام: باختصار، TCP يركز على الموثوقية (Reliability) والترتيب وضمان وصول البيانات، بينما UDP يركز على السرعة وتقليل التأخير (Low Latency). "
                    "تذكر دائماً أن اختيار البروتوكول الصحيح يعتمد على طبيعة التطبيق: دقة البيانات أم سرعة الاستجابة الفورية."
                ),
            },
        ]

    return [
        {
            "title": f"Step 0 — Comprehensive Introduction: {topic}",
            "bullets": [
                "Transport layer role between applications and network layer",
                "Core concepts: Segments, Datagrams, Ports, Reliability, Latency",
                "Why understanding protocol trade-offs matters in NES 312",
            ],
            "narration": (
                f"Starting at step zero for {topic}, we examine how transport layer protocols deliver data between applications. "
                "We will cover definitions, core mechanisms, key differences, and real-world examples step by step."
            ),
        },
        {
            "title": "Step 25 — TCP Mechanics & Reliability",
            "bullets": [
                "Transmission Control Protocol (TCP): connection-oriented",
                "Uses handshake, acknowledgments, sequencing, and congestion control",
                "Ensures complete, ordered delivery of bytes",
            ],
            "narration": (
                "TCP establishes a connection before transmitting data and guarantees reliable, ordered delivery. "
                "It handles lost segments via retransmissions and regulates traffic using flow and congestion control."
            ),
        },
        {
            "title": "Step 50 — UDP Mechanics & Low Overhead",
            "bullets": [
                "User Datagram Protocol (UDP): connectionless datagrams",
                "Minimal header overhead with no connection setup or retransmission",
                "Prioritizes speed and low latency over delivery guarantees",
            ],
            "narration": (
                "UDP sends independent datagrams without setting up a connection or guaranteeing delivery order. "
                "Its lightweight header and lack of retransmission overhead make it fast and low-latency."
            ),
        },
        {
            "title": "Step 75 — Side-by-Side Comparison & Examples",
            "bullets": [
                "TCP use cases: HTTP/HTTPS web traffic, FTP file transfer, email",
                "UDP use cases: live video/audio streaming, online gaming, DNS",
                "Trade-off: guaranteed completeness vs. real-time responsiveness",
            ],
            "narration": (
                "File transfers and web pages rely on TCP so every byte arrives intact and in order. "
                "Real-time media, gaming, and DNS favor UDP where low delay is more important than retransmitting old packets."
            ),
        },
        {
            "title": "Step 100 — Complete Summary & Takeaway",
            "bullets": [
                "TCP = reliable, ordered, connection-oriented transport",
                "UDP = fast, lightweight, connectionless transport",
                "Match protocol choice to application requirements",
            ],
            "narration": (
                "At step one hundred, remember that TCP prioritizes reliability and ordering while UDP prioritizes speed and low latency. "
                "Choosing between them depends directly on what the application needs most."
            ),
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
    img = Image.new("RGB", (w, h), (13, 19, 33))
    draw = ImageDraw.Draw(img)

    # Top accent bar & clean dark card
    draw.rectangle([0, 0, w, 8], fill=(16, 185, 129))
    draw.rounded_rectangle([36, 28, w - 36, h - 28], radius=20, fill=(20, 29, 48), outline=(51, 65, 85), width=2)

    hdr_font = _load_font(20, bold=True)
    title_font = _load_font(34, bold=True)
    bullet_font = _load_font(24, bold=False)
    cap_font = _load_font(19, bold=False)

    draw.text((70, 52), f"net.AI  •  {topic}", fill=(52, 211, 153), font=hdr_font)
    draw.rounded_rectangle([w - 155, 46, w - 68, 82], radius=10, fill=(30, 41, 59), outline=(71, 85, 105), width=1)
    draw.text((w - 135, 53), f"{idx} / {total}", fill=(226, 232, 240), font=hdr_font)

    y = 100
    for line in _wrap_lines(draw, title, title_font, w - 150)[:2]:
        draw.text((70, y), line, fill=(248, 250, 252), font=title_font)
        y += 42

    y += 8
    draw.line([(70, y), (w - 70, y)], fill=(51, 65, 85), width=2)
    y += 20

    for b in bullets[:4]:
        for line in _wrap_lines(draw, f"▸  {b}", bullet_font, w - 165):
            if y > h - 195:
                break
            draw.text((82, y), line, fill=(226, 232, 240), font=bullet_font)
            y += 34
        y += 8

    # Bottom narration box
    draw.rounded_rectangle([70, h - 165, w - 70, h - 54], radius=14, fill=(15, 23, 42), outline=(16, 185, 129), width=1)
    cap_y = h - 150
    for line in _wrap_lines(draw, narration, cap_font, w - 175)[:3]:
        draw.text((88, cap_y), line, fill=(203, 213, 225), font=cap_font)
        cap_y += 27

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
