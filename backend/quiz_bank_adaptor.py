import json
import random
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

BACKEND_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND_DIR))

try:
    import ai_keys_manager as keys_mgr  # type: ignore
except Exception:
    keys_mgr = None  # type: ignore


def load_bank_questions(bank_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    p = bank_path or (BACKEND_DIR / "quiz_bank_cache.json")
    if not p.exists():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return []
    items = raw.get("questions", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    return [
        q for q in items
        if isinstance(q, dict)
        and str(q.get("question") or "").strip()
        and str(q.get("answer") or "").strip()
    ]


def select_bank_sample(
    count: int = 10,
    chapters: Optional[List[int]] = None,
    seed: Optional[int] = None,
    bank_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """
    يختار عدداً محدداً من الأسئلة (مثلاً 5، 10، 20، 30) من بنك الكويزات المحلي،
    ويضمن سؤالاً واحداً على الأقل من كل شابتر ضمن الشابترات المحددة ثم يكمل عشوائياً.
    """
    pool = load_bank_questions(bank_path)
    if not pool:
        return []

    rng = random.Random(seed)
    target_n = max(1, int(count or 10))
    ch_list = chapters or sorted({int(q.get("chapter") or 0) for q in pool if int(q.get("chapter") or 0) > 0})

    selected: List[Dict[str, Any]] = []
    used_keys = set()

    def _q_key(item: Dict[str, Any]) -> str:
        return f"{item.get('chapter')}::{str(item.get('question') or '').strip().lower()}"

    # 1) سؤال واحد على الأقل من كل شابتر متاح
    for ch in ch_list:
        if len(selected) >= target_n:
            break
        candidates = [
            q for q in pool
            if int(q.get("chapter") or 0) == int(ch) and _q_key(q) not in used_keys
        ]
        if candidates:
            chosen = dict(rng.choice(candidates))
            selected.append(chosen)
            used_keys.add(_q_key(chosen))

    # 2) إكمال العدد المطلوب عشوائياً من باقي الأسئلة
    remaining = [q for q in pool if _q_key(q) not in used_keys]
    rng.shuffle(remaining)
    for q in remaining:
        if len(selected) >= target_n:
            break
        chosen = dict(q)
        selected.append(chosen)
        used_keys.add(_q_key(chosen))

    rng.shuffle(selected)
    return selected[:target_n]


def _extract_json_array(raw_text: str) -> List[Dict[str, Any]]:
    cleaned = (raw_text or "").strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("[")
    end = cleaned.rfind("]")
    if start != -1 and end != -1 and end > start:
        try:
            parsed = json.loads(cleaned[start : end + 1])
            if isinstance(parsed, list):
                return [x for x in parsed if isinstance(x, dict)]
        except Exception:
            pass
    return []


def _light_fallback_adjust(items: List[Dict[str, Any]], difficulty: str) -> List[Dict[str, Any]]:
    """تعديل خفيف محلي مضمون في حال عدم توفر استجابة من مزود خارجي."""
    d = (difficulty or "hard").strip().lower()
    out: List[Dict[str, Any]] = []
    for idx, q in enumerate(items, start=1):
        item = dict(q)
        item["id"] = idx
        item["difficulty"] = d
        q_text = str(item.get("question") or "").strip()
        exp_text = str(item.get("explanation") or "").strip()

        if d == "hard":
            item["question"] = f"[Challenging / Edge Case] {q_text}"
            if exp_text and "Edge-case note" not in exp_text:
                item["explanation"] = f"{exp_text} (Hard level: verify boundary conditions and exact units.)"
        elif d == "easy":
            item["question"] = f"[Simplified] {q_text}"
            if exp_text and "Simplified hint" not in exp_text:
                item["explanation"] = f"Simplified hint: focus on the core concept directly. {exp_text}"
        else:
            item["difficulty"] = "medium"
        out.append(item)
    return out


def adapt_questions_for_difficulty(
    questions: List[Dict[str, Any]],
    difficulty: str = "hard",
) -> List[Dict[str, Any]]:
    """
    يرسل الأسئلة المختارة للـ API لتعديلها حسب المستوى المطلوب:
    - hard: يصعّب الأسئلة ويعمّقها مع الحفاظ على صحة الإجابة والشرح والخيارات.
    - medium: يجعلها بمستوى متوسط واضح ومباشر.
    - easy: يجعلها أسهل بشيء بسيط ومباشر.
    """
    if not questions:
        return []

    d = (difficulty or "hard").strip().lower()
    if d not in ("easy", "medium", "hard"):
        d = "hard"

    if d == "hard":
        level_instruction = (
            "Make these questions HARDER and more analytical: add multi-step reasoning, subtle protocol/edge-case nuances, "
            "or tighter constraints while keeping the exact chapter topic and 100% consistent numbers, options, answer, and explanation."
        )
    elif d == "medium":
        level_instruction = (
            "Adjust these questions to a clear, well-balanced MEDIUM difficulty: keep the core concept and accuracy intact "
            "without unnecessary trickiness, ensuring answer, explanation, and 4 distinct options (for mcq) match consistently."
        )
    else:
        level_instruction = (
            "Make these questions SLIGHTLY EASIER (just a bit simpler and clearer, not overly trivial): simplify phrasing "
            "and make the step direct while keeping the same chapter concept, accurate answer, clear explanation, and 4 distinct options (for mcq)."
        )

    if keys_mgr is not None and hasattr(keys_mgr, "generate_text_with_fallback"):
        compact_input = [
            {
                "id": i + 1,
                "chapter": q.get("chapter"),
                "type": q.get("type", "mcq"),
                "question": q.get("question"),
                "options": q.get("options", []),
                "answer": q.get("answer"),
                "explanation": q.get("explanation", ""),
            }
            for i, q in enumerate(questions)
        ]

        prompt = (
            f"Target difficulty: {d.upper()}.\n"
            f"{level_instruction}\n"
            "Return ONLY a valid JSON array with the same number of items using keys: "
            "'chapter', 'type', 'difficulty', 'question', 'options', 'answer', 'explanation'.\n"
            f"Input questions:\n{json.dumps(compact_input, ensure_ascii=False)}"
        )

        try:
            raw_resp, _ = keys_mgr.generate_text_with_fallback(
                prompt=prompt,
                system_instruction="Output strictly valid JSON array only. Keep answer and explanation 100% accurate.",
                temperature=0.3,
            )
            adapted_raw = _extract_json_array(raw_resp)
            if len(adapted_raw) == len(questions):
                final_items: List[Dict[str, Any]] = []
                for idx, (orig, mod) in enumerate(zip(questions, adapted_raw), start=1):
                    q_txt = str(mod.get("question") or orig.get("question") or "").strip()
                    ans_txt = str(mod.get("answer") or orig.get("answer") or "").strip()
                    exp_txt = str(mod.get("explanation") or orig.get("explanation") or "").strip()
                    q_type = str(mod.get("type") or orig.get("type") or "mcq").strip().lower()
                    if q_type not in ("mcq", "solve"):
                        q_type = "mcq"

                    opts: List[str] = []
                    if q_type == "mcq":
                        raw_opts = mod.get("options") if isinstance(mod.get("options"), list) else orig.get("options", [])
                        seen_o = set()
                        for o in (raw_opts or []):
                            s = str(o).strip()
                            if s and s.lower() not in seen_o:
                                seen_o.add(s.lower())
                                opts.append(s)
                        if len(opts) < 2:
                            opts = list(orig.get("options") or [])
                        if ans_txt not in opts and opts:
                            matched = next((o for o in opts if o.lower() == ans_txt.lower()), None)
                            if matched:
                                ans_txt = matched
                            else:
                                opts[-1] = ans_txt

                    final_items.append({
                        "id": idx,
                        "chapter": int(orig.get("chapter") or 0),
                        "type": q_type,
                        "difficulty": d,
                        "question": q_txt,
                        "options": opts if q_type == "mcq" else [],
                        "answer": ans_txt,
                        "explanation": exp_txt,
                        "source": "quiz_bank_cache_adapted",
                    })
                return final_items
        except Exception:
            pass

    return _light_fallback_adjust(questions, d)


def generate_quiz_from_bank(
    count: int = 10,
    difficulty: str = "hard",
    chapters: Optional[List[int]] = None,
    seed: Optional[int] = None,
) -> List[Dict[str, Any]]:
    base_sample = select_bank_sample(count=count, chapters=chapters, seed=seed)
    return adapt_questions_for_difficulty(base_sample, difficulty=difficulty)


if __name__ == "__main__":
    sample = generate_quiz_from_bank(count=10, difficulty="hard")
    print(f"✅ تم توليد {len(sample)} أسئلة من البنك وتهيئتها لمستوى '{sample[0]['difficulty'] if sample else 'hard'}'.")
    for item in sample:
        print(f" - #{item['id']} [Ch.{item['chapter']} | {item['type']}] {item['question'][:80]}...")
