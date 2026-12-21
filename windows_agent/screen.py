"""Mimir's hands on the PC screen (2026-12-21): screenshot, click, type, keys, scroll.

Windows' own APIs through ctypes, no new dependency. Coordinates are in the
screenshot's pixels (half the real screen, which is plenty for a vision model and
quarter the bytes); this module scales them back. If he moved the mouse since
Mimir's last action, the next action is refused: he has taken over.
"""
from __future__ import annotations

import ctypes
import struct
import time
import zlib
from ctypes import wintypes

SCALE = 2  # screenshot = screen / SCALE
user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
user32.SetProcessDPIAware()  # real pixels, not scaled ones
_last_cursor: tuple[int, int] | None = None  # where Mimir left the mouse


class _BMI(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


def _png(w: int, h: int, rgb_rows: list[bytes]) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + r for r in rgb_rows)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def screenshot(full: bool = False) -> dict:
    """PNG of the primary screen at 1/SCALE size (or full size, for precise locating)."""
    sw, sh = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    w, h = (sw, sh) if full else (sw // SCALE, sh // SCALE)
    hdc = user32.GetDC(0)
    mem = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    gdi32.SelectObject(mem, bmp)
    gdi32.SetStretchBltMode(mem, 4)  # HALFTONE: a clean downscale
    gdi32.StretchBlt(mem, 0, 0, w, h, hdc, 0, 0, sw, sh, 0x00CC0020)  # SRCCOPY
    bmi = _BMI(ctypes.sizeof(_BMI), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)  # top-down BGRA
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bmi), 0)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mem)
    user32.ReleaseDC(0, hdc)
    px = buf.raw
    rows = []
    for y in range(h):
        row = px[y * w * 4:(y + 1) * w * 4]
        rgb = bytearray(w * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = row[2::4], row[1::4], row[0::4]  # BGRA -> RGB
        rows.append(bytes(rgb))
    return {"png": _png(w, h, rows), "width": w, "height": h}


def _cursor() -> tuple[int, int]:
    p = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def took_over() -> bool:
    """He moved the mouse since Mimir's last action."""
    if _last_cursor is None:
        return False
    x, y = _cursor()
    return abs(x - _last_cursor[0]) > 8 or abs(y - _last_cursor[1]) > 8


def _done() -> None:
    global _last_cursor
    _last_cursor = _cursor()


def click(x: int, y: int, button: str = "left", double: bool = False) -> None:
    down, up = {"left": (0x2, 0x4), "right": (0x8, 0x10)}.get(button, (0x2, 0x4))
    user32.SetCursorPos(int(x) * SCALE, int(y) * SCALE)
    time.sleep(0.05)
    for _ in range(2 if double else 1):
        user32.mouse_event(down, 0, 0, 0, 0)
        user32.mouse_event(up, 0, 0, 0, 0)
        time.sleep(0.05)
    _done()


def scroll(amount: int) -> None:
    user32.mouse_event(0x800, 0, 0, int(amount) * 120, 0)  # WHEEL; + up, - down
    _done()


class _KI(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class _IN(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("ki", _KI), ("pad", ctypes.c_byte * 32)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


def _send(vk: int = 0, scan: int = 0, flags: int = 0) -> None:
    i = _IN(type=1)
    i.ki = _KI(vk, scan, flags, 0, None)
    user32.SendInput(1, ctypes.byref(i), ctypes.sizeof(_IN))


def type_text(text: str) -> None:
    for ch in text:
        for unit in struct.unpack(f"<{len(ch.encode('utf-16-le')) // 2}H", ch.encode("utf-16-le")):
            _send(scan=unit, flags=0x4)        # KEYEVENTF_UNICODE
            _send(scan=unit, flags=0x4 | 0x2)  # + KEYUP
    _done()


VK = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "enter": 0x0D, "esc": 0x1B, "tab": 0x09,
      "backspace": 0x08, "delete": 0x2E, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
      "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "space": 0x20,
      **{f"f{n}": 0x6F + n for n in range(1, 13)}}


def key(combo: str) -> None:
    """'ctrl+l', 'enter', 'alt+tab', 'win+r' ..."""
    vks = [VK.get(k) or (ord(k.upper()) if len(k) == 1 else None) for k in combo.lower().split("+")]
    if None in vks:
        raise ValueError(f"unknown key in {combo!r}")
    for vk in vks:
        _send(vk=vk)
    for vk in reversed(vks):
        _send(vk=vk, flags=0x2)
    _done()


_UIA = r"""
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$u = Add-Type -MemberDefinition '[DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();' -Name U -Namespace W -PassThru
$root = [Windows.Automation.AutomationElement]::FromHandle($u::GetForegroundWindow())
$walker = [Windows.Automation.TreeWalker]::ControlViewWalker
$out = New-Object System.Collections.ArrayList
function Walk($e, $d) {
  if ($out.Count -ge 300 -or $d -gt 30) { return }
  $c = $e.Current; $r = $c.BoundingRectangle
  if ($c.Name -and -not $r.IsEmpty -and $r.Width -gt 1 -and $r.Height -gt 1 -and -not $c.IsOffscreen) {
    [void]$out.Add([ordered]@{ n = $c.Name.Substring(0, [Math]::Min(80, $c.Name.Length));
      t = $c.ControlType.ProgrammaticName.Replace('ControlType.', ''); x = [int]($r.X + $r.Width / 2); y = [int]($r.Y + $r.Height / 2) })
  }
  $ch = $walker.GetFirstChild($e)
  while ($ch) { Walk $ch ($d + 1); $ch = $walker.GetNextSibling($ch) }
}
Walk $root 0
ConvertTo-Json -Compress -InputObject @($out)
"""


def elements() -> list[dict]:
    """Named, visible elements of the window in front (Windows UI Automation): exact
    targets, in screenshot pixels like everything else here."""
    import base64
    import json
    import subprocess
    out = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand",
         base64.b64encode(_UIA.encode("utf-16-le")).decode()],
        capture_output=True, text=True, timeout=25, creationflags=0x08000000)  # no console window
    items = json.loads(out.stdout or "[]")
    return [{"name": e["n"], "type": e["t"], "x": e["x"] // SCALE, "y": e["y"] // SCALE}
            for e in (items if isinstance(items, list) else [items])]


if __name__ == "__main__":  # self-check: a real screenshot is a valid PNG of the right size
    s = screenshot()
    assert s["png"].startswith(b"\x89PNG") and s["width"] > 100 and s["height"] > 100
    assert not took_over()
    print("ok", s["width"], s["height"], len(s["png"]) // 1024, "KB")
