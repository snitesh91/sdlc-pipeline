# Cloud mode — one Epic, one side

`/sdlc:run <n>` runs in a Claude Code cloud session or on the laptop. The placement label
decides which side owns an Epic; the two never work on the same Epic. A run needs no laptop
("Cloud-first runs").

## Cloud-first runs

- **First command of every cloud session:** `record-cloud-session <n> --self` (`<n>` is the
  Initiative or Epic you drive). It places the unit in the cloud and posts this session's
  marker; `already_recorded` is fine. On `refused` another session, or a laptop run, holds
  it: stop and relay `reason`.
- **Starting a session from a cloud session:** `launch-cloud-epic` returns
  `launch_in_session: true` with `prompt`. Find the session-creation tool (`ToolSearch`
  "create session"), start a session on this repo with exactly `prompt` (the tool rejects a
  prompt that opens with `/`), then run
  `record-cloud-session <epic> --session <new id or url>`. No such tool: never try
  `claude --cloud` in the container. Relay each `prompt` to the operator once, to start from
  claude.ai, and never call `launch-cloud-epic` for that Epic again in this run (pass
  `--skip-epic <epic>` to `next-action <initiative>`).
- **A cloud Initiative run** (the Initiative carries the cloud label) does the Initiative's own
  work in session (IRD, Gate A, Epic cut). With `initiativeEpics: "cloud"` it never drives an
  Epic: it launches one session per Epic and coordinates them ("The coordinator").
- **A cloud Epic run that ends or hands over** runs `end-cloud-session`. When it returns
  `notify`, send `message` to `session` (`send_message`) and end: the coordinator starts every
  other session. Without `notify`, after closing its Epic it runs `cloud-status <initiative>`:
  launch each `launchable` Epic; on `all_closed` with `cloud: true`, run `launch-cloud-epic
  <initiative>` so the Initiative closes.
- **Laptop-only work** (a real phone, an emulator, Stage, a host the cloud denies) is a
  release item (`references/verification-rules.md`, "Local stack only"); as a release Task
  it sits under the product's standing backlog Epic, which stays local-placed. Never a local Task inside a cloud
  Epic unless the operator asks: that Epic could not close from the cloud.

## Placement rules

- **Label:** `pipeline.placement.cloudLabel` (default `sdlc:cloud`). An Epic is cloud-placed
  when it or its Initiative carries it. A Task follows its Epic; the label on a Task is ignored.
  An Initiative and its Product-Roadmap Task read the Initiative's label.
- **Local Task of a cloud Epic:** it carries `pipeline.placement.localLabel` (default
  `sdlc:local`; `place <task> --where local|cloud` adds or removes it) or matches
  `pipeline.placement.localTasks` (`e2e-test`, `integration-test`, or `label:<name>`). Use it
  only on the operator's word ("Cloud-first runs"). `create-lld-tasks` adds the label for a Task
  `lld` marks `Placement: local`.
- **Session placement:** env `SDLC_PLACEMENT` (`cloud` | `local`) wins; else a truthy
  `CLAUDE_CODE_REMOTE` means cloud; else local. `show-config` → `session_placement` reports it.
- **Guarded commands** (`next-action`, `start-stage`, `list-parallel-ready`, `list-design-ready`,
  `list-ready-for-review`) refuse a unit on the other side. On a cloud Epic, a cloud session
  skips local Tasks (`none` lists `local_tasks`); a laptop session drives only them
  (`placement_scope: "local-tasks"`).
- A laptop Initiative run skips its cloud Epics. A cloud-placed Initiative runs only in the cloud.

## `placement_mismatch`

A guarded command exits 1 with `{"error": "placement_mismatch", "session_placement", "signal", "unit_placement", "epic", "hint"}`. Stop driving that
Epic, relay `hint`, and start nothing on it. Never set `SDLC_PLACEMENT` to pass it; only the
operator sets it, for a misdetected session.

## Handoff with `place`

```bash
python3 "$SDLC" place <n> --where cloud|local [--force] --repo-path <p>
```

- On an Epic or Initiative it adds or removes the cloud label (`already: true` when nothing
  changes). On a Task of a cloud Epic it toggles `localLabel`; it refuses a Task in progress or
  held by a local worktree unless `--force`. `still_local` means a `localTasks` kind still matches.
- It refuses (`refused: true`, `worktrees`) while a live local worktree holds any unit under
  `<n>`. Push or release them, then re-run. Use `--force` only on the operator's word.
- `--where local` on an Epic of a cloud Initiative refuses (`inherited_from`): place the
  Initiative. A local-moved Initiative lists its cloud-labelled Epics in `still_cloud`.
- **Laptop → cloud:** stop the local run, then `launch-cloud-epic <n> --repo-path <p>`
  (it uses the CLI's default cloud environment, `/remote-env`).
- **Cloud → laptop:** end or stop the cloud run, run `place <n> --where local`, then `/sdlc:run <n>`.

## A cloud run

A cloud session drives its one Epic or Initiative through Steps 1–4 until the Epic closes
(`close-epic` when `pipeline.epicClose.auto` allows). It never uses continuous mode or
`ScheduleWakeup`. An Initiative session that coordinates follows "The coordinator" instead.

- A wait parks only its unit. Dispatch every other runnable unit, then ask in session ("Human
  channel"; a gate: `references/gates.md`, "Deciding a gate in session"). Run
  `cloud-heartbeat <epic> --state asking` before a question.
- **Never wait on a sibling Epic**, its close included: `close-epic` reconciles with the base
  on each call, so close as soon as the Epic is closeable.
- An idle session's VM pauses and drops background commands: never poll or self-schedule a
  check-in. A wait you cannot avoid inside a turn (CI, a long suite) gets
  `cloud-heartbeat <epic> --state waiting` first; anything longer ends the session with its
  `waits`.
- End only when nothing else can move (`none`, every question answered or deferred) or the
  operator says stop. With `"github"`, end at the first `none`.

Before the end, post the end marker:

```bash
python3 "$SDLC" end-cloud-session <epic> --outcome <outcome> [--waits-on <n> ...] [--note "<one line>"]
```

| Outcome | When | `--waits-on` |
|---|---|---|
| `closed` | the Epic merged | — |
| `waiting-human` | a gate or `needs-human` is parked | default: those units |
| `waiting-epic` | only another Epic unblocks it | required: that Epic |
| `waiting-local` | `none` says `waiting_local`: only local Tasks remain | default: the open local Tasks |
| `stopped` | stopped by the operator, or anything else | — |
| `context-reset` | the run cap ("Handing over at the cap"); relaunch-ready at once | — |
| `abandoned` | laptop only, for a dead session ("Status and stalls") | — |

The recorded wait drives the relaunch ("Initiative → cloud Epics"). Then Step 4.

### Handing over at the cap

`parallelism.maxTasksPerRun` caps one session's units; it is the only stop that sheds context.
On `stop-at-cap`, finish in-flight work, then start the successor session yourself:

1. `end-cloud-session <epic> --outcome context-reset` (frees this session's slot).
   On `notify`, message the coordinator and end; it starts the successor. Skip step 2.
2. `launch-cloud-epic <epic> --relaunch --repo-path <p>`, then start and record the session
   ("Cloud-first runs"). An Initiative session passes its own number. On `refused` or an error,
   relay it and end: the Epic stays `relaunch_ready` (`cloud-status`) for any later run.

- **Cleanup:** `merge-pr`, `close-epic` and `prune-stale` release a closed unit's worktrees as
  on a laptop: a long run's merged trees (`node_modules` included) fill the disk. `prune-stale`
  also prunes the unused Docker build cache. Stack teardown keeps its data dir (`skipped: "cloud"`).
- **e2e:** with no cloud e2e profile in the repo's cloud setup, ask the operator whether to
  make the e2e-test Task local ("Cloud-first runs").
- **e2e in a cloud session:** the e2e images must trust the agent-proxy CA. Use the repo's
  committed opt-in for it (as its pre-PR check does); a missing one is a repo gap to report,
  never a local patch. Never attest a run on an uncommitted tree; brief a cloud e2e run with this.
- **Pushed work survives** a dead session (`agents/development.md`, "Working in the repo").

## CI in a cloud run

A cloud session never uses the repo's runners. Set `attestable: "cloud"` on a suite
(`references/operations.md`, "Local-CI attestation"). It covers every PR the session opens into
a base with such a suite: the epic → `main` (or `initiative-*`) PR, a `land-epic` PR and a
parentless issue's PR into `main`. Task PRs into `epic-<n>` run no full suites.

`close-epic` and `open-dev-pr` put `<!-- sdlc:ci-local -->` on the PR body's last line (never on
a PR into a guarded `pipeline.releaseBranch`: that PR runs the repo's own CI) and add
the label `ci:local` for visibility (`open-dev-pr` returns `ci_local: true`). The proxy then
appends its footer, so the repo's PR jobs skip when the body ends with the marker **or**
contains the marker directly followed by the footer's opening
(`<marker>\n\n---\n_Generated by [Claude Code](https://claude.ai/code`). The body is in the
`opened` and `synchronize` payloads; a label added after creation is not. Never a bare
`contains` of the marker: a PR body that quotes it would skip every suite.

**Epic PR:**

1. Before the second `close-epic` call, wait until no dev lane is in flight (full IT next to
   dev lanes exhausts the VM).
2. In the epic worktree, run the epic PR's level command (`check-level --head epic-<n> --base
   <base>`). With no level, run the repo's pre-PR command with its full integration scope
   (`pipeline.prePr.command` and the repo's IT flag).
3. `record-local-ci --pr <pr> --suite <suite> --sha <head>` for each suite that passed, then
   call `close-epic` again.

**Task PR with `ci_local`:** after `pr-review` records clean and before `merge-pr`, in the
unit's worktree at the final head, run the PR's level command (`pr-checks <pr>` →
`check_level`; with no level, the pre-PR command with the IT flag), then
`record-local-ci` each suite `pr-checks <pr>` lists as `missing`. Run one such IT at a time
(the serial merge train); a failure is rework, as a failing check would be.

## GitHub access in the cloud

- **Proxy:** the session reaches api.github.com only through Anthropic's GitHub proxy. It
  rejects GraphQL (403), so `gh issue …` and `gh pr …` fail; `gh api` REST passes.
- **Client:** the control plane uses REST on both sides. Marking a PR ready and review threads
  have no REST endpoint: the cloud uses the proxy's `ccr` routes, the laptop GraphQL.
  `show-config` → `github_api` reports the client.
- **Field ids:** REST maps each `projectFields` id to `GET orgs/<org>/issue-fields` and writes
  options by name. A missing field or option is an error.
- **Footer:** the proxy appends `_Generated by [Claude Code](…)_` to comments and PR bodies. The
  control plane strips it on read.
- **Review threads:** ids read `ccr:<pr>:<comment-id>`; pass them to `resolve-thread` unchanged.
- **Branch deletes:** the proxy refuses them. Enable the repo's auto-delete of head branches;
  the control plane then leaves merged heads to GitHub.
- **Draft PRs:** `open-dev-pr` recovers a draft create the proxy answers with no body. Relay a
  `draft_warning`: the PR must be a draft before review.
- **Hand-run `gh`:** read with `gh api` GETs, never `gh issue view` / `gh pr view`. Write only
  through `python3 "$SDLC"`. A delegation prompt says exactly "read GitHub with `gh api` GETs;
  write only through `python3 "$SDLC"` commands"; never "GETs only".
- **Token:** the SessionStart hook sets `GH_TOKEN` / `GITHUB_TOKEN` from `tokenEnv`.
- **SSH key:** set it with `core.sshCommand`, never a host alias or `insteadOf` on `origin`.

## Human channel

`pipeline.humanChannel` (`show-config` → `human_channel`) decides where the operator answers.
`"github"` (default): `mark-needs-human` and gate PRs on GitHub. `"session"`: ask in this
session with `AskUserQuestion`. Never use `PushNotification` or `ScheduleWakeup`.

- **Ask about:** a `needs-human` handback, the valve's sixth bounce, an open gate, `escalate:
  true` from `nudge-cloud-epic`, and an epic close when `pipeline.epicClose.auto` is off.
- **First** dispatch every runnable unit the lane caps allow; then ask. Batch up to 4 questions.
- **A question:** the agent's exact question and options, one line of context (unit, stage,
  what it blocks), and the option "Decide later on GitHub".
- **The answer:** `record-operator-answer <n> --question "<gist>" --answer "<answer>"`, then
  resume or re-delegate the owning stage with the answer verbatim. A valve trip answered "keep
  going" gets one more context-reset round.
- **"Decide later on GitHub":** `mark-needs-human <n> --reason "<the question>"` and park.
- **Stage agents never ask the operator**; they return questions in their handback.
- **Never ask before a local command.** A cloud session runs in a disposable container. Run
  builds, tests, installs, Docker and edits or commits in the unit's worktree without asking.
  Outward-facing actions (deploys, infra applies, vendor calls, merges) keep their own rules.
  Without the profile below the container still prompts; ask the operator to install it.

## Cloud permission profile

A cloud run must not prompt for local work. The cloud environment's setup script installs the
profile into the container's `~/.claude/settings.json` before the session starts. Settings a
hook writes mid-session are not proven to apply, so the plugin does not write them. The profile
is cloud-only: never add it to the driven repo's `.claude/settings.json`, which the laptop reads too.

```json
{ "permissions": {
    "allow": ["Bash", "Read", "Edit(//tmp/**)", "Write(//tmp/**)",
              "mcp__claude-code-remote__send_message", "mcp__claude-code-remote__get_session",
              "mcp__claude-code-remote__list_sessions", "mcp__claude-code-remote__list_events",
              "mcp__claude-code-remote__create_session", "SendMessage", "ListAgents",
              "Bash(git push origin issue-*)", "Bash(git push -u origin issue-*)",
              "Bash(git push origin HEAD:issue-*)",
              "Read(//root/.claude/plugins/**)",
              "Artifact", "mcp__claude-artifacts__publish_files", "mcp__claude-artifacts__get_artifact"],
    "ask": ["Bash(gh workflow run *)", "Bash(tofu apply *)", "Bash(terraform apply *)",
            "Bash(gcloud *)", "Bash(vercel *)"] } }
```

- `ask` beats `allow`, so deploys, infra applies and vendor CLIs still prompt. Add the driven
  repo's own outward-facing commands to `ask`.
- The Bash guard still denies hand-run merges, GitHub mutations and force-push.
- Edits in the repo checkout follow the session's permission mode, as before.
- Merge the profile into an existing `~/.claude/settings.json` (e.g. `jq -s '.[0] * .[1]'`);
  never overwrite it.
- `create_session` is allowed for one use: a unit this run launches (`launch-cloud-epic` said so).
  Never start any other session. Archiving a session or changing an environment keeps prompting.
- Auto mode ignores the bare `Bash` rule, so the narrow push rules matter. Run a Task-branch push
  as its own command (`git push origin issue-<n>`), never chained after `git add` / `git commit`.

## Initiative → cloud Epics

With `pipeline.placement.initiativeEpics: "cloud"` (or the profile's `placement: "cloud"`), an
Initiative run, on the laptop or in the cloud, keeps the Initiative's own work and gives each
Epic its own cloud session. With `"local"`, a cloud Initiative run drives its Epics inline.

- `next-action <initiative>` returns `launch-cloud-epics` (`epics`). For each, run
  `launch-cloud-epic <epic> --repo-path <p>`: it places the Epic and, on a laptop, starts
  `claude --cloud "/sdlc:run <epic>"` on a pseudo-terminal and posts the session marker (in a
  cloud session: "Cloud-first runs"). Then call `next-action <initiative>` again.
- **Launchable:** open, not legacy, not blocked, no live session, footprint disjoint from every
  live cloud Epic's (unknown footprints never count as disjoint;
  `pipeline.placement.softOverlapPaths` never overlap), within `parallelism.cloudSessions`
  (default 3). An ended Epic relaunches once its recorded `waits=` clears: the waited Epic
  closed (`waiting-epic`), or a waited unit closed, changed state, got a comment, or had its
  gate PR merged, reviewed or pushed. An end marker with no waits waits for new GitHub activity.
  `--relaunch` overrides, and skips the overlap check against Epics whose session ended;
  `next-action`'s `cloud.relaunch` lists ready ones.
- **`--allow-overlap`** skips the footprint checks (marker `overlap=1`). Operator's word only.
- **A session not started by `launch-cloud-epic`:** `record-cloud-session <n> --self` from
  inside it, or `--session <url|session_…>` from outside (adds the cloud label, posts the launch
  marker with `manual=1`). `<n>` is an Epic or an Initiative.
- **Idempotent:** a live session is never relaunched (`already_running`). `ok: false` with
  `output_tail`: no session id printed; relay the tail.
- **`none`** names each Epic's cloud state. In the cloud, continue with "The coordinator". On a
  laptop, report and end; re-run `/sdlc:run <initiative>`
  to launch newly runnable Epics and, once all close, to close the Initiative
  (`references/initiatives.md`, "Closing an Initiative").
- **Optional watch** (laptop only; offer once at the end): a `Monitor` on
  `until python3 "$SDLC" cloud-status <initiative> | grep -q '"attention": true'; do sleep 600; done`.
  When it fires, re-run `next-action <initiative>` and act on `cloud-status`.

### The coordinator

A cloud Initiative session with cloud Epics stays live until its Initiative closes. It never
runs an Epic's stage, claims its units, or repeats an Epic's questions: each Epic session asks
its own operator questions, in its own session.

Run `coordinate-epics <initiative> --repo-path <p>` after launching, on every message from an Epic
session, and on every timer check. Then act on what it returns:

| Field | Do |
|---|---|
| `launch` | `launch-cloud-epic <epic> --repo-path <p>` for each, start and record it ("Cloud-first runs"). It covers restarts: an Epic whose session ended or handed over comes back here |
| `nudge` | Send `message` to `session` with `send_message`. Send nothing else |
| `remind` | One line each to the operator: the Epic, inactive since when (their time zone), `url`. Never state or guess its question |
| `all_closed` | Close the Initiative (`references/initiatives.md`, "Closing an Initiative"), then `end-cloud-session <initiative> --outcome closed` |

- Nothing returned: end the turn with no report. The command already records each nudge and
  reminder, so a quiet spell yields one of each, never a stream.
- **Timer:** once, after the first launch, schedule a recurring check every 30 minutes that
  runs this pass in this session (`CronCreate`). An idle session's VM may pause and miss it, so
  the Epic sessions' messages are the main signal. No such tool: say so once and rely on them.
- A session is inactive after `placement.stallMinutes`, one that waits for the operator included.

### Markers

Written on the Epic's issue (an Initiative's, for its own session) only by these commands:

- `<!-- sdlc:cloud-session id=<session_…> url=<url> launched=<iso> [overlap=1] [manual=1]
  [heartbeat=<iso> state=working|asking|waiting] -->`: `launch-cloud-epic` / `record-cloud-session`;
  `cloud-heartbeat`, `start-stage` and `transition` refresh `heartbeat` / `state` (at most every
  5 minutes, never failing the step).
- `<!-- sdlc:cloud-session-nudge id=… n=<k> at=<iso> [kind=remind] -->`: `nudge-cloud-epic`,
  `coordinate-epics` (`kind=remind`: the operator was reminded).
- `<!-- sdlc:cloud-session-end id=… outcome=<outcome> ended=<iso> [waits=<n>,…] -->`: `end-cloud-session`.

A session is live from its launch marker until an end marker. Markers never count as activity.

### Status and stalls

```bash
python3 "$SDLC" cloud-status <initiative|epic> [--repo-path <p>]   # read-only, any placement
python3 "$SDLC" nudge-cloud-epic <epic>
```

- `cloud-status` reports per cloud Epic: `session`, children `by_stage` / `by_status`,
  `open_prs`, `gates_pending`, `needs_human`, `last_activity`, `idle_minutes`, `stalled`,
  `end_marker`, `nudges_since_activity`, `escalate`, `waits`, `relaunch_ready` (run
  `launch-cloud-epic <epic>`). An Initiative adds `launchable`, `waiting`, `all_closed`,
  `attention`.
- `stalled`: live session, open Epic, idle ≥ `pipeline.placement.stallMinutes` (default 90), or
  that × `askingStallFactor` (default 6) while `asking` or `waiting`. Read a stalled Epic's run log first;
  end-mark a dead session.
- An Initiative's own session is in `cloud-status <initiative>` → `session`.
- `nudge-cloud-epic <epic>` (laptop only) sends `continue: /sdlc:run <epic>` to the session. After two
  nudges with no activity it returns `escalate: true`: ask the operator with the session url.
  On "abandon": `end-cloud-session <epic> --outcome abandoned`, then `launch-cloud-epic <epic>
  --relaunch` for a fresh session.

## Status board

With `pipeline.artifacts.enabled`, every session (local or cloud) keeps a live artifact page per
Initiative and Epic it drives, plus one index of every running one. The page shows, in plain
words: a one-line summary, done/running/waiting/queued counts, what waits on the operator, each
running unit (what it is, what it is doing, its PR, its mockups), grouped by Epic on an
Initiative board, and blockers. Queued work is a count, never a row. The board is read-only: the
operator still answers in the session (`humanChannel`).

**Publish** at run start, when a gate opens or passes, when `needs-human` is raised or cleared,
when a unit starts or leaves a stage, at epic close, and at session hand-over or end. Publish
the index at session start, hand-over and end.

**Approval.** `pipeline.artifacts.enabled` is the operator's approval for every board publish.
Never ask before one. The board is read-only, so it needs no wake or watch: when a publish
reports `mint_needs_approval` or "Not watching", take no action and never ask about it.

**Tools.** Hosts differ. Use the first one this session has; load deferred tools with
`ToolSearch` (`select:Artifact` or `select:mcp__claude-artifacts__publish_files,mcp__claude-artifacts__get_artifact`)
before deciding they are missing:
- `Artifact`: publish by `file_path`; give `icon` `chart` on the first publish only; update
  by the same `file_path` or the recorded url.
- `mcp__claude-artifacts__publish_files` with `get_artifact` (step 2).
Only when neither exists, skip the board and say so once in the Step 4 report; never block.

1. `status-board <n> --out <scratchpad>/sdlc-board/<n>` writes `index.html` and the running
   units' mockups and returns `files` (`as`, `path`), `title` and `artifact_url`. Pass the
   session scratchpad when it has one: the publish tools refuse other folders. View the files
   (the page and the images) before publishing them.
2. No `artifact_url`: publish the files with `title` and `icon` `chart`, no slug. Else update
   it: with `publish_files`, `get_artifact` on the url for the live version, then
   `publish_files` with that slug, `base_version` = the live version, `mode` `replace`, and `files`.
3. `set-artifact <n> --url <url> --run-id <run-id>` records the url, publish time, session,
   run and the unit tree's state in the issue body. `next-action` returns `board_due` with
   these commands until this run records one, and again whenever a unit changes stage or
   status after it: the publish never depends on remembering this section.
4. `status-board --index` does the same for the index (`pipeline.artifacts.indexUrl`). Unset:
   create it and ask the operator once to set `indexUrl`.

Each publish rebuilds the whole page from GitHub, so parallel sessions never lose each other's
update. A conflict (the base version is no longer live): `get_artifact` again and publish the
same files. Never use `edit_version`, `publish_version` or the `db_*` tools for the board. The
`watch` / `read_comments` tools are the later answer path; do not use them yet.
`enabled: false` returns `skip: true`; publish nothing.
