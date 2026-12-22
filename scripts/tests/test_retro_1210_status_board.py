"""Retro 2026-12-10: a live status board per Initiative/Epic and one index of them, built from
GitHub on every publish; `set-artifact` records the board's url in a body marker."""
import pytest

import sdlc_next as s
from tests.test_cloud_epics import NOW, CloudGh, _ago, _launched


class BoardGh(CloudGh):
    def issue_set_body(self, n, body):
        self.issues[n]["body"] = body


@pytest.fixture
def boards(monkeypatch):
    monkeypatch.setitem(s.PIPELINE, "artifacts",
                        {"enabled": True, "indexUrl": "https://claude.ai/artifact/IDX",
                         "utcOffsetMinutes": 330})


def _tree():
    return BoardGh([
        {"number": 1, "labels": ["type:initiative"], "title": "Launch"},
        {"number": 2, "labels": ["type:epic"], "parent": 1, "title": "Payments",
         "comments": [_launched(minutes=30)]},
        {"number": 5, "labels": ["type:task"], "parent": 2, "title": "Build API",
         "stage": "development", "status": "in-progress"},
        {"number": 6, "labels": ["type:task"], "parent": 2, "title": "Design",
         "stage": "architecture", "status": "awaiting-human-review"},
        {"number": 7, "labels": ["type:task"], "parent": 2, "title": "Copy",
         "status": "needs-human",
         "comments": ["🙋 Needs human input — pick the refund wording\n\n<!-- x -->"]},
        {"number": 8, "labels": ["type:task"], "parent": 2, "title": "Done", "state": "CLOSED"},
    ], prs={40: {"headRefName": "issue-5", "updatedAt": _ago(5)}})


def test_board_is_off_unless_enabled():
    out = s.cmd_status_board(_tree(), 2, now=NOW)
    assert out == {"enabled": False, "skip": True,
                   "reason": "pipeline.artifacts.enabled is off: publish nothing"}


def test_epic_board_shows_what_runs_waits_and_the_session_not_every_task(boards):
    gh = _tree()
    gh.issues[2]["body"] = "## Goal\n\nTake **card** payments at [checkout](https://x).\n\n<!-- m -->"
    gh.issues.update({9: {**gh.issues[8], "number": 9, "state": "OPEN", "title": "Queued one"}})
    out = s.cmd_status_board(gh, 2, now=NOW)
    md = out["html"]
    assert out["kind"] == "epic" and out["waiting"] == 2 and out["running"] == 1
    assert out["artifact_url"] is None
    assert '<p class="sum">Take card payments at checkout.</p>' in md
    assert "<b>Approve the design</b>: <a href=" in md and "#6 Design</a>" in md
    assert "<b>Needs your answer</b>: <a href=" in md and "#7 Copy</a> — pick the refund wording" in md
    assert "<b>1/5</b>Tasks done" in md and "<b>1</b>queued" in md
    assert '#5 Build API</a></h3><p class="stage">Building · <a href=' in md and "PR #40</a>" in md
    assert "Queued one" not in md  # queued work is a count, not a row
    assert "Cloud session <a href=\"https://claude.ai/code/session_01AAA" in md
    assert "2026-10-03 17:00 UTC+05:30" in md  # NOW in IST


def test_initiative_board_groups_running_work_under_its_epic(boards):
    md = s.cmd_status_board(_tree(), 1, now=NOW)["html"]
    assert md.startswith("<!DOCTYPE html>") and "<h1><a href=" in md
    assert "<b>0/1</b>Epics done" in md
    assert md.index("#2 Payments</a></h3>") < md.index("#5 Build API</a></h3>")
    assert "#7 Copy</a>" in md and "All running boards</a>" in md


def test_running_units_show_their_mockups_and_out_dir_writes_them(boards, monkeypatch, tmp_path):
    import sdlc.status_board as sb
    monkeypatch.setattr(sb, "mockup_files", lambda gh, i: (
        ("origin/issue-5", [f"d/issue-5/mockups/s{k}.png" for k in range(9)])
        if i["number"] == 5 else (None, [])))
    monkeypatch.setattr(sb, "_git", lambda *a, text=True: b"PNG" if a[0] == "show" else "abc\n")
    out = s.cmd_status_board(_tree(), 2, now=NOW, out_dir=str(tmp_path / "b"))
    names = [f["as"] for f in out["files"]]
    assert names[0] == "index.html" and len(names) == 1 + sb.MOCKUPS_PER_UNIT
    assert (tmp_path / "b" / "mockups" / "5" / "s0.png").read_bytes() == b"PNG"
    page = (tmp_path / "b" / "index.html").read_text()
    assert '<img src="mockups/5/s0.png"' in page and "/tree/abc/d/issue-5/mockups\">All 9 mockups" in page


def test_an_html_mockup_set_ships_its_siblings_and_shows_pages(boards, monkeypatch, tmp_path):
    import sdlc.status_board as sb
    d = "d/issue-5/mockups"
    monkeypatch.setattr(sb, "mockup_files", lambda gh, i: (
        ("HEAD", [f"{d}/a.html", f"{d}/demo.html"]) if i["number"] == 5 else (None, [])))
    ls = f"{d}/a.html\n{d}/b.html\n{d}/demo.html\n{d}/mock.css\n{d}/sub"
    monkeypatch.setattr(sb, "_git", lambda *a, text=True:
                        b"x" if a[0] == "show" else ls if a[0] == "ls-tree" else "abc\n")
    out = s.cmd_status_board(_tree(), 2, now=NOW, out_dir=str(tmp_path / "b"))
    assert [f["as"] for f in out["files"]][1:] == \
        ["mockups/5/a.html", "mockups/5/mock.css"]
    page = (tmp_path / "b" / "index.html").read_text()
    assert '<iframe src="mockups/5/a.html"' in page and 'src="mockups/5/demo.html"' not in page


def test_summary_skips_headings_and_markers_and_shortens():
    assert s_sb().summary("<!-- x -->\n# T\n\n---\n\nOne two.") == "One two."
    assert s_sb().summary("word " * 100, limit=20).endswith("…")
    assert s_sb().summary(None) == ""
    assert s_sb().summary("Found by X.\n\n## Goal\n\n- Move it.\n- Add it.\n\n## Scope\n\nNo.") \
        == "Move it. Add it."


def s_sb():
    import sdlc.status_board as sb
    return sb


def test_set_artifact_writes_then_replaces_one_marker(boards, monkeypatch):
    gh = _tree()
    gh.issues[2]["body"] = "Scope."
    s.cmd_set_artifact(gh, 2, "https://claude.ai/artifact/A", now=NOW)
    monkeypatch.setenv("CLAUDE_CODE_REMOTE_SESSION_ID", "cse_01SELF")
    out = s.cmd_set_artifact(gh, 2, "https://claude.ai/artifact/B", now=NOW)
    body = gh.issues[2]["body"]
    assert out["session"] == "session_01SELF" and body.startswith("Scope.\n\n")
    assert body.count("sdlc:artifact") == 1 and "artifact/B" in body
    assert s.cmd_status_board(gh, 2, now=NOW)["artifact_url"] == "https://claude.ai/artifact/B"


@pytest.mark.parametrize("url", ["http://x", "https://a b", "", 'https://a"x', "https://a>x"])
def test_set_artifact_refuses_a_bad_url(boards, url):
    with pytest.raises(s.GhError, match="https url"):
        s.cmd_set_artifact(_tree(), 2, url)


def test_set_artifact_refuses_a_task(boards):
    with pytest.raises(s.GhError, match="not an Epic or Initiative"):
        s.cmd_set_artifact(_tree(), 5, "https://claude.ai/artifact/A")


def test_index_lists_open_units_with_a_board_newest_first(boards):
    gh = _tree()
    s.cmd_set_artifact(gh, 1, "https://claude.ai/artifact/I", now=NOW)
    s.cmd_set_artifact(gh, 2, "https://claude.ai/artifact/E",
                       now=NOW.replace(hour=13))
    gh.issues.update({9: {**gh.issues[2], "number": 9, "state": "CLOSED",
                          "body": "<!-- sdlc:artifact url=https://x updated=y session=z -->"}})
    out = s.cmd_status_board(gh, index=True, now=NOW)
    assert [r["number"] for r in out["units"]] == [2, 1]
    assert out["artifact_url"] == "https://claude.ai/artifact/IDX"
    assert ('<a href="https://claude.ai/artifact/E">board</a></td><td>local</td>'
            "<td>2026-10-03 18:30 UTC+05:30</td>") in out["html"]


def test_index_with_no_boards_says_none(boards):
    assert "<td>None</td>" in s.cmd_status_board(_tree(), index=True, now=NOW)["html"]


def test_html_escapes_untrusted_titles_and_links_only_https(boards):
    gh = _tree()
    gh.issues[5]["title"] = "<script>x</script> [y](javascript:alert(1))"
    page = s.cmd_status_board(gh, 2, now=NOW)["html"]
    assert "<script>x" not in page and "&lt;script&gt;x&lt;/script&gt;" in page
    assert 'href="javascript' not in page


def test_a_link_in_a_title_cannot_break_out_of_its_href(boards):
    # Regression (review): an unescaped quote in a title link injected an attribute.
    gh = _tree()
    gh.issues[5]["title"] = '[x](https://a"onmouseover="alert(1)")'
    page = s.cmd_status_board(gh, 2, now=NOW)["html"]
    assert '"onmouseover' not in page


# Live run 2026-12-10 (#7096): the prose trigger was skipped, so no board was ever published.
# `next-action` now carries `board_due` until this run records a publish.
from sdlc.status_board import board_due  # noqa: E402


def test_board_due_is_silent_while_artifacts_are_off():
    assert board_due({"number": 2, "body": ""}, "run-1") == {}


def test_board_due_until_this_run_records_a_publish(boards):
    gh = _tree()
    due = board_due(gh.issues[2], "run-1")["board_due"]
    assert due["why"] == "no board yet"
    assert due["commands"] == ["status-board 2 --out <scratchpad>/sdlc-board/2",
                               "status-board --index --out <scratchpad>/sdlc-board/index",
                               "set-artifact 2 --url <url> --run-id run-1"]
    s.cmd_set_artifact(gh, 2, "https://claude.ai/artifact/B2", now=NOW, run_id="run-1")
    assert "run=run-1" in gh.issues[2]["body"]
    assert board_due(gh.issues[2], "run-1") == {}
    assert board_due(gh.issues[2], "run-2")["board_due"]["why"] == "first publish of this run"


def test_a_board_without_a_run_id_is_due_again_next_run(boards):
    gh = _tree()
    s.cmd_set_artifact(gh, 2, "https://claude.ai/artifact/B2", now=NOW)
    assert "run=" not in gh.issues[2]["body"]
    assert board_due(gh.issues[2], None) == {}
    assert board_due(gh.issues[2], "run-1")["board_due"]["why"] == "first publish of this run"


def test_next_action_reports_board_due(boards, monkeypatch):
    import sdlc.next_action as na
    gh = _tree()
    monkeypatch.setattr(na, "decide_next_action", lambda *a, **k: {"action": "none", "epic": 2})
    monkeypatch.setattr(na, "plugin_version_guard", lambda *a, **k: {})
    monkeypatch.setattr(na, "placement_scope", lambda *a, **k: None)
    monkeypatch.setattr(na, "other_live_run", lambda *a, **k: None)
    monkeypatch.setattr(na, "release_run", lambda *a, **k: None)
    monkeypatch.setattr(na, "hint_doc_roots", lambda *a, **k: None)
    monkeypatch.setattr(na, "config_drift", lambda *a, **k: None)

    class A:
        epic, run_id, repo_path = 2, "run-1", "."
    assert na.cmd_next_action(gh, A())["board_due"]["number"] == 2
    s.cmd_set_artifact(gh, 2, "https://claude.ai/artifact/B2", now=NOW, run_id="run-1")
    assert "board_due" not in na.cmd_next_action(gh, A())


# Epic #8773: ~30 stage changes produced 7 publishes; board_due fired only once per run.
def test_board_due_again_when_a_unit_changes_stage(boards):
    gh = _tree()
    s.cmd_set_artifact(gh, 2, "https://claude.ai/artifact/B2", now=NOW, run_id="run-1")
    issues = gh.issue_list()
    assert board_due(gh.issues[2], "run-1", issues) == {}
    gh.issues[5]["stage"] = "pr-review"
    due = board_due(gh.issues[2], "run-1", gh.issue_list())["board_due"]
    assert due["why"].startswith("a unit changed stage")
    s.cmd_set_artifact(gh, 2, "https://claude.ai/artifact/B2", now=NOW, run_id="run-1")
    assert board_due(gh.issues[2], "run-1", gh.issue_list()) == {}


def test_a_marker_without_state_is_not_due_within_its_run(boards):
    gh = _tree()
    gh.issues[2]["body"] = "<!-- sdlc:artifact url=https://claude.ai/artifact/B2 run=run-1 -->"
    assert board_due(gh.issues[2], "run-1", gh.issue_list()) == {}
