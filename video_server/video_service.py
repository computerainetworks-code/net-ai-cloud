from pathlib import Path
import asyncio as _asyncio
import base64
import io
import json
import os
import time as _time
from typing import Any, Dict, List
import urllib.request
import uuid as _uuid

import httpx
from fastapi import APIRouter, Body as _Body, FastAPI as _FastAPI, HTTPException as _HTTPException, Request as _Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse as _FileResponse
from gtts import gTTS

router = APIRouter()

MODELS_PRIORITY = ("gemini-3.5-flash-lite", "gemini-flash-lite-latest")


def _get_gemini_keys() -> List[str]:
    keys = [
        os.getenv("Google_API_KEY", "").strip(),
        os.getenv("Google_API_KEY2", "").strip(),
        os.getenv("Google_API_KEY3", "").strip(),
        os.getenv("GEMINI_API_KEY", "").strip(),
    ]
    seen: List[str] = []
    for k in keys:
        if k and k not in seen:
            seen.append(k)
    return seen


def _fetch_course_chunks(topic: str, top_k: int = 3) -> List[Dict[str, str]]:
    api_key = (os.environ.get("PINECONE_API_KEY") or "").strip()
    index_name = (os.environ.get("PINECONE_INDEX_NAME") or "netaiproj").strip()
    namespace = (os.environ.get("PINECONE_NAMESPACE") or "__default__").strip()
    if not api_key or not index_name or not topic.strip():
        return []

    host = ""
    try:
        from pinecone import Pinecone  # type: ignore

        pc = Pinecone(api_key=api_key)
        desc = pc.describe_index(index_name)
        host = getattr(desc, "host", None) or (desc.get("host") if isinstance(desc, dict) else "")
    except Exception:
        host = ""

    if not host:
        return []
    if not str(host).startswith("http"):
        host = f"https://{host}"

    url = f"{host}/namespaces/{namespace}/documents/search"
    payload = json.dumps({
        "top_k": max(2, min(int(top_k or 3), 5)),
        "include_fields": ["chunk_text", "title"],
        "score_by": [
            {"type": "embed", "field": "chunk_text", "query": topic[:600]}
        ],
    }).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Api-Key": api_key,
            "X-Pinecone-API-Version": "2026-07",
        },
    )

    chunks_out: List[Dict[str, str]] = []
    seen_keys: set[str] = set()
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        matches = data.get("matches") or data.get("documents") or data.get("results") or []
        for m in matches:
            if not isinstance(m, dict):
                continue
            txt = str(m.get("chunk_text") or m.get("text") or m.get("content") or "").strip()
            title_s = str(m.get("title") or m.get("_id") or "NES 312 Chunk").strip()
            if not txt:
                continue
            dedup_key = txt[:180].lower()
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)
            chunks_out.append({"title": title_s, "text": txt[:1100]})
            if len(chunks_out) >= max(2, min(int(top_k or 3), 3)):
                break
    except Exception:
        return []

    return chunks_out


def _text_to_mp3_base64(text: str, lang: str = "ar") -> str:
    clean = (text or "").strip()
    if not clean:
        return ""
    tts_lang = "ar" if lang.startswith("ar") else "en"
    buf = io.BytesIO()
    tts = gTTS(text=clean, lang=tts_lang, slow=False)
    tts.write_to_fp(buf)
    buf.seek(0)
    return base64.b64encode(buf.read()).decode("ascii")


def _estimate_duration_sec(narration: str) -> int:
    words = [w for w in (narration or "").split() if w.strip()]
    if not words:
        return 15
    return max(12, min(45, int(round(len(words) / 2.3))))


@router.post("/generate-video")
async def generate_video_endpoint(payload: Dict[str, Any] = _Body(default={})) -> Dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    topic = str(data.get("topic") or data.get("prompt") or "").strip()
    lang = str(data.get("lang") or "ar").strip().lower()
    chunk_count = max(2, min(int(data.get("chunk_count") or 3), 3))

    if not topic or len(topic) < 3 or len(set(topic.replace(" ", ""))) < 3:
        return {"error": "الموضوع قصير أو غير واضح. اكتب موضوعاً من مادة شبكات الحاسوب (NES 312).", "slides": []}

    keys = _get_gemini_keys()
    if not keys:
        return {"error": "No Google Gemini API keys configured", "slides": []}

    course_chunks = await _asyncio.to_thread(_fetch_course_chunks, topic, chunk_count)
    chunks_context = (
        "\n---\n".join(f"[{c['title']}] {c['text']}" for c in course_chunks)
        if course_chunks
        else f"Topic: {topic} (NES 312 Computer Networks)"
    )

    is_ar = lang.startswith("ar")
    if is_ar:
        language_instruction = (
            "Write a sharp, clear explanation script (total video ~60 to 120 seconds across 3 slides) "
            "in natural everyday spoken Arabic (عامية أردنية/بيضاء مفهومة للطالب الجامعي، بدون فصحى جامدة أو ركاكة). "
            "Keep technical terms in English AND explain them briefly in Arabic (e.g. TCP Handshake، Congestion Control، Subnetting). "
            "If the topic contains a problem or question, solve it step by step clearly. "
            "Explain how and why it works instead of reading slide bullets verbatim."
        )
    else:
        language_instruction = (
            "Write a short, clear, natural explanation script (total video ~60 to 120 seconds across 3 slides) "
            "in conversational English for a student, explaining the concept intuitively rather than reading raw slide text verbatim."
        )

    prompt = (
        f"You are an instructor creating a short 1-2 minute video explanation for NES 312 (Computer Networks) "
        f"about: \"{topic}\".\n"
        f"{language_instruction}\n"
        f"The audio narration will be spoken by a Text-to-Speech voice: keep each slide narration concise, natural, "
        f"and easy to follow (around 25-40 words per slide).\n"
        f"Use these retrieved course chunks as your factual ground:\n{chunks_context}\n\n"
        f"Return ONLY valid JSON with keys:\n"
        f"- \"title\": short clear title\n"
        f"- \"slides\": list of 3 slide objects, each with:\n"
        f"    * \"title\": short slide heading\n"
        f"    * \"bullets\": list of 3 concise visual points shown on the slide (NOT a wall of text)\n"
        f"    * \"mermaid_code\": simple diagram code or empty string\n"
        f"    * \"narration\": natural spoken explanation script for this slide (explains the idea clearly, never reads bullets word-for-word)\n"
        f"Do not wrap in markdown code fences."
    )

    slides_payload: Dict[str, Any] = {}
    last_err = ""
    async with httpx.AsyncClient(timeout=25.0) as client:
        for api_key in keys:
            for model_name in MODELS_PRIORITY:
                url = (
                    f"https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{model_name}:generateContent?key={api_key}"
                )
                body = {
                    "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.4, "maxOutputTokens": 2048},
                }
                try:
                    resp = await client.post(url, json=body)
                    if resp.status_code != 200:
                        last_err = f"{model_name} HTTP {resp.status_code}"
                        continue
                    text = resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
                    if text.startswith("```"):
                        text = text.strip("`").replace("json", "", 1).strip()
                    slides_payload = json.loads(text)
                    break
                except Exception as exc:
                    last_err = f"{model_name}: {exc}"
                    continue
            if slides_payload:
                break

    if not slides_payload or "slides" not in slides_payload or not isinstance(slides_payload["slides"], list):
        return {"error": last_err or "Failed to generate slides", "slides": [], "source_chunks": course_chunks}

    total_sec = 0
    for idx, slide in enumerate(slides_payload["slides"]):
        if not isinstance(slide, dict):
            continue
        narration = str(slide.get("narration") or "").strip()
        dur = _estimate_duration_sec(narration)
        slide["duration_sec"] = dur
        slide["slide_index"] = idx
        total_sec += dur
        try:
            audio_b64 = await _asyncio.to_thread(_text_to_mp3_base64, narration, lang)
            slide["audio_base64"] = audio_b64
            slide["audio_mime"] = "audio/mpeg"
        except Exception:
            slide["audio_base64"] = ""
            slide["audio_mime"] = "audio/mpeg"

    return {
        "title": slides_payload.get("title", topic),
        "lang": lang,
        "estimated_duration_sec": total_sec,
        "source_chunks": course_chunks,
        "slides": slides_payload["slides"],
    }


def _persist_video_artifact(job_id: str, cache_key: str, result_obj: Any) -> Path:
    out_dir = Path("/tmp/net_ai_videos")
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_key = "".join(ch for ch in (cache_key or job_id) if ch.isalnum() or ch in ("-", "_")) or job_id
    artifact_path = out_dir / f"{safe_key}.json"
    artifact_path.write_text(json.dumps(result_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    return artifact_path


def _sanitize_download_url(raw_dl: Any, cache_key: str) -> str:
    s = str(raw_dl or "").strip()
    if not s or s.lower() in ("null", "none", "undefined"):
        return f"/video/file/{cache_key}"
    return s


_VIDEO_JOBS: Dict[str, Dict[str, Any]] = {}

app = _FastAPI(title="net.AI Video Server")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
app.include_router(router)


@app.get("/health")
async def _health():
    import datetime as _dt
    now = _dt.datetime.now(_dt.timezone.utc)
    tomorrow = (now + _dt.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return {
        "status": "ok",
        "ok": True,
        "server_date": now.strftime("%Y-%m-%d"),
        "reset_at_epoch": int(tomorrow.timestamp()),
    }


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
            ck = str(result.get("cache_key") or result.get("file_key") or result.get("id") or job_id).strip()
            dl = _sanitize_download_url(result.get("download_url") or result.get("video_url"), ck)
            job["cache_key"] = ck
            job["download_url"] = dl
            _persist_video_artifact(job_id, ck, result)
            job["status"] = "completed"
            job["progress"] = 100
            job["artifact_type"] = "slides_json"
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
    lang = str(payload.get("lang") or payload.get("language") or "ar").strip().lower()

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


@app.get("/video/file/{file_key}")
async def serve_video_file(file_key: str):
    if not file_key or file_key.strip().lower() in ("null", "none", "undefined"):
        raise _HTTPException(status_code=404, detail="Invalid video file key")
    clean_key = file_key.strip()
    base_key = clean_key.split(".", 1)[0]
    search_dirs = [
        Path("/tmp/net_ai_videos"),
        Path("/tmp"),
        Path("/tmp/videos"),
        Path(__file__).resolve().parent,
    ]
    safe_base = "".join(ch for ch in base_key if ch.isalnum() or ch in ("-", "_"))
    out_dir = Path("/tmp/net_ai_videos").resolve()
    media_map = {
        ".mp4": "video/mp4",
        ".webm": "video/webm",
        ".mov": "video/quicktime",
        ".mp3": "audio/mpeg",
        ".wav": "audio/wav",
        ".json": "application/json",
        ".txt": "text/plain",
    }
    for d in search_dirs:
        if not d.exists():
            continue
        d_res = d.resolve()
        for ext in (".mp4", ".webm", ".mov", ".mp3", ".wav", ".json", ".txt"):
            cand = (d_res / f"{safe_base}{ext}").resolve()
            if str(cand).startswith(str(d_res)) and cand.is_file():
                return _FileResponse(path=str(cand), media_type=media_map.get(ext, "application/octet-stream"), filename=cand.name)
    for pattern in (f"*{clean_key}*", f"*{safe_base}*"):
        if out_dir.exists():
            for candidate in out_dir.rglob(pattern):
                if candidate.is_file() and candidate.suffix.lower() in media_map:
                    return _FileResponse(path=str(candidate), media_type=media_map[candidate.suffix.lower()], filename=candidate.name)
    raise _HTTPException(status_code=404, detail=f"Video file not found on server for key: {clean_key}")
