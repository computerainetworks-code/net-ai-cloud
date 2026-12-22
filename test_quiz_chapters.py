#!/usr/bin/env python3
"""Measures how many quiz questions are off-chapter. Run on your machine:
  python3 test_quiz_chapters.py https://net-ai-quiz.onrender.com 5
Asks for a quiz of ONE chapter per request, 1..6, and reports off-chapter questions.
Uses the same classifier as the server, so treat a flag as "check it", not as proof."""
import json, sys, urllib.request
sys.path.insert(0, "chat_server")
from chapter_classifier import classify

base = sys.argv[1].rstrip("/")
rounds = int(sys.argv[2]) if len(sys.argv) > 2 else 3
total = bad = 0
for ch in range(1, 7):
    for _ in range(rounds):
        req = urllib.request.Request(base + "/quiz", data=json.dumps({"count": 5, "chapters": [ch]}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        data = json.loads(urllib.request.urlopen(req, timeout=120).read())
        for q in data.get("questions", []):
            total += 1
            got, conf, _ = classify(q)
            if got != ch:
                bad += 1
                print(f"CH{ch} -> classified {got} (conf {conf}): {q['question'][:90]}")
print(f"\nchecked {total} questions, flagged {bad} ({(100*bad/max(total,1)):.1f}%)")
