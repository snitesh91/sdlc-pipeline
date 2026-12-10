"""Retro 2026-12-10 (fork B): an Epic labelled `hotfix` (a fast-follow) bases on, syncs with
and lands into the release branch, and that merge needs the operator. Each regression has a
positive control."""
import pytest

import sdlc_next as s
from tests.test_retro_1109_standing import STANDING, _rtb
from tests.test_v2_phase_tasks import FakeGh


@pytest.fixture(autouse=True)
def two_branches(tmp_path, monkeypatch):
    monkeypatch.setenv("SDLC_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setitem(s.PIPELINE, "integrationBase", "development")
    monkeypatch.setitem(s.PIPELINE, "releaseBranch", "main")


def _hotfix(gh):
    gh.issues[30]["labels"] = ["type:epic", STANDING, "hotfix"]
    return gh


def test_a_hotfix_epic_bases_on_the_release_branch():
    """Regression (hotfix-epic-base, #7335): it based on `development`."""
    gh = _hotfix(FakeGh([{"number": 30, "labels": [], "title": "Fast-follow"},
                         {"number": 31, "labels": ["type:task"], "parent": 30}]))
    assert s.epic_base(gh, 30) == "main"
    assert s.integration_base(gh, 30, "epic") == "main"
    assert s.integration_base(gh, 31) == "epic-30"


def test_a_plain_epic_still_bases_on_the_integration_base():
    """Positive control."""
    gh = FakeGh([{"number": 30, "labels": ["type:epic", STANDING], "title": "RTB"}])
    assert s.epic_base(gh, 30) == "development"


def test_land_epic_lands_a_hotfix_epic_into_main_only_with_the_operator():
    """Regression: land-epic merged a hotfix Epic into `development`, unconfirmed."""
    gh, calls = _rtb()
    _hotfix(gh)
    out = s.cmd_land_epic(gh, 30, runner=lambda argv: "")
    assert out["landed"] is False and "--operator-confirmed" in out["reason"]
    assert calls["created"][0]["base"] == "main" and calls["merged"] == []
    out = s.cmd_land_epic(gh, 30, runner=lambda argv: "", operator_confirmed=True)
    assert out["landed"] is True and calls["merged"] == [(77, "merge")]


def test_land_epic_lands_a_plain_standing_epic_into_development_unconfirmed():
    """Positive control: the integration base is never guarded."""
    gh, calls = _rtb()
    out = s.cmd_land_epic(gh, 30, runner=lambda argv: "")
    assert out["landed"] is True and calls["created"][0]["base"] == "development"
