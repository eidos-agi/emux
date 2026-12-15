# emux handoff procedure

**Purpose:** Move a permanent agent seat from “works on one box if you know the magic” to **managed, ensureable, proveable** — then ship the same contract on every emux plane.

**Status:** dogfood on HOSTKEY/e1 (kai dual-seat). Not yet an emux release feature for all planes.  
**ADR:** [0002-seat-roles-and-handoff.md](./decisions/0002-seat-roles-and-handoff.md)

---

## When this applies

- Always-on seats (chat, build, vp, health, engine).
- Cutover from laptop-driven ad-hoc chat → host emux plane.
- After a seat is “tested quite successfully” and should propagate as a **new emux version** behavior.

## Roles (do not collapse)

| Role | Example (e1) | Inject policy |
|------|----------------|---------------|
| **chat** | `hostkey-kai` + Slack bridge | Short turns; may be read-only constrained by product bridge |
| **build** | `hostkey-kai-handoff` → `hostkey-kai-build` | Write-capable; long work; **never** the Slack bridge target |
| **vp** | `hostkey-vp` | Recovery / staffed operator |

**Rule:** chat rescue must not kill build. Build ensure must not kill chat unless explicitly `ensure chat --recreate` and chat is not mid-turn.

---

## Procedure (per plane)

### 0. Preconditions

- [ ] emux installed and on PATH; note version (`emux --version`).
- [ ] tmux available; **one** server/socket policy documented for this host.
- [ ] Linear issue for the handoff epic (acceptance list).
- [ ] Seat profile written (see `seat-profiles/`).

### 1. Define seats (profile)

For each permanent seat:

```yaml
name: hostkey-kai          # emux registry name == tmux session id (preferred)
role: chat
cwd: /home/eidos/.local/share/fleet-bootstrap/seats/hostkey-kai
runtime: grok              # or claude
rules_file: .../rules.md
seed_file: .../seed.md
linear: EID-xxxx
do_not_kill: [hostkey-kai-handoff]
```

### 2. Ensure (idempotent)

```text
ensure status   → live? registered? captureable?
ensure          → start if missing; register; never self-match kill
ensure prove    → capture + send no-op or status line; registry not STALE
```

Dogfood (e1 kai):

```sh
~/repos/kai/scripts/ensure-hostkey-seats.sh status
~/repos/kai/scripts/ensure-hostkey-seats.sh ensure
~/repos/kai/scripts/ensure-hostkey-seats.sh prove
```

### 3. Prove concurrent use

- [ ] Chat path: product probe (Slack or synthetic inject) succeeds without mangling.
- [ ] Build path: `emux capture|send <build>` works while chat is idle/busy.
- [ ] Killing chat rescue does **not** remove build session.
- [ ] Burn-in: ≥1 quiet day or N successful ensure cycles.

### 4. Handoff packet

When transferring ownership (laptop manager → plane seat, or seat A → seat B):

1. Linear issue + acceptance (emux `linear link` if registered).
2. Mission file in seat cwd (STANDING / rules / seed).
3. Evidence: ensure prove output, pytest/product checks, registry dump.
4. Cutover note: who may `ensure --recreate`, who owns secrets.

### 5. Version and propagate

Only after step 3:

1. Land procedure + ensure implementation in **emux** (or product package that all planes install).
2. Bump emux version; CHANGELOG entry under **Handoff / permanent seats**.
3. Roll the same version to: hostkey e1, laptop, amux, gmux, reevux, directrux, …
4. Each plane: `ensure status` green or explicit waiver.

---

## Anti-patterns (learned 2026-07-27)

| Anti-pattern | Why it fails |
|--------------|--------------|
| One seat for Slack + multi-hour build | Contention, soft-wrap inject, send_denied |
| `pkill -f` broad patterns in ensure | Kills ensure script or build seat |
| Register without same tmux server as process | STALE forever |
| “Handoff complete” without ensure on reboot | Dead by morning |
| Propagate version before prove | Spreads broken ops |

---

## Future product shape (emux)

Target CLI (not all shipped yet):

```text
emux seats list
emux seats ensure [--profile path|name]
emux seats prove <name>
emux seats handoff --from … --to … --issue EID-…
```

Until then: product-local ensure scripts **must** follow this procedure’s rules so migration is mechanical.

## Related

- kai dual-seat dogfood: `repos/kai/memory/ops/hostkey-handoff.md`
- Directrux permanent seats pattern: `ensure-vp` / `ensure-engine` / `ensure-health-chat`
