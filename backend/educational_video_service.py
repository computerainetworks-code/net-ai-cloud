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
            "Write in simple, clear, friendly Arabic suitable for a university student reviewing Computer Networks. "
            "Keep sentences direct, easy to follow, and free of overly dense academic jargon. "
            "When mentioning an English term (like TCP, UDP, Port, Segment, Handshake), keep it brief and natural inside the Arabic sentence so there is no awkward jump between languages."
        )
    else:
        lang_instruction = (
            "Write in simple, clear, student-friendly English for a Computer Networks student. "
            "Keep explanations structured, easy to grasp, and concise without unnecessary fluff."
        )

    prompt = (
        f"You are a helpful Computer Networks tutor explaining a topic clearly and simply.\n"
        f"Topic: {topic}\n\n"
        f"Guidelines:\n"
        f"- Keep explanations simple, practical, and easy to understand step by step.\n"
        f"- Progress smoothly from basic idea (Step 0) to key mechanics, examples, and summary (Step 100).\n"
        f"- {lang_instruction}\n"
        f"- Produce exactly 8 slides. Each slide should have 3 concise bullet points and a clear 4-5 sentence narration.\n"
        f"- Use the course material below if relevant, or standard networking concepts.\n\n"
        f"Return strictly valid JSON (no markdown fences) as a list of 8 objects with keys: "
        f'"title", "bullets", "narration".\n\n'
        f"Course Material Context:\n{context[:5000] if context else 'Standard Computer Networks concepts.'}"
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
                for item in parsed[:8]:
                    if not isinstance(item, dict):
                        continue
                    title = str(item.get("title") or topic).strip()
                    bullets = [str(b).strip() for b in (item.get("bullets") or []) if str(b).strip()][:4]
                    narration = str(item.get("narration") or " ".join(bullets) or title).strip()
                    cleaned_slides.append({"title": title, "bullets": bullets, "narration": narration})
                if len(cleaned_slides) >= 5:
                    return cleaned_slides
        except Exception:
            pass

    if lang_norm == "ar":
        return [
            {
                "title": f"الخطوة 0 — مدخل شامل ومفاهيم البداية: {topic}",
                "bullets": [
                    "موقع الموضوع في طبقة النقل (Transport Layer) ودوره في الشبكات",
                    "المفاهيم المحورية: Port (المنفذ)، Segment (المقطع)، Datagram (مخطط البيانات)",
                    "لماذا نحتاج إلى مقارنة دقيقة بين البروتوكولات؟",
                ],
                "narration": (
                    f"أهلاً بكم في هذا الشرح التفصيلي لموضوع {topic} ضمن مادة شبكات الحاسوب (Computer Networks). "
                    "نبدأ من الخطوة صفر لفهم الإطار العام وكيف تتواصل التطبيقات عبر الشبكة باستخدام المنافذ (Ports). "
                    "عندما يرسل تطبيق بياناته، تمر عبر طبقة النقل (Transport Layer) التي تقسمها أو تغلفها حسب البروتوكول المستخدم. "
                    "فهم هذه الأساسيات يساعد الطالب الذي يراجع المادة على استرجاع الصورة الكاملة بوضوح وثقة. "
                    "سننتقل خطوة بخطوة من التعريفات الأولية إلى التطبيقات العملية والمقارنة الشاملة."
                ),
            },
            {
                "title": "الخطوة 15 — بروتوكول TCP: المفهوم وبناء الاتصال",
                "bullets": [
                    "TCP: Transmission Control Protocol (بروتوكول التحكم بالنقل)",
                    "موجه بالاتصال (Connection-Oriented) عبر Three-Way Handshake",
                    "إقامة جلسة واضحة بين المرسل والمستقبل قبل نقل البيانات",
                ],
                "narration": (
                    "في الخطوة الخامسة عشرة نتناول بروتوكول TCP وهو اختصار Transmission Control Protocol (بروتوكول التحكم بالنقل). "
                    "يُعد TCP بروتوكولاً موجهاً بالاتصال (Connection-Oriented) مما يعني أنه ينشئ اتصالاً منطقياً أولاً قبل إرسال البيانات الفعلية. "
                    "تتم هذه الخطوة عبر المصافحة الثلاثية (Three-Way Handshake) للتأكد من جاهزية الطرفين وتحديد أرقام التسلسل الأولية. "
                    "بهذا الأسلوب يضمن TCP أن القناة مهيأة ومستقرة قبل تدفق البيانات المهمة."
                ),
            },
            {
                "title": "الخطوة 30 — الموثوقية والترتيب والتحكم في TCP",
                "bullets": [
                    "تأكيد الاستلام (ACK) وإعادة إرسال المقاطع المفقودة (Retransmission)",
                    "الحفاظ على ترتيب المقاطع (Ordering) وإعادة تجميعها بدقة",
                    "التحكم بالتدفق (Flow Control) والازدحام (Congestion Control)",
                ],
                "narration": (
                    "ننتقل إلى الخطوة الثلاثين لنفهم سر قوة TCP في ضمان جودة النقل. "
                    "كل مقطع (Segment) يرسله TCP يرتبط برقم تسلسل (Sequence Number) وينتظر إقرار استلام (Acknowledgment - ACK) من المستقبل. "
                    "إذا فُقد مقطع أو تأخر إقراره، يقوم TCP بإعادة إرساله تلقائياً حتى تصل البيانات كاملة وبالترتيب الصحيح تماماً. "
                    "كما يضبط TCP سرعة الإرسال عبر التحكم بالتدفق (Flow Control) والتحكم بالازدحام (Congestion Control) لحماية الشبكة من الإغراق."
                ),
            },
            {
                "title": "الخطوة 45 — بروتوكول UDP: السرعة والبساطة",
                "bullets": [
                    "UDP: User Datagram Protocol (بروتوكول مخطط بيانات المستخدم)",
                    "غير موجه بالاتصال (Connectionless) دون مصافحة أو انتظار اتصال",
                    "ترويسة صغيرة (Small Header) وزمن تأخير منخفض جداً (Low Latency)",
                ],
                "narration": (
                    "في الخطوة الخامسة والأربعين ندرس بروتوكول UDP وهو اختصار User Datagram Protocol (بروتوكول مخطط بيانات المستخدم). "
                    "على عكس TCP، يعمل UDP بنمط غير موجه بالاتصال (Connectionless) حيث يرسل رسائل مستقلة تُسمى Datagrams مباشرة إلى الوجهة. "
                    "لا ينتظر UDP إنشاء اتصال مسبق ولا يتابع إعادة إرسال الحزم المفقودة ولا يرتبها إذا وصلت متأخرة. "
                    "هذه البساطة تقلل حجم الترويسة (Header Overhead) وتجعل نقل البيانات سريعاً جداً مع زمن تأخير (Latency) منخفض."
                ),
            },
            {
                "title": "الخطوة 60 — الفروق الجوهرية بين TCP و UDP",
                "bullets": [
                    "الاتصال والموثوقية: موجه بالاتصال وموثوق في TCP مقابل غير موجه وبلا ضمان في UDP",
                    "الترتيب والتحكم بالازدحام: موجودان في TCP وغير موجودين في UDP",
                    "السرعة والتكلفة: TCP أدق وأثقل نسبياً، بينما UDP أسرع وأخف",
                ],
                "narration": (
                    "في الخطوة الستين نضع TCP و UDP وجهاً لوجه لنقارن بينهما بوضوح. "
                    "الفرق الأول هو الاتصال والموثوقية (Reliability): TCP يضمن التسليم والترتيب، بينما UDP يرسل بأقصى سرعة دون ضمان وصول. "
                    "الفرق الثاني هو التحكم بالازدحام (Congestion Control) وإعادة الإرسال المتوفرة في TCP والغائبة في UDP. "
                    "الفرق الثالث يظهر في السرعة وزمن التأخير (Latency) حيث يتفوق UDP في سرعة الإرسال الأولي وتقليل التأخير."
                ),
            },
            {
                "title": "الخطوة 75 — أمثلة تطبيقية متى نختار TCP ومتى نختار UDP؟",
                "bullets": [
                    "تطبيقات TCP: تصفح الويب (HTTP/HTTPS)، نقل الملفات (FTP)، البريد الإلكتروني",
                    "تطبيقات UDP: البث المباشر (Streaming)، الألعاب التفاعلية، DNS و VoIP",
                    "مثال عملي: تحميل ملف مضغوط مقابل مكالمة صوتية فورية",
                ],
                "narration": (
                    "نصل إلى الخطوة الخامسة والسبعين مع أمثلة واقعية تقرب الفكرة للطالب. "
                    "إذا كنت تحمل ملفاً برمجياً أو تفتح صفحة ويب أو ترسل بريداً إلكترونياً، فإن فقدان بايت واحد قد يفسد الملف، ولذلك نستخدم TCP. "
                    "أما في البث المباشر أو الألعاب التفاعلية أو المكالمات الصوتية (VoIP) واستعلامات DNS، فإن تأخر الحزم يفسد التجربة اللحظية، ولذلك نستخدم UDP. "
                    "ففي المكالمة الصوتية، تجاوز حزمة متأخرة أفضل بكثير من توقف الصوت لثوانٍ بانتظار إعادة إرسالها."
                ),
            },
            {
                "title": "الخطوة 90 — أخطاء شائعة ونقاط انتباه للطالب",
                "bullets": [
                    "UDP ليس بالضرورة خطأً؛ هو الخيار الأمثل للتطبيقات الفورية",
                    "TCP لا يعني انعدام التأخير؛ فالموثوقية وإعادة الإرسال لها كلفة زمنية",
                    "الانتباه إلى طبيعة البيانات: دقة كاملة أم استجابة سريعة",
                ],
                "narration": (
                    "في الخطوة التسعين نستعرض أبرز المفاهيم الخاطئة التي يقع فيها الطلاب أثناء المراجعة أو الامتحان. "
                    "البعض يظن أن UDP ضعيف أو غير مفيد لأنه لا يعيد الإرسال، والحقيقة أنه مصمم خصيصاً للسرعة والزمن الحقيقي (Real-Time). "
                    "والبعض يظن أن TCP مثالي في كل الحالات، بينما قد يسبب تأخيراً غير مرغوب في التطبيقات التفاعلية الفورية. "
                    "دائماً اربط اختيار البروتوكول بطبيعة البيانات ومتطلبات التطبيق."
                ),
            },
            {
                "title": "الخطوة 100 — الخلاصة النهائية والمراجعة السريعة",
                "bullets": [
                    "TCP: Connection-Oriented، موثوق، مرتب، يتحكم بالازدحام",
                    "UDP: Connectionless، سريع، خفيف، منخفض التأخير (Low Latency)",
                    "القاعدة الذهبية: الموثوقية والترتيب مع TCP، والسرعة الفورية مع UDP",
                ],
                "narration": (
                    "وصلنا إلى الخطوة مئة والختام الشامل لموضوعنا. "
                    "باختصار شديد: TCP يركز على الموثوقية (Reliability)، ترتيب البيانات، والتحكم بالازدحام، بينما يركز UDP على السرعة وخفة الترويسة وتقليل التأخير (Low Latency). "
                    "بهذا تكون قد راجعت الفكرة من الخطوة صفر حتى الخطوة مئة بأسلوب واضح ومترابط يخدمك في الدراسة والامتحانات."
                ),
            },
        ]

    return [
        {
            "title": f"Step 0 — Foundations & Context: {topic}",
            "bullets": [
                "Transport layer role between applications and network delivery",
                "Key terms: Ports, Segments, Datagrams, Reliability, Latency",
                "Structured progression from Step 0 to Step 100",
            ],
            "narration": (
                f"Welcome to this detailed walkthrough of {topic} for Computer Networks. "
                "We start at Step 0 to establish the transport layer context, ports, and core protocol goals. "
                "Even if you have studied this before and need a clear refresher, each step builds systematically on the previous one. "
                "Let us examine how protocols handle data delivery and trade-offs across real scenarios."
            ),
        },
        {
            "title": "Step 20 — TCP Connection & Reliability",
            "bullets": [
                "Transmission Control Protocol (TCP) is connection-oriented",
                "Three-way handshake establishes state before data transfer",
                "Acknowledgments, sequence numbers, and retransmissions ensure delivery",
            ],
            "narration": (
                "At Step 20, we examine TCP, the Transmission Control Protocol. "
                "TCP is connection-oriented and uses a handshake to establish a session before sending application data. "
                "Sequence numbers and acknowledgments allow TCP to detect missing segments and retransmit them reliably. "
                "Data is delivered to the receiving application in exact order without gaps."
            ),
        },
        {
            "title": "Step 40 — TCP Flow & Congestion Control",
            "bullets": [
                "Flow control prevents overwhelming a slower receiver",
                "Congestion control adapts sending rate to network capacity",
                "Protects links from packet drops and severe congestion",
            ],
            "narration": (
                "At Step 40, we look at how TCP regulates traffic over time. "
                "Flow control ensures the sender does not overflow the receiver buffer. "
                "Congestion control senses network congestion and adjusts transmission rates smoothly. "
                "Together, these mechanisms keep TCP reliable under changing network conditions."
            ),
        },
        {
            "title": "Step 60 — UDP Connectionless Design",
            "bullets": [
                "User Datagram Protocol (UDP) is connectionless",
                "Sends independent datagrams with minimal header overhead",
                "No handshake, no guaranteed order, and no retransmission",
            ],
            "narration": (
                "At Step 60, we turn to UDP, the User Datagram Protocol. "
                "UDP is connectionless, meaning datagrams are sent directly without setting up a connection first. "
                "It does not guarantee delivery, ordering, or retransmission of lost datagrams. "
                "Because its header is compact and overhead is minimal, UDP achieves high speed and low latency."
            ),
        },
        {
            "title": "Step 80 — Practical Comparison & Real-World Examples",
            "bullets": [
                "TCP examples: HTTP/HTTPS web browsing, FTP file transfers, email",
                "UDP examples: live video/audio streaming, gaming, DNS, VoIP",
                "Reliability and ordering vs. speed and low latency",
            ],
            "narration": (
                "At Step 80, we compare TCP and UDP through concrete examples. "
                "Web pages, file downloads, and email require TCP because missing bytes corrupt the result. "
                "Live streaming, online games, voice calls, and DNS favor UDP because low delay matters more than retransmitting old packets."
            ),
        },
        {
            "title": "Step 100 — Complete Summary & Key Takeaways",
            "bullets": [
                "TCP: connection-oriented, reliable, ordered, congestion-aware",
                "UDP: connectionless, fast, lightweight, low-latency",
                "Choose the protocol that fits the application requirement",
            ],
            "narration": (
                "At Step 100, we wrap up the core takeaway. "
                "TCP prioritizes reliability, ordering, and congestion control, while UDP prioritizes speed and low latency. "
                "Matching the protocol to the workload ensures both accuracy and responsiveness in computer networks."
            ),
        },
    ]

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


def _sanitize_display_text(text: str) -> str:
    cleaned = (text or "").replace("—", " - ").replace("–", " - ").replace("•", "-")
    return re.sub(r"\s+", " ", cleaned).strip()


def _shape_ar_run(ar_text: str) -> str:
    s = ar_text.strip()
    if not s:
        return ""
    try:
        import arabic_reshaper  # type: ignore
        from bidi.algorithm import get_display  # type: ignore
        return get_display(arabic_reshaper.reshape(s))
    except Exception:
        return s


def _draw_mixed_line(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    line_text: str,
    size: int,
    fill: tuple[int, int, int],
    bold: bool = False,
) -> None:
    """Draws Arabic and Latin/numeric runs using dedicated fonts so no glyph becomes a missing box."""
    ar_font = _load_ar_font(size, bold=bold)
    en_font = _load_en_font(size, bold=bold)
    clean = _sanitize_display_text(line_text)
    if not clean:
        return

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
        if kind == "ar":
            disp = _shape_ar_run(chunk)
            font = ar_font
        else:
            disp = chunk
            font = en_font
        draw.text((x, y), disp, fill=fill, font=font)
        bbox = draw.textbbox((x, y), disp, font=font)
        x = max(x + 4, bbox[2] + 2)


def _wrap_simple_lines(draw: ImageDraw.ImageDraw, text: str, size: int, max_w: int, bold: bool = False) -> List[str]:
    clean = _sanitize_display_text(text)
    words = clean.split()
    if not words:
        return []
    ar_font = _load_ar_font(size, bold=bold)
    en_font = _load_en_font(size, bold=bold)

    def _measure(s: str) -> int:
        f = ar_font if re.search(r"[\u0600-\u06FF]", s) else en_font
        b = draw.textbbox((0, 0), s, font=f)
        return b[2] - b[0]

    lines: List[str] = []
    cur = words[0]
    for w in words[1:]:
        cand = f"{cur} {w}"
        if _measure(cand) <= max_w:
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

    # Top accent bar and clean card container
    draw.rectangle([0, 0, w, 8], fill=(16, 185, 129))
    draw.rounded_rectangle([36, 24, w - 36, h - 24], radius=16, fill=(24, 35, 56), outline=(51, 65, 85), width=2)

    # Topic & Slide counter (using clean ASCII digits)
    _draw_mixed_line(draw, (64, 44), f"net.AI  |  {_sanitize_display_text(topic)}", 18, (52, 211, 153), bold=True)
    badge_text = f"Slide {idx} of {total}"
    draw.rounded_rectangle([w - 185, 38, w - 64, 72], radius=8, fill=(30, 41, 59), outline=(100, 116, 139), width=1)
    _draw_mixed_line(draw, (w - 168, 45), badge_text, 17, (241, 245, 249), bold=True)

    # Slide Title
    y = 88
    for line in _wrap_simple_lines(draw, title, 30, w - 150, bold=True)[:2]:
        _draw_mixed_line(draw, (64, y), line, 30, (248, 250, 252), bold=True)
        y += 40

    y += 8
    draw.line([(64, y), (w - 64, y)], fill=(51, 65, 85), width=2)
    y += 20

    # Key points
    for b in bullets[:4]:
        for line in _wrap_simple_lines(draw, f"- {b}", 22, w - 165, bold=False):
            if y > h - 195:
                break
            _draw_mixed_line(draw, (76, y), line, 22, (226, 232, 240), bold=False)
            y += 32
        y += 8

    # Summary / caption box at bottom
    draw.rounded_rectangle([64, h - 164, w - 64, h - 46], radius=12, fill=(15, 23, 42), outline=(52, 211, 153), width=1)
    cap_y = h - 148
    for line in _wrap_simple_lines(draw, narration, 18, w - 165, bold=False)[:3]:
        _draw_mixed_line(draw, (82, cap_y), line, 18, (203, 213, 225), bold=False)
        cap_y += 28

    img.save(out_png, format="PNG")

def _split_bilingual_segments(text: str, preferred_lang: str) -> List[tuple[str, str]]:
    """Splits text into cohesive ('ar', chunk) or ('en', chunk) segments while keeping short terms smooth."""
    tokens = re.findall(
        r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF]+|[A-Za-z0-9_./+-]+|[^\u0600-\u06FF\u0750-\u077F\u08A0-\u08FFA-Za-z0-9_./+-]+",
        text,
    )
    raw_segs: List[tuple[str, str]] = []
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
                raw_segs.append((cur_lang, merged))
            cur_lang = tok_lang
            cur_buf = [tok]

    if cur_buf:
        merged = "".join(cur_buf).strip()
        if re.search(r"[\u0600-\u06FFA-Za-z0-9]", merged):
            raw_segs.append((cur_lang or preferred_lang, merged))

    if not raw_segs:
        return [(preferred_lang, text)]

    # Avoid tiny 1-2 word English fragments interrupting Arabic narration unless preferred_lang == 'en'
    if preferred_lang == "ar":
        smoothed: List[tuple[str, str]] = []
        for lang, chunk in raw_segs:
            words = chunk.split()
            if lang == "en" and len(words) <= 2 and smoothed and smoothed[-1][0] == "ar":
                prev_lang, prev_txt = smoothed[-1]
                smoothed[-1] = (prev_lang, f"{prev_txt} {chunk}")
            elif smoothed and smoothed[-1][0] == lang:
                prev_lang, prev_txt = smoothed[-1]
                smoothed[-1] = (prev_lang, f"{prev_txt} {chunk}")
            else:
                smoothed.append((lang, chunk))
        return smoothed or raw_segs

    merged_same: List[tuple[str, str]] = []
    for lang, chunk in raw_segs:
        if merged_same and merged_same[-1][0] == lang:
            merged_same[-1] = (lang, f"{merged_same[-1][1]} {chunk}")
        else:
            merged_same.append((lang, chunk))
    return merged_same



_TTS_SEM = asyncio.Semaphore(2)
_FFMPEG_SEM = asyncio.Semaphore(1)

async def _synth_one_part(idx: int, seg_lang: str, seg_text: str, ar_voice: str, en_voice: str, tmp_dir: Path) -> Optional[Path]:
    voice = en_voice if seg_lang == "en" else ar_voice
    p_mp3 = tmp_dir / f"part_{idx:02d}.mp3"
    try:
        rate_arg = "-10%" if seg_lang == "en" else "+0%"
        comm = edge_tts.Communicate(text=seg_text, voice=voice, rate=rate_arg)
        await asyncio.wait_for(comm.save(str(p_mp3)), timeout=25.0)
        if p_mp3.exists() and p_mp3.stat().st_size > 0:
            return p_mp3
    except Exception:
        return None
    return None


async def _synth_narration_to_mp3(narration: str, out_mp3: Path, preferred_lang: str, tmp_dir: Path) -> None:
    ar_voice = _env("EDGE_TTS_AR_VOICE") or "ar-SA-HamedNeural"
    en_voice = _env("EDGE_TTS_EN_VOICE") or "en-US-AndrewNeural"

    parts = _split_bilingual_segments(narration, preferred_lang)
    tasks = [
        _synth_one_part(idx, seg_lang, seg_text, ar_voice, en_voice, tmp_dir)
        for idx, (seg_lang, seg_text) in enumerate(parts)
    ]
    results = await asyncio.gather(*tasks)
    part_files: List[Path] = [p for p in results if p is not None]

    if not part_files:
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
            dur = max(8.0, _probe_duration(mp3_path) + 0.4)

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
                    "-t",
                    f"{dur:.2f}",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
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
        await asyncio.to_thread(
            subprocess.run,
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
