"""Shared by index.py and search.py: the ONNX embedder and the hybrid ranking.

PHONE CONTRACT (the phone must reproduce this exactly):
  tokenizer : BERT WordPiece, vocab.txt, lowercase + strip accents, [CLS] ... [SEP],
              truncate to 128 tokens total (special tokens included)
  inputs    : input_ids, attention_mask, token_type_ids  (int64, shape [1, n], types all 0)
  output    : last_hidden_state float32 [1, n, 384]  (first output)
  pooling   : mean over tokens weighted by attention_mask, then L2 normalize
  stored vecs are float32 little-endian, 384 values, already normalized -> cosine = dot
"""
import re
import tempfile
import urllib.request
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
MODEL_DIR = HERE / "out" / "model"
MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
DIM = 384
MAX_LEN = 128
_HF = f"https://huggingface.co/{MODEL_NAME}/resolve/main/"


def ensure_model():
    """Download the fp32 ONNX + vocab once and quantize to int8 (dynamic, weights only)."""
    onnx_path, vocab = MODEL_DIR / "model.onnx", MODEL_DIR / "vocab.txt"
    if onnx_path.exists() and vocab.exists():
        return
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    # lazy import: only the one-time export needs the heavy `onnx` package
    from onnxruntime.quantization import QuantType, quantize_dynamic
    with tempfile.TemporaryDirectory() as t:
        fp32 = Path(t) / "fp32.onnx"
        urllib.request.urlretrieve(_HF + "onnx/model.onnx", fp32)
        urllib.request.urlretrieve(_HF + "vocab.txt", vocab)
        quantize_dynamic(fp32, onnx_path, weight_type=QuantType.QInt8)


class Embedder:
    def __init__(self):
        import onnxruntime as ort
        from tokenizers import BertWordPieceTokenizer
        ensure_model()
        self.tok = BertWordPieceTokenizer(str(MODEL_DIR / "vocab.txt"), lowercase=True)
        self.tok.enable_truncation(MAX_LEN)
        self.sess = ort.InferenceSession(str(MODEL_DIR / "model.onnx"),
                                         providers=["CPUExecutionProvider"])

    def embed(self, texts):
        out = []
        for t in texts:  # one at a time: no padding, so identical to what the phone does
            e = self.tok.encode(t)
            ids = np.array([e.ids], dtype=np.int64)
            mask = np.array([e.attention_mask], dtype=np.int64)
            h = self.sess.run(None, {"input_ids": ids, "attention_mask": mask,
                                     "token_type_ids": np.zeros_like(ids)})[0]
            v = (h * mask[..., None]).sum(1) / mask.sum(1, keepdims=True)
            out.append((v / np.linalg.norm(v, axis=1, keepdims=True))[0])
        return np.array(out, dtype="<f4").reshape(-1, DIM)


def fts_query(q):
    """Words OR-ed together, each quoted so FTS5 syntax chars in user input can't break it."""
    words = re.findall(r"\w+", q.lower())
    return " OR ".join(f'"{w}"' for w in words)


def search(db, emb, q, top=12, k=60):
    """Hybrid: FTS5 bm25 rank list + cosine rank list, fused by reciprocal rank fusion."""
    ranks = {}
    fq = fts_query(q)
    if fq:
        rows = db.execute("SELECT rowid FROM memes_fts WHERE memes_fts MATCH ? "
                          "ORDER BY bm25(memes_fts) LIMIT 50", (fq,)).fetchall()
        for i, (rid,) in enumerate(rows):
            ranks[rid] = ranks.get(rid, 0) + 1 / (k + i + 1)
    rows = db.execute("SELECT id, v FROM vecs").fetchall()
    if rows:
        ids = [r[0] for r in rows]
        m = np.frombuffer(b"".join(r[1] for r in rows), dtype="<f4").reshape(-1, DIM)
        sims = m @ emb.embed([q])[0]
        for i, j in enumerate(np.argsort(-sims)[:50]):
            ranks[ids[j]] = ranks.get(ids[j], 0) + 1 / (k + i + 1)
    best = sorted(ranks, key=ranks.get, reverse=True)[:top]
    return [(rid, ranks[rid], db.execute("SELECT path, description, situations FROM memes "
            "WHERE id=?", (rid,)).fetchone()) for rid in best]
