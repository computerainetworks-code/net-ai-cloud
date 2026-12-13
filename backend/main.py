from pathlib import Path
import base64
import inspect
import os
from typing import Optional
import anyio
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from router_agent import answer_question, generate_quiz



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
    history: Optional[list[dict]] = Field(default=None, description="سجل المحادثة الحالية")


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
                        history=req.history,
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
            lambda: answer_question(question=final_question, top_k=req.top_k, history=req.history)
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


class TranscribeRequest(BaseModel):
    audio_base64: str = Field(..., description="ملف صوتي مرمز بصيغة Base64")
    mime_type: str = Field(default="audio/wav", description="نوع الملف الصوتي")
    language_hint: str = Field(default="ar", description="تلميح اللغة ar أو en")


def _transcribe_audio_with_gemini(audio_b64: str, mime_type: str = "audio/wav", lang: str = "ar") -> str:
    raw = (audio_b64 or "").split(",", 1)[-1].strip()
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
        for ef in (Path(__file__).resolve().parent / ".env", Path(__file__).resolve().parent.parent / ".env"):
            if ef.exists():
                try:
                    for rl in ef.read_text(encoding="utf-8", errors="ignore").splitlines():
                        s = rl.strip()
                        if s and not s.startswith("#") and "=" in s:
                            ek, ev = s.split("=", 1)
                            if ek.strip().lower() in ("google_api_key", "gemini_api_key") and ev.strip():
                                api_key = ev.strip().strip('"').strip("'")
                                break
                except Exception:
                    pass
            if api_key:
                break
    if not api_key:
        return ""

    prompt = (
        "فرّغ الكلام المنطوق في هذا المقطع الصوتي بدقة إلى نص مكتوب دون شرح أو إضافات. "
        "حافظ على الأرقام والرموز والمصطلحات التقنية لمادة شبكات الحاسوب (مثل TCP، UDP، IP، Subnet Mask، RTT، throughput، bandwidth)."
    )
    eff_mime = mime_type or "audio/wav"
    models = ("gemini-2.5-flash", "gemini-2.0-flash", "gemini-3.5-flash-lite")

    try:
        from google import genai
        from google.genai import types
        client = genai.Client(api_key=api_key)
        for model_name in models:
            try:
                resp = client.models.generate_content(
                    model=model_name,
                    contents=[
                        types.Part.from_bytes(data=audio_bytes, mime_type=eff_mime),
                        prompt,
                    ],
                )
                txt = (getattr(resp, "text", None) or "").strip()
                if txt:
                    return txt
            except Exception as e:
                print(f"[STT ERR via {model_name}]: {e}")
                continue
    except Exception:
        pass

    import requests as _req
    for model_name in models:
        try:
            r = _req.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent",
                params={"key": api_key},
                headers={"Content-Type": "application/json"},
                json={
                    "contents": [{
                        "parts": [
                            {"inline_data": {"mime_type": eff_mime, "data": raw}},
                            {"text": prompt},
                        ]
                    }]
                },
                timeout=30,
            )
            if r.status_code < 400:
                data = r.json() or {}
                cands = data.get("candidates") or []
                if cands:
                    parts = (((cands[0] or {}).get("content") or {}).get("parts")) or []
                    txt = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()
                    if txt:
                        return txt
        except Exception as e:
            print(f"[STT REST ERR via {model_name}]: {e}")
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

# === NET_AI_QUIZ_REAL_RAG_HANDLER ===
from typing import Any, List, Optional
from pydantic import BaseModel
from fastapi.responses import JSONResponse
import re as _re
import anyio as _anyio
from educational_video_service import InvalidTopicError, generate_topic_video

class _QuizInput(BaseModel):
    chapters: Optional[List[Any]] = None
    chapters_mode: Optional[str] = None
    count: Optional[int] = None
    num_questions: int = 5
    difficulty: str = "Medium"
    question_type: str = "MCQ"
    lang: str = "en"

def _parse_quiz_chapters(raw: Optional[List[Any]], max_ch: int = 6) -> List[int]:
    if not raw:
        return []
    out: List[int] = []
    for item in raw:
        if isinstance(item, bool):
            raise ValueError(f"Invalid chapter '{item}'. Please specify a chapter number between 1 and {max_ch}.")
        if isinstance(item, int):
            ch = item
        elif isinstance(item, str):
            s = item.strip()
            m = _re.fullmatch(r"(?:chapter|ch|شابتر)?\s*0*(\d+)", s, flags=_re.I)
            if not m:
                raise ValueError(f"Invalid chapter '{item}'. Please specify a chapter number between 1 and {max_ch}.")
            ch = int(m.group(1))
        else:
            raise ValueError(f"Invalid chapter '{item}'. Please specify a chapter number between 1 and {max_ch}.")
        if ch < 1 or ch > max_ch:
            raise ValueError(f"Chapter {ch} is out of range. Please choose a chapter between 1 and {max_ch}.")
        if ch not in out:
            out.append(ch)
    return out

def _normalize_qtype_for_router(qtype: str) -> str:
    t = (qtype or "mcq").strip().lower()
    if t in ("mcq & solve", "mcq_and_solve", "both", "mixed"):
        return "mixed"
    if t in ("solve", "problem", "problems"):
        return "solve"
    return "mcq"

@app.post("/quiz")
async def post_quiz_real(payload: _QuizInput):
    try:
        selected = _parse_quiz_chapters(payload.chapters, max_ch=6)
        mode = (payload.chapters_mode or ("select" if selected else "all")).strip().lower()
        if mode == "select" and not selected:
            return JSONResponse(status_code=400, content={"detail": "Please specify a chapter number between 1 and 6."})
    except ValueError as e:
        return JSONResponse(status_code=400, content={"detail": str(e)})

    q_count = int((payload.count if payload.count is not None else payload.num_questions) or 5)
    if q_count not in (5, 10, 20, 30):
        q_count = max(1, min(q_count, 30))

    diff_norm = (payload.difficulty or "medium").strip().lower()
    if diff_norm not in ("easy", "medium", "hard"):
        diff_norm = "medium"

    type_for_router = _normalize_qtype_for_router(payload.question_type)
    chapters_text = ", ".join(f"Chapter {c}" for c in selected)

    try:
        result = await _anyio.to_thread.run_sync(
            lambda: generate_quiz(
                count=q_count,
                difficulty=diff_norm,
                question_type=type_for_router,
                chapters_mode="select" if selected else "all",
                chapters_text=chapters_text,
                lang=payload.lang or "en",
            )
        )
        # تأكد من وجود نص واضح للإجابة والشرح في كل سؤال
        fixed_qs = []
        for idx, q in enumerate(result.get("questions") or [], 1):
            if not isinstance(q, dict):
                continue
            ans = str(q.get("answer") or "").strip()
            exp = str(q.get("explanation") or "").strip()
            if exp and exp.lower() not in ans.lower():
                combined_ans = f"{ans}\n\nExplanation: {exp}" if ans else f"Explanation: {exp}"
            else:
                combined_ans = ans
            q_copy = dict(q)
            q_copy["id"] = idx
            q_copy["answer"] = combined_ans or "Refer to the NES 312 chapter material for the full derivation."
            q_copy["explanation"] = exp or combined_ans
            fixed_qs.append(q_copy)

        return {
            "count": len(fixed_qs),
            "difficulty": diff_norm,
            "question_type": (payload.question_type or "mcq").strip().lower(),
            "chapters_mode": "select" if selected else "all",
            "chapters": selected,
            "questions": fixed_qs,
        }
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"detail": f"Quiz generation error: {e}"},
        )


class GenerateVideoRequest(BaseModel):
    topic: str = Field(..., min_length=1, max_length=240)
    lang: Optional[str] = "ar"


_gen_vid_dir = Path(__file__).resolve().parent / "generated_videos"
_gen_vid_dir.mkdir(parents=True, exist_ok=True)
app.mount("/generated_videos", StaticFiles(directory=str(_gen_vid_dir)), name="generated_videos")



import httpx as _httpx

VIDEO_WORKER_URL = (os.environ.get("VIDEO_WORKER_URL") or "").strip().rstrip("/")
VIDEO_SERVICE_SECRET = (os.environ.get("VIDEO_SERVICE_SECRET") or "").strip()


def _worker_headers() -> dict[str, str]:
    headers: dict[str, str] = {}
    if VIDEO_SERVICE_SECRET:
        headers["X-Video-Secret"] = VIDEO_SERVICE_SECRET
    return headers


def _full_worker_video_url(path_or_url: Optional[str]) -> Optional[str]:
    if not path_or_url:
        return None
    if path_or_url.startswith("http://") or path_or_url.startswith("https://"):
        return path_or_url
    if not VIDEO_WORKER_URL:
        return path_or_url
    return f"{VIDEO_WORKER_URL}/{path_or_url.lstrip('/')}"


@app.post("/generate-video")
async def generate_video_endpoint(req: GenerateVideoRequest):
    topic = (req.topic or "").strip()
    if not topic:
        raise HTTPException(status_code=400, detail="Topic is required.")
    lang = req.lang or "ar"

    if VIDEO_WORKER_URL:
        try:
            async with _httpx.AsyncClient(timeout=45.0) as client:
                resp = await client.post(
                    f"{VIDEO_WORKER_URL}/video/jobs",
                    json={"topic": topic, "lang": lang, "context": ""},
                    headers=_worker_headers(),
                )
            if resp.status_code == 400:
                raise HTTPException(status_code=400, detail=resp.text)
            resp.raise_for_status()
            data = resp.json()
            dl_url = _full_worker_video_url(data.get("download_url"))
            return {
                "status": data.get("status", "queued"),
                "cached": bool(data.get("cached", False)),
                "job_id": data.get("job_id"),
                "cache_key": data.get("cache_key"),
                "queue_position": data.get("queue_position"),
                "video_url": dl_url,
                "download_url": dl_url,
            }
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Dedicated video worker error: {e}")

    try:
        result = await generate_topic_video(topic=topic, lang=lang)
        return result
    except InvalidTopicError:
        msg = (
            "أدخلت موضوعاً غير واضح أو غير مناسب. يرجى إدخال موضوع أو سؤال محدد في مادة الشبكات لتوليد الفيديو."
            if lang.lower().startswith("ar")
            else "Invalid or unclear input. Please enter a specific networking topic or question to generate a video."
        )
        raise HTTPException(status_code=400, detail=msg)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Video generation failed: {e}")


@app.get("/video-status/{job_id}")
async def video_status_endpoint(job_id: str):
    if not VIDEO_WORKER_URL:
        raise HTTPException(status_code=400, detail="VIDEO_WORKER_URL is not configured.")
    try:
        async with _httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.get(
                f"{VIDEO_WORKER_URL}/video/jobs/{job_id}",
                headers=_worker_headers(),
            )
        if resp.status_code == 404:
            raise HTTPException(status_code=404, detail="Video job not found.")
        resp.raise_for_status()
        data = resp.json()
        dl_url = _full_worker_video_url(data.get("download_url"))
        return {
            **data,
            "video_url": dl_url,
            "download_url": dl_url,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Failed to fetch video job status: {e}")
