## Philosophy

An agent that cannot be found is not working, it is leaking. The unit worth governing is therefore not the process but the **mission** — the durable thing that carries the goal, the standing orders, the Linear issues, the budget and the delegated authority. Workers are cheap, anonymous and disposable; they form around a mission, do their part, leave a checkpoint, and dissolve. What must survive is never the pane.

From this follows the shape. The trunk is a sequoia: managers, memory and authority, persistent and load-bearing, where most of the mass exists to hold the leaves in position rather than to photosynthesise. The leaves are microbots: summoned per task, no identity, gone when done. Depth is what keeps per-node cost flat as the whole grows, because a node holds only its own children, never the tree.

And the ceiling is not compute. A real sequoia stops near 115 metres because water transport fails, not because it runs out of light. Ours stops where **intent fidelity** fails — instruction degrades with every retelling. So every node reads the source document rather than a parent's paraphrase, and structure is read from a store at the moment of acting, never carried in a context window where it silently goes stale.

## The Friction

On 2026-07-25 this laptop had 24 terminal panes across three terminal applications and nine windows. Zero were in the registry. Twelve were husks — shells still sitting at a prompt after the agent that owned them had exited hours earlier. The registry held 77 entries of which 12 were live, and nothing distinguished the dead from the working: no `last_seen`, no state, no way to tell a finished mission from a crashed one.

That conflation had already cost real work. Three issues — AIC-224, GMW-948, GMW-949 — were In Progress in Linear with no live worker anywhere, and nobody knew. AIC-224 carried two separate stale registry entries, which is the signature of the same work having been done twice by agents that could not see each other.

Meanwhile the control room, `emux web`, ships with no authentication and was bound to a tailnet address so it could be reached from an iPad. Anything that could reach that port could send keys into any session, answer approval gates, and spawn or interrupt workers, with no credential.

## The Cost of Not

Without this, sprawl is the steady state and the human is the only garbage collector. That is survivable at ten sessions and impossible at a hundred: the operator becomes a bottleneck who must personally remember what every window was for, and the fleet's effective size is capped at one person's working memory rather than at available compute.

The specific losses are not hypothetical. Work gets silently duplicated because two agents cannot see that a third already finished it. Work gets silently dropped because a session died and its Linear issue stayed In Progress with nobody watching. Conversations worth hundreds of thousands of tokens evaporate because a window closed and nothing held the transcript's identity. Approvals get rubber-stamped because the human is drowning in requests that a manager tier should have absorbed.

And the failure mode is quiet. Every one of these looks exactly like health from the outside — a pane exists, a registry row exists, a status is green. What is actually lost is discovered weeks later, by accident, usually by re-doing something.

## Why Not The Alternatives

Several paths were tried or considered before landing here, and each failed for a reason worth recording so it is not rediscovered as a novelty.

- **Terminal-application automation (iTerm2 AppleScript / menu control)** — insufficient because it does not generalise and it fails exactly when needed. There is an iTerm way, a Warp way, a Ghostty way, and none compose; worse, iTerm2's AppleScript interface times out (`-1712`) on installs with many panes, which is precisely the condition that creates the problem. Automation that breaks under load is not automation.
- **Session-level governance (register every pane, name it, link it to an issue)** — insufficient because it is an employee model. It is correct at ten sessions and collapses at ten thousand: it produced 77 registry rows for 12 live sessions and required hand-linking every pane, which is ceremony, and ceremony that does not scale gets faked rather than followed.
- **A flat fleet with one operator** — insufficient because span of control is real. Thirteen direct reports already exceeded what one person could hold, and the answer to that is not fewer agents but depth; a flat structure caps the system at human working memory.
- **A JSON registry file** — insufficient because it is read-modify-write with no locking, no transactions, no history and no queries. Under concurrent writers an entry silently disappears, and "which missions have no live worker" is a full scan in application code rather than a query, which is why dropped work had to be found by hand.
- **Keeping structure in each agent's context or brief** — insufficient because a snapshot goes stale the instant the tree changes, and every node then holds a different version of the truth with no way to arbitrate between them.

## The Unique Offer

A control plane that is **harness-neutral by construction**. It drives whatever runs in a pane — Claude Code, Codex, Grok, a build, an ssh into another machine — because the substrate is tmux and tmux does not care what is running. No model vendor will build a good control plane for a competitor's CLI, so this is a position no lab occupies and none particularly wants; it is also a position that gets *stronger* as those vendors compete harder, since each new harness is inventory rather than a threat.

The second half of the offer is memory that outlives the intelligence. Models are replaced quarterly; missions, checkpoints, learnings and the accountability trail are not. An organisation that can swap its entire workforce and lose nothing is a genuinely different thing from one that cannot, and the registry-plus-checkpoint layer is the mechanism that makes it true.

## How It Grows

It grows by measuring its own supervision and moving it. Depth is chosen from an assessed difficulty at spawn time rather than fixed, and every level records whether it accepted its child's result, sent it back, or passed it through untouched. Too shallow shows up as defects escaping to the human; too deep shows up as levels that reject nothing while adding latency. The difficulty-to-depth mapping is then moved by that evidence, in both directions — a system that can only add levels converges on paralysis.

Span grows the same way. A manager that stops absorbing decisions and starts forwarding them has exceeded what it can hold, so the escalation ratio is both the quality signal and the split trigger: when it climbs, the node divides and hands a subset of its lane to a sub-manager with attenuated authority and a smaller budget. Depth is unbounded; span is bounded; the same rule applies at every level, which is what makes the structure self-similar rather than an org chart someone redraws by hand.

Failures feed back as antibodies rather than folklore. Each defect found in operation is recorded with its cause in a learnings ledger, and the checks that would have caught it become part of the tool — so the same class of silent failure cannot recur unnoticed.

## Metric

name: ungoverned_sessions
kind: count
target: 0

## Serves

parent: root
how: The fleet is reachable, accountable and self-maintaining, so the operator's scarce attention is spent only where honesty surfaces a problem.

## Invariants

### human_signature_for_irreversible
must: No agent takes an irreversible action — killing a live session, restarting a service, mutating another host, publishing, deploying, or moving money — without a human signature obtained through hancock, and no agent approves its own request.
case: `getcontrol control --pull --apply` without `--signed` must refuse; a queued hancock request must never be self-approved by the requesting agent.
irreversible: true

### no_silent_loss
must: Work is never lost silently. A session that dies leaves a checkpoint against its mission, and a mission open in Linear with no live worker is surfaced as loudly as a failure.
case: Kill a worker mid-mission; the mission must report a dropped state within one detection window without a human noticing first.
irreversible: false

### structure_is_queried_not_remembered
must: A node never acts on a cached picture of the tree. Parent, children, mission and budget are read from the store at the moment of acting.
case: No manager brief contains an enumerated list of its children; changing an edge in the store changes behaviour without restarting any node.
irreversible: false

### verified_not_asserted
must: A claim of success is backed by an observation of the effect, never by an exit code or the existence of a process.
case: A session resumed into the wrong directory, or parked on a prompt doing nothing, must be reported as failed rather than done.
irreversible: false

## Requirements

### every_session_accounted
must: Every terminal session on the machine is either governed (mission + registry + Linear) or explicitly accounted for with a written reason.
case: `getcontrol status` exits 0.

### four_states
must: The store distinguishes live, idle, archived and dropped, with `last_seen` on every node and edge.
case: A mission idle 15 days is queryable as idle; one whose Linear issue is still In Progress with no live worker is queryable as dropped.

### hierarchy_in_a_database
must: The tree lives in a queryable, concurrency-safe store with append-only edges, so reparenting is recorded rather than overwritten.
case: Two agents registering simultaneously both survive; "what was this node's parent last Tuesday" is a single query.

### control_plane_authenticated
must: Any surface that can drive sessions requires authentication, and unauthenticated access fails closed rather than degrading to read-only.
case: An unauthenticated request to a write endpoint of the control room is refused.

### remote_workers_visible
must: Workers on other machines are discoverable, not invisible to a local survey.
case: The Mac mini worker appears in the tree without a human naming it.

### born_governed
must: New work starts inside tmux, registered, attached to a mission, and leaves no husk when it ends.
case: Starting via `gc` produces a registered session; when the work exits, the window closes rather than returning to a shell prompt.

## Preferences

- Prefer deleting a session over adopting it. Reduction beats coverage; a cleanup tool whose best outcome leaves the count unchanged has misunderstood the job.
- Prefer one verified action over nine unverified ones. Pulling a single pane surfaced three defects that a batch would have multiplied.
- Prefer the boring mechanism that survives a reboot over the clever one that needs a person watching.
