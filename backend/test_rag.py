import os
import requests
from dotenv import dotenv_values
from pinecone import Pinecone
from google import genai
from prompts import SYSTEM_PROMPT, build_rag_prompt
from math_tools import calc_subnet_from_cidr, format_result

env_vals = dotenv_values(".env")

def get_env_ci(*names):
    lower_map = {k.lower(): v for k, v in env_vals.items() if v}
    for name in names:
        if os.getenv(name):
            return os.getenv(name)
        if name.lower() in lower_map:
            return lower_map[name.lower()]
    return None

PINECONE_API_KEY = get_env_ci("PINECONE_API_KEY")
INDEX_NAME = get_env_ci("PINECONE_INDEX_NAME") or "netaiproj"
GOOGLE_API_KEY = get_env_ci("Google_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY")
OPENROUTER_API_KEY = get_env_ci("OpenRouter_API_KEY", "OPENROUTER_API_KEY")

QUESTION = "How do you divide a subnet like 192.168.56.32/26 into four equal subnets?"

def retrieve_from_pinecone(query_text: str, top_k: int = 3) -> str:
    pc = Pinecone(api_key=PINECONE_API_KEY)
    host = pc.describe_index(INDEX_NAME).host.replace("https://", "").rstrip("/")
    headers = {
        "Api-Key": PINECONE_API_KEY,
        "Content-Type": "application/json",
        "X-Pinecone-API-Version": "2026-07",
    }

    s_resp = requests.post(
        f"https://{host}/namespaces/__default__/documents/search",
        headers=headers,
        json={
            "score_by": [{"type": "text", "field": "chunk_text", "query": query_text}],
            "top_k": top_k,
        },
        timeout=30,
    )
    s_resp.raise_for_status()
    matches = s_resp.json().get("matches", [])
    ids = [m["_id"] for m in matches if m.get("_id")]
    if not ids:
        return "[لم يتم العثور على نتائج مطابقة]"

    f_resp = requests.post(
        f"https://{host}/namespaces/__default__/documents/fetch",
        headers=headers,
        json={"ids": ids},
        timeout=30,
    )
    f_resp.raise_for_status()
    docs = f_resp.json().get("documents", {})

    blocks = []
    for idx, doc_id in enumerate(ids, start=1):
        doc = docs.get(doc_id, {})
        text = doc.get("chunk_text", "")
        blocks.append(f"[{idx}] المصدر: {doc_id}\n{text}")
    return "\n\n---\n\n".join(blocks)

def generate_answer(system_prompt: str, user_prompt: str) -> str:
    if GOOGLE_API_KEY:
        client = genai.Client(api_key=GOOGLE_API_KEY)
        resp = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=user_prompt,
            config={"system_instruction": system_prompt},
        )
        if resp.text:
            return resp.text

    if OPENROUTER_API_KEY:
        r = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {OPENROUTER_API_KEY}",
                "Content-Type": "application/json",
            },
            json={
                "model": "google/gemini-2.5-flash-lite",
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            },
            timeout=30,
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]

    raise RuntimeError("لا يوجد مفتاح LLM متاح.")

def main():
    context = retrieve_from_pinecone(QUESTION, top_k=3)
    subnet_calc = format_result(calc_subnet_from_cidr("192.168.56.32/26"))
    prompt = build_rag_prompt(question=QUESTION, context=context, math_result=subnet_calc)
    answer = generate_answer(SYSTEM_PROMPT, prompt)
    print("=== الإجابة النهائية ===")
    print(answer)

if __name__ == "__main__":
    main()
