import os
from dotenv import load_dotenv
from pinecone import Pinecone

load_dotenv()
pc = Pinecone(api_key=os.getenv("PINECONE_API_KEY"))
index = pc.Index("netai")

stats = index.describe_index_stats()
dim = stats.get("dimension")
print("Dimension:", dim)
print("Total vectors:", stats.get("total_vector_count"))

if dim:
    res = index.query(
        vector=[0.0] * dim,
        top_k=15,
        include_metadata=True
    )
    print("\n--- عينة من Metadata لأول 15 نتيجة ---")
    for i, match in enumerate(res.get("matches", []), 1):
        print(f"{i}. id={match.get('id')} | score={match.get('score')} | metadata={match.get('metadata')}")
