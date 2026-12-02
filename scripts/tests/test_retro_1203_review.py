"""v0.4.8 review fixes: Release Epic routing, back-merge source, merged-issue close, guarded
release branch, Bugs Epic edge cache, release_in_flight liveness."""
import json
import os

import pytest

import sdlc_next as s
from sdlc import release as r
from sdlc import run_state
from sdlc.github import GhError
from tests.test_retro_1203_release import SHA, Gh, _gh, _record_all, runner


# ---- 1: a Release Epic is never phased or closed by close-epic ----

def test_a_release_epic_needs_no_phase_tasks():
    gh = _gh()
    assert s.epic_lacks_phase_tasks(gh.issue_list(), 50) is False
    # Positive control: a plain Epic with no phase-Tasks still needs them.
    gh.issues[51] = {**gh.issues[50], "number": 51, "labels": ["type:epic"]}
    assert s.epic_lacks_phase_tasks(gh.issue_list(), 51) is True


def test_close_epic_refuses_a_release_epic():
    out = s.cmd_close_epic(_gh(), 50, runner=runner())
    assert out["merged"] is False and "merge-release" in out["reason"]


# ---- 2: the back-merge comes from the release branch ----

def test_merge_release_back_merges_the_release_branch(monkeypatch):
    gh = _gh()
    _record_all(gh)
    monkeypatch.setattr(r, "integration_base_branch", lambda: "development")
    seen = {}

    def reconcile(path, branch, base, runner):
        seen.update(branch=branch, base=base)

    import sdlc.design_gates as dg
    import sdlc.worktrees as wt
    monkeypatch.setattr(dg, "git_reconcile_branch", reconcile)

    class Ws:
        def __init__(self, *a):
            self.path = "/tmp/x"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(wt, "BranchWorkspace", Ws)
    monkeypatch.setattr(wt, "_with_workspace", lambda result, ws: None)
    out = r.cmd_merge_release(gh, 50, operator_confirmed=True, runner=runner())
    assert out["merged"] and seen == {"branch": "development", "base": "main"}


def test_merge_release_reports_a_failed_back_merge(monkeypatch):
    gh = _gh()
    _record_all(gh)
    monkeypatch.setattr(r, "integration_base_branch", lambda: "development")
    import sdlc.worktrees as wt

    def boom(*a):
        raise GhError("couldn't find remote ref")
    monkeypatch.setattr(wt, "BranchWorkspace", boom)
    out = r.cmd_merge_release(gh, 50, operator_confirmed=True, runner=runner())
    assert out["merged"] is True and out["back_merged"] is False
    assert gh.issues[50]["state"] != "CLOSED"


# ---- 5: the pipeline never pushes a missing release branch ----

def test_a_missing_guarded_release_branch_is_never_created(monkeypatch):
    import sdlc.worktrees as wt
    monkeypatch.setitem(s.PIPELINE, "integrationBase", "development")
    monkeypatch.setitem(s.PIPELINE, "releaseBranch", "main")
    monkeypatch.setattr(wt, "origin_branch_exists", lambda *a, **k: False)
    pushed = []
    monkeypatch.setattr(wt, "ensure_branch_on_origin", lambda *a, **k: pushed.append(a))
    with pytest.raises(GhError, match="by hand"):
        wt.ensure_integration_base(None, ".", "main")
    # Positive control: an epic branch is still cut.
    monkeypatch.setattr(wt, "epic_base", lambda gh, n: "development")
    wt.ensure_integration_base(None, ".", "epic-9")
    assert pushed


# ---- 7: Bugs Epic edges skip GraphQL when nothing changed ----

class CountingGh(Gh):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.reads = 0

    def blocked_by(self, n):
        self.reads += 1
        return super().blocked_by(n)


def test_bugs_epic_edges_are_read_only_when_siblings_change(monkeypatch, tmp_path):
    monkeypatch.setenv("SDLC_RUNS_DIR", str(tmp_path))
    bugs = {"number": 92, "labels": ["type:epic", "epic:standing"], "parent": 90,
            "body": s.BUGS_EPIC_MARKER}
    gh = CountingGh([{"number": 90, "labels": ["type:initiative"]},
                     {"number": 91, "labels": ["type:epic"], "parent": 90}, bugs])
    r.ensure_bugs_epic_edges(gh, gh.issue_list(), 90)
    r.ensure_bugs_epic_edges(gh, gh.issue_list(), 90)
    assert gh.reads == 1
    gh.issues[93] = {**gh.issues[91], "number": 93}
    assert r.ensure_bugs_epic_edges(gh, gh.issue_list(), 90) == [93] and gh.reads == 2


# ---- 8: release_in_flight keeps another run's liveness ----

def test_release_in_flight_keeps_the_file_mtime_and_session(monkeypatch, tmp_path):
    monkeypatch.setenv("SDLC_RUNS_DIR", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "mine")
    path = tmp_path / "epic-7.json"
    path.write_text(json.dumps({"run_id": "r", "session_id": "theirs",
                                "in_flight": {"12": "development"}}))
    old = 1_000_000_000
    os.utime(path, (old, old))
    assert run_state.release_in_flight(12) == [7]
    state = json.loads(path.read_text())
    assert state["in_flight"] == {} and state["session_id"] == "theirs"
    assert int(os.stat(path).st_mtime) == old


# ---- 3: a merged issue is closed whatever the PR base ----

@pytest.mark.parametrize("base", ["main", "development", "epic-7"])
def test_a_merged_open_issue_is_closed_on_any_base(monkeypatch, base):
    import sdlc.checks as ck
    monkeypatch.setitem(s.PIPELINE, "integrationBase", "development")
    for name in ("cmd_mark_issue_closed", "_close_realised_issues", "record_terminal_unit"):
        monkeypatch.setattr(ck, name, lambda *a, **k: [])
    monkeypatch.setattr(ck, "cleanup_unit", lambda *a, **k: {"worktree": None})
    gh = Gh([{"number": 12, "labels": ["type:task"]}])
    out = ck._finalize_merged_pr(gh, 99, 12, ".", base, [], {})
    assert out["issue_closed"] is True and gh.issues[12]["state"] == "CLOSED"
