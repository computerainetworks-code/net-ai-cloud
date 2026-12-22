#!/usr/bin/env python3
"""Adds YouTube links to chat_server/videos_catalog.txt.

Usage (run from the project root):
  python3 add_links.py 1.1.1=https://youtu.be/AAA 1.1.2=https://youtu.be/BBB
  python3 add_links.py links.txt        # file with lines: 1.1.1 https://youtu.be/AAA  (or 1.1.1=...)
"""
import re
import sys
from pathlib import Path

CATALOG = Path(__file__).resolve().parent / "chat_server" / "videos_catalog.txt"
ID_RX = re.compile(r"^[1-6]\.[1-9]\.\d{1,2}$")


def parse_pairs(args):
    pairs = []
    for a in args:
        p = Path(a)
        if p.is_file():
            for line in p.read_text(encoding="utf-8").splitlines():
                m = re.match(r"\s*([\d.]+)\s*[=\s]\s*(\S+)", line)
                if m:
                    pairs.append((m.group(1), m.group(2)))
        elif "=" in a:
            vid, url = a.split("=", 1)
            pairs.append((vid.strip(), url.strip()))
    return pairs


def main():
    pairs = parse_pairs(sys.argv[1:])
    if not pairs:
        print("no links given"); return
    lines = CATALOG.read_text(encoding="utf-8").splitlines()
    done, missing = set(), []
    for vid, url in pairs:
        if not ID_RX.match(vid) or not url.startswith("http"):
            print(f"skip (bad input): {vid} {url}"); continue
        hit = False
        for i, line in enumerate(lines):
            parts = line.split("|")
            if parts and parts[0].strip() == vid and len(parts) >= 7:
                parts[5] = f" {url} "
                lines[i] = "|".join(parts)
                hit = True
        if hit: done.add(vid)
        else: missing.append(vid)
    CATALOG.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"updated: {sorted(done)}")
    if missing:
        print(f"not in catalog: {missing}")


if __name__ == "__main__":
    main()
