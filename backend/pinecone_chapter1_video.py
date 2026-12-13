from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import requests


def _load_dotenv_files() -> None:
    candidates = [
        Path(".env"),
        Path("../.env"),
        Path.home() / ".env",
    ]
    for env_path in candidates:
        if not env_path.exists():
            continue
        for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            if s.startswith("export "):
                s = s[len("export "):].strip()
            k, v = s.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v


_load_dotenv_files()


def _get_key(*names: str) -> str:
    for name in names:
        val = (os.getenv(name) or "").strip()
        if val:
            return val
    return ""


def _extract_doc_text(item: dict[str, Any]) -> str:
    doc_obj = item.get("document") if isinstance(item.get("document"), dict) else item
    meta = doc_obj.get("metadata") if isinstance(doc_obj.get("metadata"), dict) else {}

    candidates = [
        doc_obj.get("text"),
        doc_obj.get("content"),
        doc_obj.get("body"),
        doc_obj.get("chunk"),
        doc_obj.get("page_content"),
        meta.get("text"),
        meta.get("content"),
        meta.get("body"),
        meta.get("chunk"),
        meta.get("page_content"),
    ]
    for val in candidates:
        if isinstance(val, str) and val.strip():
            return val.strip()

    # إذا كانت الحقول موزعة في مفاتيح أخرى داخل المستند أو metadata
    parts: list[str] = []
    for container in (meta, doc_obj):
        if isinstance(container, dict):
            for k, v in container.items():
                if k in {"id", "vector", "values", "sparse_values", "score"}:
                    continue
                if isinstance(v, str) and len(v.strip()) > 20:
                    parts.append(f"{k}: {v.strip()}")
    return "\n".join(parts)


def fetch_chapter1_chunks_from_pinecone(top_k: int = 50) -> list[dict[str, Any]]:
    pinecone_key = _get_key("PINECONE_API_KEY", "pinecone_api_key")
    if not pinecone_key:
        raise RuntimeError("Missing PINECONE_API_KEY")

    from pinecone import Pinecone  # type: ignore

    pc = Pinecone(api_key=pinecone_key)
    index_name = os.getenv("PINECONE_INDEX", "netaiproj")
    host = (os.getenv("PINECONE_HOST") or "").strip()
    if not host:
        desc = pc.indexes.describe(index_name)
        host = getattr(desc, "host", None) or (desc.get("host") if isinstance(desc, dict) else "")
    if not host:
        raise RuntimeError("Could not resolve Pinecone index host.")
    if not host.startswith("http"):
        host = f"https://{host}"

    namespace = (os.getenv("PINECONE_NAMESPACE") or "").strip()
    ns_path = f"/namespaces/{namespace}" if namespace else "/namespaces/__default__"

    headers = {
        "Api-Key": pinecone_key,
        "Content-Type": "application/json",
        "X-Pinecone-API-Version": "2026-07",
    }

    queries = [
        "Chapter 1 introduction computer networks edge core access network packet switching",
        "network edge end systems ISP access network DSL cable FTTH packet circuit switching",
        "network core packet switching store and forward queuing delay throughput protocol layering encapsulation",
    ]

    seen_ids: set[str] = set()
    chunks: list[dict[str, Any]] = []

    for q in queries:
        r = requests.post(
            f"{host}{ns_path}/documents/search",
            headers=headers,
            json={"query": q, "top_k": max(15, top_k // len(queries))},
            timeout=25,
        )
        if not r.ok:
            continue
        data = r.json()
        raw_items = (
            data.get("results")
            or data.get("matches")
            or data.get("documents")
            or data.get("items")
            or []
        )
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            doc_obj = item.get("document") if isinstance(item.get("document"), dict) else item
            doc_id = str(doc_obj.get("id") or item.get("id") or len(chunks) + 1)
            if doc_id in seen_ids:
                continue
            seen_ids.add(doc_id)
            txt = _extract_doc_text(item)
            if txt:
                chunks.append({
                    "index": len(chunks) + 1,
                    "id": doc_id,
                    "text": txt,
                })
        if len(chunks) >= top_k:
            break

    if not chunks:
        lr = requests.post(
            f"{host}{ns_path}/documents/list",
            headers=headers,
            json={"limit": top_k},
            timeout=25,
        )
        if not lr.ok:
            raise RuntimeError(f"Pinecone documents request failed ({lr.status_code}): {lr.text[:300]}")
        ldata = lr.json()
        raw_items = ldata.get("documents") or ldata.get("items") or ldata.get("data") or []
        for idx_i, item in enumerate(raw_items, start=1):
            if not isinstance(item, dict):
                continue
            txt = _extract_doc_text(item)
            if txt:
                chunks.append({
                    "index": idx_i,
                    "id": str(item.get("id") or idx_i),
                    "text": txt,
                })

    return chunks[:top_k]


def _parse_json(raw: str) -> dict[str, Any]:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if match:
        obj = json.loads(match.group(0))
        if isinstance(obj, dict):
            return obj
    raise ValueError("Invalid JSON returned by model.")


def _safe_ascii_manim_text(s: str, max_len: int = 58) -> str:
    ascii_only = re.sub(r"[^\x20-\x7E]", "", s)
    ascii_only = re.sub(r"\s+", " ", ascii_only).strip()
    ascii_only = ascii_only.replace('"', "'").replace("\\", "/")
    return ascii_only[:max_len] or "Computer Networks - Chapter 1"


def generate_beginner_ch1_pack(language: str = "ar_en", out_dir: str = "generated_videos/ch1_first_20") -> Path:
    chunks = fetch_chapter1_chunks_from_pinecone(top_k=50)
    combined_context = "\n\n".join(
        f"[{c['index']}] {c['text']}" for c in chunks if c.get("text")
    )[:24000]

    groq_key = _get_key("Groq_API_KEY", "GROQ_API_KEY")
    openrouter_key = _get_key("OpenRouter_API_KEY", "OPENROUTER_API_KEY")
    google_key = _get_key("Google_API_KEY", "GOOGLE_API_KEY")

    prompt = f"""
You are an experienced university Computer Networks professor teaching a thorough, rigorous yet accessible lecture covering the FIRST 20 SLIDES of Chapter 1 using ONLY the retrieved course material below (supplemented with standard academic networking definitions where needed for clarity).

Critical quality rules:
1. Produce between 10 and 12 detailed scenes so the first 20 slides are genuinely covered (not a quick 3-scene summary).
2. Use a natural bilingual academic Arabic + English style (Arabic explanation with exact English technical terms in parentheses or inline, e.g., End Systems / Hosts, Packet Switching, Circuit Switching, Store-and-Forward, Queuing Delay, Throughput, ISP, Protocol, Encapsulation, PDU). NEVER invent weird transliterations like "البتوكيت" — always write "Packet" or "حزم البيانات (Packets)".
3. Ensure technical accuracy (e.g., Application, Transport, Network, Link, Physical layers in Internet stack; OSI 7 layers when contrasted).
4. Each scene's "narration" must be rich, clear, academic yet easy to follow (around 90-140 words per scene), suitable for a real university video lecture.
5. Provide a clean, valid "mermaid" diagram (flowchart LR or sequenceDiagram) for key architectural/protocol scenes.
6. Provide "en_title" and "en_subtitle" (concise ASCII English) for Manim visual slides.

Return STRICT JSON ONLY in this exact structure:
{{
  "course": "Computer Networks - Chapter 1 (Slides 1-20)",
  "lesson_title": "string",
  "scenes": [
    {{
      "scene_number": 1,
      "slide_range": "Slides 1-2",
      "title": "Arabic + English title",
      "en_title": "Short ASCII Title",
      "en_subtitle": "Short ASCII Subtitle",
      "narration": "Detailed academic Arabic explanation with exact English networking terms",
      "mermaid": "flowchart LR\\n    A[End System / Host] --> B[Access Network]\\n    B --> C[Network Core]",
      "manim_note": "Visual diagram description"
    }}
  ]
}}

Course Material:
{combined_context}
""".strip()

    raw_text = ""
    errors: list[str] = []

    if openrouter_key:
        try:
            r = requests.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={"Authorization": f"Bearer {openrouter_key}", "Content-Type": "application/json"},
                json={
                    "model": os.getenv("OPENROUTER_MODEL", "openrouter/free"),
                    "messages": [{"role": "user", "content": prompt}],
                },
                timeout=75,
            )
            r.raise_for_status()
            raw_text = r.json()["choices"][0]["message"]["content"]
        except Exception as exc:
            errors.append(f"OpenRouter: {exc}")

    if not raw_text and groq_key:
        try:
            r = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {groq_key}", "Content-Type": "application/json"},
                json={
                    "model": os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
                    "messages": [{"role": "user", "content": prompt}],
                    "response_format": {"type": "json_object"},
                    "temperature": 0.3,
                },
                timeout=60,
            )
            r.raise_for_status()
            raw_text = r.json()["choices"][0]["message"]["content"]
        except Exception as exc:
            errors.append(f"Groq: {exc}")

    if not raw_text and google_key:
        try:
            import google.generativeai as genai  # type: ignore

            genai.configure(api_key=google_key)
            model = genai.GenerativeModel(
                os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
                generation_config={"response_mime_type": "application/json", "temperature": 0.3},
            )
            resp = model.generate_content(prompt)
            raw_text = getattr(resp, "text", "") or ""
        except Exception as exc1:
            try:
                from google import genai as g_genai  # type: ignore
                from google.genai import types as genai_types  # type: ignore

                client = g_genai.Client(api_key=google_key)
                cfg = genai_types.GenerateContentConfig(response_mime_type="application/json", temperature=0.3)
                resp = client.models.generate_content(
                    model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
                    contents=prompt,
                    config=cfg,
                )
                raw_text = resp.text or ""
            except Exception as exc2:
                errors.append(f"Gemini: {exc1} | {exc2}")

    if not raw_text:
        raise RuntimeError("All LLM providers failed: " + " | ".join(errors))

    script_obj = _parse_json(raw_text)
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "script.json").write_text(json.dumps(script_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    # تنظيف ملفات mermaid القديمة قبل كتابة الجديدة
    for old_mmd in dest.glob("scene_*.mmd"):
        old_mmd.unlink(missing_ok=True)

    manim_lines = [
        "from manim import *",
        "",
        "class Chapter1Slides1To20(Scene):",
        "    def construct(self):",
    ]
    scenes = script_obj.get("scenes") or []
    for idx, sc in enumerate(scenes, start=1):
        en_t = _safe_ascii_manim_text(str(sc.get("en_title") or sc.get("title") or f"Scene {idx}"), 52)
        en_sub = _safe_ascii_manim_text(str(sc.get("en_subtitle") or sc.get("slide_range") or ""), 64)
        mmd = str(sc.get("mermaid") or "").strip()
        if mmd:
            mmd = mmd.replace("\\n", "\n")
            (dest / f"scene_{idx:02d}.mmd").write_text(mmd, encoding="utf-8")

        manim_lines.extend([
            f'        header_{idx} = Text("{en_t}", font_size=34, color=WHITE).to_edge(UP)',
            f'        sub_{idx} = Text("{en_sub}", font_size=22, color=TEAL_B).next_to(header_{idx}, DOWN, buff=0.25)',
            f'        box_{idx} = RoundedRectangle(width=10.5, height=3.6, corner_radius=0.2, color=BLUE_C).shift(DOWN * 0.4)',
            f'        label_{idx} = Text("Slide Focus: {en_sub}", font_size=24, color=YELLOW_B).move_to(box_{idx}.get_center())',
            f'        self.play(Write(header_{idx}), FadeIn(sub_{idx}))',
            f'        self.play(Create(box_{idx}), FadeIn(label_{idx}))',
            f'        self.wait(4)',
            f'        self.play(FadeOut(header_{idx}), FadeOut(sub_{idx}), FadeOut(box_{idx}), FadeOut(label_{idx}))',
        ])

    if not scenes:
        manim_lines.append("        self.wait(1)")

    (dest / "lesson_scene.py").write_text("\n".join(manim_lines) + "\n", encoding="utf-8")
    return dest


if __name__ == "__main__":
    folder = generate_beginner_ch1_pack()
    print("Generated lesson pack at:", folder)
