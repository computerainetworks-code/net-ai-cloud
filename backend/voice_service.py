import base64
from typing import Any, Dict, List

import httpx
from fastapi import APIRouter, Body as _Body, HTTPException

from common_keys import _ordered_voice_gemini_keys

router = APIRouter()

MODELS_PRIORITY = (
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
    "gemini-flash-latest",
)


def _normalize_mime_type(mime_type: str, audio_bytes: bytes) -> str:
    m = (mime_type or "").strip().lower()
    if m in ("audio/wav", "audio/x-wav", "audio/wave"):
        return "audio/wav"
    if m in ("audio/mp4", "audio/m4a", "audio/x-m4a", "audio/aac"):
        return "audio/mp4"
    if m in ("audio/ogg", "audio/opus", "application/ogg"):
        return "audio/ogg"
    if m in ("audio/webm",):
        return "audio/webm"
    if m in ("audio/mpeg", "audio/mp3"):
        return "audio/mpeg"

    if audio_bytes.startswith(b"RIFF") and b"WAVE" in audio_bytes[:16]:
        return "audio/wav"
    if audio_bytes.startswith(b"OggS"):
        return "audio/ogg"
    if audio_bytes.startswith(b"\x1a\x45\xdf\xa3"):
        return "audio/webm"
    if b"ftyp" in audio_bytes[:16]:
        return "audio/mp4"
    return "audio/wav"


@router.post("/transcribe")
async def transcribe_audio_endpoint(payload: Dict[str, Any] = _Body(default={})) -> Dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    b64_str = str(data.get("audio_base64") or "").strip()
    lang = str(data.get("lang") or "ar").strip().lower()
    raw_mime = str(data.get("mime_type") or "audio/wav").strip()

    if not b64_str:
        return {"text": "", "error": "empty audio_base64"}

    if "," in b64_str and b64_str.lower().startswith("data:"):
        header_part, b64_str = b64_str.split(",", 1)
        b64_str = b64_str.strip()
        if ";base64" in header_part and ":" in header_part:
            parsed_mime = header_part.split(":", 1)[1].split(";", 1)[0].strip()
            if parsed_mime:
                raw_mime = parsed_mime

    try:
        audio_bytes = base64.b64decode(b64_str, validate=False)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid base64 audio: {exc}")

    if len(audio_bytes) < 500:
        return {"text": "", "error": "audio_too_short_or_silent"}

    mime_type = _normalize_mime_type(raw_mime, audio_bytes)
    encoded_audio = base64.b64encode(audio_bytes).decode("ascii")

    is_ar = lang.startswith("ar")
    lang_hint = (
        "Transcribe the spoken audio accurately in Arabic (keep English networking terms like TCP, UDP, IP, DNS, HTTP, router, packet, subnet as spoken). "
        "Return ONLY the transcribed text without extra notes or quotes."
        if is_ar
        else "Transcribe the spoken audio accurately in English (keep Arabic or technical terms if spoken). "
        "Return ONLY the transcribed text without extra notes or quotes."
    )

    keys: List[str] = _ordered_voice_gemini_keys() or []
    if not keys:
        return {"text": "", "error": "No Gemini API key configured for voice transcription"}

    last_err = ""
    async with httpx.AsyncClient(timeout=8.0) as client:
        for api_key in keys:
            for model_name in MODELS_PRIORITY:
                url = (
                    f"https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{model_name}:generateContent?key={api_key}"
                )
                body = {
                    "contents": [
                        {
                            "role": "user",
                            "parts": [
                                {"text": lang_hint},
                                {"inlineData": {"mimeType": mime_type, "data": encoded_audio}},
                            ],
                        }
                    ],
                    "generationConfig": {
                        "temperature": 0.0,
                        "maxOutputTokens": 512,
                    },
                }
                try:
                    resp = await client.post(url, json=body)
                    if resp.status_code != 200:
                        last_err = f"{model_name} HTTP {resp.status_code}"
                        continue

                    payload_resp = resp.json()
                    cands = payload_resp.get("candidates") or []
                    if not cands:
                        last_err = f"{model_name} empty candidates"
                        continue

                    parts = ((cands[0].get("content") or {}).get("parts") or [])
                    transcript = " ".join(
                        str(p.get("text") or "").strip()
                        for p in parts
                        if isinstance(p, dict) and str(p.get("text") or "").strip()
                    ).strip()

                    if transcript:
                        if len(transcript) >= 2 and transcript[0] == transcript[-1] and transcript[0] in ('"', "'"):
                            transcript = transcript[1:-1].strip()
                        return {
                            "text": transcript,
                            "provider": "gemini",
                            "model": model_name,
                            "mime_type": mime_type,
                        }
                except Exception as exc:
                    last_err = f"{model_name}: {exc}"
                    continue

    return {"text": "", "error": last_err or "transcription_failed"}
