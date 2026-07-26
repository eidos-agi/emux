"""Permanent, append-only ledger of every message emux injects into a session.

WHY THIS EXISTS
---------------
Instructions to workers used to exist only as pixels in a pane. When the pane
died, the instruction died with it — so "who told the worker to do that" was
answerable only if the sender voluntarily wrote a note afterwards. That is
memoir, not audit: written by the actor, after the fact, at their discretion,
and absent exactly when the actor died first.

THE CHOKEPOINT
--------------
Every tmux command emux runs — local OR `ssh host tmux …` — goes through
`server._run_tmux`. That one function is therefore the only place that sees
both transports, so it is where classification happens. A tmux-level shim on
this laptop can never see `ssh mac-mini-01 tmux send-keys`: that invokes the
REMOTE tmux. Logging at the origin is the only way remote comms are visible at
all, and the origin is here.

THREE FACTS, NEVER CONFLATED
----------------------------
  sent      — we ran the command and tmux accepted it. Exit status proves ONLY
              this. Text that lands in a composer and is never submitted looks
              exactly like success.
  delivered — the text actually left the composer. Verified by looking at the
              pane (see `server._composer_text`), never by exit status.
  acted_on  — the worker did something. Requires the worker to cooperate by
              echoing `@@EMUX@@`, so its ABSENCE is ambiguous (see ack_policy
              in docs/comms-ledger.md). Never treat a missing ack as proof of
              non-delivery; that is what `delivered` is for.

READS ARE NOT COMMS
-------------------
`capture-pane`, `list-sessions` and `list-panes` are observation. Logging them
at comms fidelity buries the signal: today's audit.jsonl holds 1,865
`tmux_capture` rows against 1,642 `tmux_send` rows, so the polling loop already
outweighs every instruction ever sent. Reads are counted, never recorded.
"""

from __future__ import annotations

import atexit
import contextlib
import contextvars
import fcntl
import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

_STATE_DIR = Path(os.environ.get("EMUX_STATE") or (Path.home() / ".local" / "state" / "emux"))
COMMS_PATH = _STATE_DIR / "comms.jsonl"
READS_PATH = _STATE_DIR / "reads.json"

# ── verb classification ──────────────────────────────────────────────────────
# COMMS = anything that can put input in front of an agent. The set is
# deliberately wider than send-keys: boss.db learnings record prior bosses
# injecting GO via paste-buffer, and emux itself has ZERO paste-buffer call
# sites — so the verb nobody here uses is precisely the one that went unlogged.
_COMMS_VERBS = frozenset(
    {
        "send-keys",
        "send",  # tmux alias for send-keys
        "paste-buffer",
        "set-buffer",
        "load-buffer",
        "run-shell",
        "respawn-pane",
        "respawnp",
    }
)

# READ = observation. Counted, never recorded verbatim.
_READ_VERBS = frozenset(
    {
        "capture-pane",
        "capturep",
        "list-sessions",
        "ls",
        "list-panes",
        "lsp",
        "list-windows",
        "lsw",
        "display-message",
        "display",
        "show-options",
        "show",
        "has-session",
    }
)


def classify(args: list[str]) -> str:
    """'comms' | 'read' | 'other' for one tmux argv.

    `respawn-pane` only counts as comms with -k (it replaces a live pane's
    process — an injection by any honest reading). Control mode (-C/-CC) opens
    a channel that can carry any command, so it is comms whatever follows.
    """
    if not args:
        return "other"
    if any(a in ("-C", "-CC") for a in args):
        return "comms"
    verb = args[0]
    if verb in ("respawn-pane", "respawnp"):
        return "comms" if "-k" in args else "other"
    if verb in _COMMS_VERBS:
        return "comms"
    if verb in _READ_VERBS:
        return "read"
    return "other"


# ── origin context ───────────────────────────────────────────────────────────
# Set by the send verb so transport events know WHO is talking and about WHAT.
# A comms verb that arrives with no origin set is a BYPASS: something reached
# tmux without going through `emux send`. That is recorded, not blocked —
# refusing here would break emux's own internals mid-flight.
_origin: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "emux_comms_origin", default=None
)


@contextlib.contextmanager
def origin(
    from_agent: str | None = None,
    mission: str | None = None,
    linear_ref: str | None = None,
    intent: str | None = None,
) -> Iterator[str]:
    """Mark everything inside as ONE message. Yields its msg_id.

    All transport events within the block share that id, so typing text and
    pressing Enter is one message with two events — not two messages.
    """
    msg_id = uuid.uuid4().hex[:16]
    token = _origin.set(
        {
            "msg_id": msg_id,
            "from_agent": from_agent or _whoami(),
            "mission": mission,
            "linear_ref": linear_ref,
            "intent": intent,
        }
    )
    try:
        yield msg_id
    finally:
        _origin.reset(token)


def begin(
    from_agent: str | None = None,
    mission: str | None = None,
    linear_ref: str | None = None,
    intent: str | None = None,
) -> str:
    """`origin()` without a block, for a function with many exit points.

    Safe inside an MCP tool because every tool call runs in its own asyncio
    Task with a copied context, so the value is task-local and dies with it.
    """
    msg_id = uuid.uuid4().hex[:16]
    _origin.set(
        {
            "msg_id": msg_id,
            "from_agent": from_agent or _whoami(),
            "mission": mission,
            "linear_ref": linear_ref,
            "intent": intent,
        }
    )
    return msg_id


def _whoami() -> str:
    """Best-effort identity of the sender. EMUX_AGENT is set per seat; fall back
    to the tmux session this process is running inside."""
    return (
        os.environ.get("EMUX_AGENT")
        or os.environ.get("EMUX_SESSION")
        or os.environ.get("TMUX_PANE", "")
        and f"pane{os.environ['TMUX_PANE']}"
        or "unknown"
    )


def session_key(session: str, host: str | None) -> str:
    """`host:session`. Never a tty — tty numbers are recycled within hours and
    keys built on them go stale silently (boss.db learned this the hard way)."""
    return f"{host or 'local'}:{session}"


# ── the ledger ───────────────────────────────────────────────────────────────


def _append(row: dict[str, Any]) -> None:
    """One locked append. Never raises — a ledger failure must not break a send.

    flock because this file has many concurrent writers (17 live agents), and
    an unlocked read-modify-write on shared state is exactly the defect that
    loses registry entries today (EID-1046). Append-only + O_APPEND + flock
    means a writer can only ever add.
    """
    try:
        COMMS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(COMMS_PATH, "a", encoding="utf-8") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
                f.flush()
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except Exception:  # noqa: BLE001 — audit must never break transport
        pass


def _now() -> str:
    """UTC, Z-suffixed. Never a bare local timestamp — a naive local time in an
    evidence trail cannot be compared across hosts."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def record_send(
    args: list[str],
    session: str | None,
    host: str | None,
    rc: int,
    stderr: str = "",
) -> str | None:
    """Record one comms transport event. Returns its msg_id.

    The payload is stored VERBATIM and UNTRUNCATED: a paraphrase cannot answer
    "who told the worker to do that", and the existing audit.jsonl caps strings
    at 200 chars, which is why it cannot serve as the comms log.
    """
    ctx = _origin.get()
    row: dict[str, Any] = {
        "msg_id": (ctx or {}).get("msg_id") or uuid.uuid4().hex[:16],
        "kind": "send",
        "t_utc": _now(),
        "from_agent": (ctx or {}).get("from_agent") or _whoami(),
        "to_session_key": session_key(session, host) if session else None,
        "transport": "ssh+tmux" if host else "tmux",
        "verb": args[0] if args else None,
        "payload": args,  # verbatim argv, untruncated
        "sent_ok": rc == 0,
        "mission": (ctx or {}).get("mission"),
        "linear_ref": (ctx or {}).get("linear_ref"),
        "intent": (ctx or {}).get("intent"),
    }
    if rc != 0 and stderr:
        row["stderr"] = stderr[:500]
    if ctx is None:
        # Nothing opened an origin() block, so this reached tmux without going
        # through the send verb. Recorded as a bypass rather than refused.
        row["bypass"] = "unattributed"
    _append(row)
    return row["msg_id"]


def mark(msg_id: str, **facts: Any) -> None:
    """Amend a message with a later fact — delivered, acked, whatever.

    APPEND-ONLY: this writes a NEW row rather than mutating the original.
    Readers fold rows by msg_id. Nothing in this file is ever rewritten.
    """
    if not msg_id:
        return
    _append({"msg_id": msg_id, "kind": "amend", "t_utc": _now(), **facts})


def mark_delivered(msg_id: str, submitted: bool | None) -> None:
    """Record the delivered fact — ONLY from pane observation.

    `submitted is None` means the composer was not parseable. That is recorded
    as unknown, never as delivered: guessing here is how a send that silently
    sat in a composer gets filed as a success.
    """
    if submitted is None:
        mark(msg_id, delivered="unknown")
    else:
        mark(msg_id, delivered=bool(submitted), delivered_at=_now() if submitted else None)


def mark_acked(msg_id: str, kind: str, payload: str = "") -> None:
    """Record that the worker responded — an `@@EMUX@@` signal it chose to emit."""
    mark(msg_id, acked_at=_now(), ack_kind=kind, ack_payload=payload[:500])


def correlate_ack(session: str, kind: str, payload: str = "") -> str | None:
    """Attach an `@@EMUX@@` signal to the newest unacked message for a session.

    HEURISTIC, and flagged as one in the row it writes. tmux gives us no
    request id to echo back, so "newest unacked message to this session" is the
    best available link — it is wrong if two messages are in flight at once.
    Never let it downgrade a `delivered` fact, which IS observed.
    """
    candidates = [
        m
        for m in messages()
        if not m.get("acked_at")
        and (m.get("to_session_key") or "").split(":", 1)[-1] == session
    ]
    if not candidates:
        return None
    msg_id = candidates[-1]["msg_id"]
    mark(msg_id, acked_at=_now(), ack_kind=kind, ack_payload=payload[:500], ack_link="heuristic")
    return msg_id


# ── reads: counted, never recorded ───────────────────────────────────────────
_read_counts: dict[str, int] = {}


def count_read(verb: str) -> None:
    _read_counts[verb] = _read_counts.get(verb, 0) + 1


def _flush_reads() -> None:
    """Fold this process's read tallies into the counter file. Locked, and only
    at exit — a poll loop must not pay for a file write per capture."""
    if not _read_counts:
        return
    try:
        READS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(READS_PATH, "a+", encoding="utf-8") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                f.seek(0)
                try:
                    totals = json.loads(f.read() or "{}")
                except json.JSONDecodeError:
                    totals = {}
                for verb, n in _read_counts.items():
                    totals[verb] = totals.get(verb, 0) + n
                f.seek(0)
                f.truncate()
                f.write(json.dumps(totals, indent=2, sort_keys=True))
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        _read_counts.clear()
    except Exception:  # noqa: BLE001
        pass


atexit.register(_flush_reads)


# ── reading it back ──────────────────────────────────────────────────────────


def messages(limit: int | None = None) -> list[dict[str, Any]]:
    """Fold the ledger into one record per message, newest last."""
    folded: dict[str, dict[str, Any]] = {}
    try:
        text = COMMS_PATH.read_text(errors="replace")
    except OSError:
        return []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        mid = row.get("msg_id")
        if not mid:
            continue
        if mid in folded:
            folded[mid].update({k: v for k, v in row.items() if k not in ("kind", "msg_id")})
        else:
            folded[mid] = dict(row)
    out = list(folded.values())
    return out[-limit:] if limit else out


def unacked(older_than_seconds: int = 900) -> list[dict[str, Any]]:
    """Messages with no ack after a grace period — the alarm.

    Read the ack_policy note in docs/comms-ledger.md before wiring this to
    anything that pages a human: a worker that acts perfectly but never echoes
    `@@EMUX@@` is indistinguishable here from one that never got the message.
    `delivered` is the fact that separates them.
    """
    cutoff = time.time() - older_than_seconds
    out = []
    for m in messages():
        if m.get("acked_at") or m.get("kind") == "amend":
            continue
        try:
            ts = datetime.fromisoformat(m["t_utc"].replace("Z", "+00:00")).timestamp()
        except (KeyError, ValueError):
            continue
        if ts < cutoff:
            out.append(m)
    return out
