"""Retro 2026-12-10 (fork A): released runs stop holding units, a local placement releases
the unit, close-epic recovers only when the epic branch has nothing new, issue_view carries
issueType, and reopen-epic.

Each regression goes RED against the pre-fix code; its positive control stays GREEN either way."""
import pytest

import sdlc_next as s
from tests.test_epic_close_evidence import _marks
from tests.test_github_rest import R, _gh, _issue
from tests.test_retro_0930_fresh import _merged_epic
from tests.test_retro_1020_placement import _epic as _cloud_epic, _trees
from tests.test_v2_phase_tasks import FakeGh


# ---- routed-unit-stuck-in-flight -------------------------------------------------------

@pytest.fixture
def runs(monkeypatch, tmp_path):
    monkeypatch.setenv("SDLC_RUNS_DIR", str(tmp_path))
    s._write_run_state(9, {"run_id": "r", "terminal": [], "in_flight": {"10": "development",
                                                                        "11": "pr-review"}})


def test_a_released_run_no_longer_holds_its_in_flight_units(runs):
    # Regression: next-action `none` ran release_run, yet edit-issue kept refusing #10.
    s.release_run(9)
    assert s.live_runs_holding(10) == []


def test_a_live_run_still_holds_its_in_flight_units(runs):
    # Positive control.
    assert s.live_runs_holding(10) == ["r"]


def test_placing_a_task_local_releases_it_from_the_cloud_run(runs):
    # Regression: a routed unit then placed local stayed in in_flight for the rest of the run.
    gh = _cloud_epic({"number": 10, "title": "Manual check"})
    assert s.cmd_place(gh, 10, "local", runner=_trees())["label_added"]
    assert s.live_runs_holding(10) == []
    assert s.live_runs_holding(11) == ["r"]  # positive control: other units stay held


# ---- close-epic-reopened-recovers ------------------------------------------------------

def _reopened(head):
    gh = _merged_epic()
    gh.issues[11] = {**gh.issues[10], "state": "OPEN"}  # a gap Bug filed after the reopen
    gh.issues[11]["comments"] = []
    gh.branch_head_sha = lambda branch: head
    gh.pr_heads_for_branch = lambda branch: [{"number": 38, "state": "MERGED",
                                              "headRefOid": "merged0"}]
    return gh


def test_close_epic_does_not_recover_when_the_epic_branch_moved_past_the_merged_pr():
    # Regression (#8328): new commits on epic-<n> after a reopen were closed over unmerged.
    result = s.cmd_close_epic(_reopened("new0000"), 9)
    assert "recovered" not in result and result["merged"] is False
    assert result["open_children"] == [11]


def test_close_epic_recovers_when_the_branch_still_sits_at_the_merged_head():
    # Positive control: the cloud cannot delete the branch, so it stays at the merged head.
    gh = _reopened("merged0")
    gh.issues[11]["state"] = "CLOSED"
    result = s.cmd_close_epic(gh, 9)
    assert result["recovered"] is True


def test_close_epic_never_recovers_over_an_open_gap_when_the_branch_is_gone():
    # Regression (review): a reopened Bugs Epic whose merged epic-<n> was deleted re-closed
    # over its new open gap Bug.
    gh = _merged_epic()
    gh.issues[11] = {**gh.issues[10], "state": "OPEN", "comments": []}
    result = s.cmd_close_epic(gh, 9)
    assert "recovered" not in result and result["open_children"] == [11]
    assert gh.issues[9]["state"] != "CLOSED"


# ---- close-epic-bugs-epic-issuetype ----------------------------------------------------

def test_rest_issue_view_carries_the_issue_type():
    # Regression (#8130): no issueType, so is_epic failed on a type-classified Bugs Epic.
    gh, _ = _gh({("GET", f"{R}/issues/9"): _issue(9, type={"name": "Epic"}, comments=0)})
    assert gh.issue_view(9)["issueType"] == {"name": "Epic"}


def test_rest_issue_view_of_an_untyped_issue_has_none():
    # Positive control.
    gh, _ = _gh({("GET", f"{R}/issues/9"): _issue(9, comments=0)})
    assert gh.issue_view(9).get("issueType") is None


# ---- reopen-epic ----------------------------------------------------------------------

def _bugs(state="CLOSED", initiative="OPEN", body=s.BUGS_EPIC_MARKER):
    gh = FakeGh([{"number": 6, "labels": ["type:initiative"], "state": initiative},
                 {"number": 9, "labels": ["type:epic"], "parent": 6, "state": state,
                  "body": body, "status": "done"}])
    gh.issue_reopen = lambda n: gh.issues[n].update(state="OPEN")
    return gh


def test_reopen_epic_reopens_a_closed_bugs_epic_under_an_open_initiative():
    gh = _bugs()
    out = s.cmd_reopen_epic(gh, 9)
    assert out["reopened"] is True and gh.issues[9]["state"] == "OPEN"
    assert gh.issues[9]["status"] == "todo"


@pytest.mark.parametrize("kw", [{"state": "OPEN"}, {"body": ""}, {"initiative": "CLOSED"}])
def test_reopen_epic_refuses_anything_else(kw):
    gh = _bugs(**kw)
    out = s.cmd_reopen_epic(gh, 9)
    assert out["refused"] is True and gh.issues[9]["state"] == kw.get("state", "CLOSED")
