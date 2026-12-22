"""Subprocess tests for the plugin hooks: each hook gets JSON on stdin, as Claude Code sends it."""
import json
import os
import subprocess
import sys
import tempfile
import time

import pytest

HOOKS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _git_repo(path, config=None):
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    if config is not None:
        (path / "sdlc-pipeline.config.json").write_text(json.dumps(config))
    return str(path)


@pytest.fixture
def sdlc_repo(tmp_path):
    return _git_repo(tmp_path / "driven", {"repo": "o/r", "docRoot": "docs/sdlc"})


@pytest.fixture
def plain_repo(tmp_path):
    return _git_repo(tmp_path / "plain")


# Hook state (fan-out slots, metrics) never lands in the developer's real plugin data dir.
DATA_DIR = tempfile.mkdtemp(prefix="sdlc-hook-data-")
FAKE_GH_DIR = os.path.join(DATA_DIR, "fake-gh")
os.makedirs(FAKE_GH_DIR, exist_ok=True)
with open(os.path.join(FAKE_GH_DIR, "gh"), "w") as _f:
    _f.write('#!/bin/sh\n[ -n "$FAKE_GH_LOGGED_IN" ] && [ "$1 $2" = "auth token" ] && exit 0\nexit 1\n')
os.chmod(os.path.join(FAKE_GH_DIR, "gh"), 0o755)


def run_hook(name, payload, env=None):
    full_env = {k: v for k, v in os.environ.items()
                if k not in ("GITHUB_TOKEN", "GH_TOKEN", "CLAUDE_ENV_FILE", "SDLC_CONFIG",
                             "SDLC_RUNS_DIR", "SDLC_PLACEMENT", "CLAUDE_CODE_REMOTE")}
    full_env["CLAUDE_PLUGIN_DATA"] = DATA_DIR
    # A stub `gh` with no stored login, so the host's own gh login never leaks into a hook.
    full_env["PATH"] = FAKE_GH_DIR + os.pathsep + full_env.get("PATH", "")
    full_env["GH_CONFIG_DIR"] = FAKE_GH_DIR  # no hosts.yml: no stored login
    full_env.update(env or {})
    proc = subprocess.run([sys.executable, os.path.join(HOOKS, name)], input=json.dumps(payload),
                          capture_output=True, text=True, env=full_env, timeout=10)
    return proc


def guard(command, cwd, agent_type=None, session=None, runs=None):
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "tool_use_id": "t1",
               "cwd": cwd}
    if session:
        payload["session_id"] = session
    if agent_type:
        payload.update(agent_id="a1", agent_type=agent_type)
    proc = run_hook("bash_guard.py", payload, env={"SDLC_RUNS_DIR": str(runs)} if runs else None)
    assert proc.returncode == 0, proc.stderr
    if not proc.stdout.strip():
        return None
    out = json.loads(proc.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "PreToolUse" and out["permissionDecision"] == "deny"
    return out["permissionDecisionReason"]


DENIED = [
    "gh api graphql -f query='{ viewer { login } }'",
    "GITHUB_TOKEN=$(cat ~/.t) gh api graphql -f query=@q.graphql",
    "gh issue create --title x --body y",
    "gh -R o/r issue create --title x --body y --label bug",
    "rtk gh issue create --title x",
    "gh api graphql -f query='mutation { resolveReviewThread(input:{threadId:\"T\"}) { thread { id } } }'",
    "gh api graphql -f query='mutation { addPullRequestReviewThreadReply(input:{}) { comment { id } } }'",
    "gh issue edit 5 --add-label foo",
    "gh issue close 5",
    "gh issue reopen 5",
    "gh pr create --draft --title x --body y",
    "gh pr merge 12 --squash",
    "gh pr ready 12",
    "gh pr close 12",
    "gh api -X PATCH repos/o/r/issues/5 -f state=closed",
    "gh api repos/o/r/issues/5 --method=DELETE",
    "gh api -XPOST repos/o/r/issues",
    "git worktree add /tmp/sdlc-dev-5 -b issue-5",
    "git -C /repo worktree add /tmp/x issue-5",
    "git push --force origin issue-5",
    "git push -f",
    "git push --force-with-lease origin issue-5",
    "git push origin +issue-5",
    "git rebase origin/main",
    "git pull --rebase",
    "cd /tmp/sdlc-dev-5 && git rebase -i HEAD~2",
    "git status; gh pr merge 3",
    "echo ok | gh issue close 4",
    "rtk git rebase main",
    "git status\ngh pr merge 3",
    "echo $(gh pr merge 3)",
    # bypasses: implicit POST, gh aliases, quoted/backtick substitution, shell keywords, sh -c
    "gh api repos/o/r/issues -f title=x -f body=y",
    "gh api repos/o/r/issues --input issue.json",
    "gh issue new --title x",
    "gh pr new --title x",
    'URL="$(gh pr create --title x --body y)"',
    "echo `gh pr merge 3`",
    "if true; then gh pr merge 3; fi",
    "{ gh pr merge 3; }",
    "timeout 60 gh pr merge 3",
    "bash -c 'gh pr merge 3'",
    "eval 'git rebase main'",
    # wrapper options that take a value
    "sudo -u deploy gh pr merge 3",
    "sudo -E -u deploy git rebase main",
    "sudo -Eu deploy gh pr merge 3",
    "sudo --user deploy gh issue close 4",
    "echo 3 | xargs gh pr merge",
    "xargs -n 1 -P 4 gh pr merge < prs.txt",
    "xargs -I {} gh pr merge {} < prs.txt",
    "timeout -s KILL 60 gh pr merge 3",
    "timeout --signal=KILL 60 gh pr merge 3",
    "timeout -k 5 --signal KILL 60 git rebase main",
    "env -u GH_HOST gh pr merge 3",
]

ALLOWED = [
    'python3 "$SDLC" merge-pr 12 --issue 5',
    'python3 "$SDLC" merge-gate 40 --issue 5 --stage product --operator-confirmed',
    'python3 "$SDLC" mark-feedback-addressed 5',
    'python3 "$SDLC" open-dev-pr 5 --title t --body "gh pr merge 5 && git rebase main" --summary s',
    'python3 /x/scripts/sdlc_next.py handoff-to-pr-review 5 --pr 9 --summary "use gh api graphql"',
    "gh issue view 5 --comments",
    "gh issue comment 5 --body 'gh issue close 5'",
    "gh pr view 12 --json files",
    "gh pr diff 12",
    "gh api repos/o/r/pulls/12/comments",
    "gh api -X GET repos/o/r/issues",
    "git fetch origin && git diff origin/main...HEAD --stat",
    "git push origin issue-5",
    "git push -u origin issue-5",
    "git worktree add --detach /tmp/sdlc-review-5 origin/issue-5",
    "git worktree remove --force /tmp/sdlc-review-5",
    "git log --grep 'git rebase'",
    "echo 'git rebase main'",
    "# git rebase main\ngit status",
    "cat <<'EOF' > notes.md\ngh pr merge 3\ngit rebase main\nEOF\nwc -c notes.md",
    'git commit -m "never git rebase or gh pr merge by hand"',
    "gh api -X GET search/issues -f q=x",
    "gh run view 7 --log-failed",
    "git commit -m \"$(cat <<'EOF'\nfix: x\n\nnever gh pr merge\nEOF\n)\"",
    "gh issue comment 5 --body 'run `gh pr merge 5` yourself'",
    'gh issue comment 5 --body "ran \\`gh pr view\\`"',
    "N=$((1 + 2)); echo \"$N\"",
    "sudo -u deploy ls /srv",
    "xargs -n 1 echo gh pr merge < prs.txt",
    "timeout -s KILL 60 git status",
]


@pytest.fixture
def live(tmp_path):
    """Guard kwargs for a main thread whose session drives a run (a fresh run-state file)."""
    _run_state(tmp_path / "runs", "sess")
    return {"session": "sess", "runs": tmp_path / "runs"}


@pytest.mark.parametrize("command", DENIED)
def test_guard_denies(sdlc_repo, live, command):
    reason = guard(command, sdlc_repo, **live)
    assert reason and reason.startswith("sdlc guard: ")


@pytest.mark.parametrize("command", ALLOWED)
def test_guard_allows(sdlc_repo, command):
    assert guard(command, sdlc_repo) is None


def test_guard_reason_names_control_plane_command(sdlc_repo):
    assert "merge-pr" in guard("gh pr merge 3", sdlc_repo)
    assert "merge-design-pr" in guard("gh pr merge 3", sdlc_repo)
    reason = guard("gh pr merge 3", sdlc_repo)
    assert "merge-gate" in reason and "--operator-confirmed" in reason
    assert "operator explicitly said" in reason
    assert "open-design-pr" in guard("gh pr create --base x", sdlc_repo)
    assert "create-issue" in guard("gh issue create -t x", sdlc_repo)
    assert "set-stage" in guard("gh issue edit 5 --add-label bug", sdlc_repo)
    assert 'python3 "$SDLC" edit-issue <n> [--title T] [--body-file F] [--add-label L] [--remove-label L]' \
        in guard("gh issue edit 5 --body-file b.md", sdlc_repo)
    assert "place <n> --where" in guard("gh issue edit 5 --add-label sdlc:cloud", sdlc_repo)
    assert "resolve-thread" in guard("gh api graphql -f query='mutation { resolveReviewThread }'", sdlc_repo)
    assert "start-stage" in guard("git worktree add /tmp/x", sdlc_repo)
    assert "review-worktree-add" in guard("git worktree add /tmp/x", sdlc_repo)
    assert "sync-branch" in guard("git rebase main", sdlc_repo)


# --- the main thread is guarded only while it drives a run -------------------------------

MAIN_THREAD_WRITES = [
    "gh api graphql -f query='mutation { resolveReviewThread(input:{threadId:\"T\"}) { thread { id } } }'",
    "gh api -X PATCH repos/o/r/issues/5 -f state=closed",
    "gh issue edit 5 --add-label foo",
    "gh pr merge 12 --squash",
    "git worktree add /tmp/x -b issue-5",
    "git push --force origin issue-5",
    "git rebase origin/main",
]
OTHER_SESSION = "another-session"


@pytest.mark.parametrize("command", MAIN_THREAD_WRITES)
def test_main_thread_without_a_run_is_not_guarded(tmp_path, sdlc_repo, command):
    runs = tmp_path / "runs"
    assert guard(command, sdlc_repo, session="sess", runs=runs) is None  # no state dir at all
    _run_state(runs, OTHER_SESSION)  # another session's run does not count
    assert guard(command, sdlc_repo, session="sess", runs=runs) is None


@pytest.mark.parametrize("command", MAIN_THREAD_WRITES)
def test_main_thread_with_a_live_run_is_guarded(sdlc_repo, live, command):
    assert "sdlc guard: " in guard(command, sdlc_repo, **live)


def test_main_thread_with_a_live_run_may_run_place(sdlc_repo, live):
    assert guard(CP + "place 9 --where cloud --repo-path /r", sdlc_repo, **live) is None
    # Positive control: the hand-run label edit it replaces stays denied.
    assert "sdlc guard: " in guard("gh issue edit 9 --add-label sdlc:cloud", sdlc_repo, **live)


@pytest.mark.parametrize("command", MAIN_THREAD_WRITES)
@pytest.mark.parametrize("live_run", [False, True])
def test_stage_agents_are_guarded_with_or_without_a_run(tmp_path, sdlc_repo, command, live_run):
    if live_run:
        _run_state(tmp_path / "runs", "sess")
    for agent in ("sdlc:development", "sdlc:pr-review", "sdlc:lld"):
        assert "sdlc guard: " in guard(command, sdlc_repo, agent, session="sess",
                                       runs=tmp_path / "runs")


def test_stage_agent_role_limits_apply_without_a_run(tmp_path, sdlc_repo):
    kw = {"session": "sess", "runs": tmp_path / "runs"}
    assert "orchestrator" in guard(CP + "set-stage 5 --stage development", sdlc_repo,
                                   "sdlc:development", **kw)
    assert "read-only on the branch" in guard("git commit -am fix", sdlc_repo, "sdlc:pr-review", **kw)
    assert guard(CP + "open-dev-pr 5 --title t --body b --summary s", sdlc_repo,
                 "sdlc:development", **kw) is None
    # the main thread with no run keeps every command too
    assert guard(CP + "set-stage 5 --stage development", sdlc_repo, **kw) is None


def test_a_run_state_nothing_has_touched_for_a_day_is_not_live(tmp_path, sdlc_repo):
    # Nothing deletes a state file when its run ends; a stale one must not guard the session forever.
    runs = tmp_path / "runs"
    _run_state(runs, "sess")
    kw = {"session": "sess", "runs": runs}
    assert "sdlc guard: " in guard("gh pr merge 3", sdlc_repo, **kw)
    old = time.time() - 24 * 3600
    os.utime(runs / "epic-9.json", (old, old))
    assert guard("gh pr merge 3", sdlc_repo, **kw) is None
    os.utime(runs / "epic-9.json", (time.time() - 7 * 3600,) * 2)  # a long stage agent, still live
    assert "sdlc guard: " in guard("gh pr merge 3", sdlc_repo, **kw)


def test_main_thread_operator_pr_with_an_explicit_non_pipeline_head_is_allowed(sdlc_repo, live):
    # An operator-directed docs/config PR during a live run needs no `!` escape.
    assert guard("gh pr create --head chore/agents --title t --body b", sdlc_repo, **live) is None
    assert guard("gh pr create -H o:docs/x --title t --body b", sdlc_repo, **live) is None
    for cmd in ("gh pr create --title t --body b",           # head not named
                "gh pr create --head issue-5 --title t",       # a pipeline branch
                "gh pr create --head=o:epic-9 --title t"):
        assert "sdlc guard: " in guard(cmd, sdlc_repo, **live)
    # never for a stage agent
    assert "sdlc guard: " in guard("gh pr create --head chore/x --title t", sdlc_repo,
                                   "sdlc:development")


def test_main_thread_may_merge_an_operator_pr_by_its_non_pipeline_branch(sdlc_repo, live):
    assert guard("gh pr merge chore/sdlc-v0315 --squash", sdlc_repo, **live) is None
    assert guard("gh -R o/r pr merge --squash -t x docs/y", sdlc_repo, **live) is None
    for cmd in ("gh pr merge 12 --squash",                      # a PR number
                "gh pr merge issue-12 --squash",                 # a pipeline branch
                "gh pr merge epic-3",
                "gh pr merge https://github.com/o/r/pull/12",    # a URL
                "gh pr merge --squash",                          # no target
                "gh pr merge",
                "xargs -I {} gh pr merge {} < prs.txt"):
        reason = guard(cmd, sdlc_repo, **live)
        assert "sdlc guard: " in reason and "gh pr merge <branch>" in reason
    # never for a stage agent
    assert "sdlc guard: " in guard("gh pr merge chore/sdlc-v0315 --squash", sdlc_repo,
                                   "sdlc:development")


def test_custom_branch_prefixes_count_as_pipeline_branches(tmp_path):
    cwd = _git_repo(tmp_path / "pfx", {"repo": "o/r", "guard": {"mainThread": "always"},
                                       "pipeline": {"branches": {"issuePrefix": "sdlc-i-"}}})
    assert "sdlc guard: " in guard("gh pr create --head sdlc-i-5 --title t", cwd)
    assert guard("gh pr create --head issue-5 --title t", cwd) is None


def test_initiative_branches_are_pipeline_branches_on_the_main_thread(initiative_repo, live):
    """Regression (initiative branch, v0.3.17): with `initiativeProfiles` configured, a
    hand-run PR or merge of `initiative-<n>` is denied like `epic-<n>`; its control-plane
    commands pass."""
    sdlc_repo = initiative_repo
    for cmd in ("gh pr merge initiative-1994 --squash", "gh pr create --head initiative-1994 -t t"):
        reason = guard(cmd, sdlc_repo, **live)
        assert "sdlc guard: " in reason
    assert "merge-initiative-pr" in guard("gh pr merge initiative-1994", sdlc_repo, **live)
    for cmd in ('python3 "$SDLC" open-initiative-pr 1994 --repo-path .',
                'python3 "$SDLC" merge-initiative-pr 1994',
                'python3 "$SDLC" sync-branch 1994 --unit initiative',
                'python3 "$SDLC" initiative-profile 2011'):
        assert guard(cmd, sdlc_repo, **live) is None
    # positive control: an operator branch that merely contains the word still passes
    assert guard("gh pr merge chore/initiative-docs --squash", sdlc_repo, **live) is None


def test_initiative_commands_are_the_orchestrators_but_any_agent_may_read_the_profile(sdlc_repo):
    for cmd in ('python3 "$SDLC" open-initiative-pr 1994', 'python3 "$SDLC" merge-initiative-pr 1994'):
        assert "orchestrator" in guard(cmd, sdlc_repo, "sdlc:development")
    for agent in ("sdlc:lld", "sdlc:design-review", "sdlc:development"):
        assert guard('python3 "$SDLC" initiative-profile 2011', sdlc_repo, agent) is None


def test_a_custom_initiative_prefix_counts_as_a_pipeline_branch(tmp_path):
    cwd = _git_repo(tmp_path / "ipfx", {"repo": "o/r", "guard": {"mainThread": "always"},
                                        "pipeline": {"branches": {"initiativePrefix": "init-"},
                                                     "initiativeProfiles": [
                                                         {"match": {"label": "x"}, "branch": True}]}})
    assert "sdlc guard: " in guard("gh pr merge init-7", cwd)
    assert guard("gh pr create --head initiative-7 --title t", cwd) is None


def test_without_initiative_profiles_an_initiative_branch_is_still_a_pipeline_branch(tmp_path):
    """v0.4.5: every Initiative owns `initiative-<n>` by default, so it is guarded with no
    `initiativeProfiles`; an operator branch still passes (positive control)."""
    cwd = _git_repo(tmp_path / "noprof", {"repo": "o/r", "guard": {"mainThread": "always"}})
    assert "sdlc guard: " in guard("gh pr merge initiative-7 --squash", cwd)
    assert "sdlc guard: " in guard("gh pr merge epic-7 --squash", cwd)
    assert guard("gh pr merge hotfix-7 --squash", cwd) is None


@pytest.mark.parametrize("agent", ["sdlc:development", "sdlc:pr-review", "sdlc:lld"])
@pytest.mark.parametrize("command", ["git stash", "git stash pop", "git -C /tmp/w stash push -m x"])
def test_stage_agents_never_stash(sdlc_repo, agent, command):
    # #1186: one stash stack per repo; #1279's `stash pop` took #1317's WIP.
    assert "stash stack" in guard(command, sdlc_repo, agent)


@pytest.mark.parametrize("agent", ["sdlc:development", "sdlc:pr-review"])
@pytest.mark.parametrize("command", ["docker volume prune -f", "docker system prune -af --volumes",
                                     "docker image prune -a", "docker container prune --filter until=1h",
                                     "docker --context default system prune -af",
                                     "docker -H unix:///x volume prune -f",
                                     "docker --context=default --log-level debug builder prune -af",
                                     "docker -D network prune -f"])
def test_stage_agents_never_prune_the_host(sdlc_repo, agent, command):
    # 2026-10-19: a pr-review agent ran `docker volume prune -f` beside 10 live dev units.
    assert "host-wide" in (guard(command, sdlc_repo, agent) or "")


@pytest.mark.parametrize("command", ["docker volume prune -f --filter label=sdlc.issue=12",
                                     "docker --context default system prune -af "
                                     "--filter label=sdlc.issue=12",
                                     "docker run --rm alpine echo prune",
                                     "docker compose -p sdlc-dev-12 down -v",
                                     "docker ps --filter label=sdlc.issue=12"])
def test_stage_agents_may_clean_their_own_unit(sdlc_repo, command):
    assert guard(command, sdlc_repo, "sdlc:pr-review") is None


def test_an_unknown_session_stays_guarded(sdlc_repo):
    assert "sdlc guard: " in guard("gh pr merge 3", sdlc_repo)


def test_guard_main_thread_always_restores_the_unconditional_guard(tmp_path):
    cwd = _git_repo(tmp_path / "always", {"repo": "o/r", "guard": {"mainThread": "always"}})
    kw = {"session": "sess", "runs": tmp_path / "runs"}
    assert "sdlc guard: " in guard("gh pr merge 3", cwd, **kw)
    cwd = _git_repo(tmp_path / "runlive", {"repo": "o/r", "guard": {"mainThread": "run-live"}})
    assert guard("gh pr merge 3", cwd, **kw) is None


def test_guard_noop_outside_sdlc_repo(plain_repo, tmp_path):
    assert guard("gh pr merge 3", plain_repo) is None
    assert guard("git rebase main", str(tmp_path)) is None


def test_freshness_window_is_configurable(tmp_path):
    # guard.mainThreadFreshnessHours narrows the window; the default stays 8 h.
    runs = tmp_path / "runs"
    _run_state(runs, "sess")
    os.utime(runs / "epic-9.json", (time.time() - 2 * 3600,) * 2)
    kw = {"session": "sess", "runs": runs}
    narrow = _git_repo(tmp_path / "narrow", {"repo": "o/r", "guard": {"mainThreadFreshnessHours": 1}})
    assert guard("gh pr merge 3", narrow, **kw) is None
    default = _git_repo(tmp_path / "default", {"repo": "o/r"})
    assert "sdlc guard: " in guard("gh pr merge 3", default, **kw)
    # Positive control: a garbage value falls back to the default rather than unguarding.
    junk = _git_repo(tmp_path / "junk", {"repo": "o/r", "guard": {"mainThreadFreshnessHours": "x"}})
    assert "sdlc guard: " in guard("gh pr merge 3", junk, **kw)


def _guard_stderr(command, cwd, session, runs):
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "tool_use_id": "t1",
               "cwd": cwd, "session_id": session}
    proc = run_hook("bash_guard.py", payload, env={"SDLC_RUNS_DIR": str(runs)})
    assert proc.returncode == 0
    return proc.stdout, proc.stderr


def test_an_unguarded_main_thread_logs_one_stderr_line(tmp_path, sdlc_repo):
    runs = tmp_path / "runs"
    out, err = _guard_stderr("gh pr merge 3", sdlc_repo, "sess", runs)  # no run-state at all
    assert out == "" and err.count("\n") == 1 and "unguarded" in err and "--run-id" in err
    # Positive control: a guarded session says nothing on stderr.
    _run_state(runs, "sess")
    out, err = _guard_stderr("gh pr merge 3", sdlc_repo, "sess", runs)
    assert "deny" in out and err == ""


def test_sync_branch_denial_tells_the_agent_to_stop_and_report(sdlc_repo):
    reason = guard(CP + "sync-branch 5", sdlc_repo, "sdlc:development")
    assert "orchestrator" in reason and "SDLC-RESULT" in reason and "`blocked`" in reason
    assert "git merge origin/<base>" in reason and "sync-branch <n>" in reason
    # Positive control: another orchestrator-only command keeps the generic reason.
    generic = guard(CP + "set-stage 5 --stage development", sdlc_repo, "sdlc:development")
    assert "orchestrator" in generic and "`blocked`" not in generic


def _guard_env(command, cwd, env=None):
    return run_hook("bash_guard.py", {"tool_name": "Bash", "tool_input": {"command": command},
                                      "cwd": cwd}, env=env).stdout


def test_guard_finds_config_like_the_script(tmp_path, plain_repo):
    # Walk-up from a non-git cwd, as sdlc_next.py's _find_config does.
    root = tmp_path / "cfgroot"
    (root / ".config").mkdir(parents=True)
    (root / ".config" / "sdlc-pipeline.config.json").write_text("{}")
    (root / "a" / "b").mkdir(parents=True)
    assert "deny" in _guard_env("gh pr merge 3", str(root / "a" / "b"))
    # $SDLC_CONFIG wins over the cwd; a missing one is a no-op.
    config = root / ".config" / "sdlc-pipeline.config.json"
    assert "deny" in _guard_env("gh pr merge 3", plain_repo, {"SDLC_CONFIG": str(config)})
    assert _guard_env("gh pr merge 3", plain_repo, {"SDLC_CONFIG": str(root / "nope.json")}) == ""


def test_guard_ignores_other_tools(sdlc_repo):
    proc = run_hook("bash_guard.py", {"tool_name": "Read", "tool_input": {"file_path": "x"},
                                      "cwd": sdlc_repo})
    assert proc.returncode == 0 and proc.stdout == ""


def test_guard_fails_open_on_garbage():
    proc = subprocess.run([sys.executable, os.path.join(HOOKS, "bash_guard.py")],
                          input="not json", capture_output=True, text=True, timeout=10)
    assert proc.returncode == 0 and proc.stdout == ""


# --- role allowlist ---------------------------------------------------------------------

CP = 'python3 "$SDLC" '
ROLE_ALLOWED = [
    ("sdlc:development", CP + "open-dev-pr 5 --title t --body b --summary s"),
    ("sdlc:development", CP + "record-local-ci --pr 9 --suite backend --sha a --command c --output o"),
    ("sdlc:development", "python3 /p/scripts/sdlc_next.py handoff-to-pr-review 5 --pr 9 --summary s"),
    ("sdlc:development", 'git commit -m x && git push origin issue-5'),
    ("sdlc:pr-review", CP + "record-pr-review 5 --pr 9 --outcome clean --summary s"),
    ("sdlc:pr-review", "git restore src/a.ts && git status"),
    # The pr-review agent makes its review tree first and releases it last.
    ("sdlc:pr-review", CP + "review-worktree-add 5 --repo-path /r"),
    ("sdlc:pr-review", CP + "release-review-worktree 5"),
    ("sdlc:design-review", CP + "record-design-review 5 --role lld-review --outcome clean --summary s"),
    ("sdlc:design-review", CP + "record-design-review 5 --role arch-review --outcome rework --summary s --same-class-recurrence"),
    ("sdlc:product-review", CP + "record-design-review 5 --role product-review --outcome rework --summary s"),
    ("sdlc:exploratory", CP + "show-config"),
    ("sdlc:initiative-close", CP + "check-initiative-closeable 1"),
    ("sdlc:initiative-close", CP + "record-initiative-verification 1 --summary s"),
    ("sdlc:lld", CP + "lld-section --epic 9 --task 5 --repo-path /w"),
    ("sdlc:product", CP + "show-config"),
    ("sdlc:development", CP + "doc-root 2011"),
    ("sdlc:architecture", CP + "cite docs/a.md --line 3"),
    ("sdlc:architecture", CP + "--help"),
    ("sdlc:lld", "git commit -m 'lld' && git push origin issue-5"),
    ("sdlc:product", CP + "post-comment 5 --role product --body-file /tmp/c.md"),
    ("sdlc:architecture", CP + "post-comment 5 --body-file /tmp/c.md --role=architecture"),
    ("sdlc:lld", CP + "post-comment 5 --role lld --body-file /tmp/c.md"),
    ("sdlc:product", CP + "comment 40 --body-file /tmp/reply.md"),
    # Review roles post their full review; development a rework note (retro 2026-10-09).
    ("sdlc:design-review", CP + "post-comment 5 --role arch-review --body-file /tmp/r.md"),
    ("sdlc:design-review", CP + "post-comment 5 --role=lld-review --body-file /tmp/r.md"),
    ("sdlc:product-review", CP + "post-comment 5 --role product-review --body-file /tmp/r.md"),
    ("sdlc:pr-review", CP + "post-comment 5 --role pr-review --body-file /tmp/r.md"),
    ("sdlc:development", CP + "post-comment 5 --role development --body-file /tmp/n.md"),
    ("sdlc:development", CP + "update-pr-body 9 --body-file /tmp/body.md"),
    # Design/product reviewers read the branch in their own detached review tree.
    ("sdlc:design-review", CP + "review-worktree-add 5 --repo-path /r"),
    ("sdlc:design-review", CP + "release-review-worktree 5"),
    ("sdlc:product-review", CP + "review-worktree-add 5 --repo-path /r"),
    ("sdlc:product-review", CP + "release-review-worktree 5"),
    # Read-only gh stays open; the main thread keeps its own gh.
    ("sdlc:development", "gh run view 123 --log-failed"),
    ("sdlc:development", "gh pr view 9 --comments"),
    ("sdlc:architecture", CP + "comment 40 --body-file /tmp/reply.md"),
    ("sdlc:product", CP + "resolve-thread --thread-id T1 --reply 'applied'"),
    ("sdlc:architecture", CP + "resolve-thread --thread-id T1"),
]
ROLE_DENIED = [
    ("sdlc:lld", CP + "comment 40 --body-file f", "orchestrator"),
    ("sdlc:development", CP + "comment 40 --body-file f", "orchestrator"),
    ("sdlc:lld", CP + "resolve-thread --thread-id T1 --reply r", "orchestrator"),
    ("sdlc:development", CP + "resolve-thread --thread-id T1", "orchestrator"),
    ("sdlc:product", CP + "mark-feedback-addressed 5", "orchestrator"),
    ("sdlc:development", CP + "set-stage 5 --stage pr-review", "orchestrator"),
    ("sdlc:development", CP + "merge-pr 9 --issue 5", "orchestrator"),
    ("sdlc:development", CP + "place 9 --where cloud", "orchestrator"),
    # The human channel and the cloud sessions are the orchestrator's.
    ("sdlc:architecture", CP + "record-operator-answer 5 --question q --answer a", "orchestrator"),
    ("sdlc:product", CP + "approve-gate 5 --by-operator-session", "orchestrator"),
    ("sdlc:product", CP + "request-gate-changes 5 --feedback f", "orchestrator"),
    ("sdlc:development", CP + "launch-cloud-epic 9", "orchestrator"),
    ("sdlc:exploratory", CP + "cloud-status 9", "orchestrator"),
    ("sdlc:development", CP + "nudge-cloud-epic 9", "orchestrator"),
    ("sdlc:development", CP + "end-cloud-session 9 --outcome closed", "orchestrator"),
    ("sdlc:development", 'claude --cloud "/sdlc:run 9"', "orchestrator's"),
    ("sdlc:architecture", 'claude -p "continue: /sdlc:run 9" --cloud session_01', "orchestrator's"),
    ("sdlc:pr-review", "echo $(claude -p hi)", "orchestrator's"),
    ("sdlc:pr-review", CP + "merge-pr 9 --issue 5", "orchestrator"),
    ("sdlc:pr-review", CP + "sync-branch 5", "orchestrator"),
    ("sdlc:exploratory", CP + "record-epic-verification 9 --kind exploratory --summary s",
     "orchestrator"),
    ("sdlc:product", CP + "create-issue --parent 1 --title t --body b", "orchestrator"),
    ("sdlc:architecture", CP + "mark-needs-human 5 --reason r", "orchestrator"),
    ("sdlc:lld", 'SDLC=x; "$SDLC" finish-lld 5 --epic 9 --repo-path /w', "orchestrator"),
    ("sdlc:lld", "python3 -u /p/scripts/sdlc_next.py close-issue 5", "orchestrator"),
    ("sdlc:design-review", CP + "skip-gate 5 --stage architecture --confidence 90 --summary s", "orchestrator"),
    ("sdlc:design-review", CP + "merge-design-pr 40 --issue 5", "orchestrator"),
    ("sdlc:design-review", CP + "open-design-pr 5", "orchestrator"),
    ("sdlc:architecture", CP + "open-design-pr 5", "orchestrator"),
    ("sdlc:lld", CP + "merge-design-pr 40 --issue 5", "orchestrator"),
    ("sdlc:architecture", CP + "merge-gate 40 --issue 5 --stage architecture --operator-confirmed",
     "orchestrator"),
    ("sdlc:product", CP + "merge-gate 40 --issue 5 --stage product --operator-confirmed",
     "orchestrator"),
    ("sdlc:architecture", CP + "mark-feedback-addressed 5", "orchestrator"),
    ("sdlc:product", CP + "mark-feedback-addressed 5", "orchestrator"),
    ("sdlc:architecture", CP + "cut-phase-tasks 9 --repo-path /w", "orchestrator"),
    ("sdlc:pr-review", CP + "claim 5 --role pr-review", "orchestrator"),
    # Only pr-review makes and removes its own review tree.
    ("sdlc:development", CP + "review-worktree-add 5 --repo-path /r", "orchestrator"),
    ("sdlc:development", CP + "release-review-worktree 5", "orchestrator"),
    ("sdlc:development", CP + "prune-stale --dry-run", "orchestrator"),
    ("sdlc:exploratory", "echo $(" + CP + "close-epic 9)", "orchestrator"),
    ("sdlc:initiative-close", CP + "close-initiative 1", "orchestrator"),
    ("sdlc:development", CP + "route 5 --to merge --reason r", "orchestrator"),
    # The 2026-09-23 composites are the orchestrator's: their steps are.
    ("sdlc:product", CP + "advance-standing 5 --from product --to development --reason r",
     "orchestrator"),
    ("sdlc:architecture", CP + "finish-gate-feedback 5 --expect-stage architecture "
                               "--repo-path /w", "orchestrator"),
    ("sdlc:development", CP + "prepare-rework 5", "orchestrator"),
    ("sdlc:development", CP + "next-action 9 --run-id r --sync-epic", "orchestrator"),
    ("sdlc:exploratory", CP + "close-epic 9 --clean-worktree", "orchestrator"),
    ("sdlc:design-review", CP + "waive-gate 5 --stage architecture --summary s", "orchestrator"),
    ("sdlc:product", CP + "post-comment 5 --role architecture --body-file f", "only your own stage"),
    ("sdlc:lld", CP + "post-comment 5 --body-file f", "only your own stage"),
    ("sdlc:design-review", CP + "post-comment 5 --role lld --body-file f", "only your own stage"),
    ("sdlc:design-review", CP + "post-comment 5 --role pr-review --body-file f",
     "only your own stage"),
    ("sdlc:product-review", CP + "post-comment 5 --role arch-review --body-file f",
     "only your own stage"),
    ("sdlc:development", CP + "post-comment 5 --role pr-review --body-file f",
     "only your own stage"),
    ("sdlc:lld", CP + "update-pr-body 9 --body-file f", "orchestrator"),
    ("sdlc:pr-review", CP + "update-pr-body 9 --body-file f", "orchestrator"),
    # Stage agents post through post-comment / comment, never hand-run gh (retro 2026-10-09).
    ("sdlc:development", "gh pr comment 2588 --body-file note.md", "post-comment"),
    ("sdlc:development", "gh -R o/r pr comment 9 -b x", "post-comment"),
    ("sdlc:pr-review", "gh issue comment 5 --body x", "post-comment"),
    ("sdlc:architecture", "gh pr comment 40 --body-file r.md", "comment <pr> --body-file"),
    ("sdlc:development", "gh run rerun 123 --failed", "rerun-checks"),
    ("sdlc:pr-review", "cd /w && gh run rerun --failed 123", "rerun-checks"),
    ("sdlc:pr-review", "git commit -am fix", "read-only on the branch"),
    ("sdlc:pr-review", "git push origin issue-5", "read-only on the branch"),
    ("sdlc:design-review", "git -C /w merge origin/main", "read-only on the branch"),
    ("sdlc:product-review", "git reset --hard HEAD~1", "read-only on the branch"),
    ("sdlc:pr-review", "git checkout -- src/a.ts", "read-only on the branch"),
    # Any branch move or reset, not only --hard / `checkout --` (Fable review 2026-10-27).
    ("sdlc:pr-review", "git checkout issue-5", "read-only on the branch"),
    ("sdlc:design-review", "git -C /w switch epic-9", "read-only on the branch"),
    ("sdlc:product-review", "git reset HEAD~1", "read-only on the branch"),
    ("sdlc:development", CP + "mark-issue-closed 5", "close-issue"),
]


@pytest.mark.parametrize("agent_type,command", ROLE_ALLOWED)
def test_role_allowlist_allows(sdlc_repo, agent_type, command):
    assert guard(command, sdlc_repo, agent_type) is None


@pytest.mark.parametrize("agent_type,command,reason", ROLE_DENIED)
def test_role_allowlist_denies(sdlc_repo, agent_type, command, reason):
    assert reason in guard(command, sdlc_repo, agent_type)


@pytest.mark.parametrize("agent_type", [None, "general-purpose"])
def test_orchestrator_and_other_agents_keep_every_command(sdlc_repo, agent_type):
    assert guard(CP + "set-stage 5 --stage development", sdlc_repo, agent_type) is None
    assert guard(CP + "route 5 --to development --reason r", sdlc_repo, agent_type) is None
    assert guard(CP + "review-worktree-add 5 --repo-path /r", sdlc_repo, agent_type) is None
    assert guard(CP + "prune-stale --repo-path /r", sdlc_repo, agent_type) is None
    assert guard(CP + "update-pr-body 9 --body-file f", sdlc_repo, agent_type) is None
    assert guard("gh run rerun 123 --failed && gh pr comment 9 -b x", sdlc_repo,
                 agent_type) is None
    assert guard("git commit -m x && git reset --hard", sdlc_repo, agent_type) is None


def test_a_run_driving_main_thread_may_finish_a_reviewers_exit_actions(sdlc_repo, live):
    # After a classifier outage the orchestrator records the reported verdict itself.
    assert guard(CP + "record-pr-review 5 --pr 9 --outcome clean --summary s", sdlc_repo,
                 **live) is None
    assert guard(CP + "release-review-worktree 5", sdlc_repo, **live) is None


@pytest.mark.parametrize("command", [
    'claude --cloud "/sdlc:run 9"',
    'claude -p "continue: /sdlc:run 9" --cloud session_01XYZ',
    CP + "launch-cloud-epic 9 --repo-path /r",
    CP + "cloud-status 6",
    CP + "nudge-cloud-epic 9",
    CP + "end-cloud-session 9 --outcome closed",
    CP + "approve-gate 10 --by-operator-session",
    CP + "request-gate-changes 10 --feedback 'drop the export'",
    CP + "record-operator-answer 10 --question 'Q?' --answer 'A'",
])
def test_the_orchestrator_runs_the_cloud_and_session_commands(sdlc_repo, live, command):
    assert guard(command, sdlc_repo, **live) is None



# --- SubagentStop -----------------------------------------------------------------------

def _transcript(path, final_text, extra_lines=()):
    lines = [
        {"type": "user", "message": {"role": "user", "content": "do the stage"}},
        {"type": "assistant", "message": {"id": "m1", "role": "assistant", "content": [
            {"type": "text", "text": "SDLC-RESULT: {\"issue\": 1, \"stage\": \"old\", \"outcome\": \"done\"}"},
            {"type": "tool_use", "id": "t", "name": "Bash", "input": {}}]}},
        {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t"}]}},
        {"type": "attachment", "attachment": {}},
        {"type": "assistant", "message": {"id": "m2", "role": "assistant",
                                          "content": [{"type": "thinking", "thinking": "hmm"}]}},
        {"type": "assistant", "message": {"id": "m2", "role": "assistant",
                                          "content": [{"type": "text", "text": final_text}]}},
        *extra_lines,
    ]
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    return str(path)


def stop(tmp_path, cwd, text, agent_type="sdlc:development", active=False):
    tpath = _transcript(tmp_path / "agent.jsonl", text)
    return run_hook("subagent_stop.py", {
        "agent_id": "a1", "agent_type": agent_type, "agent_transcript_path": tpath,
        "stop_hook_active": active, "cwd": cwd, "hook_event_name": "SubagentStop"})


GOOD = 'HEAD: abc123 / PR #9\nDETAIL: https://x\nSDLC-RESULT: {"issue": 5, "stage": "development", "outcome": "done"}'


@pytest.mark.parametrize("text", [
    GOOD,
    '`SDLC-RESULT: {"issue": 7, "stage": "pr-review", "outcome": "needs-human"}`',
    'SDLC-RESULT: {"issue": 5, "stage": "development", "outcome": "done", "next": "pr-review", '
    '"why": "docs-only diff"}',
])
def test_subagent_stop_passes(tmp_path, sdlc_repo, text):
    proc = stop(tmp_path, sdlc_repo, text)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("text,problem", [
    ("All done, monitoring the suite.", "no SDLC-RESULT line"),
    ('SDLC-RESULT: {"issue": "5", "stage": "development", "outcome": "done"}', '"issue"'),
    ('SDLC-RESULT: {"issue": 5, "stage": "development", "outcome": "finished"}', '"outcome"'),
    ('SDLC-RESULT: {"issue": 5, "outcome": "done"}', '"stage"'),
    ("SDLC-RESULT: {issue: 5}", "not valid JSON"),
    ('SDLC-RESULT: {"issue": 5, "stage": "product", "outcome": "done", "next": "qa", "why": "x"}',
     '"next"'),
    ('SDLC-RESULT: {"issue": 5, "stage": "product", "outcome": "done", "why": "no next"}',
     '"next"'),
    ('SDLC-RESULT: {"issue": 5, "stage": "product", "outcome": "done", "next": "development"}',
     '"why"'),
    ('SDLC-RESULT: {"issue": 5, "stage": "product", "outcome": "done", "next": "development", '
     '"why": "' + "x" * 121 + '"}', '"why"'),
])
def test_subagent_stop_blocks(tmp_path, sdlc_repo, text, problem):
    proc = stop(tmp_path, sdlc_repo, text)
    assert proc.returncode == 2
    assert problem in proc.stderr and "SDLC-RESULT: {" in proc.stderr


LONG_BODY = "evidence line\n" * 150  # ~2,100 chars


def test_subagent_stop_blocks_an_over_cap_handback(tmp_path, sdlc_repo):
    # Regression (retro 2026-11-05): 1-3K-token handbacks filled the orchestrator's context.
    proc = stop(tmp_path, sdlc_repo, LONG_BODY + GOOD)
    assert proc.returncode == 2 and "cap is 1,500" in proc.stderr


@pytest.mark.parametrize("agent_type,text", [
    ("sdlc:development", GOOD),  # positive control: a terse handback passes
    ("sdlc:exploratory", LONG_BODY + 'SDLC-RESULT: {"issue": 5, "stage": "exploratory", "outcome": "done"}'),
    ("sdlc:development", LONG_BODY + 'SDLC-RESULT: {"issue": 5, "stage": "development", '
                                     '"outcome": "blocked", "fanout": "unavailable"}'),
])
def test_subagent_stop_handback_cap_exemptions(tmp_path, sdlc_repo, agent_type, text):
    proc = stop(tmp_path, sdlc_repo, text, agent_type=agent_type)
    assert proc.returncode == 0, proc.stderr


def test_subagent_stop_handback_cap_allows_after_one_block(tmp_path, sdlc_repo):
    proc = stop(tmp_path, sdlc_repo, LONG_BODY + GOOD, active=True)
    assert proc.returncode == 0, proc.stderr


POST_CMD = 'python3 "$SDLC" post-comment 5 --role {role} --body-file /tmp/c.md'
DONE = 'SDLC-RESULT: {{"issue": 5, "stage": "{role}", "outcome": "{outcome}"}}'


def _post_lines(role, ok=True, resume_after=False, cmd=None, tid="p1"):
    lines = [
        {"type": "assistant", "message": {"id": "m9", "role": "assistant", "content": [
            {"type": "tool_use", "id": tid, "name": "Bash",
             "input": {"command": cmd or POST_CMD.format(role=role)}}]}},
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": tid, "is_error": not ok,
             "content": '{"issue": 5, "role": "%s", "posted": true}' % role if ok
             else '{"error": "not claimed"}'}]}},
    ]
    if resume_after:
        lines.append({"type": "user", "message": {"role": "user", "content": "rework this"}})
    return lines


def stop_role(tmp_path, cwd, role, outcome="done", lines=(), agent_type=None):
    entries = [{"type": "user", "message": {"role": "user", "content": "do the stage"}}, *lines,
               {"type": "assistant", "message": {"id": "mf", "role": "assistant", "content": [
                   {"type": "text", "text": DONE.format(role=role, outcome=outcome)}]}}]
    tpath = tmp_path / "agent.jsonl"
    tpath.write_text("\n".join(json.dumps(x) for x in entries) + "\n")
    tpath = str(tpath)
    return run_hook("subagent_stop.py", {
        "agent_id": "a1", "agent_type": agent_type or f"sdlc:{role}",
        "agent_transcript_path": tpath, "stop_hook_active": False, "cwd": cwd})


@pytest.mark.parametrize("role", ["product", "architecture", "lld"])
def test_authoring_stage_done_without_a_posted_handoff_is_blocked(tmp_path, sdlc_repo, role):
    proc = stop_role(tmp_path, sdlc_repo, role)
    assert proc.returncode == 2
    assert f"post-comment 5 --role {role}" in proc.stderr


@pytest.mark.parametrize("role", ["product", "architecture", "lld"])
def test_authoring_stage_done_with_a_posted_handoff_stops(tmp_path, sdlc_repo, role):
    assert stop_role(tmp_path, sdlc_repo, role, lines=_post_lines(role)).returncode == 0


def test_a_failed_or_wrong_role_post_does_not_count(tmp_path, sdlc_repo):
    assert stop_role(tmp_path, sdlc_repo, "product",
                     lines=_post_lines("product", ok=False)).returncode == 2
    assert stop_role(tmp_path, sdlc_repo, "product",
                     lines=_post_lines("lld")).returncode == 2


def test_a_post_from_before_a_resume_message_does_not_count(tmp_path, sdlc_repo):
    lines = _post_lines("product", resume_after=True)
    assert stop_role(tmp_path, sdlc_repo, "product", lines=lines).returncode == 2
    assert stop_role(tmp_path, sdlc_repo, "product",
                     lines=[*lines, *_post_lines("product", tid="p2")]).returncode == 0


@pytest.mark.parametrize("outcome", ["needs-human", "blocked", "failed", "rework"])
def test_only_a_done_outcome_needs_the_handoff_comment(tmp_path, sdlc_repo, outcome):
    assert stop_role(tmp_path, sdlc_repo, "product", outcome=outcome).returncode == 0


@pytest.mark.parametrize("agent_type", ["sdlc:development", "sdlc:pr-review", "sdlc:design-review"])
def test_other_roles_are_not_held_to_a_handoff_comment(tmp_path, sdlc_repo, agent_type):
    assert stop_role(tmp_path, sdlc_repo, "product", agent_type=agent_type).returncode == 0


def test_the_handoff_check_fails_open_on_an_unreadable_transcript(sdlc_repo):
    proc = run_hook("subagent_stop.py", {
        "agent_type": "sdlc:product", "cwd": sdlc_repo, "stop_hook_active": False,
        "last_assistant_message": DONE.format(role="product", outcome="done"),
        "agent_transcript_path": "/nonexistent/x.jsonl"})
    assert proc.returncode == 0


def test_subagent_stop_reads_only_final_turn(tmp_path, sdlc_repo):
    # The earlier turn's valid line must not satisfy a final turn that lacks one.
    assert stop(tmp_path, sdlc_repo, "waiting for CI").returncode == 2


def test_subagent_stop_hook_active_allows(tmp_path, sdlc_repo):
    assert stop(tmp_path, sdlc_repo, "no result", active=True).returncode == 0


def test_subagent_stop_ignores_other_agents(tmp_path, sdlc_repo):
    assert stop(tmp_path, sdlc_repo, "no result", agent_type="general-purpose").returncode == 0
    assert stop(tmp_path, sdlc_repo, "no result", agent_type="sdlc:dev-worker").returncode == 0


def test_subagent_stop_noop_outside_sdlc_repo(tmp_path, plain_repo):
    assert stop(tmp_path, plain_repo, "no result").returncode == 0


def test_subagent_stop_fails_open_on_missing_transcript(sdlc_repo):
    proc = run_hook("subagent_stop.py", {"agent_type": "sdlc:lld", "cwd": sdlc_repo,
                                         "agent_transcript_path": "/nonexistent/x.jsonl"})
    assert proc.returncode == 0


# --- SessionStart -----------------------------------------------------------------------

def test_session_start_writes_env_file(tmp_path, sdlc_repo):
    env_file = tmp_path / "env.sh"
    proc = run_hook("session_start.py", {"cwd": sdlc_repo, "source": "startup"},
                    env={"CLAUDE_ENV_FILE": str(env_file), "GITHUB_TOKEN": "ghp_x"})
    assert proc.returncode == 0, proc.stderr
    content = env_file.read_text()
    assert "export SDLC=" in content and content.rstrip().endswith("scripts/sdlc_next.py")
    assert "GITHUB_TOKEN" not in content  # no tokenPath in this config
    assert "GITHUB_TOKEN" not in proc.stdout  # already set: no warning


def test_session_start_wires_token_from_config(tmp_path):
    token = tmp_path / "tok"
    token.write_text("ghp_secret\n")
    repo = _git_repo(tmp_path / "r", {"repo": "o/r", "tokenPath": str(token)})
    env_file = tmp_path / "env.sh"
    run_hook("session_start.py", {"cwd": repo}, env={"CLAUDE_ENV_FILE": str(env_file)})
    content = env_file.read_text()
    assert "export GITHUB_TOKEN=" in content and "ghp_secret" not in content
    # The env file is sourced before each Bash call: the configured file overrides an ambient token.
    probe = f"{content}\nprintf %s \"$GITHUB_TOKEN\""
    clean_env = {k: v for k, v in os.environ.items() if k != "GITHUB_TOKEN"}
    assert subprocess.run(["bash", "-c", probe], capture_output=True, text=True,
                          env=clean_env).stdout == "ghp_secret"
    assert subprocess.run(["bash", "-c", probe], capture_output=True, text=True,
                          env={**clean_env, "GITHUB_TOKEN": "github_pat_stray"}).stdout == "ghp_secret"


def _token_probe(tmp_path, config, env, ambient=None, var="GITHUB_TOKEN"):
    repo = _git_repo(tmp_path / "r", {"repo": "o/r", **config})
    env_file = tmp_path / "env.sh"
    proc = run_hook("session_start.py", {"cwd": repo}, env={"CLAUDE_ENV_FILE": str(env_file), **env})
    clean_env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_TOKEN", "GH_TOKEN")}
    clean_env.pop("MY_GH_TOKEN", None)
    clean_env.update(env)
    if ambient:
        clean_env["GITHUB_TOKEN"] = clean_env["GH_TOKEN"] = ambient
    out = subprocess.run(["bash", "-c", f'{env_file.read_text()}\nprintf %s "${var}"'],
                         capture_output=True, text=True, env=clean_env).stdout
    ctx = json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"] if proc.stdout else ""
    return out, ctx


def test_token_env_beats_token_path_and_ambient(tmp_path):
    token = tmp_path / "tok"
    token.write_text("ghp_file\n")
    out, ctx = _token_probe(tmp_path, {"tokenPath": str(token), "tokenEnv": "MY_GH_TOKEN"},
                            {"MY_GH_TOKEN": "ghp_env"}, ambient="github_pat_stray")
    assert out == "ghp_env" and "classic PAT" not in ctx


def test_token_env_also_overrides_an_ambient_gh_token(tmp_path):
    # gh prefers GH_TOKEN, and a cloud session presets it to a proxy placeholder.
    out, _ = _token_probe(tmp_path, {"tokenEnv": "MY_GH_TOKEN"}, {"MY_GH_TOKEN": "ghp_env"},
                          ambient="proxy_placeholder", var="GH_TOKEN")
    assert out == "ghp_env"


def test_token_path_also_overrides_an_ambient_gh_token(tmp_path):
    token = tmp_path / "tok"
    token.write_text("ghp_file\n")
    out, _ = _token_probe(tmp_path, {"tokenPath": str(token), "tokenEnv": "MY_GH_TOKEN"}, {},
                          ambient="github_pat_stray", var="GH_TOKEN")
    assert out == "ghp_file"


def test_an_unset_token_env_leaves_an_ambient_gh_token_alone(tmp_path):
    # Positive control: with no configured source the hook exports nothing over it.
    out, _ = _token_probe(tmp_path, {"tokenEnv": "MY_GH_TOKEN"}, {}, ambient="proxy_placeholder",
                          var="GH_TOKEN")
    assert out == "proxy_placeholder"


def test_token_env_falls_back_to_token_path_when_unset(tmp_path):
    token = tmp_path / "tok"
    token.write_text("ghp_file\n")
    out, _ = _token_probe(tmp_path, {"tokenPath": str(token), "tokenEnv": "MY_GH_TOKEN"}, {},
                          ambient="github_pat_stray")
    assert out == "ghp_file"


def test_token_env_alone_works_without_token_file(tmp_path):
    out, _ = _token_probe(tmp_path, {"tokenEnv": "MY_GH_TOKEN"}, {"MY_GH_TOKEN": "ghp_env"})
    assert out == "ghp_env"


def test_session_start_warns_when_configured_token_is_not_classic(tmp_path):
    _, ctx = _token_probe(tmp_path, {"tokenEnv": "MY_GH_TOKEN"}, {"MY_GH_TOKEN": "github_pat_x"})
    assert "not a classic PAT" in ctx


def test_session_start_ignores_an_invalid_token_env_name(tmp_path):
    token = tmp_path / "tok"
    token.write_text("ghp_file\n")
    out, _ = _token_probe(tmp_path, {"tokenPath": str(token), "tokenEnv": "x; rm -rf /"}, {})
    assert out == "ghp_file"


@pytest.mark.parametrize("token_path", ["tok", "~/tok"])
def test_session_start_exports_an_absolute_token_path(tmp_path, token_path):
    home = tmp_path / "home"
    repo = _git_repo(tmp_path / "r", {"repo": "o/r", "tokenPath": token_path})
    tok_dir = home if token_path.startswith("~") else tmp_path / "r"
    tok_dir.mkdir(exist_ok=True)
    (tok_dir / "tok").write_text("ghp_secret\n")
    env_file = tmp_path / "env.sh"
    run_hook("session_start.py", {"cwd": repo},
             env={"CLAUDE_ENV_FILE": str(env_file), "HOME": str(home)})
    content = env_file.read_text()
    assert str(tok_dir / "tok") in content and "ghp_secret" not in content
    elsewhere = tmp_path / "worktree"
    elsewhere.mkdir()
    clean_env = {k: v for k, v in os.environ.items() if k != "GITHUB_TOKEN"}
    probe = f"{content}\nprintf %s \"$GITHUB_TOKEN\""
    assert subprocess.run(["bash", "-c", probe], capture_output=True, text=True, env=clean_env,
                          cwd=elsewhere).stdout == "ghp_secret"


def test_session_start_warns_when_token_missing(tmp_path, sdlc_repo):
    env_file = tmp_path / "env.sh"
    proc = run_hook("session_start.py", {"cwd": sdlc_repo}, env={"CLAUDE_ENV_FILE": str(env_file)})
    ctx = json.loads(proc.stdout)["hookSpecificOutput"]
    assert ctx["hookEventName"] == "SessionStart" and "GITHUB_TOKEN" in ctx["additionalContext"]


def test_session_start_noop_outside_sdlc_repo(tmp_path, plain_repo):
    env_file = tmp_path / "env.sh"
    proc = run_hook("session_start.py", {"cwd": plain_repo}, env={"CLAUDE_ENV_FILE": str(env_file)})
    assert proc.returncode == 0 and proc.stdout == "" and not env_file.exists()


# --- this repo's own Stop check (.claude/dev_stop_check.py) ------------------------------

def _dev_stop(cwd, stdin):
    return subprocess.run([sys.executable, os.path.join(os.path.dirname(HOOKS), ".claude",
                                                        "dev_stop_check.py")],
                          input=stdin, capture_output=True, text=True, cwd=cwd, timeout=60)


def test_dev_stop_check_fails_open_on_a_non_object_payload(tmp_path):
    repo = _git_repo(tmp_path / "r")
    tests = tmp_path / "r" / "hooks" / "tests"
    tests.mkdir(parents=True)
    (tests / "test_x.py").write_text("def test_x():\n    assert False\n")
    assert _dev_stop(repo, "[]").returncode == 0
    assert _dev_stop(repo, '"x"').returncode == 0
    assert _dev_stop(repo, "{}").returncode == 2  # a real payload still runs the failing suite


# --- agent_guard (PreToolUse Agent|Task) -------------------------------------------------

def _policy_repo(tmp_path, pipeline=None):
    return _git_repo(tmp_path / "pol", {"repo": "o/r", "pipeline": pipeline or {}})


def launch(cwd, tmp_path, subagent_type, model="opus", prompt="do it", parent=None,
           transcript=None, env=None):
    tool_input = {"subagent_type": subagent_type, "model": model, "prompt": prompt,
                  "description": "d", "run_in_background": True}
    payload = {"tool_name": "Agent", "tool_input": tool_input, "cwd": cwd,
               "transcript_path": transcript or str(tmp_path / "s.jsonl")}
    if parent:
        payload.update(agent_id=parent[0], agent_type=parent[1])
    proc = run_hook("agent_guard.py", payload,
                    env={"CLAUDE_PLUGIN_DATA": str(tmp_path / "data"), **(env or {})})
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)["hookSpecificOutput"] if proc.stdout.strip() else None


def forced_model(out):
    assert out["permissionDecision"] == "allow", out
    return out["updatedInput"]["model"]


def test_agent_guard_forces_stage_model_and_keeps_other_fields(tmp_path, sdlc_repo):
    out = launch(sdlc_repo, tmp_path, "sdlc:development", model="opus")
    assert out["updatedInput"] == {"subagent_type": "sdlc:development", "model": "sonnet",
                                   "effort": "high", "prompt": "do it", "description": "d",
                                   "run_in_background": True}
    assert forced_model(launch(sdlc_repo, tmp_path, "sdlc:pr-review", model=None,
                               prompt="ROLE: pr-review ISSUE: 5")) == "opus"
    assert forced_model(launch(sdlc_repo, tmp_path, "sdlc:lld", model="sonnet")) == "opus"
    assert launch(sdlc_repo, tmp_path, "sdlc:lld", model="opus") is None  # already right


def test_agent_guard_config_overrides_the_policy(tmp_path):
    repo = _policy_repo(tmp_path, {"models": {"development": "opus"}})
    assert forced_model(launch(repo, tmp_path, "sdlc:development", model="sonnet")) == "opus"


def setting(out):
    assert out["permissionDecision"] == "allow", out
    return out["updatedInput"]["model"], out["updatedInput"].get("effort")


@pytest.mark.parametrize("header,want", [
    ("ROLE: development ISSUE: 5 EFFORT: Low", ("sonnet", "medium")),
    ("ROLE: development ISSUE: 5 EFFORT: Medium", ("sonnet", "high")),
    ("ROLE: development ISSUE: 5 EFFORT: High", ("opus", "medium")),
    ("ROLE: development ISSUE: 5", ("sonnet", "high")),  # no size: Medium
    ("ROLE: development ISSUE: 5 EFFORT: Huge", ("sonnet", "high")),
    ("ROLE: development ISSUE: 5 EFFORT: Low REPLACEMENT: 1", ("opus", "medium")),
    ("ROLE: development ISSUE: 5 EFFORT: Medium REPLACEMENT: 1", ("opus", "medium")),
    ("ROLE: development ISSUE: 5 EFFORT: High REPLACEMENT: 1", ("fable", "medium")),
])
def test_agent_guard_development_tier_from_task_size(tmp_path, sdlc_repo, header, want):
    assert setting(launch(sdlc_repo, tmp_path, "sdlc:development", model="haiku",
                          prompt=header + "\nBuild it")) == want


@pytest.mark.parametrize("agent,header,want", [
    ("sdlc:architecture", "ROLE: architecture ISSUE: 5", ("opus", "high")),
    ("sdlc:product", "ROLE: product ISSUE: 5", ("fable", "medium")),
    ("sdlc:exploratory", "ROLE: exploratory ISSUE: 5", ("opus", None)),
])
def test_agent_guard_fixed_model_and_effort(tmp_path, sdlc_repo, agent, header, want):
    assert setting(launch(sdlc_repo, tmp_path, agent, model="haiku",
                          prompt=header + "\nGo")) == want


def test_agent_guard_replacement_must_move_up_a_family(tmp_path):
    repo = _policy_repo(tmp_path, {"tiers": {"development": {"Medium": {
        "model": "opus", "effort": "high", "replacement": {"model": "sonnet", "effort": "max"}}}}})
    out = launch(repo, tmp_path, "sdlc:development", prompt="ROLE: development REPLACEMENT: 1\nx")
    assert out["permissionDecision"] == "deny" and "higher model family" in \
        out["permissionDecisionReason"]
    # Positive control: the first round of the same tier launches.
    assert setting(launch(repo, tmp_path, "sdlc:development",
                          prompt="ROLE: development\nx")) == ("opus", "high")


def test_agent_guard_untiered_when_config_pins_the_model(tmp_path):
    repo = _policy_repo(tmp_path, {"models": {"development": "opus"}})
    out = launch(repo, tmp_path, "sdlc:development", model="sonnet",
                 prompt="ROLE: development EFFORT: Low\nx")
    assert out["updatedInput"]["model"] == "opus" and "effort" not in out["updatedInput"]


def test_agent_guard_consult_worker_runs_the_consult_model(tmp_path, sdlc_repo):
    repo = _policy_repo(tmp_path, {"fanout": {"development": {
        "allowed": True, "maxChildren": 2, "model": "sonnet"}}})
    out = launch(repo, tmp_path, "sdlc:dev-worker", model="sonnet",
                 parent=("dev9", "sdlc:development"), prompt="AXIS: ux CONSULT: ux\nAdvise")
    assert setting(out) == ("fable", "medium")
    # Orchestrator-launched consult worker too.
    out = launch(sdlc_repo, tmp_path, "sdlc:dev-worker", model="sonnet",
                 prompt="AXIS: auth ISSUE: 12 CONSULT: security\nAdvise")
    assert setting(out) == ("fable", "medium")
    # Positive control: a plain slice worker keeps the fan-out model and no effort.
    out = launch(repo, tmp_path, "sdlc:dev-worker", model="opus",
                 parent=("dev9", "sdlc:development"), prompt="AXIS: api\nBuild")
    assert setting(out) == ("sonnet", None)


def test_agent_guard_design_review_role_header(tmp_path, sdlc_repo):
    assert forced_model(launch(sdlc_repo, tmp_path, "sdlc:design-review", model="haiku")) == "opus"
    repo = _policy_repo(tmp_path, {"models": {"lld-review": "sonnet"}})
    out = launch(repo, tmp_path, "sdlc:design-review", prompt="Review the lld")
    assert out["permissionDecision"] == "deny" and "ROLE: arch-review|lld-review" in \
        out["permissionDecisionReason"]
    assert forced_model(launch(repo, tmp_path, "sdlc:design-review",
                               prompt="ROLE: lld-review ISSUE: 5\nReview")) == "sonnet"
    assert launch(repo, tmp_path, "sdlc:design-review", model="opus",
                  prompt="ROLE: arch-review ISSUE: 5\nReview") is None


def _parent_transcript(tmp_path, agent_id, prompt):
    sub = tmp_path / "s" / "subagents"
    sub.mkdir(parents=True, exist_ok=True)
    (sub / f"agent-{agent_id}.jsonl").write_text(json.dumps(
        {"type": "user", "message": {"role": "user", "content": prompt}}) + "\n")


def test_agent_guard_forces_fanout_model(tmp_path, sdlc_repo):
    _parent_transcript(tmp_path, "p1", "ROLE: arch-review ISSUE: 5\nReview")
    out = launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet",
                 parent=("p1", "sdlc:design-review"))
    assert forced_model(out) == "opus"
    assert out["updatedInput"]["prompt"] == "do it PARENT: design-review ISSUE: 5"


@pytest.mark.parametrize("parent", ["sdlc:pr-review", "sdlc:product-review"])
def test_agent_guard_stamps_review_fanout_children(tmp_path, sdlc_repo, parent):
    _parent_transcript(tmp_path, "rv", "ROLE: pr-review ISSUE: 9\nReview")
    out = launch(sdlc_repo, tmp_path, "general-purpose", model="opus", parent=("rv", parent),
                 prompt="AXIS: edges\nFind gaps")
    # Stamped even when the model already matches, so the guards can hold the child read-only.
    assert out["permissionDecision"] == "allow"
    assert out["updatedInput"]["prompt"] == f"AXIS: edges PARENT: {parent[5:]} ISSUE: 9\nFind gaps"
    # The axis stays on the first line, so SubagentStop releases this child's own slot.
    sys.path.insert(0, HOOKS)
    from _common import prompt_header
    assert prompt_header(out["updatedInput"]["prompt"])["axis"] == "edges"


def test_agent_guard_axis_override(tmp_path):
    repo = _policy_repo(tmp_path, {"fanout": {"arch-review": {
        "allowed": True, "maxChildren": 3, "model": "sonnet", "axisModels": {"completeness": "opus"}}}})
    _parent_transcript(tmp_path, "p1", "ROLE: arch-review ISSUE: 5\nReview")
    parent = ("p1", "sdlc:design-review")
    assert forced_model(launch(repo, tmp_path, "general-purpose", model="haiku", parent=parent,
                               prompt="AXIS: completeness\nFind gaps")) == "opus"
    assert forced_model(launch(repo, tmp_path, "general-purpose", model="opus", parent=parent,
                               prompt="AXIS: flows\nTrace")) == "sonnet"


def test_agent_guard_reads_design_review_role_from_parent_transcript(tmp_path):
    repo = _policy_repo(tmp_path, {"fanout": {"lld-review": {"allowed": False}}})
    _parent_transcript(tmp_path, "arch", "ROLE: arch-review ISSUE: 5\nReview")
    _parent_transcript(tmp_path, "lld", "ROLE: lld-review ISSUE: 6\nReview")
    assert forced_model(launch(repo, tmp_path, "Explore", model="sonnet", parent=("arch", "sdlc:design-review"))) == "opus"
    out = launch(repo, tmp_path, "Explore", model="sonnet", parent=("lld", "sdlc:design-review"))
    assert out["permissionDecision"] == "deny" and "single pass" in out["permissionDecisionReason"]


@pytest.mark.parametrize("parent,cap", [("sdlc:product-review", 2), ("sdlc:pr-review", 3)])
def test_agent_guard_lets_product_and_pr_review_fan_out_at_opus(tmp_path, sdlc_repo, parent, cap):
    # Operator 2026-09-24: every review may fan out when it needs to; children run opus.
    for i in range(cap):
        assert forced_model(launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet",
                                   parent=(f"fan{cap}", parent), prompt=f"AXIS: a{i}\nGo")) == "opus"
    out = launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet", parent=(f"fan{cap}", parent))
    assert out["permissionDecision"] == "deny" and f"at most {cap}" in out["permissionDecisionReason"]


def test_agent_guard_denies_nested_stage(tmp_path, sdlc_repo):
    out = launch(sdlc_repo, tmp_path, "sdlc:development", parent=("p1", "sdlc:pr-review"))
    assert out["permissionDecision"] == "deny" and "never launches another stage" in \
        out["permissionDecisionReason"]


@pytest.mark.parametrize("parent,reason", [
    ("sdlc:development", "only the read-only Explore"), ("sdlc:exploratory", "no subagents")])
def test_agent_guard_denies_fanout_where_not_allowed(tmp_path, sdlc_repo, parent, reason):
    out = launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet", parent=("p1", parent))
    assert out["permissionDecision"] == "deny" and reason in out["permissionDecisionReason"]


def test_agent_guard_sets_stage_models_for_a_non_sdlc_parent(tmp_path, sdlc_repo):
    """A continuous-mode cycle agent (not an sdlc:* agent) launches stages like the main thread."""
    parent = ("cycle-1", "general-purpose")
    assert forced_model(launch(sdlc_repo, tmp_path, "sdlc:development", model="opus",
                               parent=parent)) == "sonnet"
    assert forced_model(launch(sdlc_repo, tmp_path, "sdlc:pr-review", model=None,
                               prompt="ROLE: pr-review ISSUE: 5", parent=parent)) == "opus"
    out = launch(sdlc_repo, tmp_path, "sdlc:design-review", model="sonnet", parent=parent,
                 prompt="ROLE: lld-review ISSUE: 6\nReview")
    assert forced_model(out) == "opus"
    assert launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet", parent=parent) is None


def test_agent_guard_lets_explore_roles_launch_explore_only(tmp_path, sdlc_repo):
    for role in ("development", "lld", "architecture", "product"):
        assert launch(sdlc_repo, tmp_path, "Explore", model="sonnet", parent=("p1", f"sdlc:{role}")) is None
    out = launch(sdlc_repo, tmp_path, "Explore", model="sonnet", parent=("p1", "sdlc:exploratory"))
    assert out["permissionDecision"] == "deny" and "no subagents" in out["permissionDecisionReason"]


@pytest.mark.parametrize("role", ["architecture", "product"])
def test_agent_guard_denies_research_roles_a_non_explore_child(tmp_path, sdlc_repo, role):
    out = launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet", parent=("p1", f"sdlc:{role}"))
    assert out["permissionDecision"] == "deny" and "only the read-only Explore" in \
        out["permissionDecisionReason"]


def test_agent_guard_development_workers_off_by_default(tmp_path, sdlc_repo):
    out = launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet",
                 parent=("p1", "sdlc:development"))
    assert out["permissionDecision"] == "deny" and "pipeline.fanout.development" in \
        out["permissionDecisionReason"]


def test_agent_guard_development_workers_capped_when_config_allows(tmp_path):
    repo = _policy_repo(tmp_path, {"fanout": {"development": {
        "allowed": True, "maxChildren": 2, "model": "sonnet"}}})
    parent = ("dev1", "sdlc:development")
    for i in range(2):
        assert forced_model(launch(repo, tmp_path, "sdlc:dev-worker", model="opus", parent=parent,
                                   prompt=f"AXIS: files-{i}\nImplement")) == "sonnet"
    out = launch(repo, tmp_path, "sdlc:dev-worker", model="opus", parent=parent)
    assert out["permissionDecision"] == "deny" and "at most 2" in out["permissionDecisionReason"]
    # Explore stays free of the worker cap.
    assert launch(repo, tmp_path, "Explore", model="sonnet", parent=parent) is None


def test_agent_guard_development_workers_ignore_light_review(tmp_path):
    """reviewDepth: light narrows review fan-out only, never development workers."""
    repo = _policy_repo(tmp_path, {"fanout": {"development": {
        "allowed": True, "maxChildren": 1, "model": "sonnet"}}})
    _parent_transcript(tmp_path, "dev2", "ROLE: development ISSUE: 5 EPIC: 3\nBuild")
    out = launch(repo, tmp_path, "sdlc:dev-worker", model="opus", parent=("dev2", "sdlc:development"),
                 env=_light_runs(tmp_path, "light"))
    assert forced_model(out) == "sonnet"


def test_agent_guard_development_workers_must_be_dev_workers(tmp_path):
    """A general-purpose worker would run under no Bash guard role (push, orchestrator commands)."""
    repo = _policy_repo(tmp_path, {"fanout": {"development": {
        "allowed": True, "maxChildren": 2, "model": "sonnet"}}})
    out = launch(repo, tmp_path, "general-purpose", model="sonnet", parent=("dev3", "sdlc:development"))
    assert out["permissionDecision"] == "deny" and "sdlc:dev-worker" in out["permissionDecisionReason"]
    # Positive control: the dedicated type passes.
    assert forced_model(launch(repo, tmp_path, "sdlc:dev-worker", model="opus",
                               parent=("dev3", "sdlc:development"))) == "sonnet"


def test_agent_guard_dev_worker_from_development_or_orchestrator(tmp_path, sdlc_repo):
    # The orchestrator launches slice workers after a `fanout: unavailable` hand-back.
    out = launch(sdlc_repo, tmp_path, "sdlc:dev-worker", model="sonnet",
                 prompt="AXIS: api ISSUE: 12\nBuild the slice")
    assert out is None or out["permissionDecision"] == "allow"
    out = launch(sdlc_repo, tmp_path, "sdlc:dev-worker", model="sonnet", prompt="Build it")
    assert out["permissionDecision"] == "deny" and "AXIS: <slice>" in out["permissionDecisionReason"]
    out = launch(sdlc_repo, tmp_path, "sdlc:dev-worker", model="sonnet", parent=("r1", "sdlc:pr-review"))
    assert out["permissionDecision"] == "deny"


@pytest.mark.parametrize("command", ["git commit -am x", "git push origin issue-5",
                                     "git checkout -b x", "git switch main", "git reset --hard",
                                     "git worktree add /tmp/x", "git rebase origin/main",
                                     'python3 "$SDLC" open-dev-pr 5 --title t',
                                     'python3 "$SDLC" handoff-to-pr-review 5',
                                     "claude --cloud hi", "docker --context x system prune -af",
                                     "git update-ref refs/heads/main HEAD", "git commit-tree HEAD^{tree}"])
def test_dev_worker_bash_limits(sdlc_repo, command):
    assert guard(command, sdlc_repo, "sdlc:dev-worker") is not None


@pytest.mark.parametrize("command", ["git status", "git diff", "git log -3", "ls src",
                                     'python3 "$SDLC" lld-section --epic 3 --task 5'])
def test_dev_worker_may_read(sdlc_repo, command):
    assert guard(command, sdlc_repo, "sdlc:dev-worker") is None


def test_agent_guard_enforces_max_children(tmp_path, sdlc_repo):
    # arch-review and lld-review now cap at different totals, so the role must be resolvable.
    _parent_transcript(tmp_path, "p1", "ROLE: arch-review ISSUE: 5\nReview")
    _parent_transcript(tmp_path, "p2", "ROLE: arch-review ISSUE: 6\nReview")
    parent = ("p1", "sdlc:design-review")
    assert forced_model(launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet", parent=parent)) == "opus"
    assert forced_model(launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet", parent=parent)) == "opus"
    out = launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet", parent=parent)
    assert out["permissionDecision"] == "deny" and "at most 2" in out["permissionDecisionReason"]
    other = launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet", parent=("p2", "sdlc:design-review"))
    assert forced_model(other) == "opus"


def test_agent_guard_lld_review_caps_at_four(tmp_path, sdlc_repo):
    _parent_transcript(tmp_path, "p1", "ROLE: lld-review ISSUE: 5\nReview")
    parent = ("p1", "sdlc:design-review")
    for _ in range(4):
        assert forced_model(launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet", parent=parent)) == "opus"
    out = launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet", parent=parent)
    assert out["permissionDecision"] == "deny" and "at most 4" in out["permissionDecisionReason"]


def _child_stop(tmp_path, cwd, child_id, parent_id, prompt):
    """A fan-out child's SubagentStop: its transcript plus the `.meta.json` naming its parent."""
    sub = tmp_path / "s" / "subagents"
    sub.mkdir(parents=True, exist_ok=True)
    path = sub / f"agent-{child_id}.jsonl"
    path.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": prompt}})
                    + "\n" + json.dumps({"type": "assistant", "message": {
                        "role": "assistant", "content": [{"type": "text", "text": "nothing"}]}})
                    + "\n")
    (sub / f"agent-{child_id}.meta.json").write_text(json.dumps(
        {"agentType": "general-purpose", "parentAgentId": parent_id, "spawnDepth": 2}))
    proc = run_hook("subagent_stop.py", {
        "agent_id": child_id, "agent_type": "general-purpose", "agent_transcript_path": str(path),
        "cwd": cwd, "stop_hook_active": False}, env={"CLAUDE_PLUGIN_DATA": str(tmp_path / "data")})
    assert proc.returncode == 0, proc.stderr


def _retry_after(out):
    assert out["permissionDecision"] == "deny", out
    tail = out["permissionDecisionReason"].split("retry_after=", 1)[1]
    return json.JSONDecoder().raw_decode(tail)[0]


def test_agent_guard_denied_launch_waits_on_the_holders_and_reclaims_when_one_reports(tmp_path, sdlc_repo):
    _parent_transcript(tmp_path, "p1", "ROLE: arch-review ISSUE: 5\nReview")
    parent = ("p1", "sdlc:design-review")
    for axis in ("flows", "completeness"):
        assert forced_model(launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet", parent=parent,
                                   prompt=f"AXIS: {axis}\nGo")) == "opus"
    third = launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet", parent=parent, prompt="AXIS: security\nGo")
    assert "at most 2" in third["permissionDecisionReason"]
    retry = _retry_after(third)
    assert retry["waiting_on"] == ["flows", "completeness"] and "re-run" in retry["hint"]
    # The flows child reports: its slot frees and the third axis seats.
    _child_stop(tmp_path, sdlc_repo, "c1", "p1", "AXIS: flows\nGo")
    assert forced_model(launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet", parent=parent,
                               prompt="AXIS: security\nGo")) == "opus"
    assert json.loads((tmp_path / "data" / "fanout" / "p1").read_text()) == ["completeness", "security"]
    fourth = launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet", parent=parent, prompt="AXIS: perf\nGo")
    assert _retry_after(fourth)["waiting_on"] == ["completeness", "security"]
    # A child of a parent holding no slots frees nothing and leaves no file behind.
    _child_stop(tmp_path, sdlc_repo, "c2", "nobody", "AXIS: flows\nGo")
    assert not (tmp_path / "data" / "fanout" / "nobody").exists()


def test_stamped_review_child_releases_its_own_axis_slot(tmp_path, sdlc_repo):
    _parent_transcript(tmp_path, "rv2", "ROLE: pr-review ISSUE: 9\nReview")
    prompts = {}
    for axis in ("blind", "edges"):
        out = launch(sdlc_repo, tmp_path, "general-purpose", model="opus",
                     parent=("rv2", "sdlc:pr-review"), prompt=f"AXIS: {axis}\nGo")
        prompts[axis] = out["updatedInput"]["prompt"]
    # The later child finishes first: its own slot frees, not the oldest one.
    _child_stop(tmp_path, sdlc_repo, "c-edges", "rv2", prompts["edges"])
    assert json.loads((tmp_path / "data" / "fanout" / "rv2").read_text()) == ["blind"]


def test_agent_guard_applies_the_stricter_cap_when_the_parent_role_is_unreadable(tmp_path, sdlc_repo):
    parent = ("nohdr", "sdlc:design-review")  # no parent transcript: the ROLE header is unreadable
    for _ in range(2):
        out = launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet", parent=parent)
        assert forced_model(out) == "opus" and "stricter arch-review" in out["additionalContext"]
    third = launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet", parent=parent)
    assert third["permissionDecision"] == "deny"
    assert "at most 2" in third["permissionDecisionReason"]
    assert "stricter arch-review" in third["permissionDecisionReason"]
    # Denied outright when the stricter of the two policies forbids fan-out.
    repo = _policy_repo(tmp_path, {"fanout": {"lld-review": {"allowed": False}}})
    out = launch(repo, tmp_path, "general-purpose", model="sonnet", parent=("nohdr2", "sdlc:design-review"))
    assert out["permissionDecision"] == "deny" and "single pass" in out["permissionDecisionReason"]
    assert "stricter lld-review" in out["permissionDecisionReason"]
    # Positive control: a readable header gets its own cap and no warning.
    _parent_transcript(tmp_path, "hdr", "ROLE: lld-review ISSUE: 5\nReview")
    for _ in range(3):
        out = launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet", parent=("hdr", "sdlc:design-review"))
        assert forced_model(out) == "opus" and "additionalContext" not in out


def test_agent_guard_counts_parallel_launches_exactly(tmp_path, sdlc_repo):
    _parent_transcript(tmp_path, "p9", "ROLE: arch-review ISSUE: 5\nReview")
    payload = json.dumps({"tool_name": "Agent", "cwd": sdlc_repo, "agent_id": "p9",
                          "agent_type": "sdlc:design-review",
                          "transcript_path": str(tmp_path / "s.jsonl"),
                          "tool_input": {"subagent_type": "general-purpose", "prompt": "x"}})
    env = {**os.environ, "CLAUDE_PLUGIN_DATA": str(tmp_path / "data")}
    procs = [subprocess.Popen([sys.executable, os.path.join(HOOKS, "agent_guard.py")],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
             for _ in range(6)]
    outs = [json.loads(p.communicate(payload)[0])["hookSpecificOutput"] for p in procs]
    assert sorted(o["permissionDecision"] for o in outs) == ["allow"] * 2 + ["deny"] * 4


def test_agent_guard_expires_stale_slots(tmp_path, sdlc_repo):
    _parent_transcript(tmp_path, "p1", "ROLE: arch-review ISSUE: 5\nReview")
    slots = tmp_path / "data" / "fanout"
    slots.mkdir(parents=True)
    (slots / "p1").write_text("2")
    os.utime(slots / "p1", (0, 0))
    assert forced_model(launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet",
                               parent=("p1", "sdlc:design-review"))) == "opus"


def test_agent_guard_leaves_other_agents_alone(tmp_path, sdlc_repo, plain_repo):
    assert launch(sdlc_repo, tmp_path, "general-purpose") is None
    assert launch(sdlc_repo, tmp_path, "Explore", model="sonnet", parent=("g1", "general-purpose")) is None
    assert launch(plain_repo, tmp_path, "sdlc:development", model="opus") is None


# --- SubagentStart ----------------------------------------------------------------------

def test_subagent_start_tells_sdlc_agents_where_things_are(sdlc_repo):
    proc = run_hook("subagent_start.py", {"agent_id": "a1", "agent_type": "sdlc:lld",
                                          "cwd": sdlc_repo},
                    env={"CLAUDE_PLUGIN_ROOT": "/plug"})
    out = json.loads(proc.stdout)["hookSpecificOutput"]
    ctx = out["additionalContext"]
    assert out["hookEventName"] == "SubagentStart" and len(ctx.splitlines()) <= 8
    assert "$SDLC=/plug/scripts/sdlc_next.py" in ctx and 'python3 "$SDLC"' in ctx
    assert "docRoot=docs/sdlc" in ctx and "/plug/references" in ctx
    assert "docTemplates=docs/sdlc/_templates" in ctx
    assert 'SDLC-RESULT: {"issue": <n>' in ctx


@pytest.mark.parametrize("env", [{"CLAUDE_CODE_REMOTE": "true"}, {"SDLC_PLACEMENT": "cloud"}])
def test_subagent_start_words_the_cloud_github_rule_as_read_vs_write(sdlc_repo, env):
    """Regression (cloud-prompt-get-only-wording): 'gh api GETs only' read as 'no writes'."""
    proc = run_hook("subagent_start.py", {"agent_id": "a1", "agent_type": "sdlc:development",
                                          "cwd": sdlc_repo},
                    env={"CLAUDE_PLUGIN_ROOT": "/plug", "SDLC_PLACEMENT": "",
                         "CLAUDE_CODE_REMOTE": "", **env})
    ctx = json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]
    assert ('read GitHub with `gh api` GETs' in ctx
            and 'write only through `python3 "$SDLC"` commands' in ctx)
    assert "GETs only" not in ctx


def test_subagent_start_adds_no_cloud_line_locally(sdlc_repo):
    proc = run_hook("subagent_start.py", {"agent_id": "a1", "agent_type": "sdlc:development",
                                          "cwd": sdlc_repo},
                    env={"CLAUDE_PLUGIN_ROOT": "/plug", "SDLC_PLACEMENT": "",
                         "CLAUDE_CODE_REMOTE": ""})
    assert "cloud session" not in json.loads(proc.stdout)["hookSpecificOutput"][
        "additionalContext"]


def test_subagent_start_ignores_other_agents_and_repos(sdlc_repo, plain_repo):
    for payload in ({"agent_type": "general-purpose", "cwd": sdlc_repo},
                    {"agent_type": "sdlc:lld", "cwd": plain_repo}):
        assert run_hook("subagent_start.py", payload).stdout == ""


BOOKSHAW_DOCS, TIJORI_DOCS = "apps/bookshaw/bookshaw-docs/sdlc", "apps/tijori/tijori-docs/sdlc"


@pytest.fixture
def two_product_repo(tmp_path):
    return _git_repo(tmp_path / "mono", {
        "repo": "o/r", "docRoot": BOOKSHAW_DOCS, "requirementsDir": "apps/bookshaw/req",
        "docRoots": [{"name": "tijori", "match": {"issues": [1994]}, "docRoot": TIJORI_DOCS,
                      "requirementsDir": "apps/tijori/req"}]})


def _start_ctx(cwd, tmp_path, prompt=None, transcript_prompt=None, hints=None):
    runs = tmp_path / "runs"
    runs.mkdir(exist_ok=True)
    if hints is not None:
        (runs / "doc-roots.cache").write_text(json.dumps(hints))
    payload = {"agent_id": "a1", "agent_type": "sdlc:development", "cwd": cwd,
               "transcript_path": str(tmp_path / "s.jsonl")}
    if prompt is not None:
        payload["prompt"] = prompt
    if transcript_prompt is not None:
        _parent_transcript(tmp_path, "a1", transcript_prompt)
    proc = run_hook("subagent_start.py", payload, env={"SDLC_RUNS_DIR": str(runs)})
    return json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]


def test_subagent_start_gives_each_unit_its_products_doc_root(two_product_repo, tmp_path):
    hints = {"2011": {"docRoot": TIJORI_DOCS, "requirementsDir": "apps/tijori/req"},
             "1970": {"docRoot": BOOKSHAW_DOCS, "requirementsDir": "apps/bookshaw/req"}}
    tijori = _start_ctx(two_product_repo, tmp_path, "ROLE: development ISSUE: `2011` EPIC: `2010`",
                        hints=hints)
    assert f"docRoot={TIJORI_DOCS}, requirementsDir=apps/tijori/req" in tijori
    assert "resolved for #2011" in tijori and "doc-root" not in tijori
    bookshaw = _start_ctx(two_product_repo, tmp_path, "ROLE: development ISSUE: 1970 EPIC: 1966",
                          hints=hints)
    assert f"docRoot={BOOKSHAW_DOCS}, requirementsDir=apps/bookshaw/req" in bookshaw


def test_subagent_start_matches_a_listed_root_issue_and_reads_the_agent_transcript(
        two_product_repo, tmp_path):
    ctx = _start_ctx(two_product_repo, tmp_path,
                     transcript_prompt="ROLE: product ISSUE: 2000 EPIC: 1994\nWrite the IRD")
    assert f"docRoot={TIJORI_DOCS}, requirementsDir=apps/tijori/req" in ctx
    assert "resolved for #1994" in ctx


def test_subagent_start_points_doc_templates_at_the_units_root_when_it_has_them(
        two_product_repo, tmp_path):
    hints = {"2011": {"docRoot": TIJORI_DOCS, "requirementsDir": "apps/tijori/req"}}
    prompt = "ROLE: development ISSUE: 2011 EPIC: 2010"
    # The unit's root has no templates: the top-level root's serve it.
    assert f"docTemplates={BOOKSHAW_DOCS}/_templates " in _start_ctx(
        two_product_repo, tmp_path, prompt, hints=hints)
    os.makedirs(os.path.join(two_product_repo, TIJORI_DOCS, "_templates"))
    assert f"docTemplates={TIJORI_DOCS}/_templates " in _start_ctx(
        two_product_repo, tmp_path, prompt, hints=hints)


def test_subagent_start_points_an_unknown_unit_at_doc_root(two_product_repo, tmp_path):
    ctx = _start_ctx(two_product_repo, tmp_path, "ROLE: development ISSUE: 3001 EPIC: 3000")
    assert f"docRoot={BOOKSHAW_DOCS}" in ctx
    assert 'python3 "$SDLC" doc-root 3001' in ctx and len(ctx.splitlines()) <= 8


def test_subagent_start_single_doc_root_output_is_unchanged(sdlc_repo, tmp_path):
    ctx = _start_ctx(sdlc_repo, tmp_path, "ROLE: development ISSUE: 2011 EPIC: 1994",
                     hints={"2011": {"docRoot": TIJORI_DOCS}})
    assert "docRoot=docs/sdlc, requirementsDir=None" in ctx
    assert "doc-root" not in ctx and "resolved for" not in ctx and len(ctx.splitlines()) == 5


@pytest.fixture
def initiative_repo(tmp_path):
    return _git_repo(tmp_path / "irepo", {
        "repo": "o/r", "docRoot": "docs/sdlc",
        "pipeline": {"initiativeProfiles": [{"name": "tijori", "match": {"label": "initiative:branch"},
                                             "branch": True, "testTasks": False}]}})


def _initiative_ctx(cwd, tmp_path, prompt, hints=None):
    runs = tmp_path / "runs"
    runs.mkdir(exist_ok=True)
    if hints is not None:
        (runs / "initiative-profiles.cache").write_text(json.dumps(hints))
    proc = run_hook("subagent_start.py", {"agent_id": "a1", "agent_type": "sdlc:lld", "cwd": cwd,
                                          "prompt": prompt}, env={"SDLC_RUNS_DIR": str(runs)})
    return json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]


def test_subagent_start_tells_lld_the_standing_test_tasks_are_off(initiative_repo, tmp_path):
    hint = {"initiative": 1994, "name": "tijori", "branch": True, "testTasks": False}
    ctx = _initiative_ctx(initiative_repo, tmp_path, "ROLE: lld ISSUE: 2012 EPIC: 1994",
                          hints={"2012": hint})
    assert "Initiative #1994 turns the standing test Tasks off" in ctx
    assert "carve no Integration-test / e2e-test Task" in ctx
    assert "initiative branch" in ctx


def test_subagent_start_says_nothing_for_a_unit_whose_initiative_did_not_opt_in(
        initiative_repo, tmp_path):
    hint = {"initiative": 6, "name": None, "branch": False, "testTasks": True}
    ctx = _initiative_ctx(initiative_repo, tmp_path, "ROLE: lld ISSUE: 12 EPIC: 6",
                          hints={"12": hint})
    assert "test Tasks" not in ctx and "initiative-profile" not in ctx


def test_subagent_start_points_an_unhinted_unit_at_initiative_profile(initiative_repo, tmp_path):
    ctx = _initiative_ctx(initiative_repo, tmp_path, "ROLE: lld ISSUE: 2012 EPIC: 1994")
    assert 'python3 "$SDLC" initiative-profile 2012' in ctx


def test_subagent_start_is_unchanged_without_initiative_profiles(sdlc_repo, tmp_path):
    """Positive control: no opt-in config, no new line, even with a stray hint file."""
    hint = {"initiative": 1994, "name": "tijori", "branch": True, "testTasks": False}
    ctx = _initiative_ctx(sdlc_repo, tmp_path, "ROLE: lld ISSUE: 2012 EPIC: 1994",
                          hints={"2012": hint})
    assert "test Tasks" not in ctx and len(ctx.splitlines()) == 5


# --- metrics (SubagentStop / SessionEnd) ------------------------------------------------

def _usage(inp, out, write=0, read=0):
    return {"input_tokens": inp, "output_tokens": out, "cache_creation_input_tokens": write,
            "cache_read_input_tokens": read}


def _assistant(msg_id, model, usage, text="", ts="2026-09-18T10:00:10Z", sidechain=False):
    return {"type": "assistant", "timestamp": ts, "isSidechain": sidechain,
            "message": {"id": msg_id, "role": "assistant", "model": model, "usage": usage,
                        "content": [{"type": "text", "text": text}]}}


def _write_jsonl(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    return str(path)


RESULT = 'SDLC-RESULT: {"issue": 13, "stage": "development", "outcome": "done"}'


def _agent_transcript(tmp_path, final=RESULT, prompt="ROLE: development ISSUE: 13 EPIC: 9\nGo"):
    path = _write_jsonl(tmp_path / "s" / "subagents" / "agent-a1.jsonl", [
        {"type": "user", "timestamp": "2026-09-18T10:00:00Z",
         "message": {"role": "user", "content": prompt}},
        # One API message over two lines: counted once, at its largest usage.
        _assistant("m1", "claude-opus-5", _usage(1000, 5, 4000, 100_000)),
        _assistant("m1", "claude-opus-5", _usage(1000, 2000, 4000, 100_000)),
        {"type": "user", "timestamp": "2026-09-18T10:01:00Z",
         "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t"}]}},
        _assistant("m2", "claude-sonnet-5", _usage(10, 100), final, ts="2026-09-18T10:02:30Z"),
        _assistant("m3", "<synthetic>", _usage(0, 0), ts="2026-09-18T10:02:30Z"),
    ])
    (tmp_path / "s" / "subagents" / "agent-a1.meta.json").write_text(json.dumps(
        {"agentType": "sdlc:development", "toolUseId": "tu1", "spawnDepth": 1}))
    return path


def _records(data_dir, repo="o__r"):
    path = os.path.join(data_dir, "metrics", f"{repo}.jsonl")
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return [json.loads(line) for line in f]


def _stop_payload(cwd, transcript, agent_type="sdlc:development", **extra):
    return {"agent_id": "a1", "agent_type": agent_type, "agent_transcript_path": transcript,
            "session_id": "sess", "cwd": cwd, "stop_hook_active": False, **extra}


def test_subagent_stop_records_metrics(tmp_path, sdlc_repo):
    data = str(tmp_path / "data")
    proc = run_hook("subagent_stop.py", _stop_payload(sdlc_repo, _agent_transcript(tmp_path)),
                    env={"CLAUDE_PLUGIN_DATA": data})
    assert proc.returncode == 0, proc.stderr
    [rec] = _records(data)
    assert rec["tokens"] == {
        "claude-opus-5": {"input": 1000, "output": 2000, "cache_write": 4000, "cache_read": 100_000},
        "claude-sonnet-5": {"input": 10, "output": 100, "cache_write": 0, "cache_read": 0}}
    # opus: 5*(1000 + 1.25*4000 + 0.1*100000)/1e6 + 25*2000/1e6; sonnet: 3*10/1e6 + 15*100/1e6
    assert rec["est_cost_usd"] == 0.1315
    assert rec["turns"] == 2 and rec["duration_s"] == 150.0
    assert (rec["issue"], rec["stage"], rec["outcome"], rec["epic"]) == (13, "development", "done", 9)
    assert rec["role"] == "development" and rec["session_id"] == "sess" and rec["repo"] == "o/r"
    assert rec["parent"] == {"spawn_depth": 1, "tool_use_id": "tu1"}


def test_metrics_record_counts_tool_calls_peak_context_and_the_run(tmp_path, sdlc_repo):
    data, runs = str(tmp_path / "data"), tmp_path / "runs"
    _run_state(runs, "sess")
    transcript = _agent_transcript(tmp_path)
    with open(transcript, "a") as f:
        for tool_id in ("t1", "t2", "t1"):  # a streamed tool_use can repeat across lines
            f.write(json.dumps({"type": "assistant", "timestamp": "2026-09-18T10:02:00Z",
                                "message": {"id": "m4", "role": "assistant", "model": "claude-opus-5",
                                            "usage": _usage(50, 1),
                                            "content": [{"type": "tool_use", "id": tool_id}]}}) + "\n")
        f.write(json.dumps(_assistant("m5", "claude-sonnet-5", _usage(1, 1), RESULT,
                                      ts="2026-09-18T10:02:30Z")) + "\n")
    run_hook("subagent_stop.py", _stop_payload(sdlc_repo, transcript),
             env={"CLAUDE_PLUGIN_DATA": data, "SDLC_RUNS_DIR": str(runs)})
    [rec] = _records(data)
    assert rec["tool_calls"] == 2
    assert rec["peak_context"] == 1000 + 4000 + 100_000  # m1's input + cache write + cache read
    assert rec["run_id"] == "r-1"


def test_subagent_stop_records_non_sdlc_agents_without_a_result(tmp_path, sdlc_repo):
    data = str(tmp_path / "data")
    transcript = _agent_transcript(tmp_path, final="found nothing", prompt="AXIS: flows\nTrace")
    run_hook("subagent_stop.py", _stop_payload(sdlc_repo, transcript, "general-purpose"),
             env={"CLAUDE_PLUGIN_DATA": data})
    [rec] = _records(data)
    assert rec["role"] == "general-purpose" and "outcome" not in rec and "epic" not in rec


def test_subagent_stop_records_a_blocked_stop_but_nothing_outside_sdlc(tmp_path, sdlc_repo, plain_repo):
    data = str(tmp_path / "data")
    blocked = run_hook("subagent_stop.py",
                       _stop_payload(sdlc_repo, _agent_transcript(tmp_path, final="waiting")),
                       env={"CLAUDE_PLUGIN_DATA": data})
    assert blocked.returncode == 2
    [rec] = _records(data)
    assert rec["agent_id"] == "a1" and "outcome" not in rec
    run_hook("subagent_stop.py", _stop_payload(plain_repo, _agent_transcript(tmp_path)),
             env={"CLAUDE_PLUGIN_DATA": data})
    assert len(_records(data)) == 1


def _handback_transcript(tmp_path, message, final="I'll hand back now."):
    """An agent that ends with a SubagentHandback tool_use, then its tool result."""
    path = _agent_transcript(tmp_path, final=final)
    with open(path, "a") as f:
        for line in (
            {"type": "assistant", "timestamp": "2026-09-18T10:03:00Z",
             "message": {"id": "m9", "role": "assistant", "model": "claude-opus-5",
                         "usage": _usage(1, 1), "content": [
                             {"type": "tool_use", "id": "hb", "name": "SubagentHandback",
                              "input": {"message": message}}]}},
            {"type": "user", "timestamp": "2026-09-18T10:03:01Z",
             "message": {"role": "user", "content": [
                 {"type": "tool_result", "tool_use_id": "hb",
                  "content": [{"type": "text", "text": '{"success":true}'}]}]}},
        ):
            f.write(json.dumps(line) + "\n")
    return path


@pytest.mark.parametrize("extra", [{}, {"last_assistant_message": ""}])
def test_a_handback_only_result_passes_and_records_its_issue(tmp_path, sdlc_repo, extra):
    data = str(tmp_path / "data")
    transcript = _handback_transcript(tmp_path, "Done: PR #9.\n\n" + RESULT)
    proc = run_hook("subagent_stop.py", _stop_payload(sdlc_repo, transcript, **extra),
                    env={"CLAUDE_PLUGIN_DATA": data})
    assert proc.returncode == 0, proc.stderr
    [rec] = _records(data)
    assert (rec["issue"], rec["stage"], rec["outcome"]) == (13, "development", "done")


def test_the_metrics_scan_reads_a_handback_result(tmp_path, sdlc_repo):
    # With the check skipped (stop_hook_active) the record comes from the scan alone.
    data = str(tmp_path / "data")
    transcript = _handback_transcript(tmp_path, RESULT)
    run_hook("subagent_stop.py", _stop_payload(sdlc_repo, transcript, stop_hook_active=True),
             env={"CLAUDE_PLUGIN_DATA": data})
    [rec] = _records(data)
    assert (rec["issue"], rec["outcome"]) == (13, "done")


def test_a_handback_without_a_result_blocks_but_records(tmp_path, sdlc_repo):
    data = str(tmp_path / "data")
    transcript = _handback_transcript(tmp_path, "Done: PR #9, all green.")
    proc = run_hook("subagent_stop.py", _stop_payload(sdlc_repo, transcript),
                    env={"CLAUDE_PLUGIN_DATA": data})
    assert proc.returncode == 2 and "no SDLC-RESULT line" in proc.stderr
    [rec] = _records(data)
    assert "issue" not in rec and rec["tool_calls"] == 1


def test_a_handback_from_an_earlier_round_does_not_count(tmp_path, sdlc_repo):
    transcript = _handback_transcript(tmp_path, RESULT)
    with open(transcript, "a") as f:
        f.write(json.dumps({"type": "user", "message": {"role": "user", "content": "resume: fix x"}}) + "\n")
        f.write(json.dumps(_assistant("m10", "claude-opus-5", _usage(1, 1), "fixed x")) + "\n")
    proc = run_hook("subagent_stop.py", _stop_payload(sdlc_repo, transcript),
                    env={"CLAUDE_PLUGIN_DATA": str(tmp_path / "data")})
    assert proc.returncode == 2


def _run_state(runs_dir, session, epic=9, **extra):
    runs_dir.mkdir(exist_ok=True)
    (runs_dir / f"epic-{epic}.json").write_text(json.dumps(
        {"run_id": "r-1", "terminal": [11], "epic": epic, "session_id": session,
         "in_flight": {"13": "development", "14": "pr-review"}, **extra}))


def test_session_end_records_the_orchestrator_main_thread_only(tmp_path, sdlc_repo):
    data, runs = str(tmp_path / "data"), tmp_path / "runs"
    _run_state(runs, "sess")
    transcript = _write_jsonl(tmp_path / "sess.jsonl", [
        {"type": "user", "timestamp": "2026-09-18T09:00:00Z",
         "message": {"role": "user", "content": "/sdlc:run 9"}},
        _assistant("o1", "claude-sonnet-5", _usage(100, 200), ts="2026-09-18T09:00:05Z"),
        _assistant("o1", "claude-sonnet-5", _usage(100, 200), ts="2026-09-18T09:00:06Z"),
        _assistant("x1", "claude-opus-5", _usage(9999, 9999), sidechain=True),
        _assistant("o2", "claude-opus-5", _usage(1, 1), ts="2026-09-18T09:10:00Z"),
    ])
    proc = run_hook("session_end.py", {"session_id": "sess", "transcript_path": transcript,
                                       "cwd": sdlc_repo, "reason": "exit"},
                    env={"CLAUDE_PLUGIN_DATA": data, "SDLC_RUNS_DIR": str(runs)})
    assert proc.returncode == 0, proc.stderr
    [rec] = _records(data)
    assert rec["agent_type"] == rec["role"] == "orchestrator" and rec["epic"] == 9
    assert rec["models"] == ["claude-opus-5", "claude-sonnet-5"] and rec["turns"] == 2
    assert rec["tokens"]["claude-sonnet-5"]["output"] == 200
    assert rec["tokens"]["claude-opus-5"]["input"] == 1  # the sidechain line is not counted
    assert rec["duration_s"] == 600.0


def test_session_end_noop_outside_sdlc_repo(tmp_path, plain_repo):
    transcript = _write_jsonl(tmp_path / "sess.jsonl", [_assistant("o1", "m", _usage(1, 1))])
    run_hook("session_end.py", {"session_id": "s", "transcript_path": transcript,
                                "cwd": plain_repo}, env={"CLAUDE_PLUGIN_DATA": str(tmp_path / "d")})
    assert not os.path.exists(tmp_path / "d")


# --- SessionStart: compaction recovery and the orchestrator model --------------------------

def _session_start(cwd, tmp_path, **payload):
    proc = run_hook("session_start.py", {"cwd": cwd, "session_id": "sess", **payload},
                    env={"CLAUDE_ENV_FILE": str(tmp_path / "env.sh"), "GITHUB_TOKEN": "ghp_x",
                         "SDLC_RUNS_DIR": str(tmp_path / "runs")})
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"] if proc.stdout else ""


def test_compaction_restates_the_run_being_driven(tmp_path, sdlc_repo):
    _run_state(tmp_path / "runs", "sess")
    _run_state(tmp_path / "runs", "another-session", epic=77)
    ctx = [l for l in _session_start(sdlc_repo, tmp_path, source="compact").splitlines()
           if "rtk" not in l]
    assert len(ctx) <= 5
    text = "\n".join(ctx)
    assert "#9" in text and "r-1" in text and "#13 (development)" in text and "#14 (pr-review)" in text
    assert "#11" in text and "#77" not in text and "next-action" in text


def test_compaction_injects_nothing_without_run_state(tmp_path, sdlc_repo):
    _run_state(tmp_path / "runs", "another-session")
    assert "compacted" not in _session_start(sdlc_repo, tmp_path, source="compact")
    _run_state(tmp_path / "runs", "sess")
    assert "compacted" not in _session_start(sdlc_repo, tmp_path, source="startup")


@pytest.mark.parametrize("model,hint", [("claude-opus-5", True), ("claude-sonnet-5", False),
                                        ({"id": "claude-opus-5[1m]"}, True), (None, False)])
def test_session_start_flags_an_off_policy_orchestrator_model(tmp_path, sdlc_repo, model, hint):
    ctx = _session_start(sdlc_repo, tmp_path, source="startup", model=model)
    assert ("orchestrator policy is sonnet" in ctx) is hint
    if hint:
        assert "Session launched on opus" in ctx and "stale after /model" in ctx
        assert "never stop the run" in ctx
    assert "restart" not in ctx


# --- bin/sdlc-run -----------------------------------------------------------------------

SDLC_RUN = os.path.join(os.path.dirname(HOOKS), "bin", "sdlc-run")


def _sdlc_run(tmp_path, *args, cwd=None):
    fake = tmp_path / "fakebin"
    fake.mkdir(exist_ok=True)
    (fake / "claude").write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    (fake / "claude").chmod(0o755)
    # No inherited $SDLC_CONFIG: scripts/tests' conftest exports the sample config's, which
    # would win over `cwd`'s config when both suites run in one pytest call.
    env = {**{k: v for k, v in os.environ.items() if k != "SDLC_CONFIG"},
           "PATH": f"{fake}:{os.path.dirname(sys.executable)}:/usr/bin:/bin"}
    return subprocess.run([SDLC_RUN, *args], capture_output=True, text=True, env=env, timeout=10,
                          cwd=cwd)


def test_sdlc_run_starts_claude_on_the_policy_orchestrator_model(tmp_path):
    with open(os.path.join(HOOKS, "model_policy.json")) as f:
        model = json.load(f)["orchestrator"]["model"]
    proc = _sdlc_run(tmp_path, "9", "--permission-mode", "auto")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == ["--model", model, "/sdlc:run 9", "--permission-mode", "auto"]


def _repo_with_orchestrator(tmp_path, model):
    return _git_repo(tmp_path / "driven", {"repo": "o/r", "docRoot": "docs/sdlc",
                                           "pipeline": {"orchestrator": {"model": model}}})


def test_sdlc_run_uses_the_configured_orchestrator_model(tmp_path):
    repo = _repo_with_orchestrator(tmp_path, "opus")
    proc = _sdlc_run(tmp_path, "9", cwd=repo)
    assert proc.stdout.splitlines() == ["--model", "opus", "/sdlc:run 9"], proc.stderr


def test_sdlc_run_falls_back_to_the_policy_model_without_a_config(tmp_path):
    with open(os.path.join(HOOKS, "model_policy.json")) as f:
        model = json.load(f)["orchestrator"]["model"]
    proc = _sdlc_run(tmp_path, "9", cwd=_git_repo(tmp_path / "plain"))
    assert proc.stdout.splitlines()[:2] == ["--model", model]


def test_sdlc_run_ignores_a_blank_configured_model(tmp_path):
    with open(os.path.join(HOOKS, "model_policy.json")) as f:
        model = json.load(f)["orchestrator"]["model"]
    proc = _sdlc_run(tmp_path, "9", cwd=_repo_with_orchestrator(tmp_path, "  "))
    assert proc.stdout.splitlines()[:2] == ["--model", model]


@pytest.mark.parametrize("configured,session,hint", [
    ("opus", "claude-opus-5-5", False), ("opus", "claude-sonnet-5-5", True),
    ("claude-opus-5-5", "claude-opus-5-5", False), ("claude-opus-5-5", "claude-sonnet-5-5", True)])
def test_session_start_hint_follows_the_configured_orchestrator_model(tmp_path, configured, session, hint):
    repo = _repo_with_orchestrator(tmp_path, configured)
    ctx = _session_start(repo, tmp_path, source="startup", model=session)
    assert ("orchestrator policy is" in ctx) is hint
    if hint:
        assert "orchestrator policy is opus" in ctx


def test_sdlc_run_needs_a_number(tmp_path):
    proc = _sdlc_run(tmp_path)
    assert proc.returncode == 2 and "usage: sdlc-run" in proc.stderr


def test_skill_frontmatter_sets_no_model():
    # A skill `model:` would override the session's (and pipeline.orchestrator.model's) model.
    with open(os.path.join(os.path.dirname(HOOKS), "skills", "run", "SKILL.md")) as f:
        head = f.read().split("\n---", 1)[0] + "\n"
    assert "\nname: run\n" in head and "\nmodel:" not in head


def test_agent_frontmatter_models_match_the_policy():
    with open(os.path.join(HOOKS, "model_policy.json")) as f:
        policy = json.load(f)
    models = {**policy["models"], "dev-worker": policy["fanout"]["development"]["model"]}
    agents = os.path.join(os.path.dirname(HOOKS), "agents")
    for name in os.listdir(agents):
        role = name[:-len(".md")]
        with open(os.path.join(agents, name)) as f:
            head = f.read().split("\n---", 1)[0]
        want = models["arch-review"] if role == "design-review" else models[role]
        assert f"\nmodel: {want}" in head, role


# --- reviewDepth: light (light-review-profile) ---

def _light_runs(tmp_path, depth):
    runs = tmp_path / "runs"
    runs.mkdir(exist_ok=True)
    (runs / "initiative-profiles.cache").write_text(json.dumps(
        {"5": {"initiative": 2, "name": "spike", "reviewDepth": depth}}))
    return {"SDLC_RUNS_DIR": str(runs)}


@pytest.mark.parametrize("parent,prompt", [
    ("sdlc:design-review", "ROLE: lld-review ISSUE: 5\nReview"),
    ("sdlc:pr-review", "ROLE: pr-review ISSUE: 5 EPIC: 3\nReview")])
def test_agent_guard_denies_fanout_under_a_light_review_initiative(tmp_path, sdlc_repo, parent,
                                                                   prompt):
    _parent_transcript(tmp_path, "p1", prompt)
    out = launch(sdlc_repo, tmp_path, "general-purpose", parent=("p1", parent),
                 env=_light_runs(tmp_path, "light"))
    assert out["permissionDecision"] == "deny" and "reviewDepth: light" in \
        out["permissionDecisionReason"]


def test_agent_guard_allows_fanout_under_a_full_review_initiative(tmp_path, sdlc_repo):
    # Positive control: the same unit at the default depth still fans out.
    _parent_transcript(tmp_path, "p1", "ROLE: lld-review ISSUE: 5\nReview")
    out = launch(sdlc_repo, tmp_path, "general-purpose", model="sonnet",
                 parent=("p1", "sdlc:design-review"), env=_light_runs(tmp_path, "full"))
    assert forced_model(out) == "opus"


def test_subagent_start_names_a_light_review_depth(initiative_repo, tmp_path):
    hint = {"initiative": 2, "name": "spike", "reviewDepth": "light"}
    ctx = _initiative_ctx(initiative_repo, tmp_path, "ROLE: pr-review ISSUE: 5 EPIC: 3",
                          hints={"5": hint})
    assert "reviewDepth: light" in ctx and "skips the mutation probe" in ctx


# --- SessionStart: ambient token locally ---------------------------------------------------

def _token_start(tmp_path, config, env):
    tmp_path.mkdir(parents=True, exist_ok=True)
    repo = _git_repo(tmp_path / "r", {"repo": "o/r", **config})
    env_file = tmp_path / "env.sh"
    proc = run_hook("session_start.py", {"cwd": repo}, env={"CLAUDE_ENV_FILE": str(env_file), **env})
    ctx = json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"] if proc.stdout else ""
    return env_file.read_text(), ctx


def test_local_ambient_gh_token_exports_no_token_plumbing(tmp_path):
    content, ctx = _token_start(tmp_path, {"tokenEnv": "MY_GH_TOKEN"}, {"GH_TOKEN": "ghp_direnv"})
    # The rtk hint says "token saver" where rtk is missing (CI); it is not token plumbing.
    assert "GH_TOKEN" not in content and "token" not in ctx.lower().replace("token saver", "")


def test_cloud_ambient_gh_token_is_still_overridden_by_token_env(tmp_path):
    # Positive control: the cloud presets GH_TOKEN to a proxy placeholder.
    content, _ = _token_start(tmp_path, {"tokenEnv": "MY_GH_TOKEN"},
                            {"GH_TOKEN": "placeholder", "MY_GH_TOKEN": "ghp_env",
                             "CLAUDE_CODE_REMOTE": "true"})
    assert 'export GITHUB_TOKEN="$MY_GH_TOKEN"' in content


def _gh_login(tmp_path):
    conf = tmp_path / "ghconf"
    conf.mkdir(parents=True, exist_ok=True)
    (conf / "hosts.yml").write_text("github.com:\n    user: someone\n    git_protocol: ssh\n")
    return {"GH_CONFIG_DIR": str(conf)}


def test_local_gh_login_silences_the_missing_token_warning(tmp_path):
    _, ctx = _token_start(tmp_path, {"tokenEnv": "MY_GH_TOKEN"}, _gh_login(tmp_path))
    assert "yield no token" not in ctx
    _, ctx = _token_start(tmp_path / "b", {}, _gh_login(tmp_path / "b"))
    assert "GITHUB_TOKEN is unset" not in ctx


def test_a_cloud_container_placed_local_still_overrides_the_placeholder(tmp_path):
    # SDLC_PLACEMENT names the Epic placement; the container's GH_TOKEN is still a placeholder.
    content, _ = _token_start(tmp_path, {"tokenEnv": "MY_GH_TOKEN"},
                              {"GH_TOKEN": "placeholder", "MY_GH_TOKEN": "ghp_env",
                               "CLAUDE_CODE_REMOTE": "true", "SDLC_PLACEMENT": "local"})
    assert 'export GITHUB_TOKEN="$MY_GH_TOKEN"' in content


def test_local_without_gh_login_still_warns(tmp_path):
    _, ctx = _token_start(tmp_path, {"tokenEnv": "MY_GH_TOKEN"}, {})
    assert "yield no token" in ctx


def test_a_fanout_handoff_result_is_a_valid_sdlc_result():
    """A reviewer with no Agent tool hands its fan-out to the orchestrator
    (review-fanout.md, "The orchestrator fans out for you"); SubagentStop must accept it."""
    sys.path.insert(0, HOOKS)
    from _common import sdlc_result
    line = ('SDLC-RESULT: {"issue": 7, "stage": "lld-review", "outcome": "blocked", '
            '"fanout": "unavailable", "axes": ["completeness", "flows"]}')
    result, problem = sdlc_result(line)
    assert problem is None and result["axes"] == ["completeness", "flows"]


# --- edit_guard: a review role edits only inside its detached review worktree ---------------

def edit_guard(path, cwd, agent_type=None, tool="Edit", root=None, prompt="ROLE: pr-review ISSUE: 12\nReview"):
    key = "notebook_path" if tool == "NotebookEdit" else "file_path"
    session = tempfile.mkdtemp(prefix="sdlc-edit-guard-")
    payload = {"tool_name": tool, "tool_input": {key: path}, "tool_use_id": "t1",
               "cwd": cwd, "transcript_path": os.path.join(session, "s.jsonl")}
    if agent_type:
        payload.update(agent_id="a1", agent_type=agent_type)
        if prompt is not None:
            os.makedirs(os.path.join(session, "s", "subagents"))
            with open(os.path.join(session, "s", "subagents", "agent-a1.jsonl"), "w") as f:
                for p in ([prompt] if isinstance(prompt, str) else prompt):
                    f.write(json.dumps({"type": "user", "message": {"role": "user", "content": p}}) + "\n")
    proc = run_hook("edit_guard.py", payload)
    assert proc.returncode == 0, proc.stderr
    if not proc.stdout.strip():
        return None
    out = json.loads(proc.stdout)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    return out["permissionDecisionReason"]


@pytest.fixture
def review_repo(tmp_path):
    root = tmp_path / "wt"
    root.mkdir()
    repo = _git_repo(tmp_path / "driven", {"repo": "o/r", "docRoot": "docs/sdlc",
                                            "pipeline": {"worktrees": {"root": str(root)}}})
    return repo, root


@pytest.mark.parametrize("tool", ["Edit", "Write", "MultiEdit", "NotebookEdit"])
def test_edit_guard_allows_a_reviewer_inside_its_review_worktree(review_repo, tool):
    repo, root = review_repo
    path = str(root / "sdlc-review-12" / "src" / "guard.ts")
    assert edit_guard(path, repo, "sdlc:pr-review", tool=tool) is None


@pytest.mark.parametrize("where", ["dev", "main", "prefix-dir", "sibling", "other-unit",
                                   "prefix-only", "longer-number"])
def test_edit_guard_denies_a_reviewer_elsewhere(review_repo, where):
    repo, root = review_repo
    path = {"dev": str(root / "sdlc-dev-12" / "src" / "guard.ts"),
            "main": os.path.join(repo, "src", "guard.ts"),
            "prefix-dir": str(root / "sdlc-review-12"),
            "sibling": str(root / "sdlc-review-12" / ".." / "sdlc-dev-12" / "a.ts"),
            "other-unit": str(root / "sdlc-review-13" / "a.ts"),
            "prefix-only": str(root / "sdlc-review-evil" / "a.ts"),
            "longer-number": str(root / "sdlc-review-123" / "a.ts")}[where]
    for role in ("sdlc:pr-review", "sdlc:design-review", "sdlc:product-review"):
        reason = edit_guard(path, repo, role)
        assert reason and "review worktree" in reason


@pytest.mark.parametrize("agent", [None, "sdlc:development", "sdlc:architecture", "general-purpose"])
def test_edit_guard_leaves_other_roles_alone(review_repo, agent):
    repo, root = review_repo
    assert edit_guard(os.path.join(repo, "src", "x.ts"), repo, agent) is None


def test_edit_guard_fails_closed_for_a_reviewer_outside_a_driven_repo(plain_repo):
    reason = edit_guard(os.path.join(plain_repo, "x.ts"), plain_repo, "sdlc:pr-review")
    assert reason and "no sdlc-pipeline.config.json" in reason
    assert edit_guard(os.path.join(plain_repo, "x.ts"), plain_repo, "sdlc:development") is None


@pytest.mark.parametrize("prompt", [None, "Review this PR"])
def test_edit_guard_denies_a_reviewer_with_no_unit_number(review_repo, prompt):
    repo, root = review_repo
    reason = edit_guard(str(root / "sdlc-review-12" / "a.ts"), repo, "sdlc:pr-review",
                        prompt=prompt)
    assert reason and "ISSUE: <n>" in reason


def test_edit_guard_rebinds_a_reviewer_resumed_onto_a_new_unit(review_repo):
    """Regression (resumed-reviewer-stale-worktree-guard): a pr-review agent resumed from #12
    onto #14 was held to sdlc-review-12, so its probe in sdlc-review-14 was denied."""
    repo, root = review_repo
    briefs = ["ROLE: pr-review ISSUE: 12\nReview", "Probe result?",
              [{"type": "tool_result", "tool_use_id": "t", "content": "ROLE: pr-review ISSUE: 99"}],
              "ROLE: pr-review ISSUE: 14\nReview the next unit"]
    assert edit_guard(str(root / "sdlc-review-14" / "a.ts"), repo, "sdlc:pr-review",
                      prompt=briefs) is None
    # Positive control: the old unit's tree is now out of bounds.
    assert edit_guard(str(root / "sdlc-review-12" / "a.ts"), repo, "sdlc:pr-review",
                      prompt=briefs)


def test_edit_guard_rebinds_a_reviewer_resumed_by_send_message(review_repo):
    """Regression (pr-review-probe-guard-stale-worktree): a SendMessage resume arrives as
    "The coordinator sent a message while you were working:\n<brief>", so the new ISSUE header
    sat on line 2 and the guard kept the reviewer on its first unit's tree."""
    repo, root = review_repo
    briefs = ["ROLE: pr-review ISSUE: 12\nReview",
              "The coordinator sent a message while you were working:\n"
              "ROLE: pr-review ISSUE: 14 EPIC: 9\nReview the next PR"]
    assert edit_guard(str(root / "sdlc-review-14" / "a.ts"), repo, "sdlc:pr-review",
                      prompt=briefs) is None
    # Positive control: a wrapped message with no header leaves the binding alone.
    assert edit_guard(str(root / "sdlc-review-12" / "a.ts"), repo, "sdlc:pr-review",
                      prompt=["ROLE: pr-review ISSUE: 12\nReview",
                              "The coordinator sent a message while you were working:\nAny news?"]) is None


def test_edit_guard_denies_a_reviewer_with_no_path(review_repo):
    repo, root = review_repo
    reason = edit_guard("", repo, "sdlc:pr-review")
    assert reason and "review worktree" in reason


def test_edit_guard_holds_a_review_fanout_child_read_only(review_repo):
    repo, root = review_repo
    path = str(root / "sdlc-review-12" / "a.ts")
    reason = edit_guard(path, repo, "general-purpose",
                        prompt="PARENT: pr-review ISSUE: 12\nAXIS: edges\nFind gaps")
    assert reason and "fan-out child is read-only" in reason
    # A general-purpose agent nobody stamped (no review parent) stays unguarded.
    assert edit_guard(path, repo, "general-purpose", prompt="AXIS: edges\nFind gaps") is None
    assert edit_guard(path, repo, "general-purpose",
                      prompt="PARENT: development ISSUE: 12\nGo") is None


def test_bash_guard_holds_a_review_fanout_child_read_only(tmp_path, sdlc_repo):
    sub = tmp_path / "s" / "subagents"
    sub.mkdir(parents=True)
    for agent, prompt in (("child", "PARENT: pr-review ISSUE: 12\nAXIS: edges"),
                          ("orch", "PARENT: pr-review ISSUE: 12 AXIS: edges\nBrief"),
                          ("lld", "PARENT: `lld-review` ISSUE: `12` AXIS: footprints\nBrief"),
                          ("free", "AXIS: edges")):
        (sub / f"agent-{agent}.jsonl").write_text(json.dumps(
            {"type": "user", "message": {"role": "user", "content": prompt}}) + "\n")

    def run(agent, command):
        proc = run_hook("bash_guard.py", {
            "tool_name": "Bash", "tool_input": {"command": command}, "cwd": sdlc_repo,
            "agent_id": agent, "agent_type": "general-purpose",
            "transcript_path": str(tmp_path / "s.jsonl")})
        assert proc.returncode == 0, proc.stderr
        return proc.stdout.strip()

    assert "read-only" in run("child", "git commit -m x")
    assert "orchestrator" in run("child", 'python3 "$SDLC" record-pr-review 12 --verdict clean')
    assert run("child", 'python3 "$SDLC" pr-checks 12') == ""
    # An orchestrator-launched axis agent (cloud fallback) carries the same header.
    assert "read-only" in run("orch", "git commit -m x")
    # A design-review child names its parent by stage (arch-review / lld-review), backticked or not.
    assert "read-only" in run("lld", "git commit -m x")
    assert run("free", "git commit -m x") == ""  # unstamped agent: not a review child


def _tools_ctx(sdlc_repo, env, agent_type="sdlc:development"):
    proc = run_hook("subagent_start.py", {"agent_id": "a1", "agent_type": agent_type,
                                          "cwd": sdlc_repo},
                    env={"CLAUDE_PLUGIN_ROOT": "/plug", "SDLC_PLACEMENT": "",
                         "CLAUDE_CODE_REMOTE": "", **env})
    return json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]


def test_subagent_start_makes_no_agent_tool_claim(sdlc_repo):
    # The harness, not the hook, decides whether a subagent gets Agent; agents read their own tool list.
    assert "Agent tool" not in _tools_ctx(sdlc_repo, {})
    assert "Agent tool" not in _tools_ctx(sdlc_repo, {"SDLC_PLACEMENT": "cloud"})


def test_subagent_start_adds_the_ste_lite_line(sdlc_repo):
    assert "STE-lite: one instruction per sentence" in _tools_ctx(sdlc_repo, {})


def test_subagent_start_adds_the_graphify_line_only_with_a_graph(sdlc_repo):
    assert "graphify" not in _tools_ctx(sdlc_repo, {})
    graph = os.path.join(sdlc_repo, "graphify-out")
    os.makedirs(graph)
    open(os.path.join(graph, "graph.json"), "w").write("{}")
    ctx = _tools_ctx(sdlc_repo, {})
    assert "Run `graphify query` before the first Grep" in ctx and graph in ctx
    assert "git diff origin/<base>...HEAD" in ctx


def test_done_with_concerns_needs_a_one_line_concern():
    sys.path.insert(0, HOOKS)
    from _common import sdlc_result
    base = 'SDLC-RESULT: {"issue": 7, "stage": "development", "outcome": "done-with-concerns"'
    result, problem = sdlc_result(base + ', "concern": "retry path untested under load"}')
    assert problem is None and result["concern"].startswith("retry")
    for tail in ("}", ', "concern": ""}', ', "concern": "' + "x" * 201 + '"}'):
        assert sdlc_result(base + tail)[0] is None
    # Positive control: plain done needs no concern.
    assert sdlc_result('SDLC-RESULT: {"issue": 7, "stage": "development", "outcome": "done"}')[1] is None


def test_done_with_concerns_is_development_only():
    sys.path.insert(0, HOOKS)
    from _common import sdlc_result
    line = ('SDLC-RESULT: {"issue": 7, "stage": "lld", "outcome": "done-with-concerns", '
            '"concern": "x"}')
    assert "development outcome" in sdlc_result(line)[1]


def test_prompt_header_strips_backticks_from_every_value():
    from _common import prompt_header
    head = prompt_header("ROLE: `lld-review` ISSUE: `#12` EPIC: **7**\nbody")
    assert head == {"role": "lld-review", "issue": "12", "epic": "7"}


def test_agent_guard_gives_arch_review_its_skip_threshold(sdlc_repo, tmp_path):
    # SubagentStart never sees the delegation prompt, so the launch carries the bar.
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "skip-thresholds.cache").write_text(json.dumps({"12": 85}))

    def prompt(p):
        out = launch(sdlc_repo, tmp_path, "sdlc:design-review", prompt=p,
                     env={"SDLC_RUNS_DIR": str(runs)})
        return (out or {}).get("updatedInput", {}).get("prompt", p)

    assert prompt("ROLE: `arch-review` ISSUE: `12` EPIC: 9\nReview").endswith(
        "Skip threshold: 85 (#12's profile bar: Gate B is skipped only when your confidence is "
        "strictly above it).")
    # Positive controls: lld-review gets no bar; an unrecorded unit gets none either.
    assert "Skip threshold" not in prompt("ROLE: lld-review ISSUE: 12 EPIC: 9")
    assert "Skip threshold" not in prompt("ROLE: arch-review ISSUE: 13 EPIC: 9")


def test_reviewers_may_still_read_and_restore(sdlc_repo):
    # Positive control: the probe's revert and read-only git stay allowed.
    for cmd in ("git restore src/a.ts", "git diff origin/main...HEAD", "git show origin/issue-5:a.md",
                "git fetch origin"):
        assert guard(cmd, sdlc_repo, "sdlc:pr-review") is None, cmd


def test_mark_issue_closed_is_denied_to_the_run_driving_main_thread(sdlc_repo, live):
    assert "close-issue" in guard(CP + "mark-issue-closed 5", sdlc_repo, **live)
    assert guard(CP + "close-issue 5 --repo-path /r", sdlc_repo, **live) is None
