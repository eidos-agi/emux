# ADR-0002 — The mission is the governed unit; workers are ephemeral

**Status:** accepted · 2026-07-26
**Supersedes in practice:** the implicit "a session is a named thing you register" model

## Context

emux today governs the **session**. You register it by name, give it a description
and tags, attach a `linear` block, and it persists in the registry until someone
removes it. That is an *employee* model: every worker has an identity, a record,
and a job title.

It is correct at ten sessions. It fails at ten thousand.

Evidence from operating it on 2026-07-25:

- 77 registry entries, **12 live**. 65 named the dead. Nothing marked them stale,
  so live and finished were visually identical.
- Worse than clutter: the registry could not distinguish *the session died* from
  *the work finished*. Three issues (AIC-224, GMW-948, GMW-949) were In Progress
  in Linear with no live worker — dropped work, invisible. AIC-224 carried **two**
  stale entries, so the same work had already been done twice.
- Governance was attached per pane, which meant a night of hand-linking each
  session to an issue — and four of them were linked to the *wrong* issue because
  bulk-linking was faster than thinking. Ceremony that does not scale gets faked.

## Decision

**Govern the mission. Let workers be ephemeral.**

- A **mission** is durable and is what carries meaning: the goal, the standing
  orders, the `linear_ids`, the budget, the delegated authority.
- A **worker** is a session doing part of a mission. It is cheap, anonymous by
  default, and disposable. It is not required to have a name, a description, or
  its own Linear link.
- What a dying worker leaves behind is a **checkpoint against the mission** —
  what it did, what is next, what it is waiting on — not a registry row that
  outlives it and lies.
- Keying: a worker is identified by where it runs (`host:tmuxN`), never by tty.
  tty numbers are recycled within hours; keys built on them go stale silently.

`grok-boss/boss.db` already implements this shape — `missions` (with
`linear_ids` and `standing_orders_path`), `worker_checkpoints` (keyed
`host:tmuxN`, carrying `summary` / `next_actions` / `waiting_on`), and
`window_hints.last_seen`. emux has none of it. See EID-1026.

## The shape this produces

Two different structures, deliberately:

- **The trunk is a sequoia.** Managers, memory, authority, budget. Persistent,
  slow-growing, load-bearing. Most of the mass of a large tree is transport and
  support, not leaves — and that is fine, because it is what lets depth 5 with
  fan-out 6 reach 7,776 workers while every node still manages only six.
  This is already the active north star: *nest managers so context cost stays
  flat as the fleet grows.*
- **The leaves are microbots.** Summoned per task, no identity, no ceremony,
  gone when done. You express a shape; workers form it and dissolve.

## What limits the height

A real sequoia stops around 115m because water transport fails, not because it
runs out of sun. The equivalent ceiling here is **intent fidelity** — an
instruction degrades with every retelling, so depth is bounded by how far
meaning survives.

The mitigation is structural, not exhortative: **every node reads the source, not
the parent's paraphrase.** Missions point at durable documents (Linear issues,
standing orders) and workers read them directly. Linear is the water table.

## Consequences

- Registry entries need a lifecycle: `last_seen`, and `stale` distinguishable
  from `finished`.
- Governance moves up: `linear_ids` belong on the mission. Per-session links
  remain legal but stop being the mechanism.
- Reconciliation becomes a first-class operation — mission open in Linear with no
  live worker is *dropped work*, and must surface as loudly as a failure.
- Cheap creation implies cheap destruction: a worker that finishes should leave a
  checkpoint and exit, not linger as a row.
- Budget and delegated authority attach to the mission and **decrement downward**,
  so a bad brief at depth two cannot spawn fifty workers.

## The thing that must not be cheap

The workers are the disposable part. **The intent channel is not.**

In Big Hero 6 the microbots were never the threat — the transmitter was, because
someone else could wear it. The same is true here: whoever can reach the control
plane can task the entire tree. `emux web` currently ships with **no
authentication** (see EID-1029), and on 2026-07-25 it was bound to a tailnet
address so it could be reached from an iPad. That is the transmitter, unattended.

Scale the swarm. Never scale access to the thing that directs it.
