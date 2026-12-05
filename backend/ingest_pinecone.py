import os
import json
import time
import requests
from dotenv import load_dotenv
from pinecone import Pinecone
from pypdf import PdfReader

load_dotenv()

API_KEY = os.getenv("PINECONE_API_KEY")
INDEX_NAME = os.getenv("PINECONE_INDEX_NAME", "netaiproj")
RAW_DIR = os.path.expanduser("~/Desktop/net.ai project/database/raw_materials")
PROGRESS_FILE = os.path.expanduser("~/Desktop/net.ai project/backend/upload_progress.json")

PRIORITY_FILES = [
    "NES 312 Syllabus.pdf",
    "Chapter_1.pdf",
    "Chapter_2.pdf",
    "Chapter_3.pdf",
    "Chapter_4.pdf",
    "Chapter_5.pdf",
    "Chapter_6.pdf",
    "Ch1_questions.pdf",
    "Ch2_questions.pdf",
    "Ch3_questions.pdf",
    "CH4_questions.pdf",
    "Computer Networking A Top-Down Approach, 8th Edition.pdf",
]

CHUNK_SIZE = 1000
OVERLAP = 150
BATCH_SIZE = 40
SLEEP_SECONDS = 2.0

def load_progress():
    if os.path.exists(PROGRESS_FILE):
        with open(PROGRESS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"completed_batches": []}

def save_progress(progress):
    with open(PROGRESS_FILE, "w", encoding="utf-8") as f:
        json.dump(progress, f, ensure_ascii=False, indent=2)

def extract_chunks_from_pdf(filepath, filename):
    reader = PdfReader(filepath)
    chunks = []
    for page_num, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        text = " ".join(text.split())
        if len(text) < 40:
            continue
        start = 0
        part = 1
        while start < len(text):
            end = start + CHUNK_SIZE
            chunk_str = text[start:end]
            record_id = f"{filename}_p{page_num}_c{part}".replace(" ", "_")
            chunks.append({
                "_id": record_id,
                "chunk_text": chunk_str,
                "title": f"{filename} - Page {page_num}"
            })
            start += (CHUNK_SIZE - OVERLAP)
            part += 1
    return chunks

def upsert_documents_rest(host, api_key, namespace, docs):
    clean_host = host.replace("https://", "").replace("http://", "").strip("/")
    url = f"https://{clean_host}/namespaces/{namespace}/documents/upsert"
    headers = {
        "Api-Key": api_key,
        "Content-Type": "application/json",
        "X-Pinecone-API-Version": "2026-07"
    }
    payload = {"documents": docs}
    resp = requests.post(url, headers=headers, json=payload, timeout=60)
    if not resp.ok:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text}")
    return resp.json()

def main():
    if not API_KEY:
        print("خطأ: PINECONE_API_KEY غير موجود في .env")
        return

    pc = Pinecone(api_key=API_KEY)
    desc = pc.describe_index(INDEX_NAME)
    host = desc.host
    progress = load_progress()
    completed = set(progress.get("completed_batches", []))

    print(f"الاتصال بـ Index: {INDEX_NAME} | Host: {host}")

    for filename in PRIORITY_FILES:
        filepath = os.path.join(RAW_DIR, filename)
        if not os.path.exists(filepath):
            print(f"[تخطي] الملف غير موجود: {filename}")
            continue

        print(f"\n--- معالجة: {filename} ---")
        records = extract_chunks_from_pdf(filepath, filename)
        total_records = len(records)
        print(f"عدد الأجزاء المستخرجة: {total_records}")

        for i in range(0, total_records, BATCH_SIZE):
            batch_num = i // BATCH_SIZE + 1
            batch_key = f"{filename}::batch_{batch_num}"
            if batch_key in completed:
                print(f"  [مرفوع مسبقاً] دفعة {batch_num}")
                continue

            batch = records[i:i + BATCH_SIZE]
            try:
                upsert_documents_rest(host, API_KEY, "__default__", batch)
                completed.add(batch_key)
                progress["completed_batches"] = list(completed)
                save_progress(progress)
                print(f"  [تم] دفعة {batch_num} ({len(batch)} جزء)")
                time.sleep(SLEEP_SECONDS)
            except Exception as e:
                print(f"\n[توقف عند {batch_key}] السبب: {e}")
                print("تم حفظ التقدم. يمكنك إعادة تشغيل السكربت للمتابعة من نفس النقطة.")
                return

    print("\nاكتملت المرحلة الأولى (السيلابس + الشباتر + الأسئلة) بنجاح!")

if __name__ == "__main__":
    main()
