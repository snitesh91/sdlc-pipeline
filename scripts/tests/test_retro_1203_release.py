"""Release Epic (item 7), runs-last edges (R6), before-merge flag (R9), pinned design merge (G3)."""
import pytest

import sdlc_next as s
from sdlc import release as r
from sdlc.github import GhError
from tests.test_v2_phase_tasks import FakeGh

SHA = "a" * 40


class Gh(FakeGh):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.match_heads: list = []
        self.refuse_merge = False

    def pr_list_for_branch(self, branch, state="open"):
        want = "MERGED" if state == "merged" else "OPEN"
        return [{"number": n, **p} for n, p in self.prs.items()
                if p.get("headRefName") == branch and p.get("state", "OPEN") == want]

    def pr_merge(self, n, delete_branch=False, method="squash", match_head=None):
        self.match_heads.append(match_head)
        if self.refuse_merge:
            raise GhError("Head branch was modified")
        self.merge_methods.append(method)
        self.prs[n]["state"] = "MERGED"


def runner(diff=""):
    calls = []

    def run(argv):
        calls.append(argv)
        if "rev-parse" in argv and any(a.startswith("origin/release-") for a in argv):
            return SHA + "\n"
        if "diff" in argv and "--name-only" in argv:
            return diff
        return ""
    run.calls = calls
    return run


def _gh(extra=()):
    return Gh([{"number": 50, "labels": ["type:epic", "release"]}, *extra])


def _record_all(gh, outcome="pass"):
    for c in r.RELEASE_CHECKS:
        r.cmd_record_release_check(gh, 50, c, outcome, SHA)


def test_release_waits_for_open_targets_and_blocks_on_them():
    gh = _gh([{"number": 60, "labels": ["type:initiative"]},
              {"number": 61, "labels": ["type:epic"]},
              {"number": 62, "labels": ["type:epic"], "parent": 60},       # waits via 60
              {"number": 63, "labels": ["type:epic", "epic:standing"]}])   # long-lived: never
    out = r.cmd_release_step(gh, 50, runner=runner())
    assert out["action"] == "wait" and out["waiting_on"] == [60, 61]
    assert sorted(gh.blocked_by(50)) == [60, 61]


def test_ship_now_drops_the_edges_and_goes_on():
    gh = _gh([{"number": 61, "labels": ["type:epic"]}])
    r.cmd_release_step(gh, 50, runner=runner())
    gh.issues[50]["labels"].append("release:ship-now")
    out = r.cmd_release_step(gh, 50, runner=runner())
    assert out["action"] == "run-checks" and gh.blocked_by(50) == []


def test_checks_then_failures_then_overrides_then_pr():
    gh = _gh()
    out = r.cmd_release_step(gh, 50, runner=runner())
    assert out["action"] == "run-checks" and out["missing"] == list(r.RELEASE_CHECKS)
    _record_all(gh)
    r.cmd_record_release_check(gh, 50, "security", "fail", SHA)
    out = r.cmd_release_step(gh, 50, runner=runner())
    assert out["action"] == "fix-failures" and out["failed"] == ["security"]
    r.cmd_record_release_check(gh, 50, "security", "fail", SHA, override_reason="known, low")
    out = r.cmd_release_step(gh, 50, runner=runner("infra/kipsa/stage/x.tf\napps/a.ts\n"))
    assert out["action"] == "ask-operator-merge" and out["overrides"] == ["security"]
    assert out["infra_roots"] == ["infra/kipsa/stage"]
    assert gh.prs[out["pr"]]["headRefName"] == "release-50"


def test_checks_at_another_sha_do_not_count():
    gh = _gh()
    for c in r.RELEASE_CHECKS:
        r.cmd_record_release_check(gh, 50, c, "pass", "b" * 40)
    assert r.cmd_release_step(gh, 50, runner=runner())["action"] == "run-checks"


def test_open_fix_tasks_and_before_merge_tasks_hold_the_pr():
    gh = _gh([{"number": 70, "labels": ["type:task"], "parent": 50}])
    assert r.cmd_release_step(gh, 50, runner=runner())["action"] == "fix"
    assert s.integration_base_in({i["number"]: i for i in gh.issue_list()}, 70) == "release-50"
    gh.issues[70]["state"] = "CLOSED"
    gh.issues[71] = {**gh.issues[50], "number": 71, "labels": ["type:task",
                                                              "release:before-merge"],
                     "comments": [], "parent": None}
    _record_all(gh)
    out = r.cmd_release_step(gh, 50, runner=runner())
    assert out["action"] == "wait-before-merge" and out["before_merge"] == [71]
    assert not gh.prs


def test_merge_release_needs_the_operator_and_pins_the_checked_sha(monkeypatch):
    gh = _gh()
    _record_all(gh)
    assert r.cmd_merge_release(gh, 50, runner=runner())["merged"] is False
    monkeypatch.setattr(r, "integration_base_branch", lambda: "main")  # no back-merge
    out = r.cmd_merge_release(gh, 50, operator_confirmed=True, runner=runner())
    assert out["merged"] and out["action"] == "ask-deploy"
    assert gh.match_heads == [SHA] and gh.merge_methods == ["merge"]
    assert gh.issues[50]["state"] == "CLOSED"


def test_merge_release_reports_a_moved_head():
    gh = _gh()
    _record_all(gh)
    gh.refuse_merge = True
    out = r.cmd_merge_release(gh, 50, operator_confirmed=True, runner=runner())
    assert out["merged"] is False and "moved" in out["reason"]


def test_record_release_check_validates_input():
    gh = _gh()
    with pytest.raises(GhError):
        r.cmd_record_release_check(gh, 50, "lint", "pass", SHA)
    with pytest.raises(GhError):
        r.cmd_record_release_check(gh, 50, "suite", "pass", SHA, override_reason="x")
    with pytest.raises(GhError):
        r.cmd_record_release_check(gh, 50, "backward-compat", "fail", SHA, override_reason="x")


def test_bugs_epic_gets_edges_to_every_open_sibling_including_late_ones():
    bugs = {"number": 82, "labels": ["type:epic", "epic:standing"], "parent": 80,
            "body": s.BUGS_EPIC_MARKER}
    gh = Gh([{"number": 80, "labels": ["type:initiative"]},
             {"number": 81, "labels": ["type:epic"], "parent": 80}, bugs])
    assert r.ensure_bugs_epic_edges(gh, gh.issue_list(), 80) == [81]
    gh.issues[83] = {**gh.issues[81], "number": 83}
    assert r.ensure_bugs_epic_edges(gh, gh.issue_list(), 80) == [83]
    assert sorted(gh.blocked_by(82)) == [81, 83]


def test_manual_check_tasks_never_hold_a_bugs_epic_open():
    def lab(*names):
        return [{"name": n} for n in names]
    bugs = {"number": 82, "labels": lab("type:epic"), "body": s.BUGS_EPIC_MARKER}
    assert s.manual_check_waits_on(bugs, {"labels": lab("manual-check")})
    assert not s.manual_check_waits_on(bugs, {"labels": []})
    assert not s.manual_check_waits_on({"labels": lab("type:epic")},
                                       {"labels": lab("manual-check")})


# --- G3: merge-design-pr pins the merge to the head it checked -----------------

from tests.test_design_pr import LLD  # noqa: E402
from tests.test_v2_phase_tasks import (_CARVED_LLD, _open_design, _review,  # noqa: E402,F401
                                       _v2_tree, repo)


def test_merge_design_pr_pins_the_checked_head(repo, monkeypatch):
    gh = _v2_tree(dict(LLD))
    pr = _open_design(gh, repo, 11, "lld.md", _CARVED_LLD)
    _review(gh, 11, "lld-review")
    seen = []
    real = gh.pr_merge
    monkeypatch.setattr(gh, "pr_merge", lambda n, **k: (seen.append(k.get("match_head")),
                                                        real(n, **k)))
    assert s.cmd_merge_design_pr(gh, pr, 11, str(repo))["merged"] is True
    assert seen and seen[0] == gh.pr_view(pr)["headRefOid"]


def test_merge_design_pr_refused_for_a_moved_head_asks_for_a_re_review(repo, monkeypatch):
    gh = _v2_tree(dict(LLD))
    pr = _open_design(gh, repo, 11, "lld.md", _CARVED_LLD)
    _review(gh, 11, "lld-review")
    checked = gh.pr_view(pr)["headRefOid"]

    def refuse(n, **k):
        raise GhError("Head branch was modified")
    monkeypatch.setattr(gh, "pr_merge", refuse)
    real_view = gh.pr_view
    monkeypatch.setattr(gh, "pr_view", lambda n, fields="": (
        {"state": "OPEN", "headRefOid": "f" * 40} if fields == "state,headRefOid"
        else real_view(n, fields)))
    out = s.cmd_merge_design_pr(gh, pr, 11, str(repo))
    assert out["merged"] is False and out["review_stale"] and out["reviewed_sha"] == checked
