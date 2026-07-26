"""Lossless round-trip on a real registry snapshot — the acceptance test.

Better than any unit test because it runs against the actual 81 entries with
their real irregularities. 23 carry Linear links and 5 carry acceptance criteria
from completed work, and most of those sit on STALE rows: a migration that keeps
only live rows destroys the only copy of that history (EID-1033).

The committed snapshot is used when present; otherwise a fixture with the same
awkward shapes stands in, so this test still means something in CI.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from emux import store

SNAPSHOT = (
    Path.home()
    / "repos-aic/aic-software-engineer-cockpit/notes/fleet/registry-snapshots"
    / "registry-20260726T155020Z.json"
)

# Same shapes as the real thing: a stale row holding acceptance criteria, a
# remote row, a manager with children, a bare row, unicode, empty collections.
FIXTURE = {
    "mgr": {"session": "mgr", "manages": ["kid", "gone"], "tags": ["manager"], "channels": ["canon"]},
    "kid": {"session": "kid", "cwd": "/k", "description": "child — em dash, ünicode"},
    "gone": {  # STALE, and the only copy of this acceptance criteria
        "session": "gone",
        "channels": ["canon"],
        "linear": {
            "issue": "GMW-948",
            "project": "GreenmarkSheets",
            "team": "Greenmark Waste",
            "acceptance": ["Migration for gms cell quality result table", "SQL proof counts"],
            "linked_at": 1784826990,
        },
        "manages": [],
        "registered_at": 1784826990,
        "tags": ["greenmark", "gms"],
    },
    "far": {"session": "tmux16", "host": "mac-mini-01", "company": "greenmark", "manages": []},
    "bare": {"session": "bare"},
}


def _registry() -> dict:
    if SNAPSHOT.exists():
        return json.loads(SNAPSHOT.read_text())
    return FIXTURE


def test_every_entry_survives_the_round_trip(tmp_path):
    """migrate → export must return every entry byte-identical."""
    src = _registry()
    conn = store.connect(tmp_path / "rt.db")
    store.migrate_registry(conn, src)
    out = store.export_registry(conn)

    assert set(out) == set(src), (
        f"entries lost/added: missing={sorted(set(src) - set(out))} "
        f"extra={sorted(set(out) - set(src))}"
    )
    mismatched = {k: (src[k], out[k]) for k in src if out[k] != src[k]}
    assert not mismatched, f"{len(mismatched)} entries changed: {list(mismatched)[:5]}"


def test_linear_blocks_and_acceptance_criteria_survive(tmp_path):
    """The 5 entries holding acceptance criteria that exist nowhere else."""
    src = _registry()
    conn = store.connect(tmp_path / "rt.db")
    store.migrate_registry(conn, src)
    out = store.export_registry(conn)

    with_linear = [k for k, e in src.items() if e.get("linear")]
    with_acceptance = [k for k, e in src.items() if (e.get("linear") or {}).get("acceptance")]
    assert with_linear and with_acceptance, "fixture/snapshot has nothing to protect"

    for k in with_linear:
        assert out[k].get("linear") == src[k]["linear"], f"{k}: linear block altered"
    for k in with_acceptance:
        assert out[k]["linear"]["acceptance"] == src[k]["linear"]["acceptance"], k


def test_stale_entries_are_not_purged(tmp_path):
    """A migration that keeps only live rows silently destroys history."""
    src = _registry()
    conn = store.connect(tmp_path / "rt.db")
    store.migrate_registry(conn, src)
    # No session in this list is live, so EVERY row is stale by liveness — and
    # every one must still be present.
    assert conn.execute("SELECT COUNT(*) c FROM nodes").fetchone()["c"] == len(src)
    assert len(store.export_registry(conn)) == len(src)


@pytest.mark.skipif(not SNAPSHOT.exists(), reason="snapshot not on this machine")
def test_snapshot_matches_the_measured_numbers():
    """Guards against silently round-tripping a different file than the one
    whose numbers were verified."""
    src = json.loads(SNAPSHOT.read_text())
    assert len(src) == 81
    assert sum(1 for e in src.values() if e.get("linear")) == 23
    assert sum(1 for e in src.values() if (e.get("linear") or {}).get("acceptance")) == 5
