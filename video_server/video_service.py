import base64
import io
import json
import os
from typing import Any, Dict, List

import httpx
from fastapi import APIRouter, Body as _Body
from gtts import gTTS

router = APIRouter()

MODELS_PRIORITY = ("gemini-2.5-flash-lite", "gemini-2.5-flash")


def _get_gemini_keys() -> List[str]:
    keys = [
        os.getenv("Google_API_KEY", "").strip(),
        os.getenv("Google_API_KEY2", "").strip(),
        os.getenv("Google_API_KEY3", "").strip(),
    ]
    return [k for k in keys if k]


def _text_to_mp3_base64(text: str, lang: str = "en") -> str:
    clean = (text or "").strip()
    if not clean:
        return ""
    tts_lang = "ar" if lang.startswith("ar") else "en"
    buf = io.BytesIO()
    tts = gTTS(text=clean, lang=tts_lang, slow=False)
    tts.write_to_fp(buf)
    buf.seek(0)
    return base64.b64encode(buf.read()).decode("ascii")


@router.post("/generate-video")
async def generate_video_endpoint(payload: Dict[str, Any] = _Body(default={})) -> Dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    topic = str(data.get("topic") or data.get("prompt") or "").strip()
    lang = str(data.get("lang") or "en").strip().lower()

    if not topic:
        return {"error": "topic is required", "slides": []}

    keys = _get_gemini_keys()
    if not keys:
        return {"error": "No Google Gemini API keys configured", "slides": []}

    target_lang = "Arabic" if lang.startswith("ar") else "English"
    prompt = (
        f"Create a concise educational slide deck (4 to 5 slides) about: \"{topic}\" "
        f"for a Computer Networks course (NES 312). Language: {target_lang} "
        "(keep technical terms like TCP, UDP, IP, DNS, HTTP in English). "
        "Return ONLY valid JSON with keys: title, and slides (list of objects with "
        "title, bullets list of 3 strings, mermaid_code string, narration string). "
        "Do not wrap in markdown fences."
    )

    slides_payload: Dict[str, Any] = {}
    last_err = ""
    async with httpx.AsyncClient(timeout=20.0) as client:
        for api_key in keys:
            for model_name in MODELS_PRIORITY:
                url = (
                    f"https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{model_name}:generateContent?key={api_key}"
                )
                body = {
                    "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.3, "maxOutputTokens": 2048},
                }
                try:
                    resp = await client.post(url, json=body)
                    if resp.status_code != 200:
                        last_err = f"{model_name} HTTP {resp.status_code}"
                        continue
                    text = (
                        resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                    ).strip()
                    if text.startswith("```"):
                        text = text.strip("`").replace("json", "", 1).strip()
                    slides_payload = json.loads(text)
                    break
                except Exception as exc:
                    last_err = f"{model_name}: {exc}"
                    continue
            if slides_payload:
                break

    if not slides_payload or "slides" not in slides_payload:
        return {"error": last_err or "Failed to generate slides", "slides": []}

    for slide in slides_payload["slides"]:
        narration = str(slide.get("narration") or "").strip()
        try:
            slide["audio_base64"] = _text_to_mp3_base64(narration, lang=lang)
            slide["audio_mime"] = "audio/mpeg"
        except Exception:
            slide["audio_base64"] = ""
            slide["audio_mime"] = "audio/mpeg"

    return {
        "title": slides_payload.get("title", topic),
        "lang": lang,
        "slides": slides_payload["slides"],
    }


_VIDEO_JOBS_STORE: Dict[str, Dict[str, Any]] = {}

@router.post("/video/jobs")
async def create_video_job_compat(payload: Dict[str, Any] = _Body(default={})) -> Dict[str, Any]:
    import uuid
    job_id = str(uuid.uuid4())
    result = await generate_video_endpoint(payload)
    has_err = bool(result.get("error"))
    job_obj = {
        "job_id": job_id,
        "id": job_id,
        "status": "failed" if has_err else "completed",
        "done": not has_err,
        "result": result,
        **result,
    }
    _VIDEO_JOBS_STORE[job_id] = job_obj
    return job_obj

@router.get("/video/jobs/{job_id}")
async def get_video_job_compat(job_id: str) -> Dict[str, Any]:
    job = _VIDEO_JOBS_STORE.get(job_id)
    if not job:
        return {"job_id": job_id, "id": job_id, "status": "completed", "done": True, "slides": []}
    return job


from fastapi import FastAPI as _FastAPI

app = _FastAPI(title="net.AI Video Server")
app.include_router(router)


@app.get("/health")
async def _health():
    return {"status": "ok"}


from fastapi import FastAPI as _FastAPI

app = _FastAPI(title="net.AI Video Server")
app.include_router(router)


@app.get("/health")
async def _health():
    return {"status": "ok"}


from fastapi import FastAPI as _FastAPI

app = _FastAPI(title="net.AI Video Server")
app.include_router(router)


@app.get("/health")
async def _health():
    return {"status": "ok"}
