import os
from pypdf import PdfReader

raw_dir = os.path.expanduser('~/Desktop/"net.ai project"/database/raw_materials')
raw_dir = os.path.expanduser('~/Desktop/net.ai project/database/raw_materials')

files = sorted(os.listdir(raw_dir))
total_mb = 0
total_pages = 0

print(f"{'الملف':<48} | {'الحجم (MB)':>10} | {'الصفحات':>8}")
print("-" * 74)

for f in files:
    path = os.path.join(raw_dir, f)
    if not os.path.isfile(path):
        continue
    size_mb = os.path.getsize(path) / (1024 * 1024)
    total_mb += size_mb
    pages_str = "-"
    if f.lower().endswith(".pdf"):
        try:
            reader = PdfReader(path)
            p_count = len(reader.pages)
            total_pages += p_count
            pages_str = str(p_count)
        except Exception as e:
            pages_str = "err"
    print(f"{f:<48} | {size_mb:>9.2f} | {pages_str:>8}")

print("-" * 74)
print(f"الإجمالي التقريبي: {total_mb:.2f} MB | مجموع صفحات PDF: {total_pages}")
