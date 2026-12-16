import json
import random
from pathlib import Path
from typing import Any, Dict, List


def build_balanced_hard_quiz(
    total_questions: int = 10,
    difficulty: str = "hard",
    chapters: List[int] | None = None,
    seed: int | None = None,
) -> List[Dict[str, Any]]:
    bank_path = Path(__file__).resolve().parent / "quiz_bank_cache.json"
    if not bank_path.exists():
        raise FileNotFoundError(f"لم يتم العثور على ملف البنك: {bank_path}")

    raw = json.loads(bank_path.read_text(encoding="utf-8", errors="ignore"))
    all_qs = raw.get("questions", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])

    rng = random.Random(seed)
    target_chapters = chapters or [1, 2, 3, 4, 5, 6]
    diff_norm = (difficulty or "hard").strip().lower()

    # تصفية الأسئلة الصالحة حسب الصعوبة المطلوبة أولاً، ثم التوسع إذا لزم الأمر
    pool = [
        q for q in all_qs
        if isinstance(q, dict)
        and str(q.get("question") or "").strip()
        and str(q.get("answer") or "").strip()
        and str(q.get("difficulty") or "").strip().lower() == diff_norm
    ]
    if not pool:
        pool = [
            q for q in all_qs
            if isinstance(q, dict)
            and str(q.get("question") or "").strip()
            and str(q.get("answer") or "").strip()
        ]

    selected: List[Dict[str, Any]] = []
    used_keys = set()

    def _q_key(item: Dict[str, Any]) -> str:
        return f"{item.get('chapter')}::{str(item.get('question') or '').strip().lower()}"

    # 1) ضمان سؤال واحد على الأقل من كل شابتر ضمن الشابترات المحددة
    for ch in target_chapters:
        ch_candidates = [
            q for q in pool
            if int(q.get("chapter") or 0) == int(ch) and _q_key(q) not in used_keys
        ]
        if ch_candidates:
            pick = rng.choice(ch_candidates)
            selected.append(pick)
            used_keys.add(_q_key(pick))

    # 2) إكمال بقية العدد المطلوب عشوائياً من باقي الأسئلة
    remaining_candidates = [q for q in pool if _q_key(q) not in used_keys]
    rng.shuffle(remaining_candidates)

    for q in remaining_candidates:
        if len(selected) >= total_questions:
            break
        selected.append(q)
        used_keys.add(_q_key(q))

    rng.shuffle(selected)
    return selected[:total_questions]


if __name__ == "__main__":
    quiz_10 = build_balanced_hard_quiz(total_questions=10, difficulty="hard")
    by_ch: Dict[int, int] = {}
    for idx, q in enumerate(quiz_10, start=1):
        ch = int(q.get("chapter") or 0)
        by_ch[ch] = by_ch.get(ch, 0) + 1
        print(f"{idx}. [Ch.{ch} | {q.get('type')} | {q.get('difficulty')}] {q.get('question')[:95]}...")
    print("\nتوزيع الشابترات في العينة (10 أسئلة):", dict(sorted(by_ch.items())))
