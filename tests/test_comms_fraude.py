"""Comms ledger against REAL tmux and fake claudes (Fraude) — zero tokens.

The unit tests prove the ledger's logic. These prove the chokepoint is actually
in the path: that a real `tmux_send` through real tmux lands in the ledger, that
a raw call around it is caught as a bypass, and that polling does not.

Never point this at a real session. Every target here is `fraude-comms-*`,
spawned and killed by the test, and EMUX_STATE is redirected to a tmp dir so the
live ledger (shared by every running agent) is untouched.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import shutil
import subprocess
import time

import pytest

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None, reason="needs real tmux")

SESSION = "fraude-comms-test"


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    """One fake claude in real tmux, with emux state isolated to a tmp dir."""
    monkeypatch.setenv("EMUX_STATE", str(tmp_path))
    monkeypatch.setenv("EMUX_REGISTRY", str(tmp_path / "registry.json"))
    monkeypatch.setenv("EMUX_AGENT", "test-manager")

    from emux import comms as _c
    from emux import server as _s

    importlib.reload(_c)
    importlib.reload(_s)

    subprocess.run(["tmux", "kill-session", "-t", SESSION], capture_output=True)
    # A plain shell is enough: we are proving transport is recorded, not that a
    # TUI parses. `cat` keeps the pane alive and echoes what it receives.
    subprocess.run(["tmux", "new-session", "-d", "-s", SESSION, "cat"], check=True)
    time.sleep(0.3)
    try:
        yield _c, _s
    finally:
        subprocess.run(["tmux", "kill-session", "-t", SESSION], capture_output=True)
        importlib.reload(_c)
        importlib.reload(_s)


def ledger(comms):
    if not comms.COMMS_PATH.exists():
        return []
    return [json.loads(ln) for ln in comms.COMMS_PATH.read_text().splitlines()]


def test_real_send_through_tmux_is_recorded_verbatim(fleet):
    comms, server = fleet
    order = "merge the PR and do the cutover"
    asyncio.run(server.tmux_send(target=SESSION, keys=order, enter=True))

    sends = [r for r in ledger(comms) if r.get("kind") == "send"]
    assert sends, "a real send left no trace in the ledger"
    assert any(order in " ".join(r["payload"]) for r in sends)
    assert sends[0]["from_agent"] == "test-manager"  # attributed, via EMUX_AGENT
    assert "bypass" not in sends[0]
    # text + Enter are one message, not two
    assert len({r["msg_id"] for r in sends}) == 1


def test_delivery_is_never_asserted_from_exit_status(fleet):
    """A shell has no composer to read, so delivery is UNKNOWN — not True.
    tmux returned 0 for every keystroke; that is `sent`, and only `sent`."""
    comms, server = fleet
    asyncio.run(server.tmux_send(target=SESSION, keys="echo hello", enter=True))
    (msg,) = [m for m in comms.messages() if m.get("kind") == "send"]
    assert msg["sent_ok"] is True
    assert msg.get("delivered") in (None, "unknown")


def test_going_around_the_send_verb_is_caught_as_a_bypass(fleet):
    """The backstop. A raw send-keys straight at the transport still lands in
    the ledger — flagged, because nothing opened a message for it."""
    comms, server = fleet
    server._run_tmux(["send-keys", "-t", SESSION, "sneaky", "Enter"])
    sends = [r for r in ledger(comms) if r.get("kind") == "send"]
    assert sends and sends[-1]["bypass"] == "unattributed"
    assert "sneaky" in " ".join(sends[-1]["payload"])


def test_paste_buffer_injection_is_caught(fleet):
    """The verb with ZERO call sites in emux — and the one boss.db says prior
    bosses actually used to inject GO."""
    comms, server = fleet
    server._run_tmux(["set-buffer", "GO"])
    server._run_tmux(["paste-buffer", "-t", SESSION])
    verbs = [r["verb"] for r in ledger(comms) if r.get("kind") == "send"]
    assert "set-buffer" in verbs and "paste-buffer" in verbs


def test_polling_does_not_enter_the_ledger(fleet):
    """1,865 captures against 1,642 sends is what burying the signal looks like."""
    comms, server = fleet
    for _ in range(5):
        server._run_tmux(["capture-pane", "-t", SESSION, "-p"])
    server._run_tmux(["list-sessions"])
    assert not ledger(comms), "reads leaked into the comms ledger"
    comms._flush_reads()
    counts = json.loads(comms.READS_PATH.read_text())
    assert counts["capture-pane"] >= 5 and counts["list-sessions"] == 1


def test_ack_correlation_closes_the_loop(fleet):
    """Sent → delivered → acted-on, using the existing @@EMUX@@ up-channel."""
    comms, server = fleet
    asyncio.run(server.tmux_send(target=SESSION, keys="do the thing", enter=True))
    linked = comms.correlate_ack(SESSION, "DONE", "did the thing")
    assert linked is not None
    (msg,) = [m for m in comms.messages() if m["msg_id"] == linked]
    assert msg["ack_kind"] == "DONE"
    assert msg["ack_link"] == "heuristic"  # honest about how it was matched
