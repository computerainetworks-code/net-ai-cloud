"""net.AI backend. Same repo, two Render services, chosen by ROLE:
  ROLE=chat  (default): chat /ask, voice /transcribe, diagrams, video catalog
  ROLE=quiz           : quizzes /quiz only (keeps the chat fast)
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

import ai_keys_manager as keys  # loads .env

ROLE = (os.environ.get("ROLE") or "chat").strip().lower()

app = FastAPI(title=f"net.AI {ROLE} server")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

if ROLE == "quiz":
    from quiz_service import router as quiz_router
    app.include_router(quiz_router)
else:
    from chat_service import router as chat_router
    from voice_service import router as voice_router
    app.include_router(chat_router)
    app.include_router(voice_router)


@app.get("/")
async def root():
    return {"service": f"net.AI {ROLE}", "ok": True}


@app.get("/health")
async def health():
    return {"ok": True, "role": ROLE, "gemini_keys": len(keys.get_active_gemini_keys()),
            "groq_keys": len(keys.get_active_groq_keys())}
