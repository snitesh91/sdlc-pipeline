"""Regression + positive-control tests for the 2026-12-03 retro (fork D): parked units leave
in_flight (R8), ...

Each regression goes RED against the pre-fix code; its positive control stays GREEN either way."""
import pytest

import sdlc_next as s
from tests.test_v2_phase_tasks import FakeGh


# ---- R8: mark-blocked / mark-needs-human release the unit from in_flight ----

@pytest.fixture
def _held(monkeypatch, tmp_path):
    monkeypatch.setenv("SDLC_RUNS_DIR", str(tmp_path))
    monkeypatch.setattr(s, "_release_parked_unit", lambda *a, **k: {})
    s._write_run_state(9, {"run_id": "r", "terminal": [], "in_flight": {"7": "development",
                                                                        "8": "pr-review"}})
    gh = FakeGh([{"number": 6}, {"number": 7, "parent": 9}, {"number": 8, "parent": 9}])
    gh._run = None
    return gh


@pytest.mark.parametrize("park", [
    lambda gh: s.cmd_mark_blocked(gh, 7, dep=6),
    lambda gh: s.cmd_mark_needs_human(gh, 7, "needs a decision"),
])
def test_parking_a_unit_releases_it_so_edit_issue_works(_held, park):
    park(_held)
    assert s.read_run_state(9)["in_flight"] == {"8": "pr-review"}
    assert s.live_runs_holding(7) == []


def test_a_classifier_denied_park_keeps_the_unit_in_flight(_held):
    # Positive control: that park resumes in the next run, so it stays held.
    s.cmd_mark_needs_human(_held, 7, "denied", classifier_denied="push")
    assert "7" in s.read_run_state(9)["in_flight"]


# ---- R7: a requiredWorkflows entry can require a non-Actions check run by name ----

def _gh_checks(checks):
    from tests.test_sdlc_next import ScriptedRunner
    import json
    runner = ScriptedRunner({("gh", "pr", "checks", "5", "--repo", s.GitHub().repo, "--json",
                              "name,state,bucket,link,workflow"): json.dumps(checks)})
    return s.GitHub(runner=runner)


_XCODE = {"name": "KipsaStub | Stage PR compile", "state": "SUCCESS", "bucket": "pass",
          "link": "", "workflow": ""}


def test_a_named_check_run_satisfies_its_required_entry(monkeypatch):
    monkeypatch.setitem(s.CONFIG, "requiredWorkflows", [
        {"workflow": "Xcode Cloud", "check": _XCODE["name"], "suite": "ios"}])
    checks = _gh_checks([dict(_XCODE)]).pr_checks(5)
    assert s.workflow_check_state(checks, "Xcode Cloud") == "passing"


def test_an_entry_without_a_check_key_leaves_unnamed_runs_alone(monkeypatch):
    # Positive control: without `check`, a non-Actions run still matches nothing.
    monkeypatch.setitem(s.CONFIG, "requiredWorkflows", [
        {"workflow": "Xcode Cloud", "suite": "ios"}])
    checks = _gh_checks([dict(_XCODE)]).pr_checks(5)
    assert s.workflow_check_state(checks, "Xcode Cloud") == "missing"


# ---- R2: open-dev-pr --allow-empty on a branch never pushed (GitHub 422 head invalid) ----

from tests.test_retro_control_plane import _EmptyBranchGh, _empty_runner  # noqa: E402


class _UnpushedGh(_EmptyBranchGh):
    def pr_create(self, base, head, title, body, draft=False):
        self.attempts += 1
        if not self.has_commit:
            raise s.GhError('HTTP 422: Validation Failed (https://docs.github.com/rest) '
                            '{"resource":"PullRequest","field":"head","code":"invalid"}')
        return 42


def test_allow_empty_pushes_an_unpushed_branch_then_opens_the_pr():
    gh = _UnpushedGh()
    result = s.cmd_open_dev_pr(gh, 10, "t", "b", "s", allow_empty=True, runner=_empty_runner(gh))
    assert result["created"] is True and result["pr"] == 42 and "empty_commit" in result


def test_without_allow_empty_an_unpushed_branch_still_refuses():
    # Positive control: no flag, no commit or push.
    gh = _UnpushedGh()
    runner = _empty_runner(gh)
    with pytest.raises(s.GhError):
        s.cmd_open_dev_pr(gh, 10, "t", "b", "s", runner=runner)
    assert not any("commit" in c for c in runner.calls)


# ---- G1: a deflake whose red jobs were cancelled re-runs them whole ----

from tests.test_retro_0930_ci import _link, _log  # noqa: E402
from tests.test_retro_1109_deflake import RED_LOG, WF, _rerun_runner  # noqa: E402


def test_a_cancelled_red_job_gets_its_run_re_run_whole(monkeypatch):
    monkeypatch.setattr(s, "REQUIRED_WORKFLOWS", ({"workflow": WF},))
    checks = [{"name": "Integration Tests", "bucket": "cancel", "link": _link(11, 111),
               "workflow": WF}]
    runner = _rerun_runner(checks, {111: _log("The operation was canceled.")})
    runner.prefix_responses[("gh", "run", "rerun")] = ""
    result = s.cmd_rerun_checks(s.GitHub(runner=runner), 42, failed_only=True)
    assert result["rerun"] == [11] and result["not_deflakable"] == []
    assert ["gh", "run", "rerun", "11", "--failed", "--repo", "owner/repo"] in runner.calls


def test_a_cancelled_run_of_a_non_required_workflow_is_never_re_run(monkeypatch):
    # Regression: a cancelled deploy on the head SHA was re-run whole.
    monkeypatch.setattr(s, "REQUIRED_WORKFLOWS", ({"workflow": WF},))
    checks = [{"name": "deploy", "bucket": "cancel", "link": _link(21, 211),
               "workflow": "Deploy"}]
    runner = _rerun_runner(checks, {211: _log("The operation was canceled.")})
    result = s.cmd_rerun_checks(s.GitHub(runner=runner), 42, failed_only=True)
    assert result["rerun"] == []
    assert not [c for c in runner.calls if c[:3] == ["gh", "run", "rerun"]]


def test_a_failed_job_beside_a_cancelled_one_gets_no_whole_rerun():
    # Positive control: a real failure keeps the old path (a spec-less cancelled job beside
    # it leaves the workflow not deflakable), never a silent whole rerun.
    checks = [{"name": "Integration Tests", "bucket": "fail", "link": _link(11, 111),
               "workflow": WF},
              {"name": "Integration Tests 2", "bucket": "cancel", "link": _link(11, 112),
               "workflow": WF}]
    runner = _rerun_runner(checks, {111: RED_LOG, 112: _log("canceled")})
    result = s.cmd_rerun_checks(s.GitHub(runner=runner), 42, failed_only=True)
    assert result["not_deflakable"] == [WF]
    assert not [c for c in runner.calls if c[:3] == ["gh", "run", "rerun"]]


# ---- R1: a live epic worktree whose branch is gone from origin never pushes its old copy ----

from tests.test_v2_phase_tasks import (_advance_origin, _git, _live_epic_worktree,  # noqa: E402
                                       repo)  # noqa: F401


def _orphaned(repo, tmp_path):
    gh = FakeGh([{"number": 9, "labels": ["type:epic"]}])
    wt = _live_epic_worktree(repo, tmp_path)
    _git("push", "-q", "origin", ":refs/heads/epic-9", cwd=repo)
    _git("fetch", "-q", "--prune", "origin", cwd=repo)
    _advance_origin(repo, "main", "stitch.txt", "the rework\n")
    return gh, wt


def test_an_orphaned_live_epic_worktree_moves_to_the_latest_base(repo, tmp_path):
    gh, wt = _orphaned(repo, tmp_path)
    result = s.cmd_worktree_add(gh, 9, unit="epic", repo_path=str(repo))
    assert result["rebased_to_base"] is True and result["origin_missing"] is False
    assert (wt / "stitch.txt").exists()
    assert _git("rev-parse", "origin/epic-9", cwd=repo) == _git("rev-parse", "origin/main",
                                                                  cwd=repo)


def test_an_orphaned_copy_with_its_own_commits_keeps_them_on_a_backup_ref(repo, tmp_path):
    gh, wt = _orphaned(repo, tmp_path)
    (wt / "old.txt").write_text("old\n")
    _git("add", "old.txt", cwd=wt)
    _git("commit", "-qm", "old work", cwd=wt)
    result = s.cmd_worktree_add(gh, 9, unit="epic", repo_path=str(repo))
    # Regression: real unpushed work was reset away; now it refuses and keeps a backup.
    assert result["refused"] is True and result["stale_backup"].startswith("epic-9-stale-")
    assert "old.txt" in _git("show", "--name-only", result["stale_backup"], cwd=repo)
    assert (wt / "old.txt").exists()
    assert "epic-9" not in _git("branch", "-r", cwd=repo)


def test_a_live_epic_worktree_whose_branch_is_on_origin_is_resumed_as_before(repo, tmp_path):
    # Positive control: origin still has the branch, so nothing is reset.
    gh = FakeGh([{"number": 9, "labels": ["type:epic"]}])
    _live_epic_worktree(repo, tmp_path)
    result = s.cmd_worktree_add(gh, 9, unit="epic", repo_path=str(repo))
    assert result["synced_to_origin"] is True and "rebased_to_base" not in result


def test_ensure_branch_on_origin_never_pushes_a_local_ref_behind_its_base(repo):
    _git("branch", "epic-9", "main", cwd=repo)
    _advance_origin(repo, "main", "stitch.txt", "the rework\n")
    assert s.ensure_branch_on_origin(str(repo), "epic-9") == "created"
    assert _git("rev-parse", "origin/epic-9", cwd=repo) == _git("rev-parse", "origin/main",
                                                                  cwd=repo)


def test_ensure_branch_on_origin_still_pushes_a_current_local_ref(repo):
    # Positive control: a local ref holding the base's tip is pushed as-is.
    _git("fetch", "-q", "origin", cwd=repo)
    _git("branch", "epic-9", "origin/main", cwd=repo)
    assert s.ensure_branch_on_origin(str(repo), "epic-9") == "pushed-local"
