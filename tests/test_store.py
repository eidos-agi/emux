"""The queryable store (EID-1046).

The two tests that matter most:
  * concurrent writers both survive — the defect this replaces loses one of them
  * an unreachable node is UNKNOWN, never dead — inferring death from
    unreachability would let a reaper kill live remote work
"""

from __future__ import annotations

import json
import multiprocessing
import time

import pytest

from emux import store


@pytest.fixture
def db(tmp_path):
    conn = store.connect(tmp_path / "fleet.db")
    yield conn
    conn.close()


# ── the defect this exists to fix ────────────────────────────────────────────


def _register(args):
    """A separate PROCESS, because threads would share a connection and prove
    nothing about the file-level contention that loses registry entries."""
    path, i = args
    conn = store.connect(path)
    try:
        store.upsert_node(conn, session=f"worker-{i}", cwd=f"/w/{i}", registry_name=f"w{i}")
    finally:
        conn.close()
    return i


def test_concurrent_registrations_all_survive(tmp_path):
    """The JSON blob loses all but the last of these. That is the whole issue:
    eighteen live agents can each call register, and two overlapping writes
    silently drop one."""
    path = str(tmp_path / "fleet.db")
    store.connect(path).close()  # create schema before the stampede
    n = 18  # today's live agent count
    with multiprocessing.Pool(n) as pool:
        pool.map(_register, [(path, i) for i in range(n)])

    conn = store.connect(path)
    got = {r["session"] for r in conn.execute("SELECT session FROM nodes")}
    assert got == {f"worker-{i}" for i in range(n)}, "a concurrent registration was lost"


def test_json_blob_loses_a_write_but_the_store_does_not(tmp_path, db):
    """Demonstrates the difference rather than asserting it.

    Two writers each load the same registry, add their own entry, and write the
    whole dict back — the exact read-modify-write in cli.py/server.py today.
    """
    blob = tmp_path / "registry.json"
    blob.write_text(json.dumps({"existing": {"session": "existing"}}))

    a = json.loads(blob.read_text())  # both load the SAME starting state
    b = json.loads(blob.read_text())
    a["agent-a"] = {"session": "agent-a"}
    b["agent-b"] = {"session": "agent-b"}
    blob.write_text(json.dumps(a))
    blob.write_text(json.dumps(b))  # last writer wins
    assert "agent-a" not in json.loads(blob.read_text())  # ...and agent-a is gone

    store.upsert_node(db, session="agent-a")
    store.upsert_node(db, session="agent-b")
    assert {r["session"] for r in db.execute("SELECT session FROM nodes")} == {"agent-a", "agent-b"}


# ── unreachable is not dead ──────────────────────────────────────────────────


def test_unreachable_remote_node_is_unknown_never_dead(db):
    """The rule that stops this system reaping live remote work."""
    store.upsert_node(db, session="tmux16", host="mac-mini-01", last_seen=time.time())
    node = db.execute("SELECT * FROM nodes").fetchone()
    # We could not reach the host, so we do not get to have an opinion.
    assert store.liveness(node, live_sessions=[], reachable_hosts=[]) == "unknown"
    assert store.liveness(node, live_sessions=[], reachable_hosts=None) == "unknown"


def test_reachable_remote_node_is_judged_normally(db):
    store.upsert_node(db, session="tmux16", host="mac-mini-01", last_seen=time.time())
    node = db.execute("SELECT * FROM nodes").fetchone()
    assert store.liveness(node, ["tmux16"], reachable_hosts=["mac-mini-01"]) == "live"


def test_never_observed_is_unknown_not_archived(db):
    """A registry entry is when someone typed it in, not evidence anything ran."""
    store.upsert_node(db, session="w1")
    node = db.execute("SELECT * FROM nodes").fetchone()
    assert node["last_seen"] is None
    assert store.liveness(node, live_sessions=[]) == "unknown"


def test_an_unknown_node_is_never_dropped(db):
    """Dropped requires an observed state. Unknown + In Progress must not alarm,
    or every unreachable host produces false dropped-work reports."""
    assert store.dropped("unknown", "In Progress") is False
    assert store.dropped("idle", "In Progress") is True
    assert store.dropped("idle", "Done") is False


def test_last_seen_never_moves_backwards(db):
    """A source that could not look must not erase a real observation."""
    store.upsert_node(db, session="w1", last_seen=1000.0, last_seen_src="tmux")
    store.upsert_node(db, session="w1", last_seen=None, last_seen_src="registry")
    row = db.execute("SELECT * FROM nodes").fetchone()
    assert row["last_seen"] == 1000.0 and row["last_seen_src"] == "tmux"


# ── the four states ──────────────────────────────────────────────────────────


def test_four_states_are_distinguishable(db):
    now = time.time()
    store.upsert_node(db, session="alive", last_seen=now)
    store.upsert_node(db, session="asleep", last_seen=now - 3 * 24 * 3600)
    store.upsert_node(db, session="old", last_seen=now - 40 * 24 * 3600)
    store.upsert_node(db, session="far", host="mini", last_seen=now)
    got = {
        r["session"]: store.liveness(r, ["alive"], reachable_hosts=[])
        for r in db.execute("SELECT * FROM nodes")
    }
    assert got == {"alive": "live", "asleep": "idle", "old": "archived", "far": "unknown"}


# ── append-only edges ────────────────────────────────────────────────────────


def test_reparent_is_a_new_row_and_history_survives(db):
    t0 = time.time()
    store.add_edge(db, "old-mgr", "worker", created_by="setup")
    time.sleep(0.01)
    t1 = time.time()
    store.reparent(db, "worker", "fleet-vp", by="recovery", reason="parent died")

    assert store.children(db, "fleet-vp") == ["worker"]
    assert store.children(db, "old-mgr") == []           # tombstoned, not deleted
    assert db.execute("SELECT COUNT(*) c FROM edges").fetchone()["c"] == 2
    # the tree explains its own history
    assert store.parent_at(db, "worker", t0 + 0.001) == "old-mgr"
    assert store.parent_at(db, "worker", t1 + 1) == "fleet-vp"


def test_children_is_one_query(db):
    for i in range(3):
        store.add_edge(db, "mgr", f"w{i}")
    assert store.children(db, "mgr") == ["w0", "w1", "w2"]


# ── dropped work ─────────────────────────────────────────────────────────────


def test_mission_with_no_live_worker_is_found(db):
    now = time.time()
    db.execute(
        "INSERT INTO missions (mission_id, linear_ids, created_at, updated_at) VALUES (?,?,?,?)",
        ("AIC-224", "AIC-224", now, now),
    )
    store.upsert_node(db, session="dead-1", mission="AIC-224", last_seen=now - 3 * 24 * 3600)
    store.upsert_node(db, session="dead-2", mission="AIC-224", last_seen=now - 4 * 24 * 3600)
    found = store.missions_without_live_worker(db, live_sessions=[])
    assert [m["mission"] for m in found] == ["AIC-224"]


def test_a_mission_with_an_unknown_node_is_not_reported_dropped(db):
    """We cannot claim a mission has no live worker when one worker was
    unreachable — that is the reaping failure in mission form."""
    now = time.time()
    db.execute(
        "INSERT INTO missions (mission_id, created_at, updated_at) VALUES (?,?,?)",
        ("GMW-950", now, now),
    )
    store.upsert_node(db, session="idle-here", mission="GMW-950", last_seen=now - 3 * 24 * 3600)
    store.upsert_node(db, session="far", host="mini", mission="GMW-950", last_seen=now)
    assert store.missions_without_live_worker(db, [], reachable_hosts=[]) == []


# ── migration ────────────────────────────────────────────────────────────────


def test_migration_preserves_every_entry_including_stale_ones(db):
    registry = {
        "mgr": {"session": "mgr", "manages": ["kid"], "cwd": "/m"},
        "kid": {"session": "kid", "cwd": "/k", "linear": {"issue": "EID-1"}},
        "long-dead": {"session": "gone", "linear": {"issue": "EID-2"}},
    }
    counts = store.migrate_registry(db, registry)
    assert counts["nodes"] == 3          # nothing dropped: stale rows carry history
    assert counts["edges"] == 1
    assert store.children(db, "local:mgr") == ["local:kid"]


def test_migration_does_not_invent_liveness(db):
    """registered_at is when a human typed it in. Importing it as an observation
    is how boss.db ended up calling a 26-hour-dead worker `active`."""
    store.migrate_registry(db, {"w": {"session": "w", "registered_at": 1000}})
    assert db.execute("SELECT last_seen FROM nodes").fetchone()["last_seen"] is None


def test_export_regenerates_the_registry_shape(db):
    store.migrate_registry(
        db, {"mgr": {"session": "mgr", "manages": ["kid"]}, "kid": {"session": "kid", "cwd": "/k"}}
    )
    out = store.export_registry(db)
    # registry NAMES, not node ids — the export has to be readable by anything
    # still consuming registry.json, which never knew about host:session keys.
    assert out["mgr"]["manages"] == ["kid"]
    assert out["kid"]["cwd"] == "/k"


def test_store_is_off_by_default(monkeypatch):
    monkeypatch.delenv("EMUX_STORE", raising=False)
    assert store.enabled() is False
    monkeypatch.setenv("EMUX_STORE", "1")
    assert store.enabled() is True


# ── checkpoints ──────────────────────────────────────────────────────────────


def test_checkpoint_survives_the_worker(db):
    """What a dying worker leaves against the mission, so its 'what next' does
    not die with the pane."""
    store.checkpoint(
        db, "local:w1", "EID-1046", summary="schema written", next_actions="wire the CLI",
        waiting_on="bossdb-study DDL",
    )
    row = db.execute("SELECT * FROM checkpoints").fetchone()
    assert row["next_actions"] == "wire the CLI" and row["waiting_on"] == "bossdb-study DDL"
