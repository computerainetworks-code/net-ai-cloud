import os
from dotenv import load_dotenv
from pinecone import Pinecone

load_dotenv()
api_key = os.getenv("PINECONE_API_KEY")

if not api_key:
    print("❌ PINECONE_API_KEY غير موجود في .env")
    exit(1)

pc = Pinecone(api_key=api_key)
indexes = pc.list_indexes()
print("Indexes الموجودة:", [idx.name for idx in indexes])

for idx in indexes:
    index = pc.Index(idx.name)
    stats = index.describe_index_stats()
    print(f"\n--- Index: {idx.name} ---")
    print("إجمالي الـ Vectors:", stats.get("total_vector_count"))
    print("Namespaces:", stats.get("namespaces"))
