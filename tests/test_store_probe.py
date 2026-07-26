"""Discovery probes: what turns `unknown` into a real state (EID-1033).

Three sources because each is blind to the others — tmux sees only this machine
and only right now, transcripts see history but not liveness, boss.db is the
only record of a worker on another host.
"""

from __future__ import annotations

import sqlite3
import time

import pytest

from emux import store


@pytest.fixture
def db(tmp_path):
    conn = store.connect(tmp_path / "fleet.db")
    yield conn
    conn.close()


def test_slug_maps_cwd_to_transcript_dir(db):
    assert store._slug("/Users/d/repos/emux") == "-Users-d-repos-emux"
    # both `/` and `.` collapse — which is exactly why the map is forward-only
    assert store._slug("/Users/d/.local/share/x") == "-Users-d--local-share-x"


def test_tmux_probe_marks_live(db):
    store.upsert_node(db, session="w1")
    assert store.probe_tmux(db, ["w1"]) == 1
    row = db.execute("SELECT * FROM nodes").fetchone()
    assert row["last_seen_src"] == "tmux"
    assert store.liveness(row, ["w1"]) == "live"


def test_transcript_probe_produces_idle_and_archived(db, tmp_path):
    """The whole point: without this, every non-live node is `unknown` forever."""
    projects = tmp_path / "projects"
    now = time.time()
    for name, cwd, age_days in [
        ("recent", "/w/recent", 3),
        ("ancient", "/w/ancient", 40),
    ]:
        store.upsert_node(db, session=name, cwd=cwd)
        d = projects / store._slug(cwd)
        d.mkdir(parents=True)
        f = d / "t.jsonl"
        f.write_text("{}")
        import os

        os.utime(f, (now - age_days * 86400, now - age_days * 86400))

    assert store.probe_transcripts(db, projects) == 2
    states = {
        r["session"]: store.liveness(r, live_sessions=[]) for r in db.execute("SELECT * FROM nodes")
    }
    assert states == {"recent": "idle", "ancient": "archived"}


def test_transcript_probe_never_moves_last_seen_backwards(db, tmp_path):
    """A months-old transcript must not overwrite "seen in tmux one second ago"."""
    projects = tmp_path / "projects"
    store.upsert_node(db, session="w1", cwd="/w/1")
    store.probe_tmux(db, ["w1"])
    fresh = db.execute("SELECT last_seen FROM nodes").fetchone()["last_seen"]

    d = projects / store._slug("/w/1")
    d.mkdir(parents=True)
    f = d / "t.jsonl"
    f.write_text("{}")
    import os

    os.utime(f, (time.time() - 90 * 86400, time.time() - 90 * 86400))

    store.probe_transcripts(db, projects)
    row = db.execute("SELECT * FROM nodes").fetchone()
    assert row["last_seen"] == fresh and row["last_seen_src"] == "tmux"


def test_node_with_no_transcript_stays_unknown(db, tmp_path):
    """Absence of a transcript is not evidence of death."""
    store.upsert_node(db, session="w1", cwd="/never/ran")
    (tmp_path / "projects").mkdir()
    assert store.probe_transcripts(db, tmp_path / "projects") == 0
    assert store.liveness(db.execute("SELECT * FROM nodes").fetchone(), []) == "unknown"


def test_bossdb_probe_is_read_only_and_takes_only_observations(db, tmp_path):
    """boss.db is live. We take last_seen; we do NOT take its asserted lane —
    `lane='active'` is what reported a worker dead 26 hours as healthy."""
    boss = tmp_path / "boss.db"
    src = sqlite3.connect(boss)
    src.executescript(
        """CREATE TABLE window_hints (needle TEXT, tty TEXT, session_id TEXT,
                                       cwd TEXT, notes TEXT, last_seen REAL);
           CREATE TABLE worker_checkpoints (tty TEXT PRIMARY KEY, lane TEXT,
                                            updated_at REAL);"""
    )
    seen = time.time() - 2 * 86400
    src.execute(
        "INSERT INTO window_hints VALUES (?,?,?,?,?,?)",
        ("mini-worker", "ttys004", "abc", "/remote/work", "", seen),
    )
    src.execute("INSERT INTO worker_checkpoints VALUES ('ttys004','active',?)", (seen,))
    src.commit()
    src.close()
    before = boss.stat().st_mtime

    store.upsert_node(db, session="tmux16", host="mac-mini-01", cwd="/remote/work")
    assert store.probe_bossdb(db, boss) == 1

    row = db.execute("SELECT * FROM nodes").fetchone()
    assert row["last_seen"] == seen and row["last_seen_src"] == "boss.db"
    assert boss.stat().st_mtime == before, "boss.db was written to"
    # ...and the remote node is still UNKNOWN unless we can reach the host
    assert store.liveness(row, [], reachable_hosts=[]) == "unknown"


def test_missing_bossdb_is_not_an_error(db, tmp_path):
    assert store.probe_bossdb(db, tmp_path / "nope.db") == 0


def test_one_unreadable_table_does_not_zero_the_others(db, tmp_path):
    """boss.db is someone else's schema and it evolves. A renamed column must
    degrade that one source, not silently report 'no remote workers'."""
    boss = tmp_path / "boss.db"
    src = sqlite3.connect(boss)
    # window_hints present; worker_checkpoints absent entirely
    src.executescript(
        """CREATE TABLE window_hints (needle TEXT, tty TEXT, session_id TEXT,
                                      cwd TEXT, notes TEXT, last_seen REAL);"""
    )
    seen = time.time() - 86400
    src.execute(
        "INSERT INTO window_hints VALUES (?,?,?,?,?,?)", ("w1", "", "", "/w/1", "", seen)
    )
    src.commit()
    src.close()

    store.upsert_node(db, session="w1", cwd="/w/1")
    assert store.probe_bossdb(db, boss) == 1  # the surviving source still works


# ── dropped work ─────────────────────────────────────────────────────────────


def test_dropped_work_is_surfaced_by_the_tool(db):
    """AIC-224 / GMW-948 / GMW-949: In Progress in Linear, no live worker."""
    now = time.time()
    for issue in ("AIC-224", "GMW-948", "GMW-949"):
        db.execute(
            "INSERT INTO missions (mission_id, linear_ids, created_at, updated_at) VALUES (?,?,?,?)",
            (issue, issue, now, now),
        )
    store.upsert_node(db, session="aic-1", mission="AIC-224", last_seen=now - 3 * 86400)
    store.upsert_node(db, session="aic-2", mission="AIC-224", last_seen=now - 4 * 86400)
    store.upsert_node(db, session="gmw948", mission="GMW-948", last_seen=now - 5 * 86400)
    store.upsert_node(db, session="gmw949", mission="GMW-949", last_seen=now - 6 * 86400)

    states = {"AIC-224": "In Progress", "GMW-948": "In Progress", "GMW-949": "In Progress"}
    found = store.dropped_missions(db, live_sessions=[], linear_states=states)
    assert {d["mission"] for d in found} == {"AIC-224", "GMW-948", "GMW-949"}
    # AIC-224 was worked TWICE — both workers surface, which is how you see it
    assert next(d for d in found if d["mission"] == "AIC-224")["workers"] == 2


def test_a_done_mission_is_not_dropped(db):
    now = time.time()
    db.execute(
        "INSERT INTO missions (mission_id, created_at, updated_at) VALUES (?,?,?)",
        ("EID-1", now, now),
    )
    store.upsert_node(db, session="w", mission="EID-1", last_seen=now - 3 * 86400)
    assert store.dropped_missions(db, [], {"EID-1": "Done"}) == []


def test_checkpoint_updated_at_is_not_treated_as_a_sighting(db, tmp_path):
    """worker_checkpoints.updated_at records when someone WROTE the row, not
    when the worker was seen. Using it stamped a remote worker as seen 35
    minutes ago while its host's tmux had no such session — the same
    asserted-not-observed error that made boss.db call a dead worker active."""
    boss = tmp_path / "boss.db"
    src = sqlite3.connect(boss)
    src.executescript(
        """CREATE TABLE window_hints (needle TEXT, tty TEXT, session_id TEXT,
                                      cwd TEXT, notes TEXT, last_seen REAL);
           CREATE TABLE worker_checkpoints (tty TEXT PRIMARY KEY, lane TEXT,
                                            updated_at REAL);"""
    )
    src.execute(
        "INSERT INTO worker_checkpoints VALUES ('rentamac:ghost','active',?)", (time.time(),)
    )
    src.commit()
    src.close()

    store.upsert_node(db, session="ghost", host="rentamac")
    store.probe_bossdb(db, boss)
    assert db.execute("SELECT last_seen FROM nodes").fetchone()["last_seen"] is None


def test_absent_on_a_reachable_host_is_an_observation(db):
    """"Not in the session list of a host we reached" is a fact, even with no
    idea when it last ran. Without this, a remote worker that was never
    observed stays `unknown` forever and its dropped work is never surfaced."""
    store.upsert_node(db, session="gone", host="rentamac")  # last_seen NULL
    node = db.execute("SELECT * FROM nodes").fetchone()
    assert store.observed_not_live(node, live_sessions=["other"], reachable_hosts=["rentamac"])
    assert not store.observed_not_live(node, live_sessions=["other"], reachable_hosts=[])
    # ...and liveness still refuses to date it
    assert store.liveness(node, ["other"], reachable_hosts=["rentamac"]) == "unknown"


def test_never_seen_remote_worker_on_reachable_host_is_dropped(db):
    """GMW-949 exactly: In Progress, host reachable, session absent, never
    observed. It must surface despite having no last_seen."""
    now = time.time()
    db.execute(
        "INSERT INTO missions (mission_id, created_at, updated_at) VALUES (?,?,?)",
        ("GMW-949", now, now),
    )
    store.upsert_node(db, session="gms-sentinel-fresh", host="rentamac", mission="GMW-949")
    found = store.dropped_missions(
        db, live_sessions=[], linear_states={"GMW-949": "In Progress"}, reachable_hosts=["rentamac"]
    )
    assert [d["mission"] for d in found] == ["GMW-949"]
    assert found[0]["last_seen"] is None


def test_one_unreachable_worker_disqualifies_the_whole_mission(db):
    """We cannot say nobody is working a mission when one of its workers was
    on a host we could not reach."""
    now = time.time()
    db.execute(
        "INSERT INTO missions (mission_id, created_at, updated_at) VALUES (?,?,?)",
        ("M", now, now),
    )
    store.upsert_node(db, session="seen-gone", mission="M", last_seen=now - 3 * 86400)
    store.upsert_node(db, session="far", host="unreachable-box", mission="M")
    assert store.dropped_missions(db, [], {"M": "In Progress"}, reachable_hosts=[]) == []


def test_an_unreachable_worker_never_produces_a_dropped_report(db):
    """The reaping failure in mission form: a live remote worker we could not
    see must not be reported as dropped work."""
    now = time.time()
    db.execute(
        "INSERT INTO missions (mission_id, created_at, updated_at) VALUES (?,?,?)",
        ("GMW-950", now, now),
    )
    store.upsert_node(db, session="far", host="mini", mission="GMW-950", last_seen=now - 3 * 86400)
    assert store.dropped_missions(db, [], {"GMW-950": "In Progress"}, reachable_hosts=[]) == []
