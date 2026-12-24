import os


def _ordered_chat_gemini_keys() -> list[str]:
    ordered: list[str] = []
    for name in (
        "Google_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY",
        "Google_API_KEY2", "GOOGLE_API_KEY2", "GEMINI_API_KEY2",
        "Google_API_KEY3", "GOOGLE_API_KEY3", "GEMINI_API_KEY3",
    ):
        v = str(os.environ.get(name) or "").strip().strip('"').strip("'")
        if v and v not in ordered:
            ordered.append(v)
    try:
        from ai_keys_manager import get_active_gemini_keys  # type: ignore
        for k in (get_active_gemini_keys() or []):
            ks = str(k or "").strip()
            if ks and ks not in ordered:
                ordered.append(ks)
    except Exception:
        pass
    return ordered


def _ordered_quiz_gemini_keys() -> list[str]:
    ordered: list[str] = []
    for name in ("Google_API_KEY2", "GOOGLE_API_KEY2", "GEMINI_API_KEY2", "Google_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY"):
        v = str(os.environ.get(name) or "").strip().strip('"').strip("'")
        if v and v not in ordered:
            ordered.append(v)
    try:
        from ai_keys_manager import get_active_gemini_keys  # type: ignore
        for k in (get_active_gemini_keys() or []):
            ks = str(k or "").strip()
            if ks and ks not in ordered:
                ordered.append(ks)
    except Exception:
        pass
    return ordered


def _ordered_voice_gemini_keys() -> list[str]:
    ordered: list[str] = []
    for name in (
        "Google_API_KEY3", "GOOGLE_API_KEY3", "GEMINI_API_KEY3",
        "Google_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY",
        "Google_API_KEY2", "GOOGLE_API_KEY2", "GEMINI_API_KEY2",
    ):
        v = str(os.environ.get(name) or "").strip().strip('"').strip("'")
        if v and v not in ordered:
            ordered.append(v)
    return ordered


def _role_ordered_keys(keys: list[str], role: str = "chat") -> list[str]:
    clean = [k.strip() for k in (keys or []) if isinstance(k, str) and k.strip()]
    if len(clean) <= 1:
        return clean
    role_map = {"video": 0, "chat": 1, "quiz": 2, "voice": 3}
    idx = role_map.get((role or "chat").lower(), 0) % len(clean)
    return clean[idx:] + clean[:idx]
