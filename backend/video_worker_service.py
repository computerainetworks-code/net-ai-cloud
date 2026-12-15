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
    t_low = (topic or "").lower()
    is_ttl = "ttl" in t_low or "time to live" in t_low or "عمر الحزمة" in t_low

    if is_ttl and is_ar:
        slides = [
            {
                "segment_label": "المقطع 1 - مقدمة",
                "heading": "المقدمة: ما هو Time To Live (TTL - عمر الحزمة)؟",
                "bullets": [
                    "Time To Live (TTL - عمر الحزمة): عداد يحدد أقصى عدد قفزات أو مدة بقاء الحزمة",
                    "Routing Loops (حلقات التوجيه): يمنع الحزم من الدوران بلا نهاية في الشبكة",
                    "الهدف: حماية الشبكة من الازدحام الناتج عن الحزم التائهة",
                ],
                "narration": "المقطع الأول، المقدمة. أهلاً بك في شرح مفهوم Time To Live أو عمر الحزمة في شبكات الحاسوب. يُعد TTL عداداً أساسياً يحدد أقصى عدد من القفزات عبر الموجهات أو المدة المسموح للحزمة بالبقاء فيها قبل إسقاطها، وذلك لمنع حلقات التوجيه غير المنتهية التي قد ترهق الشبكة عند حدوث خطأ في المسار.",
            },
            {
                "segment_label": "المقطع 2 - آلية العمل",
                "heading": "آلية عمل TTL خطوة بخطوة عند انتقال الحزمة",
                "bullets": [
                    "Source (المرسل): يضبط قيمة ابتدائية مثل 64 أو 128 في IP Header (ترويسة الحزمة)",
                    "Router (الموجه): يطرح 1 من قيمة TTL عند كل قفزة ويعيد التحقق",
                    "Time Exceeded (انقضاء الوقت): إذا وصل TTL إلى صفر، يُسقط الموجه الحزمة ويُبلغ المرسل",
                ],
                "narration": "المقطع الثاني، آلية العمل. عندما يرسل جهاز حزمة عبر الشبكة، يضع فيها قيمة ابتدائية مثل 64 أو 128 داخل ترويسة الحزمة. وفي كل مرة يستقبل فيها موجه هذه الحزمة لتوجيهها، يطرح واحداً من قيمة TTL. وإذا وصلت القيمة إلى الصفر قبل بلوغ الوجهة، يسقط الموجه الحزمة ويرسل رسالة Time Exceeded أو انقضاء الوقت للمرسل.",
            },
            {
                "segment_label": "المقطع 3 - أمثلة عملية",
                "heading": "أمثلة عملية وقيم شائعة في الشبكات",
                "bullets": [
                    "Linux و macOS: قيمة ابتدائية شائعة تساوي 64 لتقدير القفزات عبر ping",
                    "Windows: قيمة ابتدائية شائعة تساوي 128 وتُستخدم أيضاً مع traceroute",
                    "DNS Cache (ذاكرة التخزين المؤقت لنظام النطاقات): يحدد TTL مدة بقاء السجل بالثواني",
                ],
                "narration": "المقطع الثالث، أمثلة عملية. تختلف القيمة الابتدائية لـ TTL باختلاف أنظمة التشغيل، مثل 64 في لينكس وماك و128 في ويندوز. عند تشغيل أمر ping يمكنك طرح قيمة TTL الظاهرة من القيمة الابتدائية لتقدير عدد القفزات، كما تعتمد أداة traceroute على انتهاء TTL لاكتشاف المسار، وفي نظام DNS يحدد TTL مدة بقاء السجل في الكاش بالثواني.",
            },
            {
                "segment_label": "المقطع 4 - خاتمة",
                "heading": "الخاتمة: خلاصة شاملة ونقاط المراجعة",
                "bullets": [
                    "يمنع دوران الحزم للأبد وينقص بمقدار 1 عند كل موجه",
                    "يساعد في تشخيص المسارات وفهم سلوك الكاش في DNS",
                    "اختيار قيمة مناسبة يوازن بين منع الحلقات والوصول للوجهات البعيدة",
                ],
                "narration": "المقطع الرابع، الخاتمة. في الختام، يمثل Time To Live أو عمر الحزمة أداة أساسية لضمان استقرار الشبكة ومنع الحلقات غير المنتهية، حيث يتناقص عند كل موجه ويدعم تشخيص الشبكة وفهم مدة صلاحية سجلات DNS. بهذا نكون قد غطينا الموضوع بوضوح من المقدمة حتى الخاتمة.",
            },
        ]
        return slides[:target_n]

    if is_ar:
        slides = [
            {
                "segment_label": "المقطع 1 - مقدمة",
                "heading": f"المقدمة: مدخل واضح إلى {topic}",
                "bullets": [
                    "التعريف الأساسي للمفهوم وأهميته في شبكات الحاسوب",
                    "الموقع ضمن طبقات وبروتوكولات الشبكة",
                    "المشكلة العملية التي يعالجها هذا المفهوم",
                ],
                "narration": f"المقطع الأول، المقدمة. نبدأ بشرح متكامل لموضوع {topic} في شبكات الحاسوب. سنتعرف أولاً على الفكرة الأساسية للمفهوم، وموقعه ضمن عمل الشبكات، ولماذا يعد ضرورياً لفهم كيفية نقل البيانات وتنظيم الاتصال.",
            },
            {
                "segment_label": "المقطع 2 - الشرح والآلية",
                "heading": "آلية العمل والخطوات الأساسية",
                "bullets": [
                    "الخطوة الأولى: تجهيز البيانات أو الرسالة وتحديد الحقول والعناوين",
                    "الخطوة الثانية: انتقالها ومعالجتها عبر العقد أو البروتوكولات",
                    "الخطوة الثالثة: الاستقبال والتحقق والمعالجة في الطرف المقابل",
                ],
                "narration": "المقطع الثاني، آلية العمل. في آلية العمل، تمر البيانات بمراحل واضحة ومرتبة: يبدأ الطرف المرسل بتجهيز البيانات وفق القواعد المحددة، ثم تتولاها العقد أو البروتوكولات لنقلها ومعالجتها، وأخيراً تصل إلى الوجهة حيث يتم التحقق منها واستخدامها.",
            },
            {
                "segment_label": "المقطع 3 - أمثلة ومقارنة",
                "heading": "أمثلة تطبيقية واعتبارات مهمة",
                "bullets": [
                    "الجانب | السلوك الأساسي | الملاحظة التطبيقية",
                    "الأداء والموثوقية | يتحدد حسب آلية التحكم | يعتمد على طبيعة الحركة",
                    "التطبيق العملي | يظهر في سيناريوهات الشبكة الفعلية | راجع الشروط والقيود",
                ],
                "narration": "المقطع الثالث، أمثلة ومقارنة. عند تطبيق المفهوم في سيناريوهات شبكات واقعية، نلاحظ الفروق المؤثرة في الأداء والموثوقية وكيفية التعامل مع الحالات المختلفة بدقة دون خلط بين المفاهيم.",
            },
            {
                "segment_label": "المقطع 4 - خاتمة",
                "heading": "الخاتمة: ملخص شامل ونقاط المراجعة",
                "bullets": [
                    "تثبيت الفكرة الأساسية والهدف الرئيسي للموضوع",
                    "ربط الخطوات النظرية بالأمثلة التطبيقية",
                    "الانتباه للفروق الدقيقة أثناء المراجعة والاختبارات",
                ],
                "narration": "المقطع الرابع، الخاتمة. في الختام، يلخص هذا المفهوم كيفية تنظيم العمل في الشبكة وتحقيق التوازن المطلوب، وربط الفكرة الأساسية بالخطوات والأمثلة يجعل استيعابه ومراجعته أسهل وأدق.",
            },
        ]
        return slides[:target_n]

    slides_en = [
        {
            "segment_label": "Segment 1 - Introduction",
            "heading": f"Introduction: Understanding {topic}",
            "bullets": [
                "Core concept and primary role in computer networks",
                "Where it fits across network layers and protocols",
                "Key problem it addresses during communication",
            ],
            "narration": f"Segment one, introduction. Welcome to a structured explanation of {topic} in computer networks. We will cover what it means, how it works step by step, and why it matters in network communication.",
        },
        {
            "segment_label": "Segment 2 - Mechanism",
            "heading": "Step-by-Step Mechanism and Flow",
            "bullets": [
                "Step 1: prepare data, headers, or control fields at the source",
                "Step 2: forward and process across network nodes or protocols",
                "Step 3: validate and handle at the destination",
            ],
            "narration": "Segment two, mechanism. Step by step, data is prepared at the sender, moved through the network according to defined rules, and validated and processed at the destination.",
        },
        {
            "segment_label": "Segment 3 - Examples & Trade-Offs",
            "heading": "Practical Examples and Key Trade-Offs",
            "bullets": [
                "Aspect | Core Behavior | Practical Note",
                "Reliability vs Speed | Balanced by design | Depends on traffic",
                "Real Usage | Seen in network scenarios | Check constraints",
            ],
            "narration": "Segment three, examples and trade-offs. Looking at practical examples and trade-offs clarifies how reliability, overhead, and behavior show up in real network scenarios.",
        },
        {
            "segment_label": "Segment 4 - Conclusion",
            "heading": "Conclusion: Key Takeaways for Review",
            "bullets": [
                "Keep the core definition and goal clear",
                "Connect steps to concrete network examples",
                "Review key distinctions before exams",
            ],
            "narration": "Segment four, conclusion. To wrap up, keeping the core concept, step-by-step mechanism, and practical examples clear makes reviewing straightforward and reliable.",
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

    chosen_voice = ar_voice if is_ar else en_voice
    rate = "-4%" if is_ar else "-10%"
    for voice_try in [chosen_voice, "ar-SA-HamedNeural" if is_ar else "en-US-JennyNeural"]:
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
