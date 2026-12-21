# /// script
# dependencies = ["numpy", "onnxruntime", "onnx", "tokenizers", "pillow"]
# ///
"""uv run memes/test_index.py  -- fake VLM, 3 synthetic PNGs, no phone needed."""
import sqlite3
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

import index
from common import Embedder, search

FAKE = {  # what the "VLM" says per image
    "PLAN FAILED": ("a man staring at a burning house", ["when the plan fails", "after everything goes wrong"]),
    "SCAMMED": ("guy crying at an empty wallet", ["bro got scammed", "when you lose money to a fraud"]),
    "CAT": ("a cat sleeping on a keyboard", ["when you want a nap", "monday morning mood"]),
}

with tempfile.TemporaryDirectory() as t:
    index.CACHE = Path(t)
    state = {}
    for word in [*FAKE, "selfie"]:
        p = f"/sdcard/Pictures/{word}.png"
        f = index.local(p)
        f.parent.mkdir(parents=True, exist_ok=True)
        im = Image.new("RGB", (200, 80), "white")
        ImageDraw.Draw(im).text((10, 30), word, fill="black")
        im.save(f)
        state[p] = {"size": 1, "mtime": 5}

    def fake_vlm(img):
        name = Path(img).stem
        if name == "selfie":
            return {"is_meme": False, "text": "", "description": "a person", "situations": [], "tags": []}
        desc, sits = FAKE[name]
        return {"is_meme": True, "text": name, "description": desc, "situations": sits, "tags": ["meme"]}

    index.vlm = fake_vlm  # monkeypatch: analyze() looks vlm up at call time
    index.analyze(state)
    assert "vlm" in state["/sdcard/Pictures/selfie.png"]  # non-meme remembered, not re-asked
    emb = Embedder()
    db_path = Path(t) / "memes.db"
    assert index.build_db(state, db_path, emb) == 3  # selfie excluded
    db = sqlite3.connect(db_path)

    # The DB stores each meme's copy name (memes/<hash>.png); map it back.
    by_copy = {index.copy_name(p): Path(p).stem for p in state}

    def top(q):
        return by_copy[search(db, emb, q)[0][2][0]]

    assert top("scammed") == "SCAMMED", "fts"
    assert top("my plan fails") == "PLAN FAILED", "fts+vec"
    assert top("someone cheated me out of my cash") == "SCAMMED", "vector only"
    assert top("when you want a nap") == "CAT"
    search(db, emb, '!!! ( OR "')  # hostile input must not crash FTS
    db.close()  # Windows cannot delete an open file
    print("ok")
