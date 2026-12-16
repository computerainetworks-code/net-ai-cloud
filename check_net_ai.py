import json
import time
import urllib.error
import urllib.request

BASE_URL = "https://net-ai.onrender.com"
TIMEOUT_SEC = 45


def http_json(method: str, path: str, payload: dict | None = None, timeout: int = TIMEOUT_SEC):
    url = f"{BASE_URL.rstrip('/')}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            elapsed = time.perf_counter() - t0
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = raw
            return resp.status, elapsed, parsed
    except urllib.error.HTTPError as e:
        elapsed = time.perf_counter() - t0
        body = e.read().decode("utf-8", errors="replace")
        return e.code, elapsed, {"error": body}
    except Exception as e:
        elapsed = time.perf_counter() - t0
        return 0, elapsed, {"error": str(e)}


def check_health():
    status, dt, data = http_json("GET", "/health", timeout=15)
    ok = status == 200
    print(f"[HEALTH] ok={ok} status={status} time={dt:.2f}s data={str(data)[:160]}")
    return ok


def check_chat_and_reply():
    payload = {
        "message": "اشرح باختصار الفرق بين TCP و UDP في شبكات الحاسوب.",
        "history": [],
    }
    status, dt, data = http_json("POST", "/ask", payload=payload)
    reply = ""
    if isinstance(data, dict):
        reply = str(data.get("answer") or data.get("response") or data.get("reply") or "").strip()
    ok = status == 200 and len(reply) > 10
    print(f"[CHAT/REPLY] ok={ok} status={status} time={dt:.2f}s chars={len(reply)} preview={reply[:120]!r}")
    return ok, reply


def check_diagram_response():
    payload = {
        "message": "ارسم مخطط TCP 3-way handshake بين Client و Server بشكل واضح ومرتب.",
        "history": [],
    }
    status, dt, data = http_json("POST", "/ask", payload=payload)
    text = ""
    if isinstance(data, dict):
        text = str(data.get("answer") or data.get("response") or data.get("reply") or "").strip()
    has_seq = ("sequenceDiagram" in text) or ("SYN" in text and "ACK" in text)
    ok = status == 200 and has_seq
    print(f"[DIAGRAM] ok={ok} status={status} time={dt:.2f}s has_seq={has_seq} preview={text[:140]!r}")
    return ok


def check_quiz_generation():
    payload = {
        "count": 3,
        "difficulty": "medium",
        "type": "mcq",
        "chapters_mode": "all",
        "chapters": [],
    }
    for path in ["/quiz", "/generate-quiz", "/quiz/generate", "/generate_quiz"]:
        status, dt, data = http_json("POST", path, payload=payload)
        if status == 404:
            continue
        qs = []
        if isinstance(data, dict):
            qs = data.get("questions") or data.get("quiz") or []
        elif isinstance(data, list):
            qs = data
        ok = status == 200 and isinstance(qs, list) and len(qs) > 0
        print(f"[QUIZ {path}] ok={ok} status={status} time={dt:.2f}s questions={len(qs)}")
        return ok
    print("[QUIZ] ok=False reason=no matching quiz endpoint found")
    return False


def check_video_job(topic: str = "TCP 3-way handshake overview", lang: str = "en", poll_max_sec: int = 120):
    status, dt, data = http_json("POST", "/video/jobs", payload={"topic": topic, "lang": lang})
    print(f"[VIDEO SUBMIT] status={status} time={dt:.2f}s resp={str(data)[:180]}")
    if status != 200 or not isinstance(data, dict):
        return False

    job_id = str(data.get("job_id") or data.get("id") or "").strip()
    job_status = str(data.get("status") or "").lower().strip()
    if not job_id:
        print("[VIDEO] ok=False reason=missing job_id")
        return False

    t_start = time.perf_counter()
    while (time.perf_counter() - t_start) < poll_max_sec:
        if job_status in ("completed", "failed"):
            break
        time.sleep(4)
        st_code, st_dt, st_data = http_json("GET", f"/video/jobs/{job_id}", timeout=30)
        if st_code == 200 and isinstance(st_data, dict):
            data = st_data
            job_status = str(data.get("status") or "").lower().strip()
            print(f"[VIDEO POLL] job={job_id} status={job_status} poll_time={st_dt:.2f}s elapsed={time.perf_counter()-t_start:.1f}s")

    ok = job_status == "completed"
    video_url = data.get("video_url") or data.get("download_url") or data.get("url_path")
    print(f"[VIDEO RESULT] ok={ok} final_status={job_status} total_time={time.perf_counter()-t_start:.1f}s url={video_url}")
    return ok


if __name__ == "__main__":
    print("=== NET.AI FULL DIAGNOSTIC CHECK ===")
    check_health()
    check_chat_and_reply()
    check_diagram_response()
    check_quiz_generation()
    check_video_job(topic="TCP 3-way handshake in computer networks", lang="en", poll_max_sec=180)
