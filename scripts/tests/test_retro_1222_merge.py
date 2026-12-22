"""Retro 2026-12-22 (merge, release, landing, retries, `ref`). Each regression fails on the
pre-fix code; its positive control passes either way."""
import pytest

import sdlc_next as s
from sdlc import release as r
from sdlc.plugin_docs import cmd_ref
from tests.test_retro_1203_release import SHA, _gh as _release_gh, _record_all, runner as _release_runner
from tests.test_retro_1109_standing import _rtb
from tests.test_sdlc_next import _clean_pipeline_comments
from tests.test_v2_phase_tasks import FakeGh, _advance_origin, _git, repo  # noqa: F401


# --- merge-pr syncs a behind branch itself ----------------------------------------------

class _Behind(FakeGh):
    def __init__(self, checks=(), comments=None, dirty=""):
        super().__init__([{"number": 9, "labels": ["type:epic"]},
                          {"number": 31, "labels": ["type:task"], "parent": 9}])
        self.head, self.checks, self.synced, self.merged, self.dirty = "old", list(checks), [], [], dirty
        self.comments = _clean_pipeline_comments() if comments is None else comments
        self.branch_behind_by = lambda branch, base="main": 2
        self.base_delta_files = lambda head, base="main": ["backend/a.ts"]
        self.pr_files = lambda n: ["other/x.ts"]
        self.pr_checks = lambda n: list(self.checks)
        self.pr_view = lambda n, fields="": {"state": "OPEN", "baseRefName": "epic-9",
                                             "comments": [], "headRefOid": self.head}
        self.issue_view = lambda n: {"state": "OPEN", "body": "", "comments": self.comments}
        self.pr_merge = lambda n, **k: self.merged.append(k["match_head"])
        self.pr_ready = lambda n: None
        self.pr_comment = lambda n, body: None
        self._run = lambda argv: self.dirty if "status" in argv else ""


@pytest.fixture
def behind(monkeypatch):
    import sdlc.checks as c

    def make(conflict=False, tree=None, **kw):
        gh = _Behind(**kw)

        def sync(gh_, path, issue, runner=None, base=None):
            gh.synced.append(base)
            if conflict:
                return {"issue": issue, "unit": "issue", "branch": "issue-31", "base": base,
                        "synced": False, "conflict": True, "conflicting_files": ["a.ts"]}
            gh.head = "new"
            return {"issue": issue, "base": base, "synced": True}
        monkeypatch.setattr(c, "cmd_sync_branch", sync, raising=False)
        monkeypatch.setattr(c, "worktree_path_for_branch", lambda *a, **k: tree, raising=False)
        monkeypatch.setattr(c, "_finalize_merged_pr",
                            lambda gh_, pr, n, p, b, f, extra, run_id=None: {"merged": True, **extra})
        return gh
    return make


def test_merge_pr_syncs_a_behind_task_pr_and_merges_at_the_new_head(behind):
    gh = behind()
    out = s.cmd_merge_pr(gh, 42, 31)
    assert out["merged"] is True and out["synced"] is True
    assert gh.synced == ["epic-9"] and gh.merged == ["new"]


def test_merge_pr_syncs_then_waits_when_checks_ran_on_the_old_head(behind):
    gh = behind(checks=[{"name": "ci", "bucket": "pass", "workflow": "Other"}])
    out = s.cmd_merge_pr(gh, 42, 31)
    assert out["merged"] is False and out["synced"] is True and gh.merged == []


def test_merge_pr_syncs_then_waits_for_a_required_suite(behind, monkeypatch):
    import sdlc.checks as c
    monkeypatch.setattr(c, "missing_required_workflows", lambda *a, **k: ["Backend CI"])
    gh = behind()
    out = s.cmd_merge_pr(gh, 42, 31)
    assert out["awaiting_checks"] == ["Backend CI"] and out["synced"] is True and gh.merged == []


def test_merge_pr_returns_the_sync_conflict(behind):
    gh = behind(conflict=True)
    out = s.cmd_merge_pr(gh, 42, 31)
    assert out["merged"] is False and out["conflicting_files"] == ["a.ts"] and gh.merged == []


def test_merge_pr_never_syncs_an_unreviewed_or_dirty_unit(behind):
    """Positive control for the guards: no clean review, or uncommitted work, moves nothing."""
    gh = behind(comments=[])
    assert s.cmd_merge_pr(gh, 42, 31)["missing_evidence"] and gh.synced == []
    gh = behind(tree="/wt", dirty=" M a.ts\n")
    out = s.cmd_merge_pr(gh, 42, 31)
    assert "uncommitted" in out["reason"] and gh.synced == [] and gh.merged == []


# --- release-step / merge-release -------------------------------------------------------

def test_a_before_merge_child_holds_the_pr_not_the_checks():
    gh = _release_gh([{"number": 70, "labels": ["type:task", "release:before-merge"], "parent": 50}])
    assert r.cmd_release_step(gh, 50, runner=_release_runner())["action"] == "run-checks"
    _record_all(gh)
    out = r.cmd_release_step(gh, 50, runner=_release_runner())
    assert out["action"] == "wait-before-merge" and out["before_merge"] == [70]


def test_an_ordinary_child_is_still_a_fix_task():
    """Positive control."""
    gh = _release_gh([{"number": 70, "labels": ["type:task"], "parent": 50}])
    assert r.cmd_release_step(gh, 50, runner=_release_runner())["action"] == "fix"


class _Ws:
    retained = None

    def __init__(self, *a, **k):
        self.path = "/ws"

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def back_merge(monkeypatch):
    import sdlc.design_gates as dg
    import sdlc.worktrees as wt
    monkeypatch.setattr(r, "integration_base_branch", lambda: "development")
    monkeypatch.setattr(wt, "BranchWorkspace", _Ws)
    monkeypatch.setattr(dg, "git_reconcile_branch", lambda *a, **k: None)  # pushes nothing
    gh = _release_gh()
    _record_all(gh)

    def merge(contained):
        base = _release_runner()

        def run(argv):
            if "--is-ancestor" in argv and not contained:
                raise s.GhError("exit 1")
            return base(argv)
        return r.cmd_merge_release(gh, 50, operator_confirmed=True, runner=run)
    return gh, merge


def test_a_back_merge_that_pushed_nothing_keeps_the_epic_open(back_merge):
    gh, merge = back_merge
    out = merge(contained=False)
    assert out["merged"] is True and out["back_merged"] is False
    assert gh.issues[50]["state"] == "OPEN"


def test_a_verified_back_merge_closes_the_epic(back_merge):
    gh, merge = back_merge
    out = merge(contained=True)
    assert out["back_merged"] is True and gh.issues[50]["state"] == "CLOSED"


# --- land-epic re-cuts the deleted branch ------------------------------------------------

def test_ensure_branch_recuts_one_github_deleted(repo):
    _git("push", "-q", "origin", "main:refs/heads/epic-9", cwd=repo)
    _git("fetch", "-q", "origin", cwd=repo)
    remote = _git("remote", "get-url", "origin", cwd=repo).strip()
    _git("update-ref", "-d", "refs/heads/epic-9", cwd=remote)  # behind this clone's back
    assert s.ensure_branch_on_origin(str(repo), "epic-9") == "created"
    assert "epic-9" in _git("ls-remote", "--heads", "origin", cwd=repo)


def test_ensure_branch_keeps_one_origin_holds(repo):
    """Positive control."""
    _git("push", "-q", "origin", "main:refs/heads/epic-9", cwd=repo)
    assert s.ensure_branch_on_origin(str(repo), "epic-9") == "exists"


def _origin(heads):
    """A runner whose origin lists the branch as `heads` says, call by call; no local ref."""
    pushed = []

    def run(argv):
        if "ls-remote" in argv:
            return "sha\trefs/heads/epic-30\n" if (heads.pop(0) if heads else False) else ""
        if "rev-parse" in argv:
            raise s.GhError("no local ref")
        if "push" in argv:
            pushed.append(argv[-1])
        return ""
    return run, pushed


def test_land_epic_waits_for_the_delete_then_recuts(monkeypatch):
    monkeypatch.setattr(s.time, "sleep", lambda n: None)
    gh, calls = _rtb()
    run, pushed = _origin([True, True, False, False])  # the delete lands a moment after the merge
    out = s.cmd_land_epic(gh, 30, runner=run)
    assert out["landed"] is True and out["branch_state"] == "created"
    assert pushed == ["refs/remotes/origin/main:refs/heads/epic-30"]


def test_land_epic_recuts_a_missing_branch_instead_of_a_404():
    gh, calls = _rtb()

    def compare(base, head):
        raise s.GhError("HTTP 404")
    gh.branch_commits = compare
    run, pushed = _origin([])
    out = s.cmd_land_epic(gh, 30, runner=run)
    assert out["landed"] is False and out["branch_state"] == "created" and len(pushed) == 1


# --- GitHub retries ---------------------------------------------------------------------

@pytest.fixture
def flaky(monkeypatch):
    monkeypatch.setattr(s.time, "sleep", lambda n: None)

    def make(*errors):
        left, calls = list(errors), []

        def run(argv):
            calls.append(argv)
            if left:
                raise s.GhError(left.pop(0))
            return "{}"
        return s.GitHubRest(repo="o/r", runner=run), calls
    return make


@pytest.mark.parametrize("method,error", [
    (None, "unexpected end of JSON input"), ("PATCH", "HTTP 502"), ("PUT", "HTTP 503"),
    ("DELETE", "HTTP 504")])
def test_reads_and_idempotent_writes_retry(flaky, method, error):
    gh, calls = flaky(error)
    gh._api("repos/o/r/x", method=method)
    assert len(calls) == 2


def test_a_delete_that_landed_before_its_5xx_is_done(flaky):
    gh, calls = flaky("HTTP 502", "HTTP 404")
    assert gh._api("repos/o/r/x", method="DELETE") == "" and len(calls) == 2


def test_a_post_or_a_real_error_never_retries(flaky):
    """Positive control: a second POST could create a duplicate."""
    for args, kw, error in ((("-f", "title=x"), {}, "HTTP 502"), ((), {"method": "POST"}, "HTTP 502"),
                            ((), {}, "HTTP 422"), ((), {"method": "DELETE"}, "HTTP 404")):
        gh, calls = flaky(error)
        with pytest.raises(s.GhError):
            gh._api("repos/o/r/x", *args, **kw)
        assert len(calls) == 1


# --- ref --------------------------------------------------------------------------------

def test_ref_prints_one_section_or_the_headings(capsys):
    assert cmd_ref("cloud-mode", "Human channel")["heading"] == "Human channel"
    out = capsys.readouterr().out
    assert out.startswith("## Human channel") and "\n## " not in out
    cmd_ref("cloud-mode.md")
    assert "## Human channel" in capsys.readouterr().out
    assert cmd_ref("agents/pr-review")["ok"]


def test_ref_ignores_headings_inside_a_code_fence(capsys):
    cmd_ref("agents/pr-review", "Step 6 — Report")
    assert "**Verdicts:**" in capsys.readouterr().out  # after the fenced report template


@pytest.mark.parametrize("name", ["../README", "references/../../x", "/etc/hosts",
                                  "scripts/sdlc_next.py", "agents/../README"])
def test_ref_reads_nothing_outside_the_docs(name):
    with pytest.raises(s.GhError):
        cmd_ref(name)


def test_ref_names_the_headings_on_a_miss():
    with pytest.raises(s.GhError, match="Human channel"):
        cmd_ref("cloud-mode", "no such heading")
