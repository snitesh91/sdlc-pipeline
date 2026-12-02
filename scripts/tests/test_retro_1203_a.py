"""Retro 2026-12-03 (fork A): `pipeline.integrationBase` / `releaseBranch` (hotfix base, the
release merge guard, no ci-local into the release branch) and `pipeline.checks` test levels."""
import os
import sys

import pytest

import sdlc_next as s
from tests.test_v2_phase_tasks import FakeGh

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "hooks"))
import bash_guard  # noqa: E402


@pytest.fixture
def two_branches(monkeypatch):
    monkeypatch.setitem(s.PIPELINE, "integrationBase", "development")
    monkeypatch.setitem(s.PIPELINE, "releaseBranch", "main")


# --- integration base ------------------------------------------------------------------

def test_a_parentless_issue_integrates_into_the_configured_base(two_branches):
    gh = FakeGh([{"number": 12, "labels": ["type:task"]}])
    assert s.integration_base(gh, 12) == "development"
    assert s.integration_base(gh, 3, "initiative") == "development"


def test_a_hotfix_issue_bases_on_the_release_branch(two_branches):
    gh = FakeGh([{"number": 12, "labels": ["type:task", "hotfix"]}])
    assert s.integration_base(gh, 12) == "main"


def test_the_default_config_keeps_main_everywhere():
    """Positive control: one-branch repos see no change."""
    gh = FakeGh([{"number": 12, "labels": ["type:task", "hotfix"]},
                 {"number": 13, "labels": ["type:task"]}])
    assert s.integration_base(gh, 12) == "main" == s.integration_base(gh, 13)
    assert s.release_guarded("main") is False


# --- release merge guard ---------------------------------------------------------------

def test_release_guarded_only_when_the_branches_differ(two_branches):
    assert s.release_guarded("main") is True
    assert s.release_guarded("development") is False


def test_merge_pr_into_the_release_branch_needs_the_operator(two_branches, monkeypatch):
    gh = FakeGh([{"number": 12, "labels": ["type:task", "hotfix"], "stage": "development"}])
    monkeypatch.setattr(gh, "pr_view", lambda pr, fields="": {"state": "OPEN",
                                                               "baseRefName": "main"},
                        raising=False)
    out = s.cmd_merge_pr(gh, 50, 12)
    assert out["merged"] is False and out["needs_operator"] is True


def test_merge_pr_into_the_release_branch_passes_the_guard_when_confirmed(two_branches,
                                                                          monkeypatch):
    gh = FakeGh([{"number": 12, "labels": ["type:task", "hotfix"], "stage": "development"}])
    monkeypatch.setattr(gh, "pr_view", lambda pr, fields="": {"state": "OPEN",
                                                               "baseRefName": "main"},
                        raising=False)

    class Past(Exception):
        pass

    def behind(*a, **k):
        raise Past  # the guard let it through to the next step
    monkeypatch.setattr(gh, "branch_behind_by", behind, raising=False)
    with pytest.raises(Past):
        s.cmd_merge_pr(gh, 50, 12, operator_confirmed=True)


def test_no_ci_local_marker_on_a_pr_into_the_release_branch(two_branches, monkeypatch):
    monkeypatch.setattr(s, "remote_session", lambda: True)
    monkeypatch.setattr(s, "required_workflows", lambda base=None: (
        {"workflow": "IT", "suite": "it", "attestable": "cloud", "bases": []},))
    assert s._ci_local("main") is False
    assert s._ci_local("development") is True


# --- check levels ----------------------------------------------------------------------

RULES = [{"head": "issue", "base": "epic-*", "level": "unit"},
         {"head": "epic", "base": "initiative-*", "level": "guards"},
         {"head": "initiative", "base": "development", "level": "smoke"},
         {"head": "issue", "base": "main", "level": "full"},
         {"head": "release", "base": "main", "level": "full"}]
LEVELS = {"unit": "", "guards": "pre-pr --only checks", "smoke": "pre-pr --only golden",
          "full": "pre-pr --it"}


@pytest.fixture
def levels(monkeypatch):
    monkeypatch.setitem(s.PIPELINE, "checks", RULES)
    monkeypatch.setitem(s.PIPELINE, "checkLevels", LEVELS)


@pytest.mark.parametrize("head,base,level,command", [
    ("issue-12", "epic-5", "unit", ""),
    ("epic-5", "initiative-3", "guards", "pre-pr --only checks"),
    ("initiative-3", "development", "smoke", "pre-pr --only golden"),
    ("issue-12", "main", "full", "pre-pr --it"),
    ("release-9", "main", "full", "pre-pr --it"),
])
def test_the_head_kind_and_base_pick_the_level(levels, head, base, level, command):
    assert s.check_level(head, base) == {"level": level, "command": command}


def test_same_base_different_head_kind_gets_a_different_level(levels):
    """B4: base alone cannot decide -- an Epic and a Task into one base differ."""
    assert s.check_level("issue-12", "epic-5")["level"] == "unit"
    assert s.check_level("epic-5", "epic-5") is None


def test_no_rule_means_no_level(levels):
    assert s.check_level("issue-12", "development") is None
    assert s.check_level("feature-x", "main") is None


def test_no_rules_configured_means_no_level():
    assert s.check_level("issue-12", "epic-5") is None


# --- bash guard ------------------------------------------------------------------------

GUARDED = {"pipeline": {"integrationBase": "development", "releaseBranch": "main"}}


@pytest.mark.parametrize("cmd", ["git push origin main", "git push origin HEAD:main",
                                 "git push -u origin x:refs/heads/main"])
def test_push_to_the_guarded_release_branch_is_denied(cmd):
    release = bash_guard.guarded_release(GUARDED)
    assert bash_guard.verdict(cmd, "", release=release) == "push release"


@pytest.mark.parametrize("cmd", ["git push origin issue-12", "git push origin development",
                                 "git push origin main-notes"])
def test_other_pushes_pass(cmd):
    assert bash_guard.verdict(cmd, "", release=bash_guard.guarded_release(GUARDED)) is None


def test_one_branch_repos_never_guard_pushes():
    assert bash_guard.guarded_release({}) == ""
    assert bash_guard.verdict("git push origin main", "", release="") is None


def test_check_level_is_read_only_for_stage_agents():
    assert bash_guard.verdict('python3 "$SDLC" check-level --head issue-1 --base epic-2',
                              "development") is None
