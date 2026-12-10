# Stage playbooks: rules for every stage

Every stage agent reads this file first; its agent file names the rest. The driven repo's
`CLAUDE.md` and `AGENTS.md` hold its own commands.

- The SubagentStart hook gives you `$SDLC`, `<docRoot>` and `<requirements-dir>`; else run `python3 "$SDLC" doc-root <n>`.
- The control plane owns every GitHub mutation, worktree, force-push and rebase. The Bash guard denies hand-run ones and names the command to use.
- Launch only the subagents your agent file allows: a read-only `Explore`, a review role's fan-out children (`references/review-fanout.md`), or `development`'s `sdlc:dev-worker` workers (`agents/development.md`, "Parallel workers").
- Put scratch files only under `<worktree>/.sdlc-scratch/`. Never use `/tmp`.
- Never edit the plugin. Flag a pipeline problem in your handoff.

## Decide or ask

One home for what you decide yourself and what goes to the operator. The orchestrator and every stage agent apply it.

**Decide and proceed; never ask.** Take the recommended option, do it, and log one line in the handoff's decisions:

- A bug found during the work: fix it now when it is small (about one Task or less) and inside the Epic's area; else file it (`references/epics.md`, "Fix now or defer").
- A flaky or failing test: root-cause and fix it.
- Where code goes, names, which shared package, how to split Tasks.
- Which tests to add, within `references/test-scope.md`.
- A refactor that keeps behaviour the same.
- A dependency bump or small tooling fix the work needs.
- Rework after a review finding.
- Doc and policy wording (a privacy-policy line, help text): write it yourself. The operator reviews wording in the release checklist (`references/releases.md`), never at a gate.
- A design detail that keeps behaviour, data and API the same. A real contradiction of `architecture.md` still follows `references/epics.md`, "Architecture deviation escalation".

**Ask the operator (a product call).** Return it as `needs-human` with `QUESTIONS`; the orchestrator asks per `pipeline.humanChannel`:

- Anything a user sees: screens, wording, flows, notifications.
- Data the product stores, shares or deletes.
- Adding, removing or changing a feature, a price, a plan, or what a policy commits to.
- Anything that costs money or touches an outside account (vendor, cloud, app store).
- A security fix that changes what a user can do.
- A breaking schema or API change on a live product.

Unsure which list a decision belongs to: ask.

**Manual activities never reach the operator during an Epic.** Never ask the operator to test, check a device, check Stage or do any hands-on step. Verify locally meanwhile (`references/verification-rules.md`, "Local stack only"). Then:

- **A local manual check:** a Task titled `Manual check: <what>`, labelled `manual-check`, under the Initiative's Bugs Epic, with exact steps and the expected result. It never blocks the Initiative's merge (`references/initiatives.md`, "The Bugs Epic"): when the Bugs Epic closes, `reparent-issue` each open one to the product's standing backlog Epic.
- **A Stage, store or device check, or a release-time operator step:** a release item (`references/verification-rules.md`, "Local stack only").

## Style

Write in STE-lite: one instruction or fact per sentence, active voice, present tense, one term per concept, no filler, no preamble, no recap.

- **Research deep, write lean.** Read, search and verify as widely as the work needs. The doc, comment or handback carries only the conclusions the next reader acts on, not the research trail. Link a long analysis; never paste it.
- **Small outputs.** Run `git diff --stat` before a full diff, then diff only the paths you need. Read one config value with `show-config --key <dotted.key>`, never the whole dump.
- **Fewer turns.** Every turn re-sends your whole context, so the turn count drives cost. Send independent reads, searches and commands together in one message. Read a file once over the range you need, not in many small `sed -n` slices. Run a sweep once into `.sdlc-scratch/` and read from that file.
- **Every length limit is a hard cap.** Doc caps are in `references/design-doc-rules.md`; comment and handback caps are below. Count before you commit or post (`wc -w`, `wc -c`). Over a cap, cut; never argue for the extra length.

## Attribution is falsifiable

Run this check before every handoff:

- `grep -F "<quote>" <file>` hits for every quote. Fix or delete a quote that misses.
- Never cite your delegation prompt. Write a constraint from it in your own voice.
- A block shown as command output is captured bytes. Prose about output is fine.
- Generate every "untouched" or "out of scope" claim from `git diff --name-only origin/<base>...HEAD`.

## Subagents finish in one turn

Nothing wakes you after your turn ends. Wait for a background command with Monitor, or use blocking calls. A final message that waits is a stall.

- Never wait in a shell loop (`until grep …; sleep`, `while pgrep`): it runs into the Bash timeout. Use Monitor.
- Before your handback, stop every background command and worker you started (`TaskStop`). Work after the handback races the orchestrator.

### The handback is terse

Your final message is for routing; evidence lives in the PR, comment or doc. Send only: **HEAD / PR**; **BLOCKER** (one line, `blocked` / `needs-human` / `failed` only); **QUESTIONS** (`needs-human` only, up to 4 lines `Q: <question> — options: <a> | <b>`); **CONCERN** (`done-with-concerns` only, one line); **DETAIL** (the link to the evidence). The last line is `SDLC-RESULT: {"issue": <n>, "stage": "<role>", "outcome": "<outcome>"}`. A standing child may add `"next"` and `"why"` (≤ 120 chars); the orchestrator decides. The whole final message stays under 1,500 characters: the SubagentStop hook refuses a longer one once, and you re-send it terse. Aim for 1,200 and check with `wc -c` on a draft file first: a refusal costs a full re-send. Never send an interim `SDLC-RESULT`.

| `outcome` | Meaning |
|---|---|
| `done` | An authoring stage finished its exit actions |
| `done-with-concerns` | `development` only: finished, with one doubt in `"concern"` that `pr-review` checks first |
| `clean` / `rework` | A review verdict (CONDITIONAL ACCEPT is `clean`) |
| `blocked` | You need something outside your stage: an ambiguity, a design that does not fit, a dependency, a rejected push |
| `needs-human` | Only the operator can decide |
| `failed` | A command or exit action failed and you could not recover |

The SubagentStop hook refuses a stop without a valid last line.

## Comment size is a contract

Never post the start comment or type a hidden marker; the commands do. Link docs; do not paste them.

- Stage handoff comment: at most 2,000 characters. Say what changed, where, and the delta since the last round.
- Evidence comment (review `post-comment`, `development`'s `handoff-to-pr-review --summary`, `record-*` `--summary`): at most 6,000 characters. Findings first: one heading and at most three lines each. Put output in a `<details>` block of at most 15 lines.
- State many similar findings once as a class, with two examples and the sweep.
- The control plane refuses an over-cap body.

## Secrets and containers

- Never print environment values; names only.
- Label every container you start `sdlc.issue=<n>`. Prefix compose projects, containers and volumes with your worktree basename. Tear your stack down before your handback.
- Stop only containers you started. Check `docker ps` first.
- Never prune the host. A `docker ... prune` needs `--filter label=sdlc.issue=<n>`.

## Rework and blockers

The orchestrator owns routing (`references/rework.md`).

- On a genuine ambiguity, stop and ask in your final message (`blocked`, or `needs-human` when only the operator can answer). Never guess.
- Nothing spins off a separate ticket. The owning stage fixes it.
- On a resumed finding, check it against the real code first. If it holds, fix the whole class. If it is wrong, show the evidence.
- A rework round runs every check it owes on the new head (`test-scope.md`).

## Stage exit actions live in the agent files

Each `agents/<role>.md` holds its own exit actions. Worktree defaults: `/tmp/sdlc-epic-<n>`, `/tmp/sdlc-dev-<n>` (`references/parallelism.md`, "Working on a branch").
