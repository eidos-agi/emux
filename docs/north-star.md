# emux web — north star

> **Scope note (2026-07-26).** What follows describes the surface as built: one
> operator, a handful of sessions, one screen. That framing is now the *floor*,
> not the goal. The governed unit is moving from the session to the **mission**,
> with workers becoming ephemeral and anonymous under it — see
> [ADR-0002](decisions/0002-mission-is-the-governed-unit.md). Read the non-goals
> below with that in mind; two of them have already expired.

## The job

**Watch and steer several local agent/tmux sessions from one screen.**

After a handful of `claude`, `codex`, build, and backfill sessions accumulate
in tmux, the friction is: *which session is doing what right now, which one is
stuck, and how do I jump in without `tmux attach`-ing around one at a time.*
`emux web` answers that from a browser:

- **grid / groups / activity** — every session as a live mini-pane, glowing when
  it changed; grouped by tag; with a per-session change strip.
- **flow** — the sessions laid out as a `manages` hierarchy of live panes
  (orchestrator on top, the agents it drives below), each titled with the AI
  detected running in it (Claude Code, Codex, Gemini, Hermes…).
- **click any box → zoom modal** — the full live screen plus an input bar to
  prompt/steer that session. Grab the wheel, then let go.

## Target user

A founder/operator (Daniel) running a small fleet of local agent sessions who
wants one cockpit instead of N terminal tabs.

## Success signal

You leave `emux web` open on a second monitor and it becomes the place you
glance to answer "what are my agents doing?" — and the place you click to
nudge one — instead of cycling through tmux panes.

## Non-goals (deliberately)

- ~~**Not the deployed/hosted fleet view.**~~ **EXPIRING.** emux sees tmux on
  *this machine* — but the machine boundary is not where the work stops. A grok
  worker on the Mac mini (`mac-mini-01:tmux16`, mission `dally-tally-build-macmini`)
  is live, load-bearing, and structurally invisible to a local survey. Today the
  only record of it lives in `grok-boss/boss.db`. Remote workers are part of the
  tree, so discovery has to be, too.
- ~~**Not multi-user / no authentication.**~~ **EXPIRED 2026-07-25.** This held
  only while the trust boundary was loopback. It is not any more: the control
  room was bound to a tailnet address so it could be opened from an iPad, which
  means anything reaching that port can drive the whole fleet — send keys, answer
  approval gates, spawn and interrupt workers — with no credential.

  The Host/Origin guards remain correct and remain *orthogonal*: they defeat DNS
  rebinding and cross-site forgery. Neither authenticates anybody.

  This is the transmitter, not the swarm. Workers are meant to be cheap and
  disposable; access to the thing that directs them is the opposite. Auth is now
  ship-blocking — see EID-1029 and ADR-0002.
- **Not a tmux replacement.** It observes and drives existing sessions; it never
  spawns or kills them. Lifecycle stays yours.
- **`manages` edges are declared, not observed.** The hierarchy reflects what
  you put in the registry, not real delegation traffic. An evidence-based
  version (edges from observed `tmux_send` traffic) is possible future work.
- **Desktop-first.** The layout assumes a wide viewport; mobile is out of scope
  unless that changes.

## How "done" is measured

Verification lives in `.converge/` — a Converge target lattice that separates
real-surface proof (the live daemon + real tmux, via
`.converge/real_surface_probe.py`) from controlled-harness proof (the pytest
suite, which mocks tmux). Track real `score`, not `qualified_score`.
