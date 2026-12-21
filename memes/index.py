# /// script
# dependencies = ["numpy", "onnxruntime", "onnx", "tokenizers", "pillow"]
# ///
"""Index memes from the phone gallery: uv run memes/index.py

list over ADB -> pull new/changed -> local VLM (Ollama) -> embed -> memes.db -> push.
Idempotent: cache/state.json remembers what was pulled and analysed (memes and
non-memes both), so reruns only touch new or changed files. The DB is rebuilt from
the state file every run (cheap) so it never drifts.
"""
import base64
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

from common import DIM, HERE, MODEL_NAME, Embedder

CACHE, OUT = HERE / "cache", HERE / "out"
STATE = CACHE / "state.json"
PHONE_DB_DIR = "/sdcard/Android/media/com.triamb.memes"
VLM_MODEL = os.environ.get("MEMES_VLM", "huihui_ai/qwen2.5-vl-abliterated:7b")
OLLAMA = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/chat")
os.environ["MSYS_NO_PATHCONV"] = "1"  # git-bash would mangle /sdcard/... otherwise

# Purely descriptive on purpose: no judging, so edgy memes get described, not refused.
PROMPT = """Describe this image for a search index. Report what is there, neutrally.
Answer with strict JSON only, exactly these keys:
{"is_meme": true or false (true for memes, reaction images, captioned or edited funny images, AND screenshots of funny or relatable posts, reels, tweets, comments or chats from ExampleSocial, X, Reddit, WhatsApp etc: he saves those as memes. false only for plainly personal or practical images: selfies and photos of people or places, documents, receipts, tickets, maps, music players, settings or other plain app screens),
"text": "all text visible in the image, copied exactly, any language incl. Hindi/Hinglish",
"description": "one sentence: what it shows and what the joke is",
"situations": ["4-5 short phrases for when someone would send this, e.g. when the plan fails"],
"tags": ["3-5 short keywords"]}"""

#: Long side sent to the model. Full-res phone screenshots (1080x2340) cost
#: seconds of image tokens each; text stays readable at this size.
MAX_SIDE = 768
#: Requests in flight at once; Ollama must allow it (OLLAMA_NUM_PARALLEL).
PARALLEL = int(os.environ.get("MEMES_PARALLEL", "3"))


def adb(*args, check=True):
    r = subprocess.run(["adb", *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if check and r.returncode:
        raise RuntimeError(f"adb {args}: {r.stderr.strip()}")
    return r.stdout


FOLDERS = HERE / "folders.txt"  # the phone folders he chose, one per line


def _folder_lines():
    return [f.strip() for f in FOLDERS.read_text(encoding="utf-8").splitlines()] if FOLDERS.exists() else []


def excluded_folders():
    """Lines starting with "!" are never read, even inside a chosen folder
    (e.g. his ExampleSocial data export under Download: those are his DMs)."""
    return [f[1:].strip().rstrip("/") for f in _folder_lines() if f.startswith("!")]


def picked_folders():
    """Only the folders he chose, never the whole gallery. (Android's in-app
    folder picker refuses Download and others, so the choice lives here.)"""
    folders = [f for f in _folder_lines() if f.startswith(("/sdcard/", "/storage/"))]
    if not folders:
        raise SystemExit(f"No meme folders chosen: run `uv run memes/index.py --folders`, "
                         f"then put the ones to index in {FOLDERS}, one per line.")
    return folders


def list_image_folders():
    """`--folders`: every phone folder holding images, with a count, to choose from."""
    exts = " -o ".join(f"-iname '*.{e}'" for e in ("jpg", "jpeg", "png", "webp"))
    out = adb("shell", f"find /sdcard -type f \\( {exts} \\) -not -path '*/.thumbnails/*' "
                       f"-not -path '/sdcard/Android/data/*' -not -path '{PHONE_DB_DIR}/*' | sed 's|/[^/]*$||' | sort | uniq -c | sort -rn")
    print(out)


def list_phone():
    exts = " -o ".join(f"-iname '*.{e}'" for e in ("jpg", "jpeg", "png", "webp"))
    skip = " ".join(f"-not -path '{p}'" for p in
                    ("*/.thumbnails/*", "*/.cache/*", *(f"{x}/*" for x in excluded_folders())))
    roots = " ".join(f"'{f}'" for f in picked_folders())
    out = adb("shell", f"find {roots} -type f \\( {exts} \\) {skip} -exec stat -c '%s %Y %n' {{}} +")
    files = {}
    for line in out.splitlines():
        parts = line.split(" ", 2)  # path may contain spaces, so it goes last
        if len(parts) == 3 and parts[0].isdigit():
            files[parts[2]] = {"size": int(parts[0]), "mtime": int(parts[1])}
    return files


def local(path):
    return CACHE / "files" / path.removeprefix("/sdcard/")


def small_jpeg(img_path):
    """The image scaled to MAX_SIDE as JPEG bytes (the original stays untouched)."""
    with Image.open(img_path) as im:
        im = im.convert("RGB")
        im.thumbnail((MAX_SIDE, MAX_SIDE))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=88)
        return buf.getvalue()


def vlm(img_path):
    """One VLM call -> dict, or None if the reply isn't usable JSON (caller retries)."""
    body = json.dumps({"model": VLM_MODEL, "stream": False, "format": "json",
                       "options": {"temperature": 0},
                       "messages": [{"role": "user", "content": PROMPT, "images":
                                     [base64.b64encode(small_jpeg(img_path)).decode()]}]}).encode()
    req = urllib.request.Request(OLLAMA, body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        content = json.load(r)["message"]["content"]
    try:
        d = json.loads(content)
        return {"is_meme": bool(d["is_meme"]), "text": str(d.get("text", "")),
                "description": str(d.get("description", "")),
                "situations": [str(s) for s in d.get("situations", [])],
                "tags": [str(s) for s in d.get("tags", [])]}
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def _analyze_one(path):
    for _ in range(2):  # one retry on bad JSON
        try:
            got = vlm(local(path))
        except (OSError, ValueError) as ex:  # Ollama down, unreadable image: skip, retry next run
            print(f"VLM error {path}: {ex}")
            got = None
        if got:
            return got
    return None


def analyze(state, save=None):
    """Fill entry['vlm'] for entries that have none, PARALLEL at a time.
    Failures stay empty -> retried next run. `save` runs every 20 results, so
    a stopped run keeps what it already did."""
    todo = [p for p, e in state.items() if "vlm" not in e and local(p).exists()]
    done, start = 0, time.time()
    with ThreadPoolExecutor(PARALLEL) as pool:
        for i, (path, got) in enumerate(zip(todo, pool.map(_analyze_one, todo)), 1):
            rate = i / max(time.time() - start, 1e-6) * 60  # images per minute
            eta = (len(todo) - i) / max(rate, 1e-6)
            kind = "skip " if got is None else "meme " if got["is_meme"] else "photo"
            print(f"[{i}/{len(todo)}] {rate:.0f}/min  ~{eta:.0f} min left  {kind} {Path(path).name}", flush=True)
            if got is None:
                continue
            state[path]["vlm"] = got
            done += 1
            if save and done % 20 == 0:
                save()  # checkpoint: a stop now loses at most 20


SCHEMA = """
CREATE TABLE memes(id INTEGER PRIMARY KEY, path TEXT UNIQUE, text TEXT, description TEXT,
                   situations TEXT, tags TEXT, mtime INTEGER);
CREATE VIRTUAL TABLE memes_fts USING fts5(text, description, situations, tags,
                                          content='memes', content_rowid='id');
CREATE TABLE vecs(id INTEGER PRIMARY KEY, v BLOB);
CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
"""


def build_db(state, db_path, emb):
    memes = [(p, e) for p, e in sorted(state.items()) if e.get("vlm") and e["vlm"]["is_meme"]]
    Path(db_path).unlink(missing_ok=True)
    db = sqlite3.connect(db_path)
    db.executescript(SCHEMA)
    # situations/tags are stored newline-joined (plain text, FTS-friendly)
    # `path` is the copy's path relative to the app's media dir (see copy_name).
    rows = [(i, copy_name(p), v["text"], v["description"], "\n".join(v["situations"]),
             "\n".join(v["tags"]), e["mtime"])
            for i, (p, e) in enumerate(memes, 1) for v in [e["vlm"]]]
    db.executemany("INSERT INTO memes VALUES (?,?,?,?,?,?,?)", rows)
    db.execute("INSERT INTO memes_fts(rowid, text, description, situations, tags) "
               "SELECT id, text, description, situations, tags FROM memes")
    if rows:
        vecs = emb.embed([f"{r[4]}. {r[3]}. {r[2]}" for r in rows])
        db.executemany("INSERT INTO vecs VALUES (?,?)", [(r[0], v.tobytes()) for r, v in zip(rows, vecs)])
    db.executemany("INSERT INTO meta VALUES (?,?)", [("model", MODEL_NAME), ("dim", str(DIM))])
    db.commit()
    db.close()
    return len(rows)


def copy_name(path):
    """The meme's copy inside the keyboard's own folder: the keyboard reads only
    these copies, so it needs no gallery permission at all."""
    # ".bin": as .jpg, Android's media provider treats the adb-pushed copy as a
    # gallery photo owned by adb and refuses it to the permissionless keyboard
    # (EACCES, 2026-10-31). The keyboard decodes it the same either way.
    return "memes/" + hashlib.sha1(path.encode()).hexdigest()[:16] + Path(path).suffix.lower() + ".bin"


def sync_copies(state):
    """Push new memes into the app's folder; delete copies of non-memes or vanished
    ones. Non-meme images are also deleted from the PC cache: personal photos that
    slipped into a chosen folder don't stay on the PC."""
    # .nomedia: keep these copies out of his Gallery (they'd show as duplicates).
    adb("shell", f"mkdir -p {PHONE_DB_DIR}/memes && touch {PHONE_DB_DIR}/memes/.nomedia")
    want = set()
    for path, e in state.items():
        v = e.get("vlm")
        if v and not v["is_meme"]:
            local(path).unlink(missing_ok=True)
        if not (v and v["is_meme"]):
            continue
        want.add(copy_name(path))
        if e.get("copied") != copy_name(path) and local(path).exists():
            adb("push", str(local(path)), f"{PHONE_DB_DIR}/{copy_name(path)}")
            e["copied"] = copy_name(path)
    have = adb("shell", f"ls {PHONE_DB_DIR}/memes", check=False).split()
    stale = [n for n in have if f"memes/{n}" not in want and n != ".nomedia"]
    if stale:
        adb("shell", "rm -f " + " ".join(f"'{PHONE_DB_DIR}/memes/{n}'" for n in stale))


def main():
    if "--folders" in sys.argv:
        return list_image_folders()
    CACHE.mkdir(exist_ok=True)
    OUT.mkdir(exist_ok=True)
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    if "--recheck" in sys.argv:
        # Ask again about everything judged "not a meme" (e.g. after a better
        # prompt): dropping the verdict makes the loop below re-pull them.
        n = sum(1 for e in state.values() if e.get("vlm") and not e["vlm"]["is_meme"])
        state = {p: ({k: v for k, v in e.items() if k != "vlm"}
                     if e.get("vlm") and not e["vlm"]["is_meme"] else e) for p, e in state.items()}
        print(f"rechecking {n} images previously judged not-a-meme")
    phone = list_phone()
    print(f"{len(phone)} images in the chosen folders")
    for path in list(state):  # gone from phone (or folder unchosen) -> gone from index
        if path not in phone:
            del state[path]
    for path, info in phone.items():
        old = state.get(path)
        # Analysed non-memes are remembered without keeping the file on the PC.
        if old and old["size"] == info["size"] and old["mtime"] == info["mtime"] \
                and ("vlm" in old or local(path).exists()):
            continue
        local(path).parent.mkdir(parents=True, exist_ok=True)
        # Already pulled by an earlier (stopped) run: same size means same file.
        if not (local(path).exists() and local(path).stat().st_size == info["size"]):
            try:
                adb("pull", path, str(local(path)))
            except RuntimeError as ex:
                print(f"pull failed: {ex}")
                continue
        state[path] = dict(info)  # new or changed file: old vlm result dropped
    save = lambda: STATE.write_text(json.dumps(state))  # noqa: E731
    save()
    analyze(state, save)  # stop anytime: saved every 20, a rerun resumes
    save()
    sync_copies(state)
    save()
    n = build_db(state, OUT / "memes.db", Embedder())
    print(f"{n} memes in db")
    adb("shell", f"mkdir -p {PHONE_DB_DIR}")
    adb("push", str(OUT / "memes.db"), f"{PHONE_DB_DIR}/memes.db")


if __name__ == "__main__":
    main()
