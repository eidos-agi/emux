"""The JSON registry under concurrent writers, and the fail-open that destroyed it.

Two defects from the EID-1046 triage, fixed ahead of the SQLite cutover because
the live file is what nineteen agents are writing to RIGHT NOW:

  1. read-modify-write with no lock  → a concurrent registration is silently lost
  2. _load_registry returning {} on a bad read → the next save persists that
     empty dict over all 81 entries

(2) is the worse one: (1) loses a row, (2) loses everything.
"""

from __future__ import annotations

import json
import multiprocessing
import os

import pytest


def _register(args):
    """A separate PROCESS — the contention is between processes, not threads."""
    path, i = args
    os.environ["EMUX_REGISTRY"] = path
    import importlib

    from emux import server

    importlib.reload(server)
    with server._registry_lock():
        reg = server._load_registry(strict=True)
        reg[f"agent-{i}"] = {"session": f"s{i}"}
        server._save_registry(reg)
    return i


@pytest.fixture
def registry(tmp_path, monkeypatch):
    path = tmp_path / "registry.json"
    path.write_text(json.dumps({f"seed-{i}": {"session": f"seed{i}"} for i in range(10)}))
    monkeypatch.setenv("EMUX_REGISTRY", str(path))
    import importlib

    from emux import server

    importlib.reload(server)
    yield path, server
    importlib.reload(server)


# ── defect 1: the lost update ────────────────────────────────────────────────


def test_nineteen_concurrent_registrations_all_survive(tmp_path):
    """Today's live agent count. Without the lock this loses most of them."""
    path = tmp_path / "registry.json"
    path.write_text("{}")
    n = 19
    with multiprocessing.Pool(n) as pool:
        pool.map(_register, [(str(path), i) for i in range(n)])
    final = json.loads(path.read_text())
    missing = {f"agent-{i}" for i in range(n)} - set(final)
    assert not missing, f"lost {len(missing)} concurrent registrations: {sorted(missing)[:5]}"


def test_the_lock_actually_serialises(registry):
    """Guard against the lock being a no-op that happens to pass by luck."""
    path, server = registry
    import threading

    order = []

    def worker(i):
        with server._registry_lock():
            order.append(("enter", i))
            order.append(("exit", i))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # Every enter is immediately followed by its own exit — never interleaved.
    for j in range(0, len(order), 2):
        assert order[j][0] == "enter" and order[j + 1] == ("exit", order[j][1])


# ── defect 2: the fail-open that destroyed everything ────────────────────────


def test_a_corrupt_registry_no_longer_reads_as_empty(registry):
    """This is the whole bug: one unreadable read returned {}, and the next
    save persisted that over all 81 entries."""
    path, server = registry
    path.write_text("{ this is not json")
    assert server._load_registry() == {}  # readers still degrade gracefully
    with pytest.raises(server.RegistryUnreadable):
        server._load_registry(strict=True)  # writers must never guess


def test_a_missing_registry_is_legitimately_empty(registry):
    """Absent and unreadable must not collapse into the same answer."""
    path, server = registry
    path.unlink()
    assert server._load_registry(strict=True) == {}


def test_a_non_object_registry_is_rejected(registry):
    path, server = registry
    path.write_text("[1, 2, 3]")
    with pytest.raises(server.RegistryUnreadable):
        server._load_registry(strict=True)


def test_save_refuses_a_mass_deletion(registry):
    """The last line of defence: a write that drops most of the registry is far
    more likely to be a failed read than an intentional purge."""
    path, server = registry
    with pytest.raises(server.RegistryUnreadable, match="refusing to shrink"):
        server._save_registry({"only-one": {"session": "x"}})
    assert len(json.loads(path.read_text())) == 10  # untouched


def test_the_exact_disaster_path_is_blocked(registry):
    """Reproduce the original failure end to end: bad read -> {} -> save."""
    path, server = registry
    before = json.loads(path.read_text())
    path.write_text("truncated{{{")

    lenient = server._load_registry()  # the old code did exactly this
    assert lenient == {}
    with pytest.raises(server.RegistryUnreadable):
        server._save_registry(lenient)  # ...and this is what used to succeed

    # The corrupt file is still corrupt, but it was not overwritten with {}.
    # A human can still recover the 10 entries; under the old code they were gone.
    assert path.read_text() == "truncated{{{"
    assert len(before) == 10


def test_a_real_deletion_is_still_possible(registry):
    """The guard must not make legitimate bulk cleanup impossible."""
    path, server = registry
    server._save_registry({"kept": {"session": "k"}}, allow_shrink=True)
    assert set(json.loads(path.read_text())) == {"kept"}


def test_small_registries_are_not_guarded(registry):
    """Below the threshold, shrinking is normal and must not raise."""
    path, server = registry
    server._save_registry({"a": {"session": "a"}, "b": {"session": "b"}}, allow_shrink=True)
    server._save_registry({"a": {"session": "a"}})  # 2 -> 1 is unremarkable
    assert set(json.loads(path.read_text())) == {"a"}
