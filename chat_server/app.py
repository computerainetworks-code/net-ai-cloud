"""net.AI chat server: chat (/ask), voice (/transcribe), quiz (/quiz), mermaid diagrams.

Run locally:   uvicorn app:app --host 0.0.0.0 --port 8000
Render start:  uvicorn app:app --host 0.0.0.0 --port $PORT
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

import ai_keys_manager as keys  # loads .env automatically
from chat_service import router as chat_router
from voice_service import router as voice_router
from quiz_service import router as quiz_router

app = FastAPI(title="net.AI Chat Server")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

app.include_router(chat_router)
app.include_router(voice_router)
app.include_router(quiz_router)


@app.get("/")
async def root():
    return {"service": "net.AI chat server", "ok": True}


@app.get("/health")
async def health():
    return {
        "ok": True,
        "gemini_keys": len(keys.get_active_gemini_keys()),
        "groq_keys": len(keys.get_active_groq_keys()),
    }

# Mermaid strict rule: always use `flowchart TD` or `sequenceDiagram`, short alphanumeric node IDs like A[Start] --> B[End], avoid special characters or unquoted parentheses inside labels.
