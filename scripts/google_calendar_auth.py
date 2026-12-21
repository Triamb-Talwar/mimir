"""One-time Google authorisation (Calendar, Gmail, Sheets, Tasks). Run on the PC;
copy the result to the Pi.

    python scripts/google_calendar_auth.py path\\to\\client_secret.json

Uses only the standard library. google-auth-oauthlib would be the conventional
choice, but pip is blocked under PEP 668 on both machines here, and the loopback
flow is a browser redirect plus one POST — not worth fighting packaging for.

Why this runs on the PC and not the Pi: the flow needs a browser, and the Pi is
headless. Refresh tokens do not expire unless revoked, so this happens once and
the Pi then refreshes on its own forever.

What it writes is a secret — client secret and refresh token together are full
access to the calendar — so it goes to gateway/data/, which is gitignored, and
never near a tracked file.
"""

import http.server
import json
import os
import socket
import sys
import threading
import urllib.parse
import urllib.request
import webbrowser

# gmail.modify = read, draft, send and label (no permanent delete). Sheets and
# Tasks for the lead tracker and his lists. One consent covers gateway/google.py.
SCOPE = " ".join(f"https://www.googleapis.com/auth/{s}" for s in (
    "calendar.events", "gmail.modify", "spreadsheets", "tasks"))
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_PATH = os.path.join(REPO, "gateway", "data", "google_token.json")

_received: dict[str, str] = {}


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - stdlib naming
        query = urllib.parse.urlparse(self.path).query
        params = urllib.parse.parse_qs(query)
        _received.update({k: v[0] for k, v in params.items()})
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        ok = "code" in _received
        self.wfile.write(
            b"<h2>Mimir: Google connected. You can close this tab.</h2>"
            if ok else
            b"<h2>Mimir: authorisation failed. Check the terminal.</h2>"
        )

    def log_message(self, *args):
        pass  # the server's own logging is noise here


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    secret_path = sys.argv[1]
    with open(secret_path, encoding="utf-8") as handle:
        blob = json.load(handle)
    # A Desktop-app credential is stored under "installed"; a web one under "web".
    section = blob.get("installed") or blob.get("web")
    if not section:
        print("That JSON has neither an 'installed' nor a 'web' section.")
        print("Create the OAuth client as application type 'Desktop app'.")
        return 2
    client_id = section["client_id"]
    client_secret = section["client_secret"]

    port = _free_port()
    redirect_uri = f"http://127.0.0.1:{port}"
    params = urllib.parse.urlencode({
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPE,
        # Both are required to get a refresh token at all: without offline
        # access Google returns only a one-hour access token, and without
        # consent it may skip re-issuing the refresh token on a repeat run.
        "access_type": "offline",
        "prompt": "consent",
    })
    url = f"{AUTH_URL}?{params}"

    server = http.server.HTTPServer(("127.0.0.1", port), _Handler)
    threading.Thread(target=server.handle_request, daemon=True).start()

    print("Opening your browser to authorise Mimir...")
    print(f"If it does not open, paste this in:\n\n{url}\n")
    try:
        webbrowser.open(url)
    except Exception:
        pass

    print("Waiting for the redirect...")
    for _ in range(600):
        if _received:
            break
        threading.Event().wait(0.5)
    server.server_close()

    if "error" in _received:
        print(f"Google said: {_received['error']}")
        return 1
    if "code" not in _received:
        print("Timed out waiting for authorisation.")
        return 1

    data = urllib.parse.urlencode({
        "code": _received["code"],
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }).encode()
    with urllib.request.urlopen(urllib.request.Request(TOKEN_URL, data=data)) as resp:
        payload = json.load(resp)

    refresh = payload.get("refresh_token")
    if not refresh:
        print("No refresh token came back. Revoke Mimir's access at")
        print("  https://myaccount.google.com/permissions")
        print("and run this again — Google only issues one on first consent.")
        return 1

    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as handle:
        json.dump({
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh,
        }, handle, indent=2)
    print(f"\nSaved to {OUT_PATH}")
    print("That file is a secret (gitignored). Copy it to the Pi at")
    print("  ~/mimir/gateway/data/google_token.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
