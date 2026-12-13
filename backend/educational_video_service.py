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
            "Write the explanation primarily in clear, natural Arabic for an Arabic-speaking Computer Networks student. "
            "Whenever you use a technical English term (such as TCP, UDP, Segment, Datagram, Packet, Port, Handshake, Reliability, Latency, Flow Control, Congestion Control), "
            "write the English term alongside a clear Arabic translation/explanation in the same sentence so both Arabic and English technical terms are understood. "
            "Keep full sentences in Arabic rather than long English-only paragraphs."
        )
    else:
        lang_instruction = (
            "Write the entire explanation and narration in clear, thorough English suitable for a Computer Networks (NES 312) student."
        )

    prompt = (
        f"You are an expert Computer Networks (NES 312) professor recording a comprehensive, well-paced educational video.\n"
        f"Topic requested by student: {topic}\n\n"
        f"Target pacing & depth:\n"
        f"- Total spoken duration should naturally be around 3 to 5 minutes when narrated at a calm, clear educational pace.\n"
        f"- Start at Step 0 (foundations, problem motivation, core definitions) and progress systematically through detailed mechanics, worked examples, and edge cases up to Step 100 (full summary and review).\n"
        f"- Explain clearly even for a student who studied the topic earlier and needs a thorough refresher without skipping steps.\n"
        f"- Language rule: {lang_instruction}\n"
        f"- Produce exactly 8 structured slides. Each slide must have 3-4 clear, substantive bullet points and a thorough narration of 5-7 sentences.\n"
        f"- Use the course material context below as primary reference and complete standard NES 312 networking details accurately.\n\n"
        f"Return strictly valid JSON (no markdown fences) as a JSON list of 8 objects, each with:\n"
        f'  - "title": clear slide title with step label\n'
        f'  - "bullets": list of 3 to 4 informative bullet points\n'
        f'  - "narration": thorough spoken explanation (5-7 sentences)\n\n'
        f"Course Material Context:\n{context[:6500] if context else 'Standard NES 312 Computer Networks curriculum.'}"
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
    if not text or not any("\u0600" <= ch <= "\u06FF" for ch in text):
        return text
    try:
        import arabic_reshaper  # type: ignore
        from bidi.algorithm import get_display  # type: ignore
        return get_display(arabic_reshaper.reshape(text))
    except Exception:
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

    draw.rectangle([0, 0, w, 10], fill=(16, 185, 129))
    draw.rounded_rectangle([32, 24, w - 32, h - 24], radius=18, fill=(24, 35, 56), outline=(71, 85, 105), width=2)

    hdr_font = _load_font(20, bold=True)
    title_font = _load_font(34, bold=True)
    bullet_font = _load_font(24, bold=False)
    cap_font = _load_font(19, bold=False)

    top_label = _shape_arabic_if_needed(f"net.AI  •  {topic}")
    draw.text((64, 46), top_label, fill=(52, 211, 153), font=hdr_font)
    draw.rounded_rectangle([w - 150, 40, w - 60, 76], radius=10, fill=(30, 41, 59), outline=(100, 116, 139), width=1)
    draw.text((w - 130, 47), f"{idx} / {total}", fill=(248, 250, 252), font=hdr_font)

    y = 92
    for line in _wrap_lines(draw, _shape_arabic_if_needed(title), title_font, w - 140)[:2]:
        draw.text((64, y), line, fill=(248, 250, 252), font=title_font)
        y += 42

    y += 8
    draw.line([(64, y), (w - 64, y)], fill=(71, 85, 105), width=2)
    y += 18

    for b in bullets[:4]:
        shaped_b = _shape_arabic_if_needed(f"•  {b}")
        for line in _wrap_lines(draw, shaped_b, bullet_font, w - 155):
            if y > h - 195:
                break
            draw.text((76, y), line, fill=(226, 232, 240), font=bullet_font)
            y += 33
        y += 8

    draw.rounded_rectangle([64, h - 168, w - 64, h - 48], radius=14, fill=(15, 23, 42), outline=(52, 211, 153), width=1)
    cap_y = h - 154
    for line in _wrap_lines(draw, _shape_arabic_if_needed(narration), cap_font, w - 165)[:3]:
        draw.text((82, cap_y), line, fill=(203, 213, 225), font=cap_font)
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
            dur = max(18.0, _probe_duration(mp3_path) + 0.6)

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
