import os
import json
import time
import requests
from dotenv import load_dotenv
from pinecone import Pinecone

load_dotenv()

API_KEY = os.getenv("PINECONE_API_KEY")
INDEX_NAME = os.getenv("PINECONE_INDEX_NAME", "netaiproj")
PROGRESS_FILE = os.path.expanduser("~/Desktop/net.ai project/backend/upload_progress.json")

FILES_ORDER = [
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

def fetch_doc(clean_host, api_key, doc_id):
    url = f"https://{clean_host}/namespaces/__default__/documents/fetch"
    headers = {
        "Api-Key": api_key,
        "X-Pinecone-API-Version": "2026-07"
    }
    resp = requests.get(url, headers=headers, params={"ids": [doc_id]}, timeout=30)
    return resp.status_code, resp.text

def main():
    if not API_KEY:
        print("خطأ: PINECONE_API_KEY غير موجود في .env")
        return

    pc = Pinecone(api_key=API_KEY)
    desc = pc.describe_index(INDEX_NAME)
    clean_host = desc.host.replace("https://", "").replace("http://", "").strip("/")

    completed_batches = []
    if os.path.exists(PROGRESS_FILE):
        with open(PROGRESS_FILE, "r", encoding="utf-8") as f:
            completed_batches = json.load(f).get("completed_batches", [])

    print(f"فحص وجود الملفات في Index: {INDEX_NAME}\n")

    for filename in FILES_ORDER:
        batches_for_file = [b for b in completed_batches if b.startswith(f"{filename}::batch_")]
        candidate_id = f"{filename}_p1_c1".replace(" ", "_")

        code, body = fetch_doc(clean_host, API_KEY, candidate_id)
        if code == 200 and candidate_id in body:
            print(f"[نعم - موجود] {filename}  (دفعات مرفوعة مسجلة: {len(batches_for_file)} | عينة: {candidate_id})")
        elif batches_for_file:
            print(f"[مرفوع حسب السجل - {len(batches_for_file)} دفعة] {filename}  (fetch رجع {code})")
        else:
            print(f"[لا - غير موجود] {filename}  (fetch رجع {code})")
        time.sleep(0.3)

if __name__ == "__main__":
    main()
