"""Retro 2026-12-22: a reviewer launch names its unit, review trees never share node_modules,
and a cloud session reads the plugin's docs through `ref`."""
import json
import os

from test_hooks import guard, launch, run_hook, sdlc_repo  # noqa: F401

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def test_a_pr_review_launch_without_an_issue_header_is_denied(sdlc_repo, tmp_path):
    out = launch(sdlc_repo, tmp_path, "sdlc:pr-review", prompt="Review PR 12\nISSUE: 5")
    assert out["permissionDecision"] == "deny" and "ISSUE: <n>" in out["permissionDecisionReason"]


def test_a_pr_review_launch_with_its_header_passes(sdlc_repo, tmp_path):
    out = launch(sdlc_repo, tmp_path, "sdlc:pr-review", prompt="ROLE: pr-review ISSUE: 5\nReview")
    assert out is None or out["permissionDecision"] == "allow"


def test_a_reviewer_never_links_node_modules(sdlc_repo):
    link = "ln -s /tmp/sdlc-dev-5/node_modules /tmp/sdlc-review-5/node_modules"
    assert "node_modules" in guard(link, sdlc_repo, "sdlc:pr-review")
    # Positive controls: another link, and a role that owns its tree.
    assert guard("ln -s a b", sdlc_repo, "sdlc:pr-review") is None
    assert guard(link, sdlc_repo, "sdlc:development") is None


def _cloud(command, cwd, placement="cloud"):
    proc = run_hook("bash_guard.py", {"tool_name": "Bash", "tool_input": {"command": command},
                                      "cwd": cwd},
                    env={"SDLC_PLACEMENT": placement, "CLAUDE_PLUGIN_ROOT": ROOT})
    return json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecisionReason"] \
        if proc.stdout.strip() else None


def test_a_cloud_shell_read_of_the_plugin_docs_names_ref(sdlc_repo):
    sed = f"cd /x && sed -n '/## Human channel/,/^## /p' {ROOT}/references/cloud-mode.md | head"
    assert "ref <file>" in _cloud(sed, sdlc_repo)
    assert "ref <file>" in _cloud(f"grep -rn cap {ROOT}/references", sdlc_repo)


def test_other_reads_and_local_sessions_are_left_alone(sdlc_repo):
    """Positive control."""
    assert _cloud("sed -n 1,5p references/a.md", sdlc_repo) is None
    assert _cloud(f"python3 {ROOT}/scripts/sdlc_next.py ref cloud-mode", sdlc_repo) is None
    assert _cloud(f"cat {ROOT}/references/cloud-mode.md", sdlc_repo, "local") is None
