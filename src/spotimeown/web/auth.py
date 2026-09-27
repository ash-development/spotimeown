"""Shared-password login for when the site is reachable by other people (e.g. WMSC staff over Tailscale)."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
import time
from pathlib import Path

from fastapi import Request

COOKIE = "spotimeown_session"
SESSION_DAYS = 30
_PROXY_HEADERS = ("x-forwarded-for", "forwarded", "tailscale-user-login")


def load_secret(data_dir: Path) -> bytes:
    """Per-install signing key, created on first run. Deleting it logs everyone out."""
    path = data_dir / ".session-secret"
    if not path.exists():
        path.write_text(secrets.token_hex(32))
        path.chmod(0o600)
    return path.read_text().strip().encode()


def make_token(secret: bytes, days: int = SESSION_DAYS) -> str:
    expires = str(int(time.time()) + days * 86400)
    sig = hmac.new(secret, expires.encode(), hashlib.sha256).hexdigest()
    return f"{expires}.{sig}"


def token_ok(secret: bytes, token: str | None) -> bool:
    if not token or "." not in token:
        return False
    expires, sig = token.split(".", 1)
    good = hmac.new(secret, expires.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, good) and expires.isdigit() and int(expires) > time.time()


def password_ok(given: str, expected: str) -> bool:
    return hmac.compare_digest(given.encode(), expected.encode())


def is_local(request: Request) -> bool:
    """True for a browser on this computer. Proxied requests (Tailscale, Apache) count as remote."""
    if any(h in request.headers for h in _PROXY_HEADERS):
        return False
    host = request.client.host if request.client else ""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "testclient"  # FastAPI's TestClient


LOGIN_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>spotimeown</title>
<style>
  :root { --bg:#f6f5f2; --panel:#fff; --text:#1d1d1b; --muted:#6b6a66; --line:#e3e1db; --accent:#1f6f4a; --on-accent:#fff; --bad:#b3261e; }
  @media (prefers-color-scheme: dark) { :root { --bg:#151514; --panel:#1f1f1d; --text:#ecebe6; --muted:#9a9892; --line:#33322f; --accent:#5fc394; --on-accent:#10231a; --bad:#f08a80; } }
  body { margin:0; min-height:100vh; display:grid; place-items:center; background:var(--bg); color:var(--text);
         font:15px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, sans-serif; padding:16px; box-sizing:border-box; }
  form { background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:24px; width:100%; max-width:320px; }
  h1 { font-size:20px; margin:0 0 4px; } p { color:var(--muted); margin:0 0 16px; font-size:13px; }
  input { width:100%; box-sizing:border-box; border:1px solid var(--line); background:var(--bg); color:var(--text);
          border-radius:7px; padding:9px 10px; font:inherit; margin-bottom:12px; }
  button { width:100%; background:var(--accent); color:var(--on-accent); border:0; border-radius:7px; padding:9px; font:inherit; cursor:pointer; }
  .err { color:var(--bad); font-size:13px; margin-bottom:10px; }
</style></head>
<body><form method="post" action="/login">
  <h1>spotimeown</h1><p>Enter the password to grab tracks for NexGen.</p>
  {error}
  <input type="password" name="password" placeholder="Password" autofocus required autocomplete="current-password">
  <button type="submit">Log in</button>
</form></body></html>"""
