import base64
import re
from typing import Any, Dict, List

import httpx
from fastapi import APIRouter, Body as _Body, HTTPException

from common_keys import _ordered_voice_gemini_keys

router = APIRouter()

MODELS_PRIORITY = (
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
)

_HALLUCINATION_EXACT = {
    "hello", "hello.", "hello!", "hi", "hi.",
    "thank you", "thank you.", "thanks", "thanks.", "you", "bye", "bye.",
}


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


def _build_transcription_prompt(lang_hint: str = "") -> str:
    return (
        "Transcribe the spoken audio verbatim in the exact language(s) spoken "
        "(Arabic, English, or mixed Arabic-English). "
        "Do NOT translate, paraphrase, invent words, or hallucinate. "
        "If the audio is silent, noise, or unintelligible, return an empty string."
    )


def _clean_transcript(raw_txt: str) -> str:
    txt = (raw_txt or "").strip()
    if len(txt) >= 2 and txt[0] == txt[-1] and txt[0] in ('"', "'", "`"):
        txt = txt[1:-1].strip()
    txt = re.sub(r"\s+", " ", txt).strip()
    low = txt.lower()
    if low in _HALLUCINATION_EXACT or re.fullmatch(r"(hello[\s,!.]*){2,}", low, re.IGNORECASE):
        return ""
    return txt


@router.post("/transcribe")
async def transcribe_audio_endpoint(payload: Dict[str, Any] = _Body(default={})) -> Dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    b64_str = str(data.get("audio_base64") or "").strip()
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

    if len(audio_bytes) < 800:
        return {"text": "", "error": "audio_too_short_or_silent"}

    mime_type = _normalize_mime_type(raw_mime, audio_bytes)
    encoded_audio = base64.b64encode(audio_bytes).decode("ascii")

    prompt_text = (
        "You are a fast, accurate speech-to-text transcriber for Computer Networks (NES 312).\n"
        "The speaker may speak Arabic, English, or mix Arabic and English in the same sentence "
        "(e.g., Arabic words with English networking terms like TCP, UDP, IP, DNS, subnet, router, packet, RTT, window, "
        "or English sentences with Arabic words).\n"
        "Rules:\n"
        "1) Transcribe EXACTLY what was spoken in the spoken language(s). Do NOT translate between Arabic and English.\n"
        "2) If the audio is silent, noise, or unclear, return empty text (never output 'hello' or filler words).\n"
        "3) Output ONLY the transcript text without quotes or commentary."
    )

    keys: List[str] = (_ordered_voice_gemini_keys() or [])[:4]
    if not keys:
        return {"text": "", "error": "No Gemini API key configured for voice transcription"}

    last_err = ""
    async with httpx.AsyncClient(timeout=12.0) as client:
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
                                {"text": prompt_text},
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
                    if resp.status_code == 429:
                        last_err = f"{model_name} HTTP 429"
                        break
                    if resp.status_code != 200:
                        last_err = f"{model_name} HTTP {resp.status_code}"
                        continue

                    payload_resp = resp.json()
                    cands = payload_resp.get("candidates") or []
                    if not cands:
                        last_err = f"{model_name} empty candidates"
                        continue

                    parts = ((cands[0].get("content") or {}).get("parts") or [])
                    raw_transcript = " ".join(
                        str(p.get("text") or "").strip()
                        for p in parts
                        if isinstance(p, dict) and str(p.get("text") or "").strip()
                    ).strip()

                    transcript = _clean_transcript(raw_transcript)
                    if transcript:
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
