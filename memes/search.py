# /// script
# dependencies = ["numpy", "onnxruntime", "tokenizers"]
# ///
"""Test ranking on the PC: uv run memes/search.py "when the plan fails" """
import sqlite3
import sys

from common import HERE, Embedder, search

db = sqlite3.connect(HERE / "out" / "memes.db")
for rid, score, (path, desc, sit) in search(db, Embedder(), " ".join(sys.argv[1:])):
    print(f"{score:.4f}  {path}\n         {desc[:90]}")
