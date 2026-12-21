"""Files he sends Mimir on Discord (files/in) and files Mimir sends back (files/out).
files/ is Claude's working directory, so these are the only files it can touch."""
import csv
import io
import time
from pathlib import Path

from .config import settings

ROOT = Path(settings.brain_dir) / "files"
IN, OUT = ROOT / "in", ROOT / "out"
KEEP_DAYS = 7                     # the Pi's disk is small
MAX_SEND = 10 * 1024 * 1024       # Discord's free upload limit


def prune() -> None:
    cutoff = time.time() - KEEP_DAYS * 86400
    for d in (IN, OUT):
        for p in d.glob("*"):
            if p.is_file() and p.stat().st_mtime < cutoff:
                p.unlink()


def sheet_text(path: Path) -> str:
    """A workbook as plain text, one CSV block per sheet (cached values, not formulas)."""
    from openpyxl import load_workbook

    wb = load_workbook(path, read_only=True, data_only=True)
    buf = io.StringIO()
    for ws in wb.worksheets:
        buf.write(f"## Sheet: {ws.title}\n")
        w = csv.writer(buf, lineterminator="\n")
        for row in ws.iter_rows(values_only=True):
            if any(v is not None for v in row):
                w.writerow(["" if v is None else v for v in row])
    return buf.getvalue()


def save(name: str, data: bytes) -> str:
    """Store an attachment; returns how to refer to it in the prompt."""
    prune()
    IN.mkdir(parents=True, exist_ok=True)
    p = IN / f"{time.strftime('%m%d-%H%M%S')}-{Path(name).name}"
    p.write_bytes(data)
    note = f"in/{p.name}"
    if p.suffix.lower() in (".xlsx", ".xlsm"):
        try:
            txt = p.with_name(p.name + ".txt")
            txt.write_text(sheet_text(p), encoding="utf-8")
            note += f" (readable as text: in/{txt.name})"
        except Exception as exc:  # noqa: BLE001 — still hand over the raw file
            note += f" (couldn't convert: {exc.__class__.__name__})"
    return note


def outputs_since(t: float) -> list[Path]:
    """What Mimir wrote to files/out during this turn, small enough for Discord."""
    if not OUT.exists():
        return []
    return sorted(p for p in OUT.glob("*")
                  if p.is_file() and p.stat().st_mtime >= t and p.stat().st_size <= MAX_SEND)
