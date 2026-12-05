"""Download the embedding model into FASTEMBED_CACHE_DIR (run once, online) and print its file digests."""
import hashlib, os, sys
from pathlib import Path

model = os.getenv("FASTEMBED_MODEL", "BAAI/bge-small-en-v1.5")
cache = Path(os.getenv("FASTEMBED_CACHE_DIR", "data/fastembed_cache")).resolve()
cache.mkdir(parents=True, exist_ok=True)
from fastembed import TextEmbedding
TextEmbedding(model_name=model, cache_dir=str(cache))
print(f"model {model} cached in {cache}")
for p in sorted(cache.rglob("*.onnx")):
    print(hashlib.sha256(p.read_bytes()).hexdigest(), p.name, "(record this in soup.yaml)")
sys.exit(0)
