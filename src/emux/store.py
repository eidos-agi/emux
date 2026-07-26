"""The hierarchy as a queryable, concurrency-safe store (EID-1046).

WHY NOT THE JSON BLOB
---------------------
`~/.config/emux/registry.json` is one 33KB object, read-modify-written from ten
call sites with no lock. Two of the eighteen live agents registering at the same
moment both load the same 81 entries, each adds one, each writes the whole dict
back — last writer wins and the other entry is gone, with no error. The write
itself is atomic (tmp + rename), so nothing is ever corrupted; what is lost is
the other agent's fact. SQLite with WAL gives us the missing half: concurrent
writers that do not clobber each other.

WHAT WE TOOK FROM boss.db, AND WHAT WE DID NOT
----------------------------------------------
Taken: `missions` (goal + linear_ids + standing_orders_path), per-worker
checkpoints carrying summary/next_actions/waiting_on, and `last_seen` on every
node — the three things emux has no answer for today.

NOT taken — boss.db keys `worker_checkpoints` by **tty** (`tty TEXT PRIMARY
KEY`) and `window_hints` by `UNIQUE(needle, tty)`. Its own learnings record that
tty-keyed rows go stale silently because tty numbers are recycled within hours.
So the schema contradicts the lesson the same database wrote down. We key on
`host:session` instead, which survives recycling and works across machines.

ALSO NOT taken: boss.db stores `status`/`lane` as an asserted string. A human
typed `active` into it and it stayed `active` for a worker that had been dead
26 hours. Liveness here is never stored as a claim — it is COMPUTED from an
observation (`last_seen`) plus reachability, every time it is read.

THE UNREACHABLE-IS-NOT-DEAD RULE
--------------------------------
Hard constraint from bossdb-study, and the most important line in this file: a
node we cannot reach renders **UNKNOWN**, never dead. Remote liveness is not
reliable — ssh fails for a hundred reasons that have nothing to do with the
worker. Inferring death from unreachability would let this system reap live
remote work, so `liveness()` refuses to do it.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterable

_STATE_DIR = Path(os.environ.get("EMUX_STATE") or (Path.home() / ".local" / "state" / "emux"))
STORE_PATH = Path(os.environ.get("EMUX_STORE_DB") or (_STATE_DIR / "fleet.db"))

# 15 days: the window in which a mission with a touched transcript is still
# "asleep, one keystroke from resuming" rather than archived. Measured on this
# laptop, 54 missions had activity in 15 days and ~13 were live.
IDLE_WINDOW_SECONDS = 15 * 24 * 3600

SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
  node_id       TEXT PRIMARY KEY,           -- host:session — never a tty
  kind          TEXT NOT NULL DEFAULT 'worker',   -- root | manager | worker
  host          TEXT NOT NULL DEFAULT 'local',
  session       TEXT NOT NULL,
  cwd           TEXT NOT NULL DEFAULT '',   -- identity for resume: --continue is dir-scoped
  registry_name TEXT NOT NULL DEFAULT '',
  mission       TEXT NOT NULL DEFAULT '',
  created_at    REAL NOT NULL,
  last_seen     REAL,                       -- NULL = never observed, NOT dead
  last_seen_src TEXT NOT NULL DEFAULT '',   -- how we know: tmux | transcript | boss.db
  -- The original registry entry, verbatim. Migration must be LOSSLESS: 23 of
  -- the 81 entries carry Linear links and 5 carry acceptance criteria that
  -- exist nowhere else, and most of those sit on STALE rows. Structured
  -- columns above are what we query; this is what guarantees nothing is
  -- silently dropped by a schema that did not anticipate a field.
  raw           TEXT NOT NULL DEFAULT ''
);

-- APPEND-ONLY. A reparent inserts a NEW row; the superseded row is tombstoned
-- with ended_at and never rewritten, so "what was this node's parent last
-- Tuesday" is a query over created_at/ended_at rather than lost history.
CREATE TABLE IF NOT EXISTS edges (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  parent     TEXT NOT NULL,
  child      TEXT NOT NULL,
  created_at REAL NOT NULL,
  created_by TEXT NOT NULL DEFAULT '',
  ended_at   REAL,
  ended_by   TEXT NOT NULL DEFAULT '',
  reason     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_edges_child  ON edges(child);
CREATE INDEX IF NOT EXISTS idx_edges_parent ON edges(parent);

CREATE TABLE IF NOT EXISTS missions (
  mission_id           TEXT PRIMARY KEY,
  goal                 TEXT NOT NULL DEFAULT '',
  linear_ids           TEXT NOT NULL DEFAULT '',
  standing_orders_path TEXT NOT NULL DEFAULT '',
  difficulty           INTEGER,
  budget               TEXT NOT NULL DEFAULT '',
  status               TEXT NOT NULL DEFAULT 'open',   -- INTENT, not liveness
  created_at           REAL NOT NULL,
  updated_at           REAL NOT NULL
);

-- What a dying worker leaves behind, against the MISSION rather than as a
-- registry row that outlives it and lies (ADR-0002). Append-only.
CREATE TABLE IF NOT EXISTS checkpoints (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  mission      TEXT NOT NULL DEFAULT '',
  node_id      TEXT NOT NULL DEFAULT '',
  summary      TEXT NOT NULL DEFAULT '',
  next_actions TEXT NOT NULL DEFAULT '',
  waiting_on   TEXT NOT NULL DEFAULT '',
  at           REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_checkpoints_mission ON checkpoints(mission, at DESC);

-- EID-1042's ledger. Shaped now so the port is additive later; v1 leaves it empty.
CREATE TABLE IF NOT EXISTS outcomes (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  mission   TEXT NOT NULL DEFAULT '',
  node_id   TEXT NOT NULL DEFAULT '',
  level     INTEGER,
  verdict   TEXT NOT NULL DEFAULT '',   -- accepted | rework | passthrough | escaped
  reason    TEXT NOT NULL DEFAULT '',
  at        REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    """A connection safe for many concurrent writers.

    WAL lets readers run while a writer holds the file, and busy_timeout makes
    a contended write WAIT rather than raise — the two settings that turn
    "eighteen agents register at once" from data loss into a queue.
    """
    p = Path(path) if path else STORE_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    return conn


def node_id(session: str, host: str | None) -> str:
    """`host:session`. boss.db keys checkpoints by tty and its own learnings say
    that goes stale silently; this is the correction, not a style preference."""
    return f"{host or 'local'}:{session}"


# ── writes ───────────────────────────────────────────────────────────────────


def upsert_node(conn: sqlite3.Connection, **f: Any) -> str:
    """Register or update one node. Concurrency-safe: this is a single statement,
    not the load-whole-file / mutate / write-whole-file cycle that loses entries."""
    nid = f.get("node_id") or node_id(f["session"], f.get("host"))
    now = time.time()
    conn.execute(
        """INSERT INTO nodes (node_id, kind, host, session, cwd, registry_name,
                              mission, created_at, last_seen, last_seen_src, raw)
           VALUES (:node_id, :kind, :host, :session, :cwd, :registry_name,
                   :mission, :created_at, :last_seen, :last_seen_src, :raw)
           ON CONFLICT(node_id) DO UPDATE SET
             kind=excluded.kind, cwd=excluded.cwd,
             registry_name=excluded.registry_name, mission=excluded.mission,
             raw=CASE WHEN excluded.raw != '' THEN excluded.raw ELSE nodes.raw END,
             -- never move last_seen BACKWARDS, and never overwrite a real
             -- observation with a NULL from a source that could not look
             last_seen=MAX(COALESCE(excluded.last_seen, 0), COALESCE(nodes.last_seen, 0)),
             last_seen_src=CASE WHEN excluded.last_seen IS NOT NULL
                                THEN excluded.last_seen_src ELSE nodes.last_seen_src END""",
        {
            "node_id": nid,
            "kind": f.get("kind", "worker"),
            "host": f.get("host") or "local",
            "session": f["session"],
            "cwd": f.get("cwd", "") or "",
            "registry_name": f.get("registry_name", "") or "",
            "mission": f.get("mission", "") or "",
            "created_at": f.get("created_at") or now,
            "last_seen": f.get("last_seen"),
            "last_seen_src": f.get("last_seen_src", "") or "",
            "raw": f.get("raw", "") or "",
        },
    )
    return nid


def add_edge(
    conn: sqlite3.Connection, parent: str, child: str, created_by: str = "", reason: str = ""
) -> int:
    """Record a parent→child edge as a NEW row. Never updates an existing one."""
    cur = conn.execute(
        "INSERT INTO edges (parent, child, created_at, created_by, reason) VALUES (?,?,?,?,?)",
        (parent, child, time.time(), created_by, reason),
    )
    return int(cur.lastrowid or 0)


def reparent(
    conn: sqlite3.Connection, child: str, new_parent: str, by: str = "", reason: str = ""
) -> int:
    """Move a node. The old edge is tombstoned (ended_at), the new one inserted.

    The superseded row keeps its parent/child/created_at untouched, so the tree
    can still answer "who was this node's parent last Tuesday" after the move.
    """
    now = time.time()
    conn.execute(
        "UPDATE edges SET ended_at=?, ended_by=?, reason=? WHERE child=? AND ended_at IS NULL",
        (now, by, reason or "reparented", child),
    )
    return add_edge(conn, new_parent, child, created_by=by, reason=reason or "reparented")


def checkpoint(conn: sqlite3.Connection, node: str, mission: str, **f: Any) -> None:
    """What this worker did, what is next, what it is waiting on. Append-only."""
    conn.execute(
        """INSERT INTO checkpoints (mission, node_id, summary, next_actions, waiting_on, at)
           VALUES (?,?,?,?,?,?)""",
        (
            mission,
            node,
            f.get("summary", ""),
            f.get("next_actions", ""),
            f.get("waiting_on", ""),
            time.time(),
        ),
    )


# ── the four states, computed and never asserted ─────────────────────────────


def liveness(
    node: dict[str, Any] | sqlite3.Row,
    live_sessions: Iterable[str],
    reachable_hosts: Iterable[str] | None = None,
    now: float | None = None,
) -> str:
    """live | idle | archived | unknown — DERIVED, every time, from observation.

    This function is deliberately incapable of returning "dead" for a node it
    could not look at. If the node lives on a host that is not in
    `reachable_hosts`, the answer is **unknown**, full stop: remote liveness is
    not reliable, and treating unreachable as dead would let a reaper kill live
    remote work. `dropped` is NOT decided here — see `dropped()`, which requires
    a Linear fact on top of a state we actually observed.

    `reachable_hosts=None` means "reachability unknown for every remote host",
    which is the honest default for a caller that did not probe.
    """
    now = now or time.time()
    host = (node["host"] if isinstance(node, sqlite3.Row) else node.get("host")) or "local"
    session = node["session"] if isinstance(node, sqlite3.Row) else node.get("session")
    last_seen = node["last_seen"] if isinstance(node, sqlite3.Row) else node.get("last_seen")

    if host != "local":
        reachable = set(reachable_hosts or ())
        if host not in reachable:
            return "unknown"  # could not look — say so, do not guess

    if session in set(live_sessions):
        return "live"
    if last_seen is None:
        return "unknown"  # never observed is not the same as gone
    return "idle" if (now - last_seen) <= IDLE_WINDOW_SECONDS else "archived"


def observed_not_live(
    node: dict[str, Any] | sqlite3.Row,
    live_sessions: Iterable[str],
    reachable_hosts: Iterable[str] | None = None,
) -> bool:
    """Did we LOOK, and find no live worker?

    Separate from `liveness()` on purpose. Liveness answers "how stale is this",
    which needs a date; this answers "is anything running", which does not. A
    node on a reachable host, absent from that host's session list, is OBSERVED
    not-live even when we have no idea when it last ran — and that is the fact
    dropped-work detection actually needs.

    Returns False whenever we could not look, so unreachable never implies gone.
    """
    host = (node["host"] if isinstance(node, sqlite3.Row) else node.get("host")) or "local"
    session = node["session"] if isinstance(node, sqlite3.Row) else node.get("session")
    if host != "local" and host not in set(reachable_hosts or ()):
        return False  # could not look
    return session not in set(live_sessions)


def dropped(state: str, linear_state: str | None) -> bool:
    """Dropped work: no live worker, but Linear still says In Progress.

    Requires a state we actually observed. An `unknown` node is never dropped —
    that is exactly the inference that would reap live remote work.
    """
    if state not in ("idle", "archived"):
        return False
    return is_in_progress(linear_state)


def is_in_progress(linear_state: str | None) -> bool:
    return (linear_state or "").strip().lower() in ("in progress", "started")


# ── reads: the three queries EID-1046 says must be single queries ────────────


def children(conn: sqlite3.Connection, parent: str) -> list[str]:
    """"Who are my children" — one query, no whole-file parse."""
    return [
        r["child"]
        for r in conn.execute(
            "SELECT child FROM edges WHERE parent=? AND ended_at IS NULL ORDER BY created_at",
            (parent,),
        )
    ]


def parent_at(conn: sqlite3.Connection, child: str, when: float) -> str | None:
    """"What was this node's parent last Tuesday" — one query, because the
    superseded edge is still there."""
    row = conn.execute(
        """SELECT parent FROM edges
           WHERE child=? AND created_at<=? AND (ended_at IS NULL OR ended_at>?)
           ORDER BY created_at DESC LIMIT 1""",
        (child, when, when),
    ).fetchone()
    return row["parent"] if row else None


def missions_without_live_worker(
    conn: sqlite3.Connection, live_sessions: Iterable[str], reachable_hosts: Iterable[str] | None = None
) -> list[dict[str, Any]]:
    """"Which missions have no live worker" — one query plus a derivation.

    Missions whose every node is idle/archived. Nodes in `unknown` state make a
    mission ineligible: we cannot claim a mission has no live worker when we
    could not see one of its workers.
    """
    live = set(live_sessions)
    out = []
    for m in conn.execute("SELECT * FROM missions WHERE status='open'"):
        nodes = conn.execute("SELECT * FROM nodes WHERE mission=?", (m["mission_id"],)).fetchall()
        if not nodes:
            continue
        states = [liveness(n, live, reachable_hosts) for n in nodes]
        if "live" in states or "unknown" in states:
            continue
        out.append({"mission": m["mission_id"], "linear_ids": m["linear_ids"], "nodes": len(nodes)})
    return out


# ── migration from the JSON blob ─────────────────────────────────────────────


def migrate_registry(conn: sqlite3.Connection, registry: dict[str, Any]) -> dict[str, int]:
    """Import registry entries. Preserves ALL of them, including the stale ones.

    Stale rows carry `linear` links and acceptance criteria — history worth
    keeping (EID-1033), so nothing is dropped. `manages` becomes edges. Nothing
    here writes to the source registry; pass it a dict you already loaded.
    """
    counts = {"nodes": 0, "edges": 0, "missions": 0}
    name_to_node: dict[str, str] = {}

    for name, e in registry.items():
        session = e.get("session") or name
        host = e.get("host")
        linear = e.get("linear") or {}
        mission = linear.get("issue") or ""
        nid = upsert_node(
            conn,
            session=session,
            host=host,
            cwd=e.get("cwd", ""),
            registry_name=name,
            mission=mission,
            kind="manager" if e.get("manages") else "worker",
            created_at=e.get("registered_at"),
            # A registry entry is NOT an observation of liveness. registered_at
            # says when someone typed it in, not that the session was ever seen.
            last_seen=None,
            raw=json.dumps(e, sort_keys=True),
        )
        name_to_node[name] = nid
        counts["nodes"] += 1
        if mission and not conn.execute(
            "SELECT 1 FROM missions WHERE mission_id=?", (mission,)
        ).fetchone():
            now = time.time()
            conn.execute(
                """INSERT INTO missions (mission_id, goal, linear_ids, created_at, updated_at)
                   VALUES (?,?,?,?,?)""",
                (mission, e.get("description") or "", mission, now, now),
            )
            counts["missions"] += 1

    for name, e in registry.items():
        for child_name in e.get("manages") or []:
            child = name_to_node.get(child_name)
            if child:
                add_edge(conn, name_to_node[name], child, created_by="migration", reason="manages")
                counts["edges"] += 1
    return counts


def export_registry(conn: sqlite3.Connection) -> dict[str, Any]:
    """Regenerate the registry JSON shape from the store — LOSSLESSLY.

    The compat view: once the store is the source of truth, registry.json is a
    generated export so anything still reading the file keeps working.

    Rebuilt from the verbatim `raw` entry rather than from the structured
    columns, because a column set can only reproduce the fields it knew to
    model — and the fields most worth keeping (a `linear` block with its
    acceptance criteria) are the ones sitting on stale rows nobody thought to
    model. Only `manages` is overlaid from the edge table, so a reparent shows
    up in the export instead of being frozen at migration time.
    """
    out: dict[str, Any] = {}
    node_to_name = {
        n["node_id"]: n["registry_name"]
        for n in conn.execute("SELECT node_id, registry_name FROM nodes")
    }
    for n in conn.execute("SELECT * FROM nodes WHERE registry_name != ''"):
        try:
            entry = json.loads(n["raw"]) if n["raw"] else {}
        except json.JSONDecodeError:
            entry = {}
        if not entry:  # a node created through the store, not migrated in
            entry = {"session": n["session"], "cwd": n["cwd"]}
            if n["host"] != "local":
                entry["host"] = n["host"]
        kids = [node_to_name.get(c, c) for c in children(conn, n["node_id"])]
        if kids or "manages" in entry:
            entry["manages"] = kids
        out[n["registry_name"]] = entry
    return out


# ── discovery: three sources, because each is blind to the others ────────────


def _slug(cwd: str) -> str:
    """A cwd as Claude Code's transcript directory name: `/` and `.` become `-`.

    Mapped FORWARD (cwd → slug) on purpose. The reverse is ambiguous — both `/`
    and `.` collapse to the same character, so `-Users-x--local` could be
    `.local` or `/local` — and guessing wrong silently mis-attributes a
    mission's activity to the wrong node.
    """
    return re.sub(r"[/.]", "-", cwd)


def probe_tmux(conn: sqlite3.Connection, live_sessions: Iterable[str], host: str | None = None) -> int:
    """Stamp nodes visible in a tmux inventory. A live session is the strongest
    observation there is: the process exists right now."""
    now = time.time()
    n = 0
    for session in live_sessions:
        nid = node_id(session, host)
        cur = conn.execute(
            "UPDATE nodes SET last_seen=?, last_seen_src='tmux' WHERE node_id=?", (now, nid)
        )
        n += cur.rowcount
    return n


def probe_hosts(
    conn: sqlite3.Connection, run_tmux: Any = None, timeout: int = 20
) -> tuple[set[str], list[str]]:
    """Ask every remote host in the store for its live sessions.

    Returns (reachable_hosts, errors). This is the probe that makes remote
    dropped-work detectable at all: without it every remote node is `unknown`
    forever, which is correct but useless. Reaching the host is what converts
    "we cannot say" into "we looked, and nothing is running there".

    A host that fails to answer is simply absent from the returned set — it is
    never recorded as evidence of anything, because a failed ssh says nothing
    about the worker.
    """
    if run_tmux is None:  # imported lazily: server imports store-free
        from .server import _run_tmux as run_tmux

    reachable: set[str] = set()
    errors: list[str] = []
    hosts = [
        r["host"] for r in conn.execute("SELECT DISTINCT host FROM nodes WHERE host != 'local'")
    ]
    for host in hosts:
        try:
            code, out, err = run_tmux(
                ["list-sessions", "-F", "#{session_name}"], host=host, timeout=timeout
            )
        except Exception as e:  # noqa: BLE001 — an unreachable host is data, not a crash
            errors.append(f"{host}: {type(e).__name__}")
            continue
        if code != 0:
            errors.append(f"{host}: {(err or '').strip()[:80]}")
            continue
        reachable.add(host)
        probe_tmux(conn, out.split(), host=host)
    return reachable, errors


def probe_transcripts(conn: sqlite3.Connection, projects_root: Path | str | None = None) -> int:
    """Stamp nodes from Claude Code transcript mtimes — the idle/archived source.

    This is what makes a big tree affordable: an idle mission is a `cwd` plus a
    transcript on disk, costing nothing, so "show me everything from the last 15
    days" is cheap. Without it every non-live node is `unknown` forever.
    """
    root = Path(projects_root or (Path.home() / ".claude" / "projects"))
    if not root.is_dir():
        return 0
    n = 0
    for row in conn.execute("SELECT node_id, cwd FROM nodes WHERE cwd != ''").fetchall():
        d = root / _slug(row["cwd"])
        if not d.is_dir():
            continue
        try:
            newest = max((f.stat().st_mtime for f in d.glob("*.jsonl")), default=None)
        except OSError:
            continue
        if newest is None:
            continue
        cur = conn.execute(
            """UPDATE nodes SET last_seen=?, last_seen_src='transcript'
               WHERE node_id=? AND (last_seen IS NULL OR last_seen < ?)""",
            (newest, row["node_id"], newest),
        )
        n += cur.rowcount
    return n


def probe_bossdb(conn: sqlite3.Connection, path: Path | str | None = None) -> int:
    """Stamp REMOTE workers from boss.db — the only record of a worker on
    another machine, which no local survey can see.

    READ-ONLY, and opened read-only at the URI level: boss.db is live and in use
    by running agents. We take its `last_seen` observations and none of its
    asserted state — `lane='active'` is what lied about a worker dead 26 hours.
    """
    p = Path(path or (Path.home() / ".grok/plugin-data/grok-boss/boss.db"))
    if not p.exists():
        return 0
    n = 0
    try:
        src = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5.0)
        src.row_factory = sqlite3.Row
    except sqlite3.Error:
        return 0

    def query(sql: str) -> list[sqlite3.Row]:
        """Each source degrades on its own. boss.db is someone else's schema and
        it evolves; one renamed column must not silently zero every other
        source and report 'no remote workers found' when there are some."""
        try:
            return src.execute(sql).fetchall()
        except sqlite3.Error:
            return []

    try:
        # ONLY window_hints. `last_seen` there means "this window was seen".
        #
        # worker_checkpoints.updated_at is deliberately NOT used, though its
        # `tty` values match our node_id exactly and it is tempting. It records
        # when someone WROTE a checkpoint row, not when the worker was seen —
        # a fact about the writer, not the worker. Using it stamped
        # rentamac:gms-harvest-native as seen 35 minutes ago while rentamac's
        # own tmux had no such session: precisely the asserted-not-observed
        # error that made boss.db call a 26-hour-dead worker `active`.
        hints = query("SELECT needle, session_id, cwd, last_seen FROM window_hints")
    finally:
        src.close()

    def observe(where: str, params: tuple) -> int:
        cur = conn.execute(
            f"""UPDATE nodes SET last_seen=?, last_seen_src='boss.db'
                WHERE {where} AND (last_seen IS NULL OR last_seen < ?)""",
            params,
        )
        return cur.rowcount

    for h in hints:
        if not h["last_seen"]:
            continue
        # Several join keys because boss.db names workers inconsistently:
        # `needle` is sometimes the session name, sometimes a prose title;
        # `session_id` is sometimes the session name, sometimes a uuid, sometimes
        # the literal "this-grok-session". cwd is the most stable of the three.
        for where, key in (
            ("session=?", h["needle"]),
            ("session=?", h["session_id"]),
            ("cwd=? AND cwd != ''", h["cwd"]),
        ):
            if key and key != "this-grok-session":
                n += observe(where, (h["last_seen"], key, h["last_seen"]))
    return n


def dropped_missions(
    conn: sqlite3.Connection,
    live_sessions: Iterable[str],
    linear_states: dict[str, str],
    reachable_hosts: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    """Missions Linear still calls In Progress with no live worker — the alarm.

    `linear_states` maps issue id → Linear state, supplied by the caller. emux
    deliberately holds no Linear API client: the point is to compare OBSERVED
    local state against Linear's, and mixing the fetch into the comparison would
    make the comparison untestable offline.
    """
    live = set(live_sessions)
    out = []
    for m in conn.execute("SELECT * FROM missions"):
        mission = m["mission_id"]
        if not is_in_progress(linear_states.get(mission)):
            continue
        nodes = conn.execute("SELECT * FROM nodes WHERE mission=?", (mission,)).fetchall()
        if not nodes:
            continue
        # EVERY worker must have been looked at and found not-live. One worker
        # we could not reach is enough to disqualify the mission: we cannot say
        # nobody is working it when we could not see one of them.
        if not all(observed_not_live(n, live, reachable_hosts) for n in nodes):
            continue
        out.append(
            {
                "mission": mission,
                "linear_state": linear_states.get(mission),
                "workers": len(nodes),
                "sessions": [n["session"] for n in nodes],
                "last_seen": max((n["last_seen"] or 0) for n in nodes) or None,
                "states": [liveness(n, live, reachable_hosts) for n in nodes],
            }
        )
    return out


def untargetable(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Nodes that cannot be resumed or observed, and why (EID-869's lint).

    `emux register` stamps `cwd` now, but that fix only ever helped entries
    registered AFTER it landed. Everything older is bare — and without a cwd a
    node has no identity for resume (`--continue` is directory-scoped) and no
    transcript to read a last-activity time from, so it can never leave the
    `unknown` state no matter how many probes run. Naming them is the only
    honest option: the cwd of a session that already exited is not recoverable.
    """
    out = []
    for n in conn.execute("SELECT * FROM nodes ORDER BY registry_name"):
        why = []
        if not n["cwd"]:
            why.append("no cwd — cannot resume, cannot find transcript")
        if n["last_seen"] is None:
            why.append("never observed")
        if why:
            out.append(
                {"node_id": n["node_id"], "registry_name": n["registry_name"], "why": why}
            )
    return out


def enabled() -> bool:
    """The flag. Off by default: the live registry keeps working untouched until
    someone deliberately turns this on."""
    return os.environ.get("EMUX_STORE", "").lower() in ("1", "true", "yes")


def load_registry_copy(path: Path | str | None = None) -> dict[str, Any]:
    """Read the registry WITHOUT taking a write path anywhere near it."""
    p = Path(path or os.environ.get("EMUX_REGISTRY") or (Path.home() / ".config/emux/registry.json"))
    try:
        return json.loads(p.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
