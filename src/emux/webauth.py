"""Authentication for the emux web control room (EID-1029).

WHY THIS IS NOT A DASHBOARD PROBLEM
-----------------------------------
This surface sends keystrokes into live agent sessions, answers approval gates,
and spawns and interrupts workers. It is remote code execution by design. The
security model was "bound to loopback", and that held exactly until the control
room became useful remotely — on 2026-07-25 it was bound to a tailnet address so
it could be opened from an iPad, and at that moment every device on the tailnet
could drive the entire fleet with no credential.

`_host_allowed()` and `_origin_allowed()` in web.py remain correct and remain
ORTHOGONAL: they defeat DNS-rebinding and cross-site forgery. Neither of them
authenticates anybody.

THE RULE
--------
Auth is required exactly when the trust boundary is crossed — i.e. when the
daemon is bound anywhere other than loopback. That keeps the local case
frictionless (which it must stay) while making the remote case fail CLOSED:
an unauthenticated caller gets 401 on everything, and never silently degrades
to a read-only view it was not granted.

WHAT A SHARED TOKEN CAN AND CANNOT DO
-------------------------------------
A single token proves *someone authorised* reached the port. It cannot say WHO,
and the issue explicitly asks for an actor: "a key was sent" is not enough. So
the actor is resolved separately and best-effort via `tailscale whois`, which
gives a real identity on a tailnet. Where that is unavailable the actor is
recorded as `web-token` — honestly anonymous rather than falsely specific.
"""

from __future__ import annotations

import hmac
import os
import secrets
import subprocess
from http.cookies import SimpleCookie
from pathlib import Path

_STATE_DIR = Path(os.environ.get("EMUX_STATE") or (Path.home() / ".local" / "state" / "emux"))
TOKEN_PATH = Path(os.environ.get("EMUX_WEB_TOKEN_FILE") or (_STATE_DIR / "web-token"))
COOKIE_NAME = "emux_auth"

# The controller API carries its own credential (StaticTokenBoundary, keyed off
# EMUX_REMOTE_CONTROLLER_TOKEN) and returns 503 when that is unset. It is
# authenticated, just by a different credential, so gating it again here would
# break paired controllers without adding security.
_SELF_AUTHENTICATING = ("/api/controller/",)

_LOOPBACK = {"127.0.0.1", "localhost", "::1", "", None}


def required(bind_host: str | None) -> bool:
    """Auth is on precisely when the daemon is reachable beyond this machine."""
    return bind_host not in _LOOPBACK


def load_or_create_token() -> str:
    """The token, minted on first use. 0600, because it is a fleet-wide key."""
    try:
        existing = TOKEN_PATH.read_text().strip()
        if existing:
            return existing
    except OSError:
        pass
    token = secrets.token_urlsafe(32)
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Create with the right mode from the start — writing then chmod'ing leaves
    # a window where a fleet-wide credential is world-readable.
    fd = os.open(TOKEN_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token + "\n")
    return token


def presented(headers: object, cookie_header: str | None) -> str | None:
    """The credential this request carries, from Authorization or the cookie."""
    get = getattr(headers, "get", None)
    auth = str((get("Authorization") if callable(get) else None) or "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    if cookie_header:
        try:
            jar = SimpleCookie()
            jar.load(cookie_header)
        except Exception:  # noqa: BLE001 — a malformed cookie is simply no cookie
            return None
        morsel = jar.get(COOKIE_NAME)
        if morsel:
            return morsel.value
    return None


def valid(candidate: str | None, token: str) -> bool:
    """Constant-time compare: a timing-distinguishable check on a credential
    that drives the whole fleet is not worth saving three lines over."""
    if not candidate or not token:
        return False
    return hmac.compare_digest(candidate, token)


def exempt(path: str) -> bool:
    return path.startswith(_SELF_AUTHENTICATING)


def actor(client_ip: str | None) -> str:
    """Best-effort human identity for the audit trail.

    `tailscale whois` names the actual device owner on a tailnet, which is the
    only place this surface is currently exposed. Anything else is honestly
    anonymous — a shared token cannot tell two people apart, and recording a
    confident-looking name we did not verify would be worse than admitting it.
    """
    if not client_ip:
        return "web-token"
    try:
        out = subprocess.run(
            ["tailscale", "whois", "--json", client_ip],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if out.returncode == 0 and out.stdout.strip():
            import json

            data = json.loads(out.stdout)
            login = (data.get("UserProfile") or {}).get("LoginName")
            if login:
                return str(login)
    except Exception:  # noqa: BLE001 — identity enrichment must never block a request
        pass
    return "web-token"


def cookie_header_value(token: str) -> str:
    """HttpOnly so page scripts cannot read the fleet key; SameSite=Strict so a
    foreign site cannot ride the session even if it guesses a URL."""
    return f"{COOKIE_NAME}={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000"
