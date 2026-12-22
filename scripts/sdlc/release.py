"""The Release Epic: an Epic labelled `release` ships the integration base to the release
branch through `release-<n>` (references/releases.md)."""
from __future__ import annotations

import os
import re
from typing import Optional

from .config import LABELS, PIPELINE, Runner, base_branch
from .config import release_branch as config_release_branch
from .github import GhError, GitHub, _default_runner
from .units import (  # noqa: F401 -- is_release_epic is re-exported
    has_label, is_bugs_epic, is_epic, is_epic_standing, is_initiative, is_release_epic,
)

RELEASE_CHECKS = ("security", "backward-compat", "suite")
_CHECK_RE = re.compile(
    r"<!-- sdlc:release-check (\S+) (pass|fail) ([0-9a-f]{7,40})( override)? -->")
_INFRA_PREFIX = "infra/"


def integration_base_branch() -> str:
    return base_branch()


def release_target_branch() -> str:
    return config_release_branch()


def release_suite_command() -> str:
    return PIPELINE["checkLevels"].get("release", "")


def release_branch(epic: int) -> str:
    return f"release-{epic}"


def release_targets(issues: list, epic: int) -> list:
    """Open units the release waits for: every Initiative, and every parentless non-standing
    Epic (an Epic under an Initiative waits through its Initiative)."""
    return sorted(i["number"] for i in issues
                  if i["state"] == "OPEN" and i["number"] != epic and not is_release_epic(i)
                  and (is_initiative(i) or (is_epic(i) and not i.get("parent")
                                            and not is_epic_standing(i))))


def ensure_runs_last_edges(gh: GitHub, epic: int, siblings: list) -> list:
    """Native blockedBy edges from `epic` to every open sibling it lacks; returns the added."""
    have = set(gh.blocked_by(epic))
    added = [s for s in siblings if s not in have]
    for s in added:
        gh.add_blocked_by(epic, s)
    return added


def ensure_bugs_epic_edges(gh: GitHub, all_issues: list, initiative: int,
                           created: Optional[int] = None) -> list:
    """The Initiative's Bugs Epic (open, or just `created`) runs last: edges to every open
    sibling Epic, including ones cut after it."""
    kids = [i for i in all_issues if is_epic(i) and i["state"] == "OPEN"
            and (i.get("parent") or {}).get("number") == initiative]
    bugs = created or next((i["number"] for i in sorted(kids, key=lambda i: i["number"])
                            if is_bugs_epic(i)), None)
    if bugs is None:
        return []
    siblings = sorted(i["number"] for i in kids if i["number"] != bugs and not is_bugs_epic(i))
    from .run_state import read_cache, write_cache
    key = f"bugs-edges-{initiative}"
    if not created and read_cache(key) == [bugs, siblings]:
        return []  # no sibling cut or closed since the last check: skip the GraphQL reads
    added = ensure_runs_last_edges(gh, bugs, siblings)
    write_cache(key, [bugs, siblings])
    return added


def release_checks_at(comments: list, sha: str) -> dict:
    """`{check: (outcome, overridden)}` recorded for `sha`; the latest record wins."""
    found: dict = {}
    for c in comments:
        for name, outcome, at, override in _CHECK_RE.findall(c.get("body") or ""):
            if sha.startswith(at) or at.startswith(sha):
                found[name] = (outcome, bool(override))
    return found


def cmd_record_release_check(gh: GitHub, epic: int, check: str, outcome: str, sha: str,
                             summary: str = "", override_reason: Optional[str] = None) -> dict:
    """Record one release check at `sha`. A failed check with the operator's
    `override_reason` counts as passed."""
    if check not in RELEASE_CHECKS:
        raise GhError(f"--check must be one of {', '.join(RELEASE_CHECKS)}")
    if outcome not in ("pass", "fail"):
        raise GhError("--outcome must be pass or fail")
    if override_reason is not None and (outcome != "fail" or not override_reason.strip()):
        raise GhError("--override-reason needs --outcome fail and a non-empty reason")
    if override_reason is not None and check == "backward-compat":
        raise GhError("backward-compat is a hard rule: it takes no override")
    if not re.fullmatch(r"[0-9a-f]{7,40}", sha):
        raise GhError("--sha must be a commit SHA")
    note = f"\n\nOperator override: {override_reason.strip()}" if override_reason else ""
    gh.issue_comment(epic, f"Release check `{check}`: **{outcome}** at `{sha[:10]}`."
                           f"{(' ' + summary) if summary else ''}{note}\n\n"
                           f"<!-- sdlc:release-check {check} {outcome} {sha}"
                           f"{' override' if override_reason else ''} -->")
    return {"epic": epic, "check": check, "outcome": outcome, "sha": sha,
            "overridden": bool(override_reason)}


def _infra_roots(repo_path: str, sha: str, runner: Runner) -> list:
    """Directories under `infra/` the release changes against the release branch."""
    # shortcut: fixed `infra/` prefix; make it configurable when a repo keeps infra elsewhere.
    out = runner(["git", "-C", repo_path, "diff", "--name-only",
                  f"origin/{release_target_branch()}...{sha}"])
    return sorted({os.path.dirname(f) for f in out.splitlines()
                   if f.startswith(_INFRA_PREFIX)})


def cmd_release_step(gh: GitHub, epic: int, repo_path: str = ".",
                     runner: Runner = _default_runner) -> dict:
    """The Release Epic's next move: `wait` (open units still target the integration base),
    `fix` (open fix Tasks), `run-checks`, `fix-failures`, `wait-before-merge` (open
    before-merge Tasks), or `ask-operator-merge` with the PR pinned to the checked SHA."""
    from .worktrees import ensure_branch_on_origin
    detail = gh.issue_view(epic)
    all_issues = gh.issue_list()
    entry = next((i for i in all_issues if i["number"] == epic), None) or detail
    if not is_release_epic(entry):
        return {"epic": epic, "action": "none",
                "reason": f"#{epic} is not an Epic labelled `{LABELS['release']}`"}
    if entry.get("state") == "CLOSED":
        return {"epic": epic, "action": "done", "reason": "the release Epic is closed"}
    branch, target = release_branch(epic), release_target_branch()
    result = {"epic": epic, "branch": branch, "release_branch": target}
    if gh.pr_list_for_branch(branch, state="merged"):
        return {**result, "action": "finish",
                "reason": f"`{branch}` already merged: run `merge-release {epic} "
                          f"--operator-confirmed` to back-merge and close"}
    targets = release_targets(all_issues, epic)
    if has_label(entry, LABELS["releaseShipNow"]):
        for t in set(gh.blocked_by(epic)) & set(targets):
            gh.remove_blocked_by(epic, t)
    elif targets:
        ensure_runs_last_edges(gh, epic, targets)
        return {**result, "action": "wait", "waiting_on": targets,
                "reason": f"{len(targets)} open unit(s) still target "
                          f"`{integration_base_branch()}`; the operator can add "
                          f"`{LABELS['releaseShipNow']}` to ship what is there"}
    result["branch_on_origin"] = ensure_branch_on_origin(
        repo_path, branch, base=integration_base_branch(), runner=runner)
    # Before-merge Tasks are children too; they hold the PR (`wait-before-merge`), not the checks.
    open_children = sorted(i["number"] for i in all_issues if i["state"] == "OPEN"
                           and (i.get("parent") or {}).get("number") == epic
                           and not has_label(i, LABELS["beforeMerge"]))
    if open_children:
        return {**result, "action": "fix", "open_children": open_children,
                "reason": f"fix Task(s) open into `{branch}`: "
                          f"{', '.join(f'#{n}' for n in open_children)}"}
    sha = runner(["git", "-C", repo_path, "rev-parse", f"origin/{branch}"]).strip()
    result["sha"] = sha
    recorded = release_checks_at(detail.get("comments", []), sha)
    missing = [c for c in RELEASE_CHECKS if c not in recorded]
    if missing:
        return {**result, "action": "run-checks", "missing": missing,
                "suite_command": release_suite_command(),
                "reason": f"run {', '.join(missing)} on `{branch}` at {sha[:10]}, then "
                          f"`record-release-check {epic} --check <c> --outcome pass|fail "
                          f"--sha {sha}`"}
    failed = [c for c, (outcome, overridden) in recorded.items()
              if outcome == "fail" and not overridden]
    if failed:
        return {**result, "action": "fix-failures", "failed": failed,
                "reason": f"file fix Tasks under #{epic} (they merge into `{branch}`) for: "
                          f"{', '.join(failed)}; the checks re-run at the new head"}
    before = sorted(i["number"] for i in all_issues if i["state"] == "OPEN"
                    and has_label(i, LABELS["beforeMerge"]))
    if before:
        return {**result, "action": "wait-before-merge", "before_merge": before,
                "reason": f"before-merge release Task(s) still open: "
                          f"{', '.join(f'#{n}' for n in before)}"}
    overrides = sorted(c for c, (_, overridden) in recorded.items() if overridden)
    infra = _infra_roots(repo_path, sha, runner)
    prs = gh.pr_list_for_branch(branch)
    if prs:
        pr = prs[0]["number"]
    else:
        pr = gh.pr_create(target, branch, f"Release #{epic}: {branch} -> {target}",
                          f"Release Epic #{epic}. Checks, overrides and the checked SHA are on "
                          f"the Epic. Merge only through `merge-release {epic} "
                          f"--operator-confirmed` (merge commit, pinned to the checked SHA).")
    return {**result, "action": "ask-operator-merge", "pr": pr, "overrides": overrides,
            "infra_roots": infra,
            "reason": f"all release checks pass at {sha[:10]}; ask the operator to merge PR "
                      f"#{pr} (`merge-release {epic} --operator-confirmed`)"
                      + (f"; infra roots changed: {', '.join(infra)}" if infra else "")
                      + (f"; overridden: {', '.join(overrides)}" if overrides else "")}


def cmd_merge_release(gh: GitHub, epic: int, operator_confirmed: bool = False,
                      repo_path: str = ".", runner: Runner = _default_runner) -> dict:
    """Merge `release-<n>` into the release branch (merge commit, pinned to the checked SHA),
    back-merge it into the integration base, close the Epic. Never deploys."""
    from .design_gates import MergeConflict, git_reconcile_branch
    from .worktrees import (
        BranchWorkspace, _is_ancestor, _run_retry_transient, _with_workspace, branch_lock,
    )
    if not operator_confirmed:
        return {"epic": epic, "merged": False,
                "reason": "a merge into the release branch needs the operator: re-run with "
                          "--operator-confirmed after they say yes"}
    branch, base = release_branch(epic), integration_base_branch()
    merged = gh.pr_list_for_branch(branch, state="merged")
    result: dict = {"epic": epic, "branch": branch}
    if not merged:
        step = cmd_release_step(gh, epic, repo_path, runner)
        if step.get("action") != "ask-operator-merge":
            return {**step, "merged": False}
        try:
            gh.pr_merge(step["pr"], method="merge", match_head=step["sha"])
        except GhError as exc:
            if gh.pr_view(step["pr"], fields="state").get("state") != "MERGED":
                return {**result, "merged": False, "pr": step["pr"],
                        "reason": f"GitHub refused the merge ({exc}); the head likely moved "
                                  f"past the checked SHA -- run `release-step {epic}` again"}
        result.update(pr=step["pr"], sha=step["sha"])
    if base != release_target_branch():
        target = release_target_branch()

        def fetch(*branches: str) -> None:
            # Explicit refspecs: they refresh the refs whatever the clone's fetch config.
            _run_retry_transient(["git", "-C", repo_path, "fetch", "origin",
                                  *(f"+refs/heads/{b}:refs/remotes/origin/{b}"
                                    for b in branches)], runner)
        try:
            fetch(target)
            with branch_lock(base), BranchWorkspace(base, repo_path, runner) as ws:
                # From the release branch, not release-<n>: hotfixes flow back too, and
                # release-<n> may already be deleted on merge.
                git_reconcile_branch(ws.path, base, base=release_target_branch(), runner=runner)
            _with_workspace(result, ws)
            fetch(target, base)
            if not _is_ancestor(repo_path, f"origin/{target}", f"origin/{base}", runner):
                raise GhError(f"origin/{base} still lacks origin/{target}")
            result["back_merged"] = True
        except MergeConflict as exc:
            return {**result, "merged": True, "back_merged": False, "conflict": True,
                    "conflicting_files": exc.files,
                    "reason": f"back-merge of `{release_target_branch()}` into `{base}` "
                              f"conflicts; resolve it (references/parallelism.md), then re-run "
                              f"merge-release"}
        except GhError as exc:
            return {**result, "merged": True, "back_merged": False,
                    "reason": f"back-merge into `{base}` failed ({exc}); fix it, then re-run "
                              f"merge-release"}
    gh.issue_comment(epic, f"Released: `{branch}` merged into `{release_target_branch()}` "
                           f"and back into `{base}`.")
    gh.issue_close(epic)
    return {**result, "merged": True, "closed": True, "action": "ask-deploy",
            "reason": "ask the operator whether to deploy; never dispatch a deploy yourself"}
