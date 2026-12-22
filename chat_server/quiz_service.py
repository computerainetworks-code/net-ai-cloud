"""Quiz routes. All logic lives in quiz_engine.py (grounded, verified, hard, chapter-locked)."""
from typing import Any

from fastapi import APIRouter, Body as _Body

import quiz_engine

router = APIRouter()


@router.post("/quiz")
@router.post("/generate-quiz")
@router.post("/quiz/generate")
@router.post("/generate_quiz")
async def generate_quiz_endpoint(payload: dict[str, Any] = _Body(default={})) -> dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    try:
        count = max(1, min(40, int(data.get("count", data.get("num_questions", data.get("limit", 10))) or 10)))
    except Exception:
        count = 10
    chapters = quiz_engine.parse_chapters(data.get("chapters", data.get("chapter")))
    q_type = str(data.get("question_type") or data.get("type") or "mixed").strip().lower()
    try:
        return await quiz_engine.generate_quiz(count, chapters, q_type)
    except Exception as exc:
        return {"ok": False, "source": "quiz_error", "detail": str(exc)[:200], "questions": [], "quiz": []}
