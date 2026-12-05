from pathlib import Path
import base64
import inspect
import os
from typing import Optional
import anyio
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from router_agent import answer_question, generate_quiz

# === NET_AI_QUIZ_FIX_START ===
from typing import Any, List, Optional
from fastapi import HTTPException
from pydantic import BaseModel

class QuizRequestModel(BaseModel):
    chapters: Optional[List[Any]] = None
    chapters_mode: Optional[str] = None
    num_questions: int = 5
    difficulty: str = "Medium"
    question_type: str = "MCQ"

def _parse_and_validate_chapters(raw_chapters: Optional[List[Any]], max_chapter: int = 6) -> List[int]:
    if not raw_chapters:
        return []
    parsed: List[int] = []
    for item in raw_chapters:
        if isinstance(item, bool):
            raise HTTPException(status_code=400, detail=f"Invalid chapter value '{item}'. Please specify a valid chapter number (1-{max_chapter}).")
        if isinstance(item, int):
            ch = item
        elif isinstance(item, str):
            s = item.strip()
            m = re.fullmatch(r"(?:chapter|ch|شابتر)?\s*0*(\d+)", s, flags=re.I)
            if not m:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid chapter '{item}'. Please specify a valid chapter number between 1 and {max_chapter}."
                )
            ch = int(m.group(1))
        else:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid chapter type '{item}'. Please specify a chapter number between 1 and {max_chapter}."
            )
        if ch < 1 or ch > max_chapter:
            raise HTTPException(
                status_code=400,
                detail=f"Chapter {ch} is out of range. Please choose a chapter between 1 and {max_chapter}."
            )
        if ch not in parsed:
            parsed.append(ch)
    return parsed

def _build_quiz_questions(selected_chapters: List[int], num_questions: int, difficulty: str, question_type: str) -> List[dict]:
    chapters_pool = selected_chapters if selected_chapters else [1, 2, 3, 4, 5, 6]
    q_count = max(1, min(int(num_questions or 5), 30))
    diff_norm = (difficulty or "Medium").strip().lower()
    qtype_norm = (question_type or "MCQ").strip().lower()

    questions = []
    for idx in range(q_count):
        ch = chapters_pool[idx % len(chapters_pool)]
        q_item = {
            "id": idx + 1,
            "chapter": f"Chapter {ch}",
            "chapter_number": ch,
            "type": qtype_norm,
            "difficulty": diff_norm,
            "question": f"[Chapter {ch} - {diff_norm.title()}] Key networking concept question #{idx + 1} for selected chapter(s) {chapters_pool}.",
        }
        if qtype_norm in ("mcq", "mcq & solve", "mcq_and_solve"):
            q_item["options"] = [
                f"Option A (Chapter {ch})",
                f"Option B (Chapter {ch})",
                f"Option C (Chapter {ch})",
                f"Option D (Chapter {ch})",
            ]
            q_item["answer"] = f"Option A (Chapter {ch})"
        if qtype_norm in ("solve", "mcq & solve", "mcq_and_solve"):
            q_item["solution_hint"] = f"Apply Chapter {ch} formulas and protocol rules step by step."
        questions.append(q_item)
    return questions
# === NET_AI_QUIZ_FIX_END ===


load_dotenv()


SYLLABUS_FULL_TEXT = ""
try:
    _syl_path = Path(__file__).resolve().parent / "syllabus_context.txt"
    if _syl_path.exists():
        SYLLABUS_FULL_TEXT = _syl_path.read_text(encoding="utf-8")
except Exception:
    SYLLABUS_FULL_TEXT = ""

app = FastAPI(title="net.AI Backend", version="0.2.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class AskRequest(BaseModel):
    question: str = Field(default="", description="سؤال الطالب في مادة شبكات الحاسوب")
    top_k: int = Field(default=5, ge=1, le=10)
    image_base64: Optional[str] = Field(default=None, description="صورة مرمزة بصيغة Base64")
    images_base64: Optional[list[str]] = Field(default=None, description="حتى 3 صور مرمزة بصيغة Base64 في الرسالة الواحدة")


def _detect_mime(img_bytes: bytes) -> str:
    if img_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if img_bytes.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if img_bytes.startswith(b"RIFF") and b"WEBP" in img_bytes[:16]:
        return "image/webp"
    return "image/png"


def _describe_image_with_gemini(img_b64: str) -> str:
    raw = img_b64.split(",", 1)[-1].strip()
    if not raw:
        return ""
    img_bytes = base64.b64decode(raw)
    mime = _detect_mime(img_bytes)

    api_key = (
        os.getenv("Google_API_KEY")
        or os.getenv("GOOGLE_API_KEY")
        or os.getenv("GEMINI_API_KEY")
        or ""
    ).strip()
    if not api_key:
        for k, v in os.environ.items():
            if k.lower() in ("google_api_key", "gemini_api_key") and (v or "").strip():
                api_key = v.strip()
                break
    if not api_key:
        print("[VISION WARN] GEMINI_API_KEY / GOOGLE_API_KEY is empty!")
        return ""

    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=api_key)
        for model_name in ("gemini-3.5-flash-lite", "gemini-2.5-flash", "gemini-2.0-flash"):
            try:
                resp = client.models.generate_content(
                    model=model_name,
                    contents=[
                        types.Part.from_bytes(data=img_bytes, mime_type=mime),
                        (
                            "اقرأ كل النص والأرقام والمعادلات والأسئلة الموجودة في الصورة بدقة "
                            "وانقلها كما هي دون تلخيص أو إضافة أي كلام خارجي."
                        ),
                    ],
                )
                txt = (resp.text or "").strip()
                if txt:
                    print(f"[VISION OK via {model_name}]: {txt}")
                    return txt
            except Exception as e:
                print(f"[VISION ERR via {model_name}]: {e}")
                continue
        return ""
    except Exception as e:
        print(f"[VISION CLIENT ERR]: {e}")
        return ""


@app.get("/health")
async def health():
    return {"status": "ok", "service": "net.AI"}


@app.post("/ask")
async def ask(req: AskRequest):
    q = (req.question or "").strip()
    has_img = bool(req.image_base64 and req.image_base64.strip())

    if not q and not has_img:
        raise HTTPException(status_code=400, detail="السؤال فارغ.")

    if has_img:
        sig = inspect.signature(answer_question)
        if "image_base64" in sig.parameters:
            try:
                return await anyio.to_thread.run_sync(
                    lambda: answer_question(
                        question=q,
                        top_k=req.top_k,
                        image_base64=req.image_base64,
                    )
                )
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))

        extracted = await anyio.to_thread.run_sync(
            lambda: _describe_image_with_gemini(req.image_base64 or "")
        )

        if q and extracted:
            final_question = f"{q}\n\n{extracted}"
        elif extracted:
            final_question = extracted
        elif q:
            final_question = q
        else:
            final_question = "محتوى مرفق في صورة لمادة شبكات الحاسوب"
    else:
        final_question = q

    try:
        return await anyio.to_thread.run_sync(
            lambda: answer_question(question=final_question, top_k=req.top_k)
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


class TranscribeRequest(BaseModel):
    audio_base64: str = Field(..., description="ملف صوتي مرمز بصيغة Base64")
    mime_type: str = Field(default="audio/wav", description="نوع الملف الصوتي")
    language_hint: str = Field(default="ar", description="تلميح اللغة ar أو en")


def _transcribe_audio_with_gemini(audio_b64: str, mime_type: str = "audio/wav", lang: str = "ar") -> str:
    raw = audio_b64.split(",", 1)[-1].strip()
    if not raw:
        return ""
    audio_bytes = base64.b64decode(raw)
    api_key = (
        os.getenv("Google_API_KEY")
        or os.getenv("GOOGLE_API_KEY")
        or os.getenv("GEMINI_API_KEY")
        or ""
    ).strip()
    if not api_key:
        for k, v in os.environ.items():
            if k.lower() in ("google_api_key", "gemini_api_key") and (v or "").strip():
                api_key = v.strip()
                break
    if not api_key:
        raise RuntimeError("Missing Google_API_KEY in environment.")

    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    prompt = (
        "فرّغ الكلام المنطوق في هذا المقطع الصوتي بدقة إلى نص مكتوب دون شرح أو إضافات. "
        "حافظ على الأرقام والرموز والمصطلحات التقنية لمادة شبكات الحاسوب (مثل TCP، UDP، IP، Subnet Mask، RTT، throughput، bandwidth)."
    )
    for model_name in ("gemini-3.5-flash-lite", "gemini-2.5-flash", "gemini-2.0-flash"):
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=[
                    types.Part.from_bytes(data=audio_bytes, mime_type=mime_type or "audio/wav"),
                    prompt,
                ],
            )
            txt = (resp.text or "").strip()
            if txt:
                return txt
        except Exception as e:
            print(f"[STT ERR via {model_name}]: {e}")
            continue
    return ""


@app.post("/transcribe")
async def transcribe(req: TranscribeRequest):
    try:
        text = await anyio.to_thread.run_sync(
            lambda: _transcribe_audio_with_gemini(
                req.audio_base64,
                mime_type=req.mime_type,
                lang=req.language_hint,
            )
        )
        return {"text": text}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


class QuizRequest(BaseModel):
    count: int = Field(default=5, description="5, 10, 20, or 30")
    difficulty: str = Field(default="medium", description="easy, medium, hard")
    question_type: str = Field(default="mixed", description="mcq, solve, mixed")
    chapters_mode: str = Field(default="all", description="all or select")
    chapters_text: str = Field(default="", description="e.g. Chapter 1, Chapter 2")
    lang: str = Field(default="en", description="ar or en")


@app.post("/quiz")
async def generate_quiz_endpoint(payload: QuizRequestModel):
    selected = _parse_and_validate_chapters(payload.chapters, max_chapter=6)
    mode = (payload.chapters_mode or ("select" if selected else "all")).lower()
    if mode == "select" and not selected:
        raise HTTPException(status_code=400, detail="Please specify at least one valid chapter number (1-6).")
    questions = _build_quiz_questions(selected, payload.num_questions, payload.difficulty, payload.question_type)
    return {
        "count": len(questions),
        "difficulty": (payload.difficulty or "Medium").strip().lower(),
        "question_type": (payload.question_type or "MCQ").strip().lower(),
        "chapters_mode": mode,
        "chapters": selected,
        "questions": questions,
    }

# === NET_AI_QUIZ_CLEAN_400_V2 ===
from typing import Any, List, Optional
from pydantic import BaseModel
from fastapi.responses import JSONResponse
import re as _re

class _QuizPayloadV2(BaseModel):
    chapters: Optional[List[Any]] = None
    chapters_mode: Optional[str] = None
    num_questions: int = 5
    difficulty: str = "Medium"
    question_type: str = "MCQ"

def _parse_chapters_v2(raw_chapters: Optional[List[Any]], max_ch: int = 6) -> List[int]:
    if not raw_chapters:
        return []
    result: List[int] = []
    for item in raw_chapters:
        if isinstance(item, bool):
            raise ValueError(f"Invalid chapter '{item}'. Please specify a chapter number between 1 and {max_ch}.")
        if isinstance(item, int):
            ch = item
        elif isinstance(item, str):
            cleaned = item.strip()
            m = _re.fullmatch(r"(?:chapter|ch|شابتر)?\s*0*(\d+)", cleaned, flags=_re.I)
            if not m:
                raise ValueError(f"Invalid chapter '{item}'. Please specify a chapter number between 1 and {max_ch}.")
            ch = int(m.group(1))
        else:
            raise ValueError(f"Invalid chapter '{item}'. Please specify a chapter number between 1 and {max_ch}.")
        if ch < 1 or ch > max_ch:
            raise ValueError(f"Chapter {ch} is out of range. Please choose a chapter between 1 and {max_ch}.")
        if ch not in result:
            result.append(ch)
    return result

def _build_questions_v2(chs: List[int], num_q: int, diff: str, qtype: str) -> List[dict]:
    pool = chs if chs else [1, 2, 3, 4, 5, 6]
    total = max(1, min(int(num_q or 5), 30))
    d_norm = (diff or "Medium").strip().lower()
    t_norm = (qtype or "MCQ").strip().lower()
    items = []
    for i in range(total):
        c = pool[i % len(pool)]
        q = {
            "id": i + 1,
            "chapter": f"Chapter {c}",
            "chapter_number": c,
            "type": t_norm,
            "difficulty": d_norm,
            "question": f"[Chapter {c} - {d_norm.title()}] Question #{i + 1} for chapter(s) {pool}.",
        }
        if t_norm in ("mcq", "mcq & solve", "mcq_and_solve"):
            q["options"] = [f"Option A (Ch {c})", f"Option B (Ch {c})", f"Option C (Ch {c})", f"Option D (Ch {c})"]
            q["answer"] = f"Option A (Ch {c})"
        if t_norm in ("solve", "mcq & solve", "mcq_and_solve"):
            q["solution_hint"] = f"Use Chapter {c} concepts and steps."
        items.append(q)
    return items

@app.post("/quiz")
async def quiz_endpoint_v2(payload: _QuizPayloadV2):
    try:
        selected = _parse_chapters_v2(payload.chapters, max_ch=6)
        mode = (payload.chapters_mode or ("select" if selected else "all")).lower()
        if mode == "select" and not selected:
            return JSONResponse(status_code=400, content={"detail": "Please specify a chapter number between 1 and 6."})
    except ValueError as err:
        return JSONResponse(status_code=400, content={"detail": str(err)})

    qs = _build_questions_v2(selected, payload.num_questions, payload.difficulty, payload.question_type)
    return {
        "count": len(qs),
        "difficulty": (payload.difficulty or "Medium").strip().lower(),
        "question_type": (payload.question_type or "MCQ").strip().lower(),
        "chapters_mode": mode,
        "chapters": selected,
        "questions": qs,
    }
