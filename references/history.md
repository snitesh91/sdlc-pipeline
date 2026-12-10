# History — why the rules exist

The why-log: one entry per change, newest first. Instruction files do not depend on it; every
rule lives in its own file. Entries older than ~3 weeks are pruned; the full history is in git
(`git log -p -- references/history.md`).

## Changes

- **v0.4.10 — board publish is pushed, not remembered (#7096 live run, 2026-12-10).** The first v0.4.9 cloud run read the Status board section and never published. `next-action` now returns `board_due` (with the commands) until `set-artifact --run-id` records this run's publish.
- **v0.4.9 — status boards (retro 2026-12-10).** `status-board <n>` / `--index` rebuild one artifact per Initiative or Epic, plus one index of running ones, from GitHub on each publish (`pipeline.artifacts`, off by default); answers stay in session. A `hotfix` Epic bases on and lands into `releaseBranch`, operator-confirmed.
- **Parked fixes.** Released or local-placed units leave `in_flight`; close-epic recovers only when `epic-<n>` sits at the merged head; `reopen-epic` for a gap under a closed Bugs Epic; `issue_view` carries `issueType`; arch-review gets its skip threshold at launch; the probe guard follows a resumed reviewer. Epic doc folders stay as design records; release-time work goes to `pipeline.releaseItemsPath`, never a Task; the pipeline decides doc wording. Cloud permission profile and cross-session message allow rules documented.
- **v0.4.8 — autonomous development (retro 2026-12-03).** `pipeline.integrationBase` / `releaseBranch` replace the hard-coded `main`; a `hotfix` issue bases on the release branch; merges into the release branch need `--operator-confirmed`, never carry the ci-local marker, and the Bash guard blocks pushes to it. `pipeline.checks` / `checkLevels` pick the test level by head kind plus base; Task PRs no longer run the pre-PR command.
- **Release Epic.** An Epic labelled `release` ships the integration base through `release-<n>` at a checked SHA (`release-step`, `record-release-check`, `merge-release`): merge commit, operator-confirmed, back-merge, never deploys. The Bugs Epic gets `blockedBy` edges to every sibling; `release:before-merge` Tasks hold the release PR; `merge-design-pr` pins the reviewed head.
- **Decide or ask; product docs.** One home for which development calls agents make alone. Manual checks never reach the operator during an Epic: local ones become `manual-check` Tasks, Stage and device ones release Tasks. An Epic's last `docs` Task folds its design into the product docs and deletes `epic-<e>/`. SubagentStart no longer claims the Agent tool.
- **Parked fixes.** A stale epic worktree is never pushed (R1); `open-dev-pr --allow-empty` pushes a new branch (R2); `requiredWorkflows[].check` (R7); parking releases `in_flight` (R8); an all-cancelled deflake re-runs whole (G1); the Bash guard heartbeats the run lock (G2).
- **Scoped pre-PR runs; no asking in cloud.** `development` uses a repo's documented partial pre-PR runs between rounds; the unfiltered run stays the gate. A cloud session never asks before a local command: the container is disposable.
- **Model tiers by Task size.** `development` runs at the lld `Effort:` size's model and effort; its context-reset replacement moves up one family; resumed rework adds `ultrathink` (a resumed agent's effort is fixed). `CONSULT:` dev-workers run fable for UI/UX and security guidance.
- **Fixed stage models; length caps are hard.** `architecture` runs opus+high, `product` fable+medium, `exploratory` opus (`efforts` in `hooks/model_policy.json`). Docs ran up to 10× their "guidance" targets, so the targets became realistic caps (raised about 1.5×) that a review blocks only over 2×, to avoid length-only rework rounds; `development` writes the least code.
- **Turns drive context cost.** A 10-day transcript audit: agents sent one tool call per turn in 85–97% of turns (`development` 126 turns, `lld` 279), and read `verification-rules.md` / `review-fanout.md` whole for one section. Agents now batch calls, `lld` hands sweeps to `Explore`, and the two sections moved to `test-scope.md` and `review-rules.md`.
- **Run-log fixes (laptop and cloud, 2026-11-22).** Handbacks refused for 3–84 characters over the cap; probes `Edit` before `Read`; end checks called with an issue number; the orchestrator fixing code and re-running suites a stage ran; `until … sleep` loops hitting the Bash timeout; agents working after their handback; 34 KB diffs and 9.5 KB `show-config` dumps. Rules for each; `show-config --key`; end checks accept the issue.

- **2026-11-21 — retro (v0.4.6).** Cloud-first: a cloud session registers itself (`record-cloud-session --self`), starts its successor and its Initiative's Epic sessions in session (`launch_in_session`; the container's `claude --cloud` is not logged in), a cloud Initiative run launches one session per Epic, and a closing Epic session relays the next launches; `waiting` heartbeat; no polling. No phase-boundary stops; standing children always get `pr-review`. A Task directly under an Initiative runs against `initiative-<i>`. `close-epic`: no install (`prepare-epic-tree`), brief by default, `--operator-override`, deflake runs count, `base_moved`; `land-epic` reads only the landing PR; REST reads retry 5xx. `merge-initiative-pr` needs the `met` verification first. One run per Epic per machine (`--take-over`); merged heads are left to GitHub; `prune-stale` reports host disk. All checks during development run on the local stack; Stage, store and device checks become release Tasks.
  Whole-plugin review before the tag: `skip-pr-review`, `route --to merge` and `pr-add-label` are removed; `close-epic` pins its merge to the head it judged; `record-initiative-verification --sha`; a cloud Initiative session hands over at the cap; `cloud-status <initiative>` returns `cloud`; `open-gate` re-runs; `teardown-epic-stack` refuses the base profile.
  Why: operator, 2026-11-21: the work moves to cloud sessions with no laptop in the loop; 27 findings parked since v0.4.5.

- **2026-11-10 — retro (v0.4.5).** Standing Epics own `epic-<n>` like any Epic; Initiatives get `initiative-<i>` by default (`branch: false` opts out); each Initiative gets a Bugs Epic (hidden body marker, run last, `file-closing-delta --defer`); `land-epic` lands a long-lived standing Epic into `main` and keeps it open; a hotfix is a parentless issue. No new labels. `rerun-checks --failed-only` deflakes only the failed specs; the ci-local gate matches the marker only as the body's last line; `ci-failure-summary` keeps test-runner lines; rework handoff moves `development` → `pr-review` itself; `post-comment` accepts an unclaimed `pr-review`.

- **2026-11-09 — v0.4.4.** A cloud session at `maxTasksPerRun` ends with `context-reset` and launches its own successor (`launch-cloud-epic --relaunch`); a cloud relaunch that gets no session id posts no marker, so the laptop can still relaunch. A cloud Task PR into a base with `attestable: "cloud"` suites (a standing Epic's Task PR into `main`) gets `<!-- sdlc:ci-local -->` and runs its CI in session.
  Why: operator, 2026-11-09: cloud sessions sat at the cap with no end marker, and standing-Epic Task PRs from the cloud ran on the self-hosted runners (#5678).
- **2026-11-05 — retro (v0.4.3).** `sdlc_next.py` splits into the `scripts/sdlc/` package; numbered commands read only their unit's tree (no open-issue listing), reads run in a bounded pool with a per-command cache, and call-budget tests guard it (`next-action` 91 calls/74 s → 3/3 s); the GraphQL lister is gone. `attestable: "cloud"` lets a cloud epic close attest its suites via `record-local-ci` (label `ci:local`); `remove-blocked-by`, `ci-failure-summary`, `close-epic --brief`, `pipeline.epicClose.versionedFiles`; structured close-epic conflicts, idempotent `create-issue`, cloud worktree release; runs stop at phase boundaries and handbacks cap at 1,500 chars; UI Tasks compare screens with mockups, and `product.md` ships mockups and a demo.

- **2026-10-27 — retro (v0.4.2).** Issue reads are scoped to the unit (open issues plus the closed sub-issues and parents it reaches; the whole-repo closed-issue disk cache is gone); REST paging retries a short or empty page and fails rather than return a cut list; `pass-gate --doc-only`; `post-comment` refuses a repeated body; `create-lld-tasks` applies `Placement: local`. Every agent and the orchestrator docs are rewritten in STE-lite to a word budget; design docs get audience rules (`product.md` non-technical, `architecture.md` plain words first) and length targets as guidance, never a blocking limit; `development` gets RED proof, `done-with-concerns` and a slice hand-back without an `Agent` tool; `pr-review` runs a blind diff-only pass and rates findings by confidence; cross-cutting Tasks make integration tests mandatory; the review edit guard matches its own worktree exactly and keeps fan-out children read-only.
  Why: park issue #3957 (15 findings): truncated listings poisoned the cache, the whole-repo cache did not scale, agent prompts were 5–20× public equivalents, cloud fan-out failed silently. Operator chose STE-lite over caveman, a full rewrite and unit-scoped reads.
- **2026-10-20 — v0.4.1.** One test-scope policy: the full integration suite runs once, as the epic PR's CI into `main`; a Task runs integration specs only when its brief says `Integration tests: mandatory` or it adds specs. `pr-review` gets `Edit` for its mutation probe, fenced to its review worktree.
  Why: ITs ran on every Task and in the standing IT Task's full pass; pr-review re-ran whole suites.
- **2026-10-20 — retro (v0.4.0).** Task-level placement (`sdlc:local`, `localTasks`); cloud sessions keep working through waits, record them (`--waits-on`) and relaunch once they clear; heartbeat stall detection; review fan-out fallback without an `Agent` tool; optional `development` workers; idempotent `mark-blocked`.
  Why: park issue #3004 (18 findings) and a sweep of 29 cloud sessions.
- **2026-10-12 — retro (v0.3.22).** Per-process issue index and one `git fetch` per process (`next-action` 50 s → 9 s); cloud sessions skip local `/tmp` cleanup; a standing child integrates into its Initiative's branch; `close-epic` speed-ups; `reviewDepth: light`.
  Why: park issue #2669 (15 findings plus 11 carried); cut-phase-tasks took minutes.
- **2026-10-09 — retro (v0.3.21).** Review roles post their own comment and review on a detached worktree; `verify-exit` refuses a detached or unpushed HEAD; `record-local-ci` attests suites no workflow covers; `transition` returns the profile skip threshold.
  Why: review agents detached unit worktrees; a 6-round arch-review ratchet never escalated; 4 of 10 pr-review bounces were comment-only.
- **2026-10-07 — v0.3.20.** `launch-cloud-epic` runs `claude --cloud` on a pseudo-terminal.
  Why: the CLI refuses `--cloud` without a terminal, so every laptop launch failed.
- **2026-10-07 — v0.3.19.** `SKILL.md` keeps the core loop; command tables, Initiatives and the retro move to on-demand references.
  Why: the skill loaded 59 KB on every run.
- **2026-10-07 — v0.3.18.** `requiredWorkflows[].bases` take globs; `pipeline.prePr.command`; `next-action` refuses an older plugin than the run started with; `park-finding` parks retro findings.
  Why: development moved to cloud sessions with no CI on Task PRs; findings were lost between retros.
- **2026-10-07 — v0.3.17.** Opt-in initiative branch per Initiative label (`initiativeProfiles[].branch: true`): Epics close into `initiative-<i>`, which reaches `main` once.
  Why: one plugin for every repo; an Initiative must not reach `main` before it is done.

## Incidents behind standing rules

- **Never hand-type fetch/checkout/merge/push.** A silently failed checkout merged and pushed onto the wrong branch.
- **Branch and diff from `origin/main`, never local `main`.** Local `main` goes stale; epic #156 worktrees started 4 commits behind.
- **Classic PAT only.** The org's Free plan blocks fine-grained PATs on check-runs.
- **Parked/closed units release their worktree; stale ones don't count as slots.** #186's leftover worktree ran the lane at one-third capacity with no error.
- **`product.md` follows the repo's IRD form and names no vendor.** Epic #98's product doc was rejected on ten counts, all written-down pipeline rules.
- **Never a two-dot diff range.** It reported 4 files where the agent had touched 1.
- **Resolve docs by branch name, not a SHA from an old comment.** `pr-review` blocked on an unreachable superseded draft (epic #110).
- **Compile-checking is not verification.** #209's E2E locator passed `--list` and was broken.
- **Establish a number by running the tool, not a grep that models it.** Epic #156 shipped 18+ wrong measurements; a stale `tsbuildinfo` made `tsc` emit 92 of 533 files.
- **A finding this unit won't fix goes to the owning sibling or backlog epic, never only a closing PR.** #243's coverage gap survived only by hand.
- **A replacement agent starts from the committed work.** #238/#251 replacements had to be told by hand.
- **Rework rounds are scoped.** A scoped pass took 277s vs 913s and still found a blocker.
- **Name the recurring class, not the bounce.** #234 and #243 settled one round after the class was named.
- **Commit and push after every step.** #274's batching replacement lost three rounds; per-finding commits survived nine interruptions.
- **Force-push only with `--force-with-lease` after proving a content superset.** A resumed agent hit a push rejected by an intervening rebase.
- **The machine's resource cap is the real cap.** The full IT suite was OOM-killed in the Docker VM.
- **Hold long waits in the orchestrator; run long jobs detached, writing under the bind mount.** Poll-and-re-park burned ~190k tokens; `--rm` containers lost reports.
- **Reviews stay empirical, not diff-only.** Re-running caught an IPv6-mapped-address bypass.
- **Never create the epic branch as an orphan.** `epic-110` had no merge base and could never merge.
