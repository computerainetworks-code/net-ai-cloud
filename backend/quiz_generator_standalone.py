import json
import random
import time
from pathlib import Path
from typing import Any, Dict, List, Optional


def _load_strict_bank(base_dir: Path) -> List[Dict[str, Any]]:
    """
    يقرأ الأسئلة الموجودة فعلياً في ملفات بنك الأسئلة دون اختراع أي سؤال أو معلومة خارجية.
    """
    project_root = base_dir.parent
    candidates = [
        base_dir / "quiz_bank_cache.json",
        project_root / "database" / "quiz_bank.json",
    ]
    loaded: List[Dict[str, Any]] = []
    seen_questions = set()

    for file_path in candidates:
        if not file_path.exists() or file_path.stat().st_size == 0:
            continue
        try:
            raw = json.loads(file_path.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            continue

        if isinstance(raw, dict):
            entries = raw.get("questions") or raw.get("items") or raw.get("bank") or []
        elif isinstance(raw, list):
            entries = raw
        else:
            entries = []

        for item in entries:
            if not isinstance(item, dict):
                continue
            q_text = str(item.get("question") or "").strip()
            answer = item.get("answer")
            if not q_text or answer is None or str(answer).strip() == "":
                continue
            key = q_text.lower()
            if key in seen_questions:
                continue
            seen_questions.add(key)

            ch_val = item.get("chapter")
            try:
                ch_int = int(ch_val) if ch_val is not None else None
            except (ValueError, TypeError):
                ch_int = None

            opts = item.get("options")
            clean_opts = [str(o).strip() for o in opts] if isinstance(opts, list) and opts else []

            loaded.append({
                "id": item.get("id"),
                "chapter": ch_int,
                "type": str(item.get("type") or ("mcq" if clean_opts else "solve")).strip().lower(),
                "difficulty": str(item.get("difficulty") or "medium").strip().lower(),
                "question": q_text,
                "options": clean_opts,
                "answer": str(answer).strip(),
                "explanation": str(item.get("explanation") or "").strip(),
            })

    return loaded


def generate_batch_strict_from_chapter(
    bank: List[Dict[str, Any]],
    count: int,
    chapter: Optional[int] = None,
    difficulty: Optional[str] = None,
    seed: Optional[int] = None,
) -> Dict[str, Any]:
    """
    يولّد دفعة من الأسئلة (5 / 10 / 20 / 30) بالاعتماد الصارم على الأسئلة الموجودة في بنك الشابتر
    فقط، دون تعديل نص السؤال أو اختراع خيارات أو إجابات من خارج المادة.
    """
    started_at = time.perf_counter()
    rng = random.Random(seed)

    if not bank:
        elapsed_ms = (time.perf_counter() - started_at) * 1000.0
        return {
            "requested_count": count,
            "actual_count": 0,
            "chapter": chapter,
            "elapsed_ms": round(elapsed_ms, 3),
            "questions": [],
            "error": "بنك الأسئلة فارغ أو غير موجود؛ لم يتم توليد أسئلة لتجنب اختراع محتوى خارج المادة.",
        }

    pool = list(bank)
    if chapter is not None:
        ch_filtered = [q for q in pool if q.get("chapter") == chapter]
        if not ch_filtered:
            elapsed_ms = (time.perf_counter() - started_at) * 1000.0
            return {
                "requested_count": count,
                "actual_count": 0,
                "chapter": chapter,
                "elapsed_ms": round(elapsed_ms, 3),
                "questions": [],
                "error": f"لا توجد أسئلة مسجلة للشابتر {chapter} في بنك الأسئلة.",
            }
        pool = ch_filtered

    if difficulty:
        diff_l = difficulty.strip().lower()
        diff_filtered = [q for q in pool if q.get("difficulty") == diff_l]
        if diff_filtered:
            pool = diff_filtered

    rng.shuffle(pool)

    selected: List[Dict[str, Any]] = []
    while len(selected) < count:
        for base_q in pool:
            if len(selected) >= count:
                break
            q_copy = {
                "index": len(selected) + 1,
                "chapter": base_q.get("chapter"),
                "type": base_q.get("type"),
                "difficulty": base_q.get("difficulty"),
                "question": base_q.get("question"),
                "options": list(base_q.get("options") or []),
                "answer": base_q.get("answer"),
                "explanation": base_q.get("explanation"),
            }
            selected.append(q_copy)

    elapsed_ms = (time.perf_counter() - started_at) * 1000.0
    return {
        "requested_count": count,
        "actual_count": len(selected),
        "chapter": chapter,
        "elapsed_ms": round(elapsed_ms, 3),
        "questions": selected,
    }


def format_batch_report(batch: Dict[str, Any], show_all_questions: bool = True) -> str:
    lines: List[str] = []
    req_c = batch["requested_count"]
    act_c = batch["actual_count"]
    ch = batch["chapter"]
    ms = batch["elapsed_ms"]

    ch_label = f"الشابتر {ch}" if ch is not None else "جميع الشابترات المتاحة في البنك"
    lines.append("=" * 72)
    lines.append(f"الدفعة: {req_c} أسئلة | المُولَّد فعلياً: {act_c} | النطاق: {ch_label}")
    lines.append(f"الوقت المستغرق لتوليد هذه الدفعة: {ms:.3f} ms ({ms / 1000.0:.6f} sec)")
    lines.append("=" * 72)

    if batch.get("error"):
        lines.append(f"[تنبيه]: {batch['error']}")
        return "\n".join(lines)

    if show_all_questions:
        for q in batch["questions"]:
            lines.append(f"\n[{q['index']}] (Chapter: {q['chapter']} | Type: {q['type']} | Level: {q['difficulty']})")
            lines.append(f"السؤال: {q['question']}")
            if q["options"]:
                lines.append("الخيارات:")
                for idx_opt, opt in enumerate(q["options"], start=1):
                    lines.append(f"   {idx_opt}) {opt}")
            lines.append(f"الجواب: {q['answer']}")
            if q.get("explanation"):
                lines.append(f"التوضيح (من البنك): {q['explanation']}")

    return "\n".join(lines)


def run_batches(
    batch_sizes: List[int] = [5, 10, 20, 30],
    chapter: Optional[int] = None,
    difficulty: Optional[str] = None,
    show_questions: bool = True,
) -> None:
    backend_dir = Path(__file__).resolve().parent
    bank = _load_strict_bank(backend_dir)

    print(f"عدد الأسئلة المعتمدة في بنك الشابترات بدون اختراع: {len(bank)}")
    total_started = time.perf_counter()

    for idx, size in enumerate(batch_sizes, start=1):
        batch = generate_batch_strict_from_chapter(
            bank=bank,
            count=size,
            chapter=chapter,
            difficulty=difficulty,
            seed=100 + idx,
        )
        print(format_batch_report(batch, show_all_questions=show_questions))

    total_ms = (time.perf_counter() - total_started) * 1000.0
    print("=" * 72)
    print(f"إجمالي وقت تشغيل جميع الدفعات ({batch_sizes}): {total_ms:.3f} ms ({total_ms / 1000.0:.6f} sec)")
    print("=" * 72)


if __name__ == "__main__":
    # لتحديد شابتر معين مثلاً شابتر 1: غيّر chapter=None إلى chapter=1
    run_batches(batch_sizes=[5, 10, 20, 30], chapter=None, difficulty=None, show_questions=True)


# --- LOCAL_QUIZ_BANK_ONLY_GUARD ---
import json as _json_bank
import random as _rand_bank
from pathlib import Path as _Path_bank

def _load_local_quiz_bank_questions(chapter=None, difficulty=None, q_type=None, limit=10):
    bank_path = _Path_bank(__file__).resolve().parent / "quiz_bank_cache.json"
    if not bank_path.exists():
        return []
    try:
        raw = _json_bank.loads(bank_path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return []
    items = raw.get("questions", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    pool = [q for q in items if isinstance(q, dict) and q.get("question") and q.get("answer")]

    if chapter is not None and str(chapter).strip().lower() not in ("", "all", "0", "none"):
        try:
            ch_num = int(str(chapter).replace("Chapter", "").replace("ch", "").strip())
            matched_ch = [q for q in pool if int(q.get("chapter") or 0) == ch_num]
            if matched_ch:
                pool = matched_ch
        except Exception:
            pass

    if difficulty and str(difficulty).strip().lower() not in ("", "all", "any"):
        diff_l = str(difficulty).strip().lower()
        matched_d = [q for q in pool if str(q.get("difficulty") or "").strip().lower() == diff_l]
        if matched_d:
            pool = matched_d

    if q_type and str(q_type).strip().lower() not in ("", "all", "any", "mixed"):
        type_l = str(q_type).strip().lower()
        matched_t = [q for q in pool if str(q.get("type") or "").strip().lower() == type_l]
        if matched_t:
            pool = matched_t

    _rand_bank.shuffle(pool)
    return pool[: max(1, int(limit or 10))]


# === QUIZ_BANK_LOCAL_API_HOOK ===
import sys as _sys_qhook
from pathlib import Path as _Path_qhook
from typing import Any as _Any_qhook, Dict as _Dict_qhook, List as _List_qhook, Optional as _Optional_qhook

_BACKEND_HOOK_DIR = _Path_qhook(__file__).resolve().parent
if str(_BACKEND_HOOK_DIR) not in _sys_qhook.path:
    _sys_qhook.path.insert(0, str(_BACKEND_HOOK_DIR))

from quiz_bank_adaptor import generate_quiz_from_bank as _generate_quiz_from_bank  # type: ignore

def serve_local_bank_quiz(
    count: int = 10,
    difficulty: str = "hard",
    chapters: _Optional_qhook[_List_qhook[int]] = None,
    seed: _Optional_qhook[int] = None,
) -> _Dict_qhook[str, _Any_qhook]:
    items = _generate_quiz_from_bank(
        count=max(1, int(count or 10)),
        difficulty=(difficulty or "hard").strip().lower(),
        chapters=chapters,
        seed=seed,
    )
    return {
        "ok": True,
        "source": "quiz_bank_cache_local",
        "difficulty": (difficulty or "hard").strip().lower(),
        "count": len(items),
        "questions": items,
        "quiz": items,
    }
