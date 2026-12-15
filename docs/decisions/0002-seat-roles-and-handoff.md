# ADR 0002 — Seat roles and handoff (management contract)

**Status:** accepted (dogfood on hostkey/e1 first; productize in emux version)  
**Date:** 2026-07-27  
**Linear:** [EID-1146](https://linear.app/eidos-agi/issue/EID-1146) (kai dual-seat) · emux version follow-on TBD  
**Context:** Handing a Grok/Claude seat from “one-off tmux” to “always-on managed plane” failed several times: STALE registry, wrong tmux parent, builder seat killing itself while “fixing” chat, laptop controller vs local emux split.

## Decision

emux (and every plane that embeds it) treats **permanent seats** as a first-class management object with:

| Concept | Meaning |
|---------|---------|
| **Role** | `chat` · `build` · `vp` · `health` · `engine` (extensible) |
| **Policy** | What inject is allowed (read-only chat vs write build) |
| **Ensure** | Idempotent create/register/heal **without** matching the ensure process itself |
| **Prove** | capture + send round-trip + registry live (not STALE) |
| **Handoff** | Documented cutover: who owns what, Linear, evidence, do-not-kill list |

Ad-hoc `tmux new-session` + `emux register` is **not** a handoff. It is scaffolding.

## Roles (minimum)

| Role | Job | Kill policy |
|------|-----|-------------|
| `chat` | Instant human surface (e.g. Slack bridge → hostkey-kai) | Rescue may recreate **only** this seat; never the build seat |
| `build` | Multi-step write work (repo, tests, docs) | Never killed by chat rescue; never kills itself while ensuring chat |
| `vp` | Always-on operator / recovery | Own ensure; does not steal chat/build panes |

## Non-goals (this ADR)

- emux web still does not own lifecycle for *arbitrary* sessions (see north-star).
- **Permanent seat ensure** is an explicit ops path (`ensure` scripts / future `emux seats ensure`), not silent spawn from web.
- Cross-host fleet deploy is separate (version propagate step).

## Consequences

1. **Dogfood on e1:** `kai/scripts/ensure-hostkey-seats.sh` + `memory/ops/hostkey-handoff.md` until emux ships `seats` CLI.
2. **Procedure doc:** `docs/handoff-procedure.md` is the source of truth for cutover steps.
3. **Version gate:** do not claim “all emuxes support handoff” until procedure is tested and release-noted in a version > current dogfood.
4. **Self-kill ban:** ensure code must never `pkill -f` patterns that match the ensure script or the build seat when recreating chat.

## Proof of need (2026-07-27)

- `hostkey-kai` STALE while Grok alive under wrong parent tmux.
- `hostkey-kai-handoff` died mid “recreate chat” work order.
- Doctor printed macOS TCC advice on Linux.
- Slack bridge path and build path must not share one pane.
