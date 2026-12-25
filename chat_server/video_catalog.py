"""Pre-recorded NES 312 videos (catalog only, no generation).

Video ids: chapter.section.index (e.g. 1.1.1 = chapter 1, section 1.1, video 1). Shown to students as "CH 1".
decide() returns:
  show    - explicit request for a section/video that exists (all its videos, with links)
  replay  - explicit request, but every video of it was already shown on this device
  missing - explicit request, nothing in the catalog
  offer   - section asked about 3+ times without a video request: offer videos (never auto-play)
"""
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

CATALOG = Path(os.environ.get("VIDEO_CATALOG") or Path(__file__).resolve().parent / "videos_catalog.txt")
_CACHE: Dict[str, Any] = {"mtime": 0.0, "items": []}

_FULL_ID = re.compile(r"(?<![\d.])([1-6])\s*\.\s*([1-9])\s*\.\s*(\d{1,2})(?!\d)")
_SEC_ID = re.compile(r"(?<![\d.])([1-6])\s*\.\s*([1-9])(?![\d.])")
_CH_NUM = re.compile(r"(?:شابتر|شاب?تر|الفصل|فصل|chapter|ch\.?)\s*([1-6])(?!\d)", re.I)
_SEC_NUM = re.compile(r"(?:سكشن|قسم|section|sec\.?)\s*([1-9](?:\.[1-9]){1,2})(?![\d])", re.I)
_VIDEO_ASK = re.compile(r"فيديو|فيديوهات|video|شغّل|شغل|اعرض|play", re.I)



_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")

def _norm_text(s: str) -> str:
    return (s or "").translate(_AR_DIGITS)

def parse_catalog(text: str) -> List[Dict[str, Any]]:
    items = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 3 or not parts[0]:
            continue
        vid = parts[0]
        sec = parts[2] if len(parts) > 2 else ".".join(vid.split(".")[:2])
        try:
            ch = int(parts[1]) if len(parts) > 1 and parts[1] else int(vid.split(".")[0])
        except ValueError:
            ch = int(vid.split(".")[0])
        items.append({
            "id": vid, "chapter": ch, "section": sec,
            "title_ar": parts[3] if len(parts) > 3 else "",
            "title_en": parts[4] if len(parts) > 4 else "",
            "youtube": parts[5] if len(parts) > 5 else "",
            "keywords": [k.strip() for k in (parts[6] if len(parts) > 6 else "").split(";") if k.strip()],
        })
    return items



# --- manifest url sync ---
def _sync_manifest_urls(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    manifest_path = Path(__file__).resolve().parent.parent / "flutter_app" / "assets" / "videos_manifest.json"
    if not manifest_path.exists():
        return items
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        rows = data.get("videos") if isinstance(data, dict) else []
    except Exception:
        return items
    by_code: Dict[str, str] = {}
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        url = str(r.get("url") or "").strip()
        if not url:
            continue
        for key in (r.get("code"), r.get("id")):
            k = str(key or "").strip()
            if k:
                by_code[k] = url
                parts = k.split(".")
                if len(parts) == 3:
                    by_code.setdefault(".".join(parts[:2]), url)
    for item in items:
        vid = str(item.get("id") or "").strip()
        sec = str(item.get("section") or "").strip()
        if vid in by_code:
            item["youtube"] = by_code[vid]
        elif sec in by_code and not str(item.get("youtube") or "").strip():
            item["youtube"] = by_code[sec]
    return items

def load() -> List[Dict[str, Any]]:
    try:
        mt = CATALOG.stat().st_mtime
    except Exception:
        return []
    if _CACHE["mtime"] == mt and _CACHE["items"]:
        return _CACHE["items"]
    items = parse_catalog(CATALOG.read_text(encoding="utf-8"))
    items = _sync_manifest_urls(items)
    _CACHE.update(mtime=mt, items=items)
    return items


def ref_of(text: str) -> Optional[Dict[str, str]]:
    """Returns {'video': '1.1.1'} or {'section': '1.1'} found in the text, or None."""
    t = _norm_text(text or "")
    m = _FULL_ID.search(t)
    if m:
        return {"video": f"{m.group(1)}.{m.group(2)}.{m.group(3)}"}
    ch, sec = _CH_NUM.search(t), _SEC_NUM.search(t)
    if ch and sec:
        s = sec.group(1)
        s = s if "." in s else f"{ch.group(1)}.{s}"
        if s.startswith(ch.group(1)):
            return {"section": s}
        return {"section": f"{ch.group(1)}.{s.split('.')[-1]}"}
    m2 = _SEC_ID.search(t)
    if m2:
        return {"section": f"{m2.group(1)}.{m2.group(2)}"}
    return None


def section_of(text: str) -> Optional[str]:
    r = ref_of(text)
    if not r:
        return None
    return r.get("section") or ".".join(r["video"].split(".")[:2])


def public(v: Dict[str, Any], shown: bool) -> Dict[str, Any]:
    return {
        "id": str(v["id"]),
        "label": f"CH {v.get('chapter')}",
        "chapter": v.get("chapter"),
        "section": v.get("section"),
        "title_ar": v.get("title_ar", ""),
        "title_en": v.get("title_en", ""),
        "youtube": v.get("youtube", ""),
        "shown": shown,
    }


def _keyword_hits(text: str, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    low = (text or "").lower()
    scored = []
    for v in items:
        hits = sum(1 for k in v.get("keywords", []) if k and str(k).lower() in low)
        if hits:
            scored.append((hits, v))
    if not scored:
        return []
    best = max(h for h, _ in scored)
    return [v for h, v in scored if h == best]


def decide(question: str, past_user_msgs: Iterable[str], shown_ids: List[str]) -> Optional[Dict[str, Any]]:
    items = [
        v for v in load()
        if str(v.get("youtube") or "").strip().startswith(("https://", "http://", "local:", "file://")) or Path("videos", f"{v.get('id')}.mp4").exists()
    ]
    if not items:
        return None
    ref = ref_of(question)
    asks_video = bool(_VIDEO_ASK.search(question or "")) or bool(ref_of(question or ""))
    if asks_video:
        if ref and "video" in ref:
            matched = [v for v in items if str(v["id"]) == ref["video"]]
        elif ref and "section" in ref:
            matched = [v for v in items if v.get("section") == ref["section"]] or [v for v in items if str(v.get("id") or "").startswith(ref["section"] + ".")]
        else:
            matched = _keyword_hits(question, items)
        if not matched:
            sec_req = ref.get("section") if ref else None
            vid_req = ref.get("video") if ref else None
            return {"mode": "missing", "videos": [], "requested_section": sec_req, "requested_video": vid_req}
        vids = [public(v, str(v["id"]) in shown_ids) for v in matched]
        mode = "replay" if all(v["shown"] for v in vids) else "show"
        return {"mode": mode, "videos": vids}
    sec = section_of(question)
    if not sec:
        return None
    matched = [v for v in items if v.get("section") == sec]
    if not matched:
        return None
    past = sum(1 for m in past_user_msgs if section_of(m) == sec)
    if past >= 3 and not all(str(v["id"]) in shown_ids for v in matched):
        return {"mode": "offer", "videos": [public(v, str(v["id"]) in shown_ids) for v in matched]}
    return None
