import json
import re
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List


def clean_bank_file(cache_path: Path | None = None) -> Dict[str, Any]:
    p = cache_path or (Path(__file__).resolve().parent / "quiz_bank_cache.json")
    if not p.exists():
        raise FileNotFoundError(f"لم يتم العثور على الملف: {p}")

    shutil.copy2(p, p.with_suffix(".json.bak"))

    raw_text = p.read_text(encoding="utf-8", errors="ignore")
    cleaned_text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", raw_text)

    decoder = json.JSONDecoder()
    pos = 0
    length = len(cleaned_text)
    extracted: List[Dict[str, Any]] = []

    while pos < length:
        while pos < length and cleaned_text[pos].isspace():
            pos += 1
        if pos >= length:
            break
        try:
            obj, next_pos = decoder.raw_decode(cleaned_text, pos)
            pos = next_pos
            if isinstance(obj, dict):
                if isinstance(obj.get("questions"), list):
                    extracted.extend([x for x in obj["questions"] if isinstance(x, dict)])
                elif obj.get("question"):
                    extracted.append(obj)
            elif isinstance(obj, list):
                extracted.extend([x for x in obj if isinstance(x, dict)])
        except Exception:
            pos += 1

    clean_questions: List[Dict[str, Any]] = []
    seen_keys = set()

    for item in extracted:
        q_text = str(item.get("question") or "").strip()
        ans_text = str(item.get("answer") or "").strip()
        exp_text = str(item.get("explanation") or "").strip()

        if not q_text or not ans_text:
            continue

        try:
            ch = int(item.get("chapter")) if item.get("chapter") is not None else 0
        except Exception:
            ch = 0

        q_type = str(item.get("type") or "mcq").strip().lower()
        if q_type not in ("mcq", "solve"):
            q_type = "mcq"

        diff = str(item.get("difficulty") or "hard").strip().lower()
        if diff not in ("easy", "medium", "hard"):
            diff = "hard"

        opts: List[str] = []
        if q_type == "mcq" and isinstance(item.get("options"), list):
            seen_opts = set()
            for opt in item["options"]:
                s = str(opt).strip()
                if s and s.lower() not in seen_opts:
                    seen_opts.add(s.lower())
                    opts.append(s)
            if ans_text not in opts:
                matched = next((o for o in opts if o.lower() == ans_text.lower()), None)
                if matched:
                    ans_text = matched
                elif len(opts) < 4:
                    opts.append(ans_text)

        key = f"{ch}::{q_text.lower()}"
        if key in seen_keys:
            continue
        seen_keys.add(key)

        clean_questions.append({
            "id": len(clean_questions) + 1,
            "chapter": ch,
            "type": q_type,
            "difficulty": diff,
            "question": q_text,
            "options": opts if q_type == "mcq" else [],
            "answer": ans_text,
            "explanation": exp_text,
            "source": str(item.get("source") or "notebooklm_chapter_bank").strip(),
        })

    output_obj = {
        "questions": clean_questions,
        "total": len(clean_questions),
        "updated_at": int(time.time()),
    }
    p.write_text(json.dumps(output_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    by_ch: Dict[int, int] = {}
    for q in clean_questions:
        c = int(q.get("chapter") or 0)
        by_ch[c] = by_ch.get(c, 0) + 1

    return {
        "total": len(clean_questions),
        "by_chapter": dict(sorted(by_ch.items())),
    }


if __name__ == "__main__":
    summary = clean_bank_file()
    print(f"✅ تم تنظيف وترتيب quiz_bank_cache.json بنجاح! إجمالي الأسئلة: {summary['total']}")
    for ch_num, cnt in summary["by_chapter"].items():
        print(f"   - Chapter {ch_num}: {cnt} سؤال")
