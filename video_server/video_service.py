from pathlib import Path
import base64
import io
import json
import os
from typing import Any, Dict, List

import httpx
from fastapi import APIRouter, Body as _Body
from gtts import gTTS

router = APIRouter()

MODELS_PRIORITY = ("gemini-3.5-flash-lite", "gemini-flash-lite-latest")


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



def _persist_video_artifact(job_id: str, cache_key: str, result_obj: Any) -> str:
    out_dir = Path("/tmp/net_ai_videos")
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_key = "".join(ch for ch in (cache_key or job_id) if ch.isalnum() or ch in ("-", "_")) or job_id
    # If base64 mp4/audio exists in result, write binary file; otherwise write JSON/text bundle so download never 404s
    mp4_path = out_dir / f"{safe_key}.mp4"
    if isinstance(result_obj, dict):
        for b64_key in ("video_base64", "mp4_base64", "audio_base64"):
            b64_val = str(result_obj.get(b64_key) or "").strip()
            if b64_val:
                try:
                    raw_bytes = base64.b64decode(b64_val)
                    if raw_bytes:
                        mp4_path.write_bytes(raw_bytes)
                        return str(mp4_path)
                except Exception:
                    pass
    bundle_path = out_dir / f"{safe_key}.json"
    bundle_path.write_text(json.dumps(result_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(bundle_path)

def _sanitize_download_url(raw_dl: Any, cache_key: str) -> str:
    s = str(raw_dl or "").strip()
    if not s or s.lower() in ("null", "none", "undefined"):
        return f"/video/file/{cache_key}"
    return s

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


# === VIDEO JOBS ENDPOINTS ===
import asyncio as _asyncio
import time as _time
import uuid as _uuid
from fastapi import HTTPException as _HTTPException, Request as _Request

_VIDEO_JOBS: Dict[str, Dict[str, Any]] = {}


async def _run_video_job(job_id: str, topic: str, lang: str, raw_payload: Dict[str, Any]) -> None:
    job = _VIDEO_JOBS.get(job_id)
    if not job:
        return
    job["status"] = "processing"
    job["progress"] = 20
    try:
        merged = dict(raw_payload)
        merged.setdefault("topic", topic)
        merged.setdefault("lang", lang)
        result = await generate_video_endpoint(merged)
        if isinstance(result, dict) and result.get("error"):
            job["status"] = "failed"
            job["error"] = str(result["error"])
            job["progress"] = 100
        else:
            ck = ""
            dl = ""
            if isinstance(result, dict):
                ck = str(result.get("cache_key") or result.get("file_key") or result.get("id") or job_id).strip()
                dl = _sanitize_download_url(result.get("download_url") or result.get("video_url"), ck)
            else:
                ck = job_id
                dl = f"/video/file/{ck}"
            job["cache_key"] = ck
            job["download_url"] = dl
            ck = ""
            dl = ""
            if isinstance(result, dict):
                ck = str(result.get("cache_key") or result.get("file_key") or result.get("id") or job_id).strip()
                dl = _sanitize_download_url(result.get("download_url") or result.get("video_url"), ck)
            else:
                ck = job_id
                dl = f"/video/file/{ck}"
            job["cache_key"] = ck
            job["download_url"] = dl
            _persist_video_artifact(job_id, ck, result)
            job["status"] = "completed"
            job["progress"] = 100
            job["result"] = result
            job["video"] = result
    except Exception as exc:
        job["status"] = "failed"
        job["error"] = str(exc)
        job["progress"] = 100
    finally:
        job["updated_at"] = _time.time()


@app.post("/video/jobs")
async def create_video_job(request: _Request):
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    topic = str(
        payload.get("topic")
        or payload.get("prompt")
        or payload.get("title")
        or payload.get("text")
        or ""
    ).strip()
    lang = str(payload.get("lang") or payload.get("language") or "en").strip().lower()

    if not topic:
        raise _HTTPException(status_code=400, detail="topic or prompt is required")

    job_id = str(_uuid.uuid4())
    now = _time.time()
    job_record: Dict[str, Any] = {
        "job_id": job_id,
        "id": job_id,
        "status": "queued",
        "progress": 5,
        "topic": topic,
        "lang": lang,
        "created_at": now,
        "updated_at": now,
    }
    _VIDEO_JOBS[job_id] = job_record
    _asyncio.create_task(_run_video_job(job_id, topic, lang, payload))
    return job_record


@app.get("/video/jobs/{job_id}")
async def get_video_job(job_id: str):
    job = _VIDEO_JOBS.get(job_id)
    if not job:
        raise _HTTPException(status_code=404, detail="Video job not found")
    return job


@app.delete("/video/jobs/{job_id}")
async def delete_video_job(job_id: str):
    _VIDEO_JOBS.pop(job_id, None)
    return {"deleted": True, "job_id": job_id}


from fastapi.responses import FileResponse as _FileResponse, Response as _Response

@app.get("/video/file/{file_key}")
async def serve_video_file(file_key: str):
    if not file_key or file_key.strip().lower() in ("null", "none", "undefined"):
        raise _HTTPException(status_code=404, detail="Invalid video file key")
    clean_key = file_key.strip()
    base_key = clean_key.split(".", 1)[0]
    search_dirs = [
        Path("/tmp"),
        Path("/tmp/net_ai_videos"),
        Path("/tmp/videos"),
        Path(__file__).resolve().parent,
        Path(__file__).resolve().parent / "output",
        Path(__file__).resolve().parent / "videos",
    ]
    exts = (".mp4", ".webm", ".mov", ".mp3", ".wav", ".json", ".txt")
    for pattern in (f"*{clean_key}*", f"*{base_key}*"):
        for d in search_dirs:
            if not d.exists():
                continue
            for candidate in d.rglob(pattern):
                if candidate.is_file() and candidate.suffix.lower() in exts:
                    media = "video/mp4" if candidate.suffix.lower() == ".mp4" else (
                        "application/json" if candidate.suffix.lower() == ".json" else "application/octet-stream"
                    )
                    return _FileResponse(path=str(candidate), media_type=media, filename=candidate.name)
    raise _HTTPException(status_code=404, detail=f"Video file not found on server for key: {clean_key}")
