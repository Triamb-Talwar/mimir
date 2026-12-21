"""One-time Spotify authorisation. Run on the PC; copy the result to the Pi.

    python scripts/spotify_auth.py CLIENT_ID

PKCE: only the Client ID (not a secret) is needed, so no client secret is ever
copied anywhere. Spotify rotates the refresh token on each refresh; the Pi
(gateway/spotify.py) saves the new one.

Create the app at https://developer.spotify.com/dashboard and add EXACTLY this
redirect URI to it: http://127.0.0.1:8888/callback  (Spotify requires the
redirect to be pre-registered, so unlike the Google script the port is fixed).

Standard library only, same reasoning as google_calendar_auth.py. Writes
gateway/data/spotify_token.json (gitignored secret); copy it to the Pi.
"""

import base64
import hashlib
import http.server
import json
import os
import sys
import threading
import urllib.parse
import urllib.request
import webbrowser

SCOPE = ("user-modify-playback-state user-read-playback-state user-read-currently-playing "
         "playlist-read-private playlist-read-collaborative user-library-read")
AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
PORT = 8888
REDIRECT = f"http://127.0.0.1:{PORT}/callback"

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_PATH = os.path.join(REPO, "gateway", "data", "spotify_token.json")

_received: dict[str, str] = {}


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - stdlib naming
        params = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        _received.update({k: v[0] for k, v in params.items()})
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"<h2>Mimir: Spotify connected. You can close this tab.</h2>"
                         if "code" in _received else b"<h2>Mimir: authorisation failed.</h2>")

    def log_message(self, *args):
        pass


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    client_id = sys.argv[1]
    state = base64.urlsafe_b64encode(os.urandom(12)).decode()
    verifier = base64.urlsafe_b64encode(os.urandom(48)).decode().rstrip("=")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id, "response_type": "code", "redirect_uri": REDIRECT,
        "scope": SCOPE, "state": state, "code_challenge_method": "S256", "code_challenge": challenge,
        "show_dialog": "true"})  # always show which Spotify account is signing in

    server = http.server.HTTPServer(("127.0.0.1", PORT), _Handler)
    threading.Thread(target=server.handle_request, daemon=True).start()
    print(f"Opening your browser to authorise Mimir...\nIf it does not open, paste this in:\n\n{url}\n")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    for _ in range(600):
        if _received:
            break
        threading.Event().wait(0.5)
    server.server_close()

    if "error" in _received or "code" not in _received:
        print(f"Failed: {_received.get('error', 'timed out')}")
        return 1
    if _received.get("state") != state:
        print("State mismatch, aborting.")
        return 1

    req = urllib.request.Request(TOKEN_URL, data=urllib.parse.urlencode({
        "grant_type": "authorization_code", "code": _received["code"], "redirect_uri": REDIRECT,
        "client_id": client_id, "code_verifier": verifier}).encode())
    with urllib.request.urlopen(req) as resp:
        payload = json.load(resp)
    if not payload.get("refresh_token"):
        print("No refresh token came back.")
        return 1

    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as h:
        json.dump({"client_id": client_id, "refresh_token": payload["refresh_token"]}, h, indent=2)
    print(f"\nSaved to {OUT_PATH}\nThat file is a secret (gitignored). Copy it to the Pi at")
    print("  ~/mimir/gateway/data/spotify_token.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
