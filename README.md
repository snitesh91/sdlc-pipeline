# sdlc-pipeline

A Claude Code plugin (`sdlc`) that runs an agent-driven SDLC over GitHub Issues.
`/sdlc:run <n>` drives an Initiative or Epic stage by stage — `product`, `architecture`,
`lld` as their own phase-Tasks, then each Task through `development` → `pr-review` → merge —
with human gates on the product and architecture docs. A deterministic control plane
(`scripts/sdlc_next.py`) owns every GitHub and branch mutation; hooks enforce that.

The plugin is generic. Everything project-specific lives in one config file in the repo you drive.

## Layout

```
.claude-plugin/                  plugin.json, marketplace.json (this repo is its own marketplace)
skills/run/SKILL.md              the orchestrator contract, invoked as /sdlc:run <n>
agents/*.md                      stage agents, addressed as sdlc:<role>
references/*.md                  on-demand rules shared by the skill and the agents
templates/*.template.md          product.md / architecture.md skeletons
hooks/                           hooks.json, the hook scripts, model_policy.json, hooks/tests
bin/sdlc-run                     starts a run on the policy's orchestrator model (on PATH)
scripts/sdlc_next.py             the control plane's CLI entry point; scripts/tests is its suite
scripts/sdlc/                    the control plane's code, one module per concern
scripts/sdlc_metrics.py          cost/outcome report over the metrics store
workflows/gate-auto-advance.yml  real-time gate backstop, copied into the driven repo
.github/workflows/tests.yml      this repo's CI: both pytest suites on every PR and on main
sdlc.config.sample.json          config template
```

## Install in a driven repo

1. **Enable the plugin** in the repo's `.claude/settings.json`, pinned to a tag:

   ```json
   {
     "extraKnownMarketplaces": {
       "sdlc-pipeline": { "source": { "source": "github", "repo": "snitesh91/sdlc-pipeline", "ref": "<tag>" } }
     },
     "enabledPlugins": { "sdlc@sdlc-pipeline": true }
   }
   ```

2. **Add the config.** Copy `sdlc.config.sample.json` to `<repo>/sdlc-pipeline.config.json`
   (repo root, `.config/` or `.claude/`), fill in every value and commit it. A missing
   config is a loud error, never a silent run on placeholders.
3. **Provision GitHub's org-level Issue Types** `Task`, `Bug`, `Feature`, `Epic`,
   `Initiative` (mandatory: every issue the pipeline files gets one) **and custom Issue
   Fields** `Stage`, `Pipeline Status` (plus optional `Priority`, `Effort`) via
   Settings → Issue types / Issue fields. No Projects-v2 board is involved. Look up the ids
   for `projectFields` once, from your own terminal:

   ```bash
   gh api graphql -f query='query { repository(owner:"OWNER", name:"REPO") {
     issueTypes(first:20){nodes{id name}} } }'
   gh api graphql -f query='query { organization(login:"ORG") {
     issueFields(first:20){nodes{ ... on IssueFieldSingleSelect { id name options { id name } } }} } }'
   ```

4. **Copy the workflow**: `workflows/gate-auto-advance.yml` → `<repo>/.github/workflows/`.
   Set the Actions secret `SDLC_GH_TOKEN` (classic PAT) and the Actions variable
   `SDLC_PIPELINE_REF` to the same tag `.claude/settings.json` pins (defaults to `main`).
5. **Token**: point the config's `tokenPath` at a file holding a classic PAT (`ghp_`), or name an
   env var in `tokenEnv`; fine-grained PATs cannot read check-runs or write the custom fields.
   Locally, an ambient `GH_TOKEN`/`GITHUB_TOKEN` (e.g. per-folder via direnv) is used as is and
   the hook exports nothing. Otherwise, and always in a cloud container (`CLAUDE_CODE_REMOTE`), the
   SessionStart hook exports the
   `tokenEnv` var, else the `tokenPath` file, as `GITHUB_TOKEN` and `GH_TOKEN`, overriding any
   ambient one, and warns when it is not a `ghp_` token (no missing-token warning locally when `gh`'s `hosts.yml` names a login).
6. Optional: a repo-specific `<docRoot>/<pipeline.docTemplates>/{product,architecture}.template.md`
   (default `_templates`) overrides the plugin's templates.
7. Recommended: enable the repo setting **Settings → General → Automatically delete head
   branches**. The pipeline then leaves merged heads to GitHub. It reports any deletion that
   fails in a `warnings` list.
8. Start a run with `sdlc-run <initiative-or-epic-number> [claude args]`: it launches `claude`
   on the orchestrator model (`pipeline.orchestrator.model`, else the policy's) with `/sdlc:run <n>` (a skill's `model:` does not
   outlast its turn).

**Upgrading**: bump the `ref` in `.claude/settings.json` and `SDLC_PIPELINE_REF` together,
install the tag, and start a new session (the commands, and when the pin is read:
`references/operations.md`, "Plugin pin"). `show-config` → `plugin` reports
the running version (manifest version, plus the HEAD sha of a git checkout).

Repo-specific commands (lint, build, test, suite names, ports) belong in the driven repo's
`CLAUDE.md` / `AGENTS.md`, which every stage agent reads.

## Hooks

Every hook is a no-op unless it finds `sdlc-pipeline.config.json`: `$SDLC_CONFIG`, else the
first of `<dir>/`, `<dir>/.config/`, `<dir>/.claude/` walking up from the session's cwd.
They are stdlib Python, and they fail open on internal errors, except the Edit/Write guard,
which fails closed for a review role.

| Hook | Enforces |
|---|---|
| `SessionStart` | Exports `$SDLC`, and `GITHUB_TOKEN` and `GH_TOKEN` (from `tokenEnv` / `tokenPath`; locally only when no ambient token is set) for every Bash call; warns when no token is available; suggests `rtk init` if `rtk` is absent; flags a session model off the policy's orchestrator model (advisory; may be stale after `/model`); after a compaction, restates this session's run (epic, run-id, units in flight) |
| `PreToolUse` (Bash) | Denies hand-run `gh api graphql`, `gh issue create/edit/close/reopen`, `gh pr create/merge/ready/close`, mutating `gh api`, `git worktree add` (except `--detach`), force-push and rebase, naming the `python3 "$SDLC"` command to use instead; limits each `sdlc:<role>` agent to its role's control-plane commands (`post-comment` only with its own `--role`), denies every stage agent `git stash`, `claude`, a host-wide `docker ... prune`, hand-run `gh pr comment` / `gh issue comment`, `gh run rerun` and `sync-branch`; denies review roles (and the fan-out children they or the orchestrator launch with a `PARENT: <review role>` header) `git commit/push/merge/reset/checkout/switch`; denies `mark-issue-closed` to every guarded session (CI's). A main-thread `gh pr create --head <branch>` or `gh pr merge <branch>` naming a non-pipeline branch (an operator-directed PR) is allowed; an operator-directed issue title/body/label edit goes through `edit-issue`. Only each segment's leading words count. Stage agents are always guarded; the main thread only while its session drives a run (a run-state file written in the last 8 h, stamped by `next-action --run-id`), so hand-run backlog or issue cleanup outside a run is allowed. `guard.mainThread: "always"` guards every main-thread session |
| `PreToolUse` (Agent) | Sets every `sdlc:*` agent's `model` (and its `effort`, from `efforts` or a tier) from `hooks/model_policy.json` (overridable per role by `pipeline.models` / `pipeline.fanout` / `pipeline.tiers` / `pipeline.efforts`), whether the main thread or a continuous-mode cycle agent launches it; appends an arch-review's `Skip threshold: <N>` to its prompt; denies nested stages and fan-out a role may not do or has exhausted; lets the policy's `explore` roles (`development`, `lld`, `architecture`, `product`) launch a read-only `Explore` search; caps `development`'s parallel workers when `pipeline.fanout.development` allows them (off by default), which run only as `sdlc:dev-worker` (no git writes, no control-plane commands, no `SDLC-RESULT`) |
| `PreToolUse` (Edit/Write) | Lets a review role (`product-review`, `design-review`, `pr-review`) edit only inside its own detached review worktree (`<worktrees.root>/<reviewPrefix><n>/`, for `pr-review`'s reverted mutation probe); every other role and the main thread are unaffected |
| `SubagentStart` | Gives each `sdlc:*` agent `$SDLC`, its unit's `docRoot` / `requirementsDir` (per `docRoots`), `docTemplates`, its Initiative profile, the cloud GitHub line (cloud only), the STE-lite style line, the graphify line (when a graph exists; it notes the graph shows `main`) the references path and the `SDLC-RESULT` format |
| `SubagentStop` | An `sdlc:*` agent cannot stop until its final message ends with `SDLC-RESULT: {"issue": <n>, "stage": "<stage>", "outcome": "done\|done-with-concerns\|clean\|rework\|blocked\|needs-human\|failed"}` (optional `"next"`/`"why"`: a standing child's recommended next stage; `done-with-concerns`, `development` only, needs a one-line `"concern"`); and, for `product`/`architecture`/`lld` finishing `done`, until its handoff went out via `post-comment`; refuses once a final message over 1,500 characters (not `exploratory`, `initiative-close` or a `"fanout"` hand-back); records every finished agent's metrics |
| `SessionEnd` | Records the orchestrator's (main thread's) metrics |

## Tunables

Every tunable is a config key with a code default; `sdlc.config.sample.json` shows most of
them, and `python3 "$SDLC" show-config` prints the effective values.

| Key | Default | Controls |
|---|---|---|
| `parallelism.devLane` / `.prReview` / `.designLane` | 1 / 1 / 1 | Lane caps; set a lane above 1 to fan it out |
| `parallelism.crossEpicFootprintCheck` | false | Also check dev-lane footprints against other epics' live worktrees (they never hold a slot) |
| `parallelism.maxTasksPerRun` | 0 (unlimited) | Units driven to a terminal state per run; about 5 keeps the orchestrator's context small (`references/context-budget.md`) |
| `parallelism.cloudSessions` | 3 | Live claude.ai cloud sessions (one per Epic) `launch-cloud-epic` allows repo-wide |
| `repo` / `docRoot` / `requirementsDir` / `tokenPath` / `humanAssignee` | — (required) | `owner/name`, doc tree, requirements docs (IRDs), PAT file, the operator login `check-epics-closeable` assigns |
| `docRoots` | unset | Per-product doc trees in a repo hosting several products: `[{"name", "match": {"issues": [<root issue>, ...]} or {"label": "<label>"}, "docRoot", "requirementsDir"?}]`. A unit takes the first entry naming it or an ancestor (Task → Epic → Initiative) by number or label, else the top-level `docRoot` / `requirementsDir` (unset = exactly the top-level values, nothing looked up). `doc-root <n>` prints a unit's roots; the SubagentStart hook gives each agent its unit's |
| `pipeline.docTemplates` | `_templates` | Directory under `docRoot` whose `product.template.md` / `architecture.template.md` override the plugin's |
| `guard.mainThread` | `run-live` | `run-live`: the Bash guard denies the main thread's hand-run mutations only while its session drives a run; `always`: in every session |
| `tokenEnv` | unset | Env var holding the PAT; wins over `tokenPath`; locally ignored when `GH_TOKEN`/`GITHUB_TOKEN` is already set |
| `pipeline.classification.*` | `{}` (sample: `type:initiative` / `type:epic` / `type:task` labels) | The only way an issue is an Initiative, Epic or Task |
| `pipeline.profiles` | `legacy`, `standing`, `"*"` | Epic behaviour by label: `driven`, `epicLevelPhase`, `childrenNeedArchitectedEpic`, `closes`, `gates.*` |
| `pipeline.labels.*` | `epic:standing` / `epic:legacy` / `epic:architected` | Epic labels |
| `pipeline.branches.*` / `pipeline.worktrees.*` | `issue-` / `epic-`; `/tmp/sdlc-dev-<n>` etc. | Branch and worktree naming |
| `pipeline.locks.*` | `{worktreesRoot}/.sdlc-locks`, 600 s | Per-branch `flock` |
| `pipeline.stack.*` | `enabled: false` | Per-epic isolated runtime stack |
| `pipeline.gates.skipConfidenceThreshold` / `.requiresHumanGateA` / `.requiresHumanGateB` | 80 / `true` / `true` (`standing` profile: both `false`) | Gate B skip bar; whether Gate A / Gate B needs a human (else `waive-gate`) |
| `pipeline.productWip.maxGateAPending` | 5 | Open Gate A PRs allowed repo-wide |
| `pipeline.escalation.replaceAt` / `.needsHumanAt` | 3 / 6 | Bounces before a context-reset replacement / `needs-human` |
| `pipeline.continuous.cycleCap` | 8 | Merges per unattended run before pausing |
| `pipeline.resume.liveWindowMinutes` | 30 | A `next-action` resume claimed sooner than this is flagged `likely_live`; a second run id on an Epic is refused for this long (`--take-over`) |
| `projectFields.issueFieldsRest` | none | Snapshot of the org's issue fields (`show-issue-fields` prints it). Required for cloud sessions: the GitHub proxy blocks org endpoints |
| `pipeline.placement.cloudLabel` | `sdlc:cloud` | Label that hands an Epic (or its Initiative) to a cloud session — a local session never drives it, a cloud session drives nothing else (`references/cloud-mode.md`) |
| `pipeline.placement.initiativeEpics` | `local` | `cloud`: an Initiative run, laptop or cloud, launches each runnable Epic in its own cloud session (`launch-cloud-epic`) instead of driving it (`references/cloud-mode.md`, "Initiative → cloud Epics") |
| `pipeline.initiativeProfiles[].placement` | unset | `cloud` / `local`: overrides `pipeline.placement.initiativeEpics` for the Initiatives that profile matches |
| `pipeline.prePr.command` | `""` | Pre-PR check for a PR no `pipeline.checks` rule matches: `development` runs it green in its worktree, with `PRE_PR_BASE=origin/<PR base>` exported, before `open-dev-pr` (`agents/development.md`) |
| `pipeline.integrationBase` | `main` | Branch Initiatives, Epics and parentless issues integrate into (e.g. `development`) |
| `pipeline.releaseBranch` | `main` | What ships. A parentless issue labelled `pipeline.labels.hotfix` (`hotfix`) bases on it. When it differs from `integrationBase`, `merge-pr` into it needs `--operator-confirmed`, no ci-local marker goes on a PR into it, and the Bash guard blocks `git push` to it |
| `pipeline.checks` / `pipeline.checkLevels` | `[]` / `{}` | Test level per merge target: ordered `{head: issue\|epic\|initiative\|release, base: <glob>, level}` rules (first match wins) and level → command (`""` = unit tests of changed files only). `check-level --head --base` and `pr-checks` report it (`references/test-scope.md`) |
| `pipeline.retro.parkIssue` | unset | Open issue `park-finding` parks retro findings on (`references/retro.md`); issues labelled `pipeline.labels.retro` (`sdlc:retro`) are never pipeline work |
| `pipeline.placement.stallMinutes` | 90 | A live cloud Epic idle this long (since its heartbeat or its last GitHub activity) is `stalled` in `cloud-status`; an `asking` or `waiting` session only after `stallMinutes` × `askingStallFactor` |
| `pipeline.placement.askingStallFactor` | 6 | Multiplier on `stallMinutes` for a session whose heartbeat says `asking` or `waiting`, so a session that died there still frees its cloud slot |
| `pipeline.placement.localLabel` | `sdlc:local` | Label (`place <task> --where local`) that keeps one Task of a cloud Epic on the laptop: the cloud session skips it, a laptop `/sdlc:run <epic>` drives only such Tasks |
| `pipeline.placement.localTasks` | `[]` | Task kinds local with no label: `e2e-test`, `integration-test` (by title) or `label:<name>`; a cloud session ends `waiting-local` once only these remain |
| `pipeline.placement.softOverlapPaths` | `[]` | fnmatch globs (e.g. a migrations index, a docs table) dropped from Epic footprints before `launch-cloud-epic`'s overlap check: overlap confined to them never holds a launch |
| `pipeline.humanChannel` | `github` | Where the operator answers: `github` (needs-human, gate PRs) or `session` (the orchestrator asks with `AskUserQuestion` and records the answer; `references/cloud-mode.md`, "Human channel") |
| `pipeline.orchestrator.model` | `hooks/model_policy.json` (`sonnet`) | Model `sdlc-run` starts the orchestrator on, and the one the session-start hook expects; a family (`opus`) or a full model id |
| `pipeline.models.<role>` / `pipeline.fanout.<role>` | `hooks/model_policy.json` | Model per stage; which reviews fan out, how wide, at which model; `development` parallel workers (off by default) |
| `pipeline.efforts.<role>` | `hooks/model_policy.json` | Fixed effort for an untiered role (`architecture`: high, `product`: medium) |
| `pipeline.tiers.<role>` / `pipeline.consult` | `hooks/model_policy.json` | Model and effort per Task size (`EFFORT:` header) and for the context-reset replacement (one family up); the `CONSULT:` dev-worker's model. A role set in `models` but not `tiers` runs untiered |
| `pipeline.epicClose.auto` | `false` | Whether the orchestrator closes a verified epic itself |
| `pipeline.epicClose.prepare` | `""` | Shell command `prepare-epic-tree` runs in the epic worktree before the exploratory pass (e.g. a dependency install); reported as `prepare` |
| `pipeline.epicClose.versionedFiles` | `[]` | `[{versionFile, versionPattern, textPaths}]`: when any `textPaths` glob's file differs between the base and the epic, `versionFile`'s version (regex, group 1 if any) must differ from the base's; `close-epic` refuses with `version_collisions` else |
| `requiredWorkflows[].check` | — | A non-Actions check run's name (e.g. an Xcode Cloud check). A head check run with that name and no Actions workflow counts as this entry's `workflow`; set `attestable: false` when no local run can stand in |
| `requiredWorkflows[].attestable` | `true` | `false`: only the workflow's check counts. `"cloud"`: an attestation counts only from a cloud session (no runner there; `references/cloud-mode.md`, "CI in a cloud run") |
| `pipeline.issueDefaults.priority` / `.effort` | `Medium` / `Medium` | Priority / Effort `create-issue` sets when no flag or lld line names one |
| `projectFields.issueTypeIds` | — | Native Issue Type ids; `create-issue` refuses a type missing here |
| `projectFields.priorityFieldId` / `.priorityOptionIds` / `.effortFieldId` / `.effortOptionIds` | unset | Optional Priority / Effort fields; when set, `create-issue` writes them |

## Notification cost

Each background-task or subagent notification carries about 300 tokens of fixed harness text, which the plugin cannot shrink. The orchestrator cuts the event count instead: batch dispatch, one `Monitor` per wait, CI polls at the rate CI changes, and one `SDLC-RESULT` per stage (`references/context-budget.md`, "Fewer events").

## Metrics

The `SubagentStop` and `SessionEnd` hooks append one JSON line per finished agent to
`$CLAUDE_PLUGIN_DATA/metrics/<owner>__<repo>.jsonl` (never the driven repo's tree; `sdlc_metrics.py`,
run from Bash where that variable is unset, derives the same `<plugin>-<marketplace>` directory): per-model
tokens, estimated cost (prices in `hooks/_metrics.py`), duration, turns, tool calls, peak
context (the largest single request), the `SDLC-RESULT` issue/stage/outcome, and the
control-plane run id (`next-action --run-id`) when the session drives one. `--by route`
groups each issue under the stages its agents ran (e.g. `architecture>development>pr-review`),
so `report --epic <standing epic> --by route` compares routed flows' rework rate with full ones.

```bash
python3 scripts/sdlc_metrics.py report [--repo o/r] [--epic N] [--run ID] [--since YYYY-MM-DD] [--by role|model|issue|epic|route]
python3 scripts/sdlc_metrics.py backfill --projects-dir ~/.claude/projects/<project>   # history, idempotent
```

## How it runs

- **Initiative-driven**: `product` writes one IRD for the Initiative; after Gate A the
  orchestrator cuts independently shippable Epics from it, ordered by native `blockedBy` edges
  (`create-issue --blocked-by`). `/sdlc:run <initiative>` then loops: `next-action` returns
  `cut-phase-tasks` for the next runnable Epic that has none and `run-epic` to drive it, one Epic
  at a time under one run id and one `maxTasksPerRun` cap (`--skip-epic` parks a stalled one).
  With `pipeline.placement.initiativeEpics: cloud` it instead launches each runnable Epic in
  its own claude.ai cloud session (`launch-cloud-epic`, watched with `cloud-status`). A cloud
  session registers itself (`record-cloud-session --self`) and starts its successor and the
  next Epic sessions; no laptop takes part (`references/cloud-mode.md`, "Cloud-first runs").
  `merge-gate --operator-confirmed` merges a gate PR, only when the operator says to.
- **Engineering-driven**: a bare Epic with its scope in the body starts at architecture.
- Every Epic owns a branch `epic-<n>`, standing ones included, and **every child branches
  from it**; `epic-<n>` reaches its base (the Initiative's `initiative-<i>` by default, else
  `main`) with full CI. A long-lived standing Epic lands with `land-epic` and stays open. For a
  non-standing Epic: its `architecture` and `lld` run as their own phase-Tasks that author
  `<docRoot>/epic-<n>/architecture.md` / `lld.md` directly; a design PR `issue-<n>` →
  `epic-<n>` carries each through review. The pipeline merges it on a clean review
  (`lld-review` always; `arch-review` above the skip threshold, else the human at Gate B);
  `finish-lld` then creates the Tasks. Every Epic also gets Integration-test and e2e-test
  standing Tasks. Product-Roadmap Tasks and parentless issues (hotfixes) gate into `main`.
- Tasks run `development` → `pr-review` → auto-merge into the epic branch. The epic closes
  after an exploratory pass (the pipeline never runs the full e2e suite; the e2e-test Task
  authors and runs only the Epic's new specs), and an Initiative closes after a PM-style
  validation of its `product.md`.
- Issue tracking sits behind a `WorkItemProvider` interface, and GitHub is the only
  implementation, a REST client on the laptop and in the cloud; only PR ready-for-review and
  review threads differ by placement (`references/cloud-mode.md`, "GitHub access in the
  cloud"). Code hosting is GitHub.

## Running the tests

```bash
(cd scripts && python3 -m pytest -q)   # control plane: offline, against the sample config
python3 -m pytest -q hooks/tests       # hooks: each runs as a subprocess with JSON on stdin
```

Contributors: see `CLAUDE.md`. This repo's `.claude/settings.json` runs the relevant suite on
`Stop` whenever `scripts/` or `hooks/` has uncommitted changes.
