"""Auth for the control room (EID-1029).

The surface under test sends keystrokes into live agent sessions, so the
property that matters most is that it fails CLOSED — an unauthenticated caller
gets 401, and never a degraded read-only view it was not granted.

Every server here binds 127.0.0.1 on an EPHEMERAL port in-process. The running
daemon is never contacted, never restarted, and never reconfigured.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from emux import web, webauth


@pytest.fixture(autouse=True)
def isolated_token(tmp_path, monkeypatch):
    monkeypatch.setenv("EMUX_STATE", str(tmp_path))
    monkeypatch.setattr(webauth, "TOKEN_PATH", tmp_path / "web-token")
    # tailscale is not present in CI and must never be required
    monkeypatch.setattr(webauth, "actor", lambda ip: "web-token")
    yield


# ── the rule: auth is on exactly when the boundary is crossed ────────────────


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1", ""])
def test_loopback_stays_frictionless(host):
    assert webauth.required(host) is False


@pytest.mark.parametrize("host", ["100.72.135.59", "0.0.0.0", "192.168.1.10"])
def test_anything_reachable_requires_auth(host):
    """100.72.135.59 is the tailnet address that removed the only protection."""
    assert webauth.required(host) is True


def test_token_file_is_created_private(tmp_path):
    token = webauth.load_or_create_token()
    assert len(token) > 30
    mode = webauth.TOKEN_PATH.stat().st_mode & 0o777
    assert mode == 0o600, f"fleet-wide credential is {oct(mode)}"
    assert webauth.load_or_create_token() == token  # stable across restarts


def test_credential_is_read_from_header_or_cookie():
    class H:
        def __init__(self, v):
            self._v = v

        def get(self, k):
            return self._v if k == "Authorization" else None

    assert webauth.presented(H("Bearer abc"), None) == "abc"
    assert webauth.presented(H("bearer abc"), None) == "abc"  # case-insensitive
    assert webauth.presented(H(None), "emux_auth=xyz") == "xyz"
    assert webauth.presented(H(None), "other=1") is None
    assert webauth.presented(H(None), "!!malformed") is None


def test_validation_rejects_empties():
    assert webauth.valid("", "tok") is False
    assert webauth.valid("tok", "") is False
    assert webauth.valid(None, "tok") is False
    assert webauth.valid("tok", "tok") is True
    assert webauth.valid("wrong", "tok") is False


def test_cookie_is_httponly_and_samesite():
    v = webauth.cookie_header_value("t")
    assert "HttpOnly" in v and "SameSite=Strict" in v


def test_controller_paths_are_exempt_because_they_carry_their_own_credential():
    assert webauth.exempt("/api/controller/v1/requests") is True
    assert webauth.exempt("/api/sessions") is False


# ── wired up, against a real server ──────────────────────────────────────────


@pytest.fixture
def server(monkeypatch):
    """A real daemon on an ephemeral loopback port, with auth forced ON."""
    token = "test-token-not-a-real-secret"
    monkeypatch.setattr(web.EmuxWebHandler, "auth_token", token)
    monkeypatch.setattr(web.EmuxWebHandler, "extra_host", None)
    monkeypatch.setattr(web.EmuxWebHandler, "log_message", lambda *a, **k: None)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.EmuxWebHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}", token
    finally:
        srv.shutdown()
        srv.server_close()


def _get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def _post(url, payload, headers=None):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers={**(headers or {})}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_unauthenticated_read_is_refused_not_downgraded(server):
    """"Unauthenticated must fail closed, not degrade to read-only-by-accident."""
    base, _ = server
    status, body, _ = _get(f"{base}/api/sessions")
    assert status == 401
    assert json.loads(body)["error"] == "unauthorized"
    assert b"session" not in body.lower().replace(b"sessions", b"")  # no data leaked


def test_unauthenticated_write_is_refused(server):
    """The branch that matters: sending keys into a live agent session."""
    base, _ = server
    status, body = _post(f"{base}/api/send", {"session": "x", "keys": "rm -rf /"})
    assert status == 401
    assert json.loads(body)["error"] == "unauthorized"


def test_the_page_itself_is_refused_when_unauthenticated(server):
    base, _ = server
    status, _, _ = _get(f"{base}/")
    assert status == 401


def test_bearer_token_is_accepted(server):
    base, token = server
    status, _, _ = _get(f"{base}/api/sessions", {"Authorization": f"Bearer {token}"})
    assert status == 200


def test_wrong_token_is_refused(server):
    base, _ = server
    status, _, _ = _get(f"{base}/api/sessions", {"Authorization": "Bearer wrong"})
    assert status == 401


def test_cookie_is_accepted(server):
    base, token = server
    status, _, _ = _get(f"{base}/api/sessions", {"Cookie": f"emux_auth={token}"})
    assert status == 200


def test_one_time_url_hands_the_token_to_a_cookie_and_strips_it(server):
    """How a phone or iPad gets in without the token living in the URL bar."""
    base, token = server

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    try:
        r = opener.open(f"{base}/?token={token}", timeout=10)
        status, headers = r.status, dict(r.headers)
    except urllib.error.HTTPError as e:
        status, headers = e.code, dict(e.headers)
    assert status == 303
    assert headers["Location"] == "/"  # token no longer in the address bar
    assert f"emux_auth={token}" in headers["Set-Cookie"]
    assert "HttpOnly" in headers["Set-Cookie"]


def test_wrong_token_in_url_does_not_set_a_cookie(server):
    base, _ = server
    status, _, headers = _get(f"{base}/?token=wrong")
    assert status == 401
    assert "Set-Cookie" not in headers


def test_the_access_log_never_records_the_token(monkeypatch):
    """http.server logs every request line to stderr, and emux pipes panes into
    durable stream logs — so an unredacted `GET /?token=SECRET` would write the
    fleet-wide key to disk in plain text. The one-time handover URL is useless
    if using it publishes the secret."""
    captured = []

    class Probe(web.EmuxWebHandler):
        def __init__(self):  # bypass the socket machinery; we only want logging
            pass

        def log_date_time_string(self):
            return ""

        def address_string(self):
            return "1.2.3.4"

    monkeypatch.setenv("EMUX_WEB_ACCESS_LOG", "1")  # worst case: logging ON
    probe = Probe()
    import sys as _sys

    real = _sys.stderr
    try:
        class Sink:
            def write(self, s):
                captured.append(s)

            def flush(self):
                pass

        _sys.stderr = Sink()
        probe.log_message('"%s" %s', "GET /?token=SUPERSECRET HTTP/1.1", "303")
    finally:
        _sys.stderr = real

    out = "".join(captured)
    assert "SUPERSECRET" not in out, "the fleet key was written to the access log"
    assert "REDACTED" in out


@pytest.mark.parametrize(
    "line",
    [
        "GET /?token=abc123 HTTP/1.1",
        "GET /?foo=1&token=abc123 HTTP/1.1",
        "GET /?TOKEN=abc123 HTTP/1.1",
        "GET /?access_token=abc123 HTTP/1.1",
    ],
)
def test_redaction_covers_the_shapes_a_credential_arrives_in(line):
    assert "abc123" not in web._TOKEN_IN_URL.sub(r"\1REDACTED", line)


def test_healthz_stays_open_for_monitoring(server):
    """Deliberate: leaks nothing, and launchd must be able to probe liveness
    without holding a fleet-wide credential."""
    base, _ = server
    status, _, _ = _get(f"{base}/healthz")
    assert status == 200


def test_loopback_daemon_needs_no_credential(monkeypatch):
    """The local case must stay frictionless — that is a requirement, not a
    convenience."""
    monkeypatch.setattr(web.EmuxWebHandler, "auth_token", None)
    monkeypatch.setattr(web.EmuxWebHandler, "log_message", lambda *a, **k: None)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.EmuxWebHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        status, _, _ = _get(f"http://127.0.0.1:{srv.server_address[1]}/api/sessions")
        assert status == 200
    finally:
        srv.shutdown()
        srv.server_close()
