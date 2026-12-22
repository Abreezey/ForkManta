"""Local 384-dim sentence-transformer embedding worker for ForkManta Runtime."""
import json
import os
import sys


def main() -> int:
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    import torch
    from sentence_transformers import SentenceTransformer

    torch.set_num_threads(3)
    model_path = os.getenv("FORKMANTA_EMBED_MODEL") or os.getenv("EMBED_PATH") or "sentence-transformers/all-MiniLM-L6-v2"
    model = SentenceTransformer(model_path, device="cpu", local_files_only=True)
    print(model.get_sentence_embedding_dimension(), flush=True)
    for line in sys.stdin:
        texts = json.loads(line)
        vecs = model.encode(texts, normalize_embeddings=True, show_progress_bar=False).tolist()
        print(json.dumps(vecs), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
