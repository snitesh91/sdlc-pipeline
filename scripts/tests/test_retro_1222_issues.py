"""Retro 2026-12-22 (issues): RTB lookup and rollover, reopen-issue, a parentless Epic, the
`Normal` severity, and create-lld-tasks' closed-child match.

Each regression goes RED against the pre-fix code; its positive control stays GREEN either way."""
import json

import pytest

import sdlc_next as s
from tests.test_github_rest import R, _gh, _issue
from tests.test_retro_lld_tasks import _CARVED_LLD, _push_doc_branch, _v2_tree, repo  # noqa: F401
from tests.test_v2_phase_tasks import DOC, FakeGh


class RtbGh(FakeGh):
    """`FakeGh` whose issues carry a milestone and a sub-issue total."""

    def _node(self, n):
        return {**super()._node(n), "milestone": self.issues[n].get("milestone")}

    def sub_issue_total(self, n):
        return self.issues[n].get("total", 0) + sum(i["parent"] == n for i in self.issues.values())

    def milestone_number(self, n):
        return {"M4": 4, "M4.1": 5}.get(self.issues[n].get("milestone"))

    def issue_create(self, title, body, labels, milestone=None):
        n = super().issue_create(title, body, labels)
        self.issues[n]["milestone"] = {4: "M4", 5: "M4.1"}.get(milestone)
        return n


def _rtb(n, milestone="M4.1", total=10, labels=(), **kw):
    return {"number": n, "title": f"[Epic] Shop RTB backlog ({n}) - {milestone}", "total": total,
            "labels": ["type:epic", "epic:standing", *labels], "milestone": milestone, **kw}


def _file(gh, **kw):
    return s.cmd_create_rtb_issue(gh, "M4.1", "Fix it", "body", [], "Bug", **kw)


@pytest.fixture
def products(monkeypatch):
    monkeypatch.setitem(s.CONFIG, "docRoots", [
        {"name": "shop", "match": {"label": "product:shop"}, "docRoot": "apps/shop/docs"}])


def test_rtb_lists_each_open_rtb_epic_with_its_free_slots(products):
    gh = RtbGh([_rtb(1), _rtb(2, "M4", 98, ["hotfix", "product:shop"]),
                _rtb(3, state="CLOSED"),                                  # done
                _rtb(4, milestone=None), _rtb(5, parent=20),              # none / under a parent
                _rtb(6, body=s.BUGS_EPIC_MARKER), _rtb(7, labels=["release"]),
                {"number": 8, "labels": ["type:epic"], "milestone": "M4.1"},  # not standing
                {"number": 20, "labels": ["type:initiative"]}])
    rows = s.cmd_rtb(gh)["rtb"]
    assert [(r["epic"], r["product"], r["milestone"], r["hotfix"], r["free"]) for r in rows] == [
        (1, "default", "M4.1", False, 90), (2, "shop", "M4", True, 2)]


def test_rtb_names_one_epic_or_refuses(products):
    gh = RtbGh([_rtb(1), _rtb(2, labels=["product:shop"]), _rtb(3, "M4", labels=["hotfix"])])
    assert s.cmd_rtb(gh, "m4.1", "shop")["epic"] == 2
    assert s.cmd_rtb(gh, "M4", hotfix=True)["epic"] == 3
    both = s.cmd_rtb(gh, "M4.1")
    assert both["refused"] and [c["epic"] for c in both["candidates"]] == [1, 2]
    assert s.cmd_rtb(gh, "M4")["refused"]       # the hotfix one is never the silent answer
    assert s.cmd_rtb(gh, "M9")["refused"]


def test_rtb_prefers_the_only_one_with_room():
    assert s.cmd_rtb(RtbGh([_rtb(1, total=100), _rtb(2, total=56)]), "M4.1")["epic"] == 2
    assert s.cmd_rtb(RtbGh([_rtb(1, total=30), _rtb(2, total=56)]), "M4.1")["refused"]
    assert s.cmd_rtb(RtbGh([_rtb(1, total=100), _rtb(2, total=99)]), "M4.1")["refused"]


def test_create_issue_rtb_files_under_it_without_a_rollover_below_95():
    gh = RtbGh([_rtb(8, total=94)])
    filed = _file(gh)
    assert filed["parent"] == 8 and "rolled_over_from" not in filed and len(gh.issues) == 2


def test_create_issue_rtb_rolls_over_once_and_files_in_the_successor():
    gh = RtbGh([_rtb(8, total=95, labels=["product:shop", s.cloud_label()], body="Scope.")])
    first = _file(gh)
    new = gh.issues[first["parent"]]
    assert first["rolled_over_from"] == 8 and new["title"] == "[Epic] Shop RTB backlog (9) - M4.1"
    assert new["milestone"] == "M4.1" and new["issue_type"] == "Epic" and new["parent"] is None
    assert set(new["labels"]) == {"type:epic", "epic:standing", "product:shop"}
    assert new["body"].startswith("Scope.\n\nContinues #8.")
    assert f"#{first['parent']}" in gh.issues[8]["comments"][0] and gh.issues[8]["state"] == "OPEN"
    second = _file(gh)
    assert second["parent"] == first["parent"] and "rolled_over_from" not in second
    # The successor fills in turn: the full #8 it continues is no rival candidate.
    new["total"] = 95
    third = _file(gh)
    assert third["rolled_over_from"] == first["parent"]
    assert gh.issues[third["parent"]]["title"].endswith("(10) - M4.1")
    assert gh.issues[third["parent"]]["body"].count("Continues") == 1


def test_a_half_made_successor_files_nothing_else():
    gh = RtbGh([_rtb(8, total=95)])

    def boom(*a):
        raise s.GhError("boom")
    gh.set_issue_type = boom
    out = _file(gh)
    assert out["ok"] is False and "--parent" not in out["reason"] and len(gh.issues) == 2


def test_create_issue_rtb_creates_nothing_when_no_epic_matches():
    gh = RtbGh([_rtb(8, "M4")])
    assert _file(gh)["refused"] and len(gh.issues) == 1


@pytest.mark.parametrize("title,want", [("RTB backlog", "RTB backlog (2)"),
                                        ("RTB (9) - M4 (lands on x)", "RTB (10) - M4 (lands on x)")])
def test_next_title(title, want):
    assert s._next_title(title) == want


def test_rtb_through_the_cli_lists_only_open_epics(monkeypatch, capsys):
    epic = _issue(8, labels=[{"name": "type:epic"}, {"name": "epic:standing"}],
                  milestone={"title": "M4.1", "number": 5}, sub_issues_summary={"total": 33})
    gh, _ = _gh({("GET", f"{R}/issues?state=open&per_page=100&labels=type%3Aepic"
                         "&sort=created&direction=asc"): [epic]})
    monkeypatch.setattr("sdlc.cli.get_work_item_provider", lambda *a, **k: gh)
    monkeypatch.setattr(gh, "sub_issue_total", lambda n: 33)
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    assert s.main(["rtb", "--milestone", "M4.1"]) == 0
    assert json.loads(capsys.readouterr().out)["epic"] == 8


def test_issue_create_sends_the_milestone_number():
    gh, runner = _gh({("POST", f"{R}/issues"): {"number": 9}})
    gh.issue_create("t", "b", ["l"], milestone=5)
    gh.issue_create("t", "b", ["l"])
    fields = [c[2] for c in runner.calls]
    assert ("-F", "milestone=5") in fields[0] and len(fields[1]) == 3


# ---- create-issue without a parent -----------------------------------------------------

def _create_epic(monkeypatch, capsys, *flags):
    gh = FakeGh([{"number": 1, "labels": ["type:initiative"]}])
    monkeypatch.setattr("sdlc.cli.get_work_item_provider", lambda *a, **k: gh)
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    assert s.main(["create-issue", "--title", "E", "--body", "b", "--type", "Epic", *flags]) == 0
    return gh.issues[json.loads(capsys.readouterr().out)["issue"]]


def test_create_issue_makes_a_parentless_epic(monkeypatch, capsys):
    # Regression: --parent was mandatory, so an Epic of its own needed a hand `gh issue create`.
    assert _create_epic(monkeypatch, capsys)["parent"] is None


def test_create_issue_files_an_epic_under_its_initiative(monkeypatch, capsys):
    # Positive control.
    assert _create_epic(monkeypatch, capsys, "--parent", "1")["parent"] == 1


def test_create_issue_refuses_a_parentless_task():
    gh = FakeGh([])
    with pytest.raises(s.GhError, match="needs a parent"):
        s.cmd_create_issue(gh, "t", "b", None, [], "Task")
    assert gh.issues == {}


# ---- reopen-issue ----------------------------------------------------------------------

def _closed(**kw):
    gh = FakeGh([{"number": 9, "labels": ["type:epic"]},
                 {"number": 10, "parent": 9, "state": "CLOSED", "status": "done", **kw}])
    gh.issue_reopen = lambda n: gh.issues[n].update(state="OPEN")
    return gh


def test_reopen_issue_reopens_a_closed_task():
    gh = _closed()
    out = s.cmd_reopen_issue(gh, 10, "closed by mistake")
    assert out["reopened"] and "warning" not in out
    assert (gh.issues[10]["state"], gh.issues[10]["status"]) == ("OPEN", "todo")
    assert "closed by mistake" in gh.issues[10]["comments"][0]


def test_reopen_issue_warns_under_a_closed_parent():
    gh = _closed()
    gh.issues[9]["state"] = "CLOSED"
    assert "#9 is closed" in s.cmd_reopen_issue(gh, 10, "r")["warning"]


@pytest.mark.parametrize("change", [{"state": "OPEN"}, {"labels": ["type:epic"]}])
def test_reopen_issue_refuses_an_open_issue_and_an_epic(change):
    gh = _closed(**change)
    assert s.cmd_reopen_issue(gh, 10, "r")["refused"] and gh.issues[10]["comments"] == []


# ---- post-comment on another issue -----------------------------------------------------

def test_a_refused_post_comment_names_the_comment_command(tmp_path):
    # Regression: agents did not find `comment` and hand-ran `gh api -X POST .../comments`.
    note = tmp_path / "n.md"
    note.write_text("hello")
    gh = FakeGh([{"number": 10, "stage": "development", "status": "todo"}])
    with pytest.raises(s.GhError, match="`comment 10 --body-file"):
        s.cmd_post_comment(gh, 10, "architecture", str(note))


# ---- severity words as a priority ------------------------------------------------------

def test_normal_takes_the_default_priority():
    # Regression (#8774): 'Priority Normal is not a configured option'.
    assert s.issue_field_values("Normal")["priority"] == "Medium"


def test_other_priorities_keep_their_meaning():
    # Positive control.
    assert s.issue_field_values("blocker")["priority"] == "Urgent"
    assert s.issue_field_values("low")["priority"] == "Low"
    with pytest.raises(s.GhError):
        s.issue_field_values("none")


# ---- create-lld-tasks matches a closed child -------------------------------------------

def _quoting(state):
    return _v2_tree({"number": 980, "labels": ["type:task"], "parent": 9, "state": state,
                     "body": "x\n\n<!-- task-key: skeleton-health -->"})


def test_create_lld_tasks_skips_a_closed_child_that_quotes_the_key(repo):  # noqa: F811
    # Regression (#9349): the new Task landed on closed correction issue #11041.
    _push_doc_branch(repo, "epic-9", f"{DOC}/epic-9/lld.md", _CARVED_LLD)
    out = s.cmd_create_lld_tasks(_quoting("CLOSED"), 9, repo_path=str(repo))
    assert out["tasks"]["skeleton-health"] != 980 and out["reused"] == []


def test_create_lld_tasks_still_adopts_an_open_child_after_a_crash(repo):  # noqa: F811
    # Positive control.
    _push_doc_branch(repo, "epic-9", f"{DOC}/epic-9/lld.md", _CARVED_LLD)
    out = s.cmd_create_lld_tasks(_quoting("OPEN"), 9, repo_path=str(repo))
    assert out["tasks"]["skeleton-health"] == 980
