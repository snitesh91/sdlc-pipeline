"""Retro 2026-12-22, cloud: the Initiative coordinator, the hand-over prompt `create_session`
accepts, standing Epics without a footprint, `--waits-on` an Initiative."""
import pytest

import sdlc_next as s
from tests.test_cloud_epics import (  # noqa: F401 -- cloud_mode is a fixture
    CLOUD, NOW, CloudGh, FakeClaude, FakeGit, _ended, _initiative, _launched, _nudged, _survey, cloud_mode,
)
from datetime import timedelta

COORD = "session_COORD1"


@pytest.fixture(autouse=True)
def _comment_edits(monkeypatch):
    def issue_comment_edit(self, comment, body):
        for i in self.issues.values():
            i["comments"] = [body if (c["body"] if isinstance(c, dict) else c) == comment["body"]
                             else c for c in i["comments"]]
    monkeypatch.setattr(CloudGh, "issue_comment_edit", issue_comment_edit, raising=False)


@pytest.fixture
def cloud(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    monkeypatch.setenv("CLAUDE_CODE_REMOTE_SESSION_ID", "cse_01SELF")


def _tree(*comments, **epic):
    gh = _initiative({"number": 2, "labels": ["type:epic", CLOUD],
                      "comments": [_launched(), *comments], **epic})
    gh.issues[1]["comments"].append(_launched(COORD))
    return gh


def _pass(gh, minutes=0):
    return s.cmd_coordinate_epics(gh, 1, runner=FakeGit(), now=NOW + timedelta(minutes=minutes))


@pytest.mark.parametrize("number", [1, 2])
def test_the_in_session_prompt_never_opens_with_a_slash(cloud, number):
    out = s.cmd_launch_cloud_epic(_initiative(2), number, runner=FakeGit(), claude=FakeClaude(""))
    assert out["launch_in_session"] and not out["prompt"].startswith(("/", "<"))
    assert f"sdlc:run skill with argument {number}" in out["prompt"]


def test_an_idle_session_gets_one_nudge_then_the_operator_one_reminder(cloud_mode):
    gh = _tree()
    first = _pass(gh)
    assert [(n["epic"], n["session"]) for n in first["nudge"]] == [(2, "session_01AAA")]
    assert first["remind"] == []
    early = _pass(gh, minutes=5)
    assert early["nudge"] == [] and early["remind"] == []
    later = _pass(gh, minutes=30)
    assert later["nudge"] == [] and [r["epic"] for r in later["remind"]] == [2]
    assert later["remind"][0]["url"].endswith("session_01AAA")
    again = _pass(gh, minutes=60)
    assert again["nudge"] == [] and again["remind"] == []


def test_a_session_waiting_on_the_operator_is_reminded_never_nudged(cloud_mode):
    gh = _initiative({"number": 2, "labels": ["type:epic", CLOUD], "comments": [
        _launched().replace(" -->", " heartbeat=2026-10-03T10:00:00Z state=asking -->")]})
    gh.issues[1]["comments"].append(_launched(COORD))
    out = _pass(gh)
    assert out["nudge"] == [] and [r["epic"] for r in out["remind"]] == [2]


def test_new_activity_starts_a_new_quiet_spell(cloud_mode):
    gh = _tree()
    _pass(gh), _pass(gh, minutes=30)
    s.cmd_cloud_heartbeat(gh, 2, now=NOW + timedelta(minutes=40), force=True)
    assert _pass(gh, minutes=60)["nudge"] == []  # active again
    assert [n["epic"] for n in _pass(gh, minutes=140)["nudge"]] == [2]


def test_an_active_epic_is_left_alone(cloud_mode):
    gh = _initiative({"number": 2, "labels": ["type:epic", CLOUD],
                      "comments": [_launched(minutes=10)]})
    gh.issues[1]["comments"].append(_launched(COORD))
    out = _pass(gh)
    assert out["nudge"] == [] and out["remind"] == [] and out["running"] == [2]


def test_a_handed_over_epic_comes_back_as_a_launch(cloud_mode):
    assert _pass(_tree(_ended(outcome="context-reset")))["launch"] == [2]


def test_coordinating_needs_the_cloud_placement():
    with pytest.raises(s.GhError, match="runs its Epics itself"):
        _pass(_tree())


def test_an_ending_epic_session_names_the_live_coordinator_only():
    gh = _tree()
    out = s.cmd_end_cloud_session(gh, 2, "context-reset")
    assert out["notify"]["session"] == COORD
    alone = _initiative({"number": 2, "comments": [_launched()]})
    assert "notify" not in s.cmd_end_cloud_session(alone, 2, "context-reset")
    ended = _tree()
    ended.issues[1]["comments"].append(_ended(COORD, outcome="stopped"))
    assert "notify" not in s.cmd_end_cloud_session(ended, 2, "context-reset")


FP = "## Footprint\n- `apps/x/*`\n"


def test_a_standing_epic_without_a_footprint_launches_beside_a_running_one():
    running = {"number": 2, "labels": ["type:epic", CLOUD], "body": FP, "comments": [_launched()]}
    out = _survey(_initiative(running, {"number": 3, "labels": ["type:epic", "epic:standing"]}))
    assert out["launchable"] == [3]
    control = _survey(_initiative(running, 3))
    assert control["launchable"] == [] and "no readable" in control["waiting"][0]["reason"]


def test_waits_on_accepts_an_initiative_and_still_refuses_a_task():
    gh = _initiative({"number": 2, "comments": [_launched()]}, extra=[{"number": 9, "parent": 2}])
    with pytest.raises(s.GhError, match="not an Epic or Initiative"):
        s.cmd_end_cloud_session(gh, 2, "waiting-epic", waits_on=[9])
    assert s.cmd_end_cloud_session(gh, 2, "waiting-epic", waits_on=[1])["waits"] == [1]
