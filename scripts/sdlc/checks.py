"""Required checks, suite evidence, attestation staleness and `merge-pr`."""
from __future__ import annotations

import fnmatch
import io
import json
import os
import posixpath
import re
import time
from typing import Optional

from .config import (
    CI_INFRA_FAILURE_PATTERNS, CONFIG, CONFIG_FILENAME, EPIC_BRANCH_PREFIX,
    INITIATIVE_BRANCH_PREFIX, ISSUE_BRANCH_PREFIX, PIPELINE, Runner, _find_config,
    all_doc_roots, base_branch, issue_branch, release_branch, release_guarded,
)
from .github import GhError, GitHub, WorkItemProvider, _default_runner, _utc_now_marker
from .units import cloud_skips_local_cleanup, current_stage, resolve_initiative_profile
from .evidence import (
    LOCAL_CI_CLOUD_MARKER, _LOCAL_CI_MARKER, _glob_matches, epic_branch, integration_base,
    local_ci_suites_attested, missing_pipeline_evidence, remote_session,
)
from .run_state import record_terminal_unit
from .worktrees import _docker_cleanup_enabled, docker_sweep, release_worktree, unit_docker_prefix
from .design_gates import DESIGN_STAGE_REVIEW, cmd_sync_branch
from .plugin_version import worktree_path_for_branch
from .lld_tasks import realised_issues
from .gates import phase_task_parent


def checks_status(checks: list) -> str:
    if not checks:
        return "passed"
    buckets = {c["bucket"] for c in checks}
    if "fail" in buckets or "cancel" in buckets:
        return "failed"
    if buckets - {"pass", "skipping"}:
        return "pending"
    return "passed"


# Workflows required when a PR touches their paths. `workflow` must match the
# workflow file's `name:`; `suite` names the `local-ci` attestation that can stand in for it.
# `excludeGlobs` mirrors the workflow's path negations (`!**/*.md`): a match never counts.
# `bases`: the PR base branches (names or fnmatch globs) this entry applies to (empty = every
# base). `attestable`:
# False when no `local-ci` attestation can stand in for it (a passing GHA check only);
# "cloud" when one can only from a cloud session (no runner there; laptops keep the check).
def _normalise_workflows(raw: list) -> tuple:
    return tuple(
        {"workflow": w["workflow"], "suite": w["suite"],
         "prefixes": tuple(w["prefixes"]), "files": tuple(w.get("files", ())),
         "excludeGlobs": tuple(w.get("excludeGlobs", ())),
         "bases": tuple(w.get("bases", ())),
         "attestable": w.get("attestable", True)}
        for w in raw)


REQUIRED_WORKFLOWS = _normalise_workflows(CONFIG["requiredWorkflows"])


_BASE_WORKFLOWS_CACHE: dict = {}


def _base_config_workflows(base_ref: str, runner: "Runner" = None) -> list:
    """`requiredWorkflows` from the config as committed on `origin/<base_ref>`; [] when it
    cannot be read (no such ref, no config there, not a git checkout)."""
    path = _find_config()
    if not path:
        return []
    run = runner or _default_runner
    try:
        top = run(["git", "-C", os.path.dirname(os.path.abspath(path)), "rev-parse",
                   "--show-toplevel"]).strip()
        rel = os.path.relpath(os.path.abspath(path), top)
        raw = json.loads(run(["git", "-C", top, "show", f"origin/{base_ref}:{rel}"]))
        return list(raw.get("requiredWorkflows") or [])
    except (GhError, OSError, ValueError, AttributeError):
        return []


def required_workflows(base_ref: Optional[str] = None) -> tuple:
    """`REQUIRED_WORKFLOWS` plus any entry the base branch's own config adds (a workflow an
    epic or initiative branch introduced before the integration base has it). Local entries win
    by name."""
    if not base_ref or base_ref == base_branch():
        return REQUIRED_WORKFLOWS
    if base_ref not in _BASE_WORKFLOWS_CACHE:
        try:
            _BASE_WORKFLOWS_CACHE[base_ref] = _normalise_workflows(
                _base_config_workflows(base_ref))
        except (KeyError, TypeError):
            _BASE_WORKFLOWS_CACHE[base_ref] = ()
    names = {w["workflow"] for w in REQUIRED_WORKFLOWS}
    return REQUIRED_WORKFLOWS + tuple(w for w in _BASE_WORKFLOWS_CACHE[base_ref]
                                      if w["workflow"] not in names)


# Suites whose attestation `record-local-ci` refuses (`attestable: false`): only a passing
# GHA check satisfies their required workflow.
NON_ATTESTABLE_SUITES = frozenset(
    w["suite"] for w in CONFIG["requiredWorkflows"] if w.get("attestable") is False)
CLOUD_ATTESTABLE_SUITES = frozenset(
    w["suite"] for w in CONFIG["requiredWorkflows"] if w.get("attestable") == "cloud")


def suite_not_attestable(suite: str) -> bool:
    """Whether no `local-ci` attestation can stand in for `suite` in this session: an
    `attestable: false` suite, or an `attestable: "cloud"` one outside a cloud session (the
    harness's CLAUDE_CODE_REMOTE, never the SDLC_PLACEMENT override)."""
    return suite in NON_ATTESTABLE_SUITES or (
        suite in CLOUD_ATTESTABLE_SUITES and not remote_session())


def _attestation_counts(spec: dict, attested: set, cloud_attested: set) -> bool:
    """Whether a gate takes `spec`'s suite as attested: never an `attestable: false` suite,
    and an `attestable: "cloud"` one only from an attestation stamped in a cloud session."""
    suite = spec.get("suite")
    if spec.get("attestable") is False or suite in NON_ATTESTABLE_SUITES:
        return False
    if spec.get("attestable") == "cloud" or suite in CLOUD_ATTESTABLE_SUITES:
        return suite in cloud_attested
    return suite in attested


def _workflow_covers(spec: dict, path: str) -> bool:
    """Whether the workflow's `paths:` filter (prefixes/files minus excludeGlobs) matches.
    A leading `**/` also matches at the repo root, as in GHA."""
    if any(_glob_matches(path, g) for g in spec["excludeGlobs"]):
        return False
    return path.startswith(spec["prefixes"]) or path in spec["files"]


def _workflow_applies_to_base(spec: dict, base_ref: Optional[str]) -> bool:
    """Whether a base-scoped entry applies to a PR into `base_ref`. An entry with no `bases`
    applies to every base; a scoped entry applies only when `base_ref` matches one of its
    names or fnmatch globs (`initiative-*`); an unknown `base_ref` never matches."""
    if not spec["bases"]:
        return True
    return base_ref is not None and any(fnmatch.fnmatchcase(base_ref, b) for b in spec["bases"])


def workflow_check_state(checks: list, workflow: str) -> str:
    """One required workflow's check runs on a head, as `passing` | `failing` | `pending` |
    `skipped` | `missing`. Every gate that accepts a GHA check reads it through this: a
    workflow passes only when no run failed, was cancelled or is still running."""
    buckets = [c.get("bucket") for c in checks if c.get("workflow", "") == workflow]
    if not buckets:
        return "missing"
    if "fail" in buckets or "cancel" in buckets:
        return "failing"
    if set(buckets) - {"pass", "skipping"}:
        return "pending"
    return "passing" if "pass" in buckets else "skipped"


_CARRY_MAX_SYNCS = 5


def effective_checks(gh: GitHub, pr: int) -> list:
    """The PR head's checks, with each required workflow still pending, cancelled or absent
    on a sync merge carried from the head it last passed on (`_carry_checks_across_sync`)."""
    checks = gh.pr_checks(pr)
    if not PIPELINE["ci"].get("carryChecksAcrossSync", True) \
            or not hasattr(gh, "commit_checks"):
        return checks
    try:
        return _carry_checks_across_sync(gh, pr, checks)
    except GhError:
        return checks


def _carriable(checks: list, workflow: str) -> bool:
    buckets = {c.get("bucket") for c in checks if c.get("workflow", "") == workflow}
    return not buckets - {"pending", "cancel"}


def _carry_checks_across_sync(gh: GitHub, pr: int, checks: list) -> list:
    """Walk back through sync merges (two-parent heads, first parent = the PR's own line) to
    the last head a workflow passed on; carry that pass when nothing merged in since touches
    the workflow's paths or the pipeline config (`_suite_reattest_needed`)."""
    view = gh.pr_view(pr, "headRefOid,baseRefName")
    head, base = view.get("headRefOid"), view.get("baseRefName")
    files = gh.pr_files(pr)
    wanted = [spec for spec in required_workflows(base)
              if _workflow_applies_to_base(spec, base)
              and any(_workflow_covers(spec, p) for p in files)
              and _carriable(checks, spec["workflow"])]
    sha, carried = head, {}
    for _ in range(_CARRY_MAX_SYNCS):
        if not wanted:
            break
        parents = gh.commit_parents(sha)
        if len(parents) != 2:
            break
        sha = parents[0]
        delta = gh.files_since(sha, head)
        prior = gh.commit_checks(sha)
        for spec in list(wanted):
            if _suite_reattest_needed(spec, delta):
                wanted.remove(spec)
            elif workflow_check_state(prior, spec["workflow"]) == "passing":
                carried[spec["workflow"]] = sha
                wanted.remove(spec)
    if not carried:
        return checks
    kept = [c for c in checks if c.get("workflow", "") not in carried]
    return kept + [{"name": f"{w} (carried)", "state": "SUCCESS", "bucket": "pass",
                    "link": "", "workflow": w, "carried_from": sha}
                   for w, sha in carried.items()]


def missing_required_workflows(changed_files: list, checks: list,
                               comments: list = None, head_sha: str = None,
                               base_ref: Optional[str] = None, deferred: tuple = ()) -> list:
    """Names of required workflows the PR touches that have neither a passing GHA check
    from that workflow nor a `local-ci` attestation for `head_sha`. A base-scoped entry
    (`bases`) is skipped unless the PR's `base_ref` matches it."""
    attested = local_ci_suites_attested(comments or [], head_sha)
    cloud_attested = local_ci_suites_attested(comments or [], head_sha, cloud_only=True)
    missing = []
    for spec in required_workflows(base_ref):
        if not _workflow_applies_to_base(spec, base_ref):
            continue
        if not any(_workflow_covers(spec, p) for p in changed_files):
            continue
        if workflow_check_state(checks, spec["workflow"]) == "passing":
            continue
        if _attestation_counts(spec, attested, cloud_attested) or spec.get("suite") in deferred:
            continue
        missing.append(spec["workflow"])
    return missing


def _pr_deferred_suites(gh: WorkItemProvider, head_ref: Optional[str],
                        base_ref: Optional[str]) -> tuple:
    """The Initiative profile's `deferSuites` for an epic PR `epic-<n>` -> `initiative-<i>`
    (what close-epic defers to the initiative -> main merge), else `()`. A Task PR
    `issue-<n>` -> `initiative-<i>` defers every base-scoped suite the initiative PR into
    `main` owes, like one into `epic-<n>`."""
    head, base = _unit_of_branch(head_ref), _unit_of_branch(base_ref)
    if head and head[0] == "issue" and base and base[0] == "initiative":
        # A suite scoped to `initiative-*` alone never runs on the initiative PR: owed here.
        return tuple(w["suite"] for w in required_workflows(base_ref)
                     if w["bases"] and _workflow_applies_to_base(w, base_branch()))
    if not (head and head[0] == "epic" and base and base[0] == "initiative"):
        return ()
    try:
        info = gh.issue_epic_info(base[1])
    except GhError:
        return ()
    return tuple(resolve_initiative_profile(info)["deferSuites"])


def base_delta_needs_reattest(base_delta_files: list) -> bool:
    """Whether a behind-base PR must re-sync and re-attest, given the files its base
    changed. False only for a fully read delta of docs that touches no required suite
    or pipeline config; an unrecognised path counts as code."""
    # 300 is GitHub's compare-API file cap: the delta may be truncated.
    if len(base_delta_files) >= 300:
        return True
    if touches_pipeline_config(base_delta_files):
        return True
    for spec in REQUIRED_WORKFLOWS:
        if any(_workflow_covers(spec, p) for p in base_delta_files):
            return True
    return not all(_is_doc_path(p) for p in base_delta_files)


def _is_doc_path(path: str) -> bool:
    """True for a path under any configured doc root, any `*.md`, or anything under `docs/`."""
    return (path.startswith(tuple(f"{root}/" for root in all_doc_roots()))
            or path.endswith(".md")
            or path.startswith("docs/"))


_UNCOVERED_HINT = "no required workflow covers these paths; no suite ran for them"


def uncovered_paths(changed_files: list, base_ref: Optional[str] = None) -> list:
    """Changed non-doc files (the pipeline config aside) no required workflow covers on any
    base: a config coverage gap. A path whose suite is scoped to another base is covered."""
    workflows = required_workflows(base_ref)
    return [p for p in changed_files
            if not _is_doc_path(p) and os.path.basename(p) != CONFIG_FILENAME
            and not any(_workflow_covers(w, p) for w in workflows)]


def _with_uncovered(result: dict, changed_files: list, base_ref: Optional[str] = None) -> dict:
    """`result` plus `uncovered_paths`/`uncovered_hint` when any; a warning, never a gate."""
    uncovered = uncovered_paths(changed_files, base_ref)
    return {**result, "uncovered_paths": uncovered, "uncovered_hint": _UNCOVERED_HINT} \
        if uncovered else result


def touches_pipeline_config(changed_files: list) -> bool:
    """True when the changes include the driven repo's pipeline config file."""
    return any(os.path.basename(f) == CONFIG_FILENAME for f in changed_files)


def merge_gate_status(changed_files: list, checks: list,
                      comments: list = None, head_sha: str = None,
                      base_ref: Optional[str] = None, deferred: tuple = ()) -> tuple:
    """`(status, missing_workflows)` for pr-checks and merge-pr. A pending/failed check
    status wins over `missing-checks`, but `missing` is always returned alongside it.
    Suites in `deferred` are never missing (`_pr_deferred_suites`)."""
    status = checks_status(checks)
    missing = missing_required_workflows(changed_files, checks, comments, head_sha, base_ref,
                                         deferred)
    if status != "passed":
        return status, missing
    return ("missing-checks" if missing else "passed"), missing


# Why a required workflow's check can be absent, ordered most-likely first; surfaced by
# pr-checks/merge-pr so `missing-checks` is not mistaken for "a check still running".
_MISSING_WORKFLOW_HINT = (
    "A required workflow reported no check on this head. Likely causes, in order: (1) the "
    "workflow does not run on this PR (e.g. main-only) and its suite is not attested for the "
    "current head -- re-run the suite and `record-local-ci` for this head; (2) the workflow "
    "file is not on the PR branch (added on "
    "the base after the branch was cut) -- run `sync-branch` and push so it can run; (3) the "
    "workflow was renamed/disabled out of step with `requiredWorkflows` -- a config defect, "
    "`mark-needs-human`.")


def _latest_attested_sha_by_suite(comments: list, cloud_only: bool = False) -> dict:
    """The most recent attested sha per suite from `local-ci` markers (comments in order;
    `cloud_only`: only those stamped in a cloud session)."""
    latest = {}
    for c in comments:
        if cloud_only and LOCAL_CI_CLOUD_MARKER not in c.get("body", ""):
            continue
        for m in _LOCAL_CI_MARKER.finditer(c.get("body", "")):
            latest[m.group(1)] = m.group(3).lower()
    return latest


def _suite_reattest_needed(spec: dict, delta_files: list) -> bool:
    """Whether the files changed since a suite's attested sha force a re-attest: a truncated
    delta, a pipeline-config change, or any file the suite's workflow covers. Mirrors merge-pr's
    carry-forward rule, scoped to one suite."""
    if len(delta_files) >= 300 or touches_pipeline_config(delta_files):
        return True
    return any(_workflow_covers(spec, p) for p in delta_files)


def _held_suite_reason(suite: str, workflow: str, head: str, attested_sha: Optional[str],
                       check: str) -> str:
    """Why a required suite holds the PR: its attestation state and its check's state."""
    attested = (f"local attestation is at {attested_sha[:7]}, not head {head[:7]},"
                if attested_sha else f"no local attestation on head {head[:7]}")
    return f"`{suite}`: {attested} and check '{workflow}' is {check}"


def pr_stale_attestations(gh: WorkItemProvider, issue: int, pr: int) -> dict:
    """For each attestable required workflow the PR touches (base-scoped), whether its suite is
    satisfied at the PR head: a fresh attestation, a passing GHA check for the workflow on that
    head, or an attestation carried forward when the only files changed since its sha fall
    outside the suite's coverage (the merge-pr carry-forward rule). Returns `{"stale":
    [{suite, workflow, attested_sha, check, reason}], "carried": [suite, ...],
    "passed_by_check": [suite, ...]}`; a suite with no attestation is `stale` with
    `attested_sha: None`. A non-attestable suite is never listed: merge-pr alone gates it."""
    view = gh.pr_view(pr, "comments,headRefOid,baseRefName")
    head = view.get("headRefOid")
    comments = view.get("comments", [])
    base_ref = view.get("baseRefName")
    changed = gh.pr_files(pr)
    checks = apply_deflakes(gh, effective_checks(gh, pr), comments, head)
    fresh = local_ci_suites_attested(comments, head)
    latest = _latest_attested_sha_by_suite(comments)
    stale, carried, passed_by_check = [], [], []
    deferred = _pr_deferred_suites(gh, issue_branch(issue), base_ref)
    for spec in required_workflows(base_ref):
        suite = spec.get("suite")
        if not suite or suite_not_attestable(suite) or suite in deferred:
            continue
        if not _workflow_applies_to_base(spec, base_ref):
            continue
        if not any(_workflow_covers(spec, p) for p in changed):
            continue
        if suite in fresh:
            continue
        check = workflow_check_state(checks, spec["workflow"])
        if check == "passing":
            passed_by_check.append(suite)
            continue
        attested_sha = latest.get(suite)
        if attested_sha:
            try:
                delta = gh.files_since(attested_sha, issue_branch(issue))
            except GhError:
                delta = None
            if delta is not None and not _suite_reattest_needed(spec, delta):
                carried.append(suite)
                continue
        stale.append({"suite": suite, "workflow": spec["workflow"], "attested_sha": attested_sha,
                      "check": check,
                      "reason": _held_suite_reason(suite, spec["workflow"], head or "",
                                                   attested_sha, check)})
    return {"stale": stale, "carried": carried, "passed_by_check": passed_by_check}


_CHECK_LINK_RE = re.compile(r"/actions/runs/(\d+)(?:/job/(\d+))?")


_FAILURE_EXCERPT_LINES = 20


def _check_run_and_job(check: dict) -> tuple:
    """`(run_id, job_id)` parsed from an Actions check's `link`; either is None when absent."""
    m = _CHECK_LINK_RE.search(check.get("link") or "")
    if not m:
        return None, None
    return int(m.group(1)), (int(m.group(2)) if m.group(2) else None)


def _is_failed_check(check: dict) -> bool:
    return check.get("bucket") in ("fail", "cancel")


def infra_suspect_text(text: Optional[str]) -> bool:
    """Whether a failure log matches any `pipeline.ci.infraFailurePatterns` entry."""
    if not text:
        return False
    for pattern in CI_INFRA_FAILURE_PATTERNS:
        try:
            if re.search(pattern, text, re.IGNORECASE | re.MULTILINE):
                return True
        except re.error:
            if pattern.lower() in text.lower():
                return True
    return False


def enrich_failed_checks(gh, checks: list) -> bool:
    """Add `failure_excerpt` (last <=20 non-empty lines of the job's failed-step log, or None
    when it cannot be fetched/parsed) and `infra_suspect` to every fail/cancel check, in place.
    Fetches nothing for other checks and never raises. Returns whether any is infra-suspect."""
    any_suspect = False
    for check in checks:
        if not _is_failed_check(check):
            continue
        excerpt = None
        try:
            _, job = _check_run_and_job(check)
            if job is not None:
                lines = [l for l in gh.job_failed_log(job).splitlines() if l.strip()]
                excerpt = "\n".join(lines[-_FAILURE_EXCERPT_LINES:]) or None
        except Exception:  # a missing log must never mask the check result itself
            excerpt = None
        check["failure_excerpt"] = excerpt
        check["infra_suspect"] = infra_suspect_text(excerpt)
        any_suspect = any_suspect or check["infra_suspect"]
    return any_suspect


# Test-runner failure markers only: a passing test's logger ERROR line is not a failure (#5273).
# jest `●` test headers (not `● Console`), `Tests: N failed`, jest/vitest/playwright FAIL and
# cross lines, assertion diffs, and the step's `##[error]` line.
_FAILURE_LINE_RE = re.compile(
    r"●(?! Console)|^\s*Tests?:.*\b\d+ failed|^\s*(FAIL|✕|✗|×|✘)\s|^\s*\d+\) \[|"
    r"^\s*(Expected|Received)\b|##\[error\]|ENOSPC")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_LOG_PREFIX_RE = re.compile(r"^[^\t]*\t[^\t]*\t(?:\d{4}-\d\d-\d\dT[\d:.]+Z ?)?")
_FALLBACK_TAIL_LINES = 10
CI_SUMMARY_LINES_PER_JOB = 25
CI_SUMMARY_CHAR_CAP = 4000


def _failure_lines(log: str) -> list:
    """The failure-naming lines of a `--log-failed` log, job/step/timestamp prefix stripped,
    de-duplicated in order.
    When no test-runner line matches (a `##[error]` line alone names no test), the failing
    step's name and its last 10 lines follow."""
    seen, out, tail, step = set(), [], [], None
    for raw in log.splitlines():
        raw = _ANSI_RE.sub("", raw)
        line = _LOG_PREFIX_RE.sub("", raw).rstrip()
        if not line.strip():
            continue
        parts = raw.split("\t")
        step = parts[1] if len(parts) > 2 else step
        tail = (tail + [line[:300]])[-_FALLBACK_TAIL_LINES:]
        if _FAILURE_LINE_RE.search(line) and line not in seen:
            seen.add(line)
            out.append(line[:300])
    if not tail or any("##[error]" not in l for l in out):
        return out
    return out + [f"(no test-runner failure line; failing step: {step or 'unknown'}, "
                  f"last lines)"] + [l for l in tail if l not in seen]


def cmd_ci_failure_summary(gh: GitHub, pr_number: int) -> dict:
    """A PR's failing checks with only their failure lines (failing tests, assertions,
    errors), bounded per job and in total, so a raw CI log never reaches the orchestrator."""
    checks = gh.pr_checks(pr_number)
    budget = CI_SUMMARY_CHAR_CAP
    out = []
    for check in (c for c in checks if _is_failed_check(c)):
        entry = {"name": check.get("name"), "workflow": check.get("workflow"),
                 "link": check.get("link"), "failures": None}
        try:
            _, job = _check_run_and_job(check)
            lines = _failure_lines(gh.job_failed_log(job)) if job is not None else None
        except Exception:  # a missing log must never mask the failing check itself
            lines = None
        if lines is not None:
            kept = []
            for line in lines[:CI_SUMMARY_LINES_PER_JOB]:
                if len(line) > budget:
                    break
                budget -= len(line)
                kept.append(line)
            entry.update(failures=kept, truncated=len(kept) < len(lines),
                         infra_suspect=infra_suspect_text("\n".join(lines)))
        out.append(entry)
    return {"pr": pr_number, "failing": out,
            "passed": sum(c.get("bucket") == "pass" for c in checks),
            "pending": sum(c.get("bucket") == "pending" for c in checks)}


def _infra_hint(pr_number: int) -> str:
    return (f"A failed check's log matches a CI-infrastructure pattern (runner disk, docker "
            f"daemon, lost runner, OOM) -- infra_suspect, not a code failure. Fix the runner, "
            f"then `rerun-checks {pr_number}`.")


def check_level(head_ref: Optional[str], base_ref: Optional[str]) -> Optional[dict]:
    """The first `pipeline.checks` rule matching the PR's head kind (`issue`/`epic`/`initiative`,
    or `release` for a `release-*` head) and base glob: `{level, command}`; command "" means
    unit tests of the changed files only. None when no rule matches (behaviour as before)."""
    prefixes = (("issue", ISSUE_BRANCH_PREFIX), ("epic", EPIC_BRANCH_PREFIX),
                ("initiative", INITIATIVE_BRANCH_PREFIX), ("release", "release-"))
    kind = next((k for k, p in prefixes if (head_ref or "").startswith(p)), None)
    for rule in PIPELINE["checks"]:
        if (kind and rule.get("head") == kind and base_ref
                and fnmatch.fnmatchcase(base_ref, rule.get("base") or "*")):
            return {"level": rule["level"],
                    "command": PIPELINE["checkLevels"].get(rule["level"], "")}
    return None


def cmd_pr_checks(gh: GitHub, pr_number: int) -> dict:
    view = gh.pr_view(pr_number, "comments,headRefOid,baseRefName")
    checks = apply_deflakes(gh, effective_checks(gh, pr_number), view.get("comments", []),
                            view.get("headRefOid"), pr_number)
    files = gh.pr_files(pr_number)
    # An epic PR into its Initiative's branch owes no deferred suite, as in close-epic.
    deferred: tuple = ()
    if (_unit_of_branch(view.get("baseRefName")) or ("",))[0] == "initiative":
        head_ref = gh.pr_view(pr_number, "headRefName").get("headRefName")
        deferred = _pr_deferred_suites(gh, head_ref, view.get("baseRefName"))
    status, missing = merge_gate_status(
        files, checks,
        view.get("comments", []), view.get("headRefOid"), view.get("baseRefName"), deferred)
    infra = enrich_failed_checks(gh, checks)
    result = {"pr": pr_number, "status": status,
              "missing_required_workflows": missing, "checks": checks, "infra_suspect": infra}
    if deferred:
        result["deferred_to_initiative"] = list(deferred)
    if PIPELINE["checks"]:
        head_ref = gh.pr_view(pr_number, "headRefName").get("headRefName")
        result["check_level"] = check_level(head_ref, view.get("baseRefName"))
    hints = ([_MISSING_WORKFLOW_HINT] if missing else []) + ([_infra_hint(pr_number)] if infra else [])
    if hints:
        result["hint"] = " ".join(hints)
    return _with_uncovered(result, files, view.get("baseRefName"))


PR_BODY_CAP = 65_536  # GitHub's PR body limit


_CLOSES_RE = re.compile(r"^(?:Closes|Fixes|Resolves) #\d+\s*$", re.IGNORECASE | re.MULTILINE)


def cmd_update_pr_body(gh: GitHub, pr: int, body_file: str) -> dict:
    """Replace an open PR's description with `body_file`'s text (a rework round keeps the
    description current). A `Closes #<n>` line the old body had and the new one lacks is kept,
    so the merge still closes the issue. Refuses a closed/merged PR."""
    try:
        with io.open(os.path.expanduser(body_file), encoding="utf-8") as fh:
            body = fh.read().strip()
    except OSError as exc:
        raise GhError(f"--body-file must be a readable file holding the PR description: {exc}")
    if not body:
        raise GhError("--body-file is empty -- a PR description must say something")
    view = gh.pr_view(pr, fields="state,body")
    if view.get("state") != "OPEN":
        raise GhError(f"PR #{pr} is {view.get('state')}, not open -- only an open PR's "
                      f"description is updated")
    kept = [m.group(0).strip() for m in _CLOSES_RE.finditer(view.get("body") or "")
            if m.group(0).strip().lower() not in body.lower()]
    if kept:
        body = body + "\n\n" + "\n".join(kept)
    if len(body) > PR_BODY_CAP:
        return {"pr": pr, "refused": True, "updated": False,
                "reason": f"the description is {len(body):,} chars, over GitHub's "
                          f"{PR_BODY_CAP:,}-char PR body limit; nothing was changed"}
    gh.pr_edit_body(pr, body)
    return {"pr": pr, "updated": True, "chars": len(body), "kept_closing_lines": kept}


# ---- deflake: re-run only a red suite's failed spec files on the same head ----
# The word before the path is a Jest project's display name (`FAIL android src/a.test.tsx`).
_FAILED_SPEC_RE = re.compile(
    r"^\s*FAIL\s+(?:([\w-]+)\s+)?(\S+\.(?:it-spec|spec|test)\.[cm]?[jt]sx?)(?=\s|$)")
# `turbo run --log-order=grouped`: every line of a task is prefixed `<package>:<task>:`.
_PACKAGE = r"(?:@[\w.-]+/)?[\w.-]+"
_TURBO_LINE_RE = re.compile(rf"^({_PACKAGE}):(test(?::[\w-]+)*):(?: (.*))?$")
_TURBO_TASKS_RE = re.compile(r"^\s*Tasks:\s+(\d+) successful, (\d+) total$")
_TURBO_FAILED_RE = re.compile(r"^\s*Failed:\s+(\S.*)$")
# The checkout is `<work>/<repo>/<repo>/<package dir>`.
_TURBO_ERROR_RE = re.compile(
    rf"^({_PACKAGE})#[\w:-]+:\s+ERROR\s+command \(\S*/([^/\s]+)/\2/([^\s)]+)\)")
_SUMMARY_RE = re.compile(r"^(?:Test Suites:|\s*Test Files)\s+(?:(\d+) failed\b)?(.*)$")
_RUNNER_RE = re.compile(r"(?:jest|vitest)\b")
# Failures no spec file names: a vitest unhandled error, a coverage threshold.
_UNNAMED_FAILURE_RE = re.compile(
    r"^\s*Errors\s+\d+ error|coverage threshold for .* not met|does not meet .*threshold",
    re.IGNORECASE)
_NPM_SCRIPT_RE = re.compile(rf"^> {_PACKAGE}@\S+ \S+$")
_DEFLAKE_MARKER = re.compile(
    r'<!-- sdlc:deflake workflow="([^"]+)" sha=([0-9a-f]{40}) specs=(\S+) -->')
DEFLAKE_TITLE_PREFIX = "deflake: "


def _log_lines(log: str) -> list:
    return [_LOG_PREFIX_RE.sub("", _ANSI_RE.sub("", raw)).rstrip() for raw in log.splitlines()]


def _task_failed_files(lines: list) -> Optional[set]:
    """The spec files one failed test task names, or None unless its log proves they are all of
    its failures and that nothing after them was left unrun."""
    named, summaries, scripts = set(), [], []
    for before, line in zip([""] + lines, lines):
        if _UNNAMED_FAILURE_RE.search(line):
            return None
        if _NPM_SCRIPT_RE.match(before) and line.startswith("> "):
            scripts.append([part.strip() for part in line[2:].split("&&")])
        spec, summary = _FAILED_SPEC_RE.match(line), _SUMMARY_RE.match(line)
        if spec:
            named.add((spec.group(1), posixpath.normpath(spec.group(2))))
        if summary:
            summaries.append(summary)
    # `a && b` stops at a's failure, so b's tests may never have run: each chain must end in a
    # test runner, every runner must have reported, and only the last one failed.
    runners = [part for parts in scripts for part in parts if _RUNNER_RE.match(part)]
    if not runners or len(summaries) != len(runners) \
            or any(len(parts) > 1 and not _RUNNER_RE.match(parts[-1]) for parts in scripts) \
            or [bool(m.group(1)) for m in summaries] != [False] * (len(runners) - 1) + [True]:
        return None
    paths = {p for _, p in named}
    # Jest prints a path a second time from its rootDir: `a.spec.ts` beside `src/a.spec.ts`.
    files = {p for p in paths if not any(q.endswith("/" + p) for q in paths)}
    # A file that failed in two Jest projects counts twice.
    totals = {len(files), len({n for n in named if n[0] and n[1] in files})}
    if " of " in summaries[-1].group(2) or int(summaries[-1].group(1)) not in totals:
        return None
    return files


def _turbo_failures(lines: list) -> Optional[dict]:
    """`{package: {"dir", "files"}}` of a red turbo run (`dir` None when the log does not name
    it), or None unless the run is complete: every task ran, and only test tasks failed."""
    tasks = [m for m in map(_TURBO_TASKS_RE.match, lines) if m]
    failed = [m for m in map(_TURBO_FAILED_RE.match, lines) if m]
    if len(tasks) != 1 or len(failed) != 1:
        return None
    red = [t.strip().partition("#") for t in failed[0].group(1).split(",")]
    if int(tasks[0].group(1)) + len(red) != int(tasks[0].group(2)):
        return None
    dirs = {m.group(1): m.group(3) for m in map(_TURBO_ERROR_RE.match, lines) if m}
    output: dict = {}
    for m in filter(None, map(_TURBO_LINE_RE.match, lines)):
        output.setdefault((m.group(1), m.group(2)), []).append(m.group(3) or "")
    out: dict = {}
    for package, _, task in red:
        files = _task_failed_files(output.get((package, task), []))
        if not files:
            return None
        out.setdefault(package, {"dir": dirs.get(package), "files": set()})["files"] |= files
    return out


def failed_specs(log: str) -> list:
    """The spec files a Jest/Vitest log reports as `FAIL <path>`, sorted, de-duplicated. In a
    turbo log each is `<package>:<path>`, and an incomplete red run names none."""
    lines = _log_lines(log)
    if any(_TURBO_LINE_RE.match(l) or _TURBO_TASKS_RE.match(l) for l in lines):
        return sorted(f"{package}:{path}" for package, t in (_turbo_failures(lines) or {}).items()
                      for path in t["files"])
    return sorted({m.group(2) for m in map(_FAILED_SPEC_RE.match, lines) if m})


def _red_job_specs(gh, checks: list, workflow: str) -> Optional[set]:
    """The spec files `workflow`'s red jobs failed, re-read from their logs; None when any
    red job names no spec (setup, build) or its log cannot be read."""
    specs = set()
    for check in checks:
        if check.get("workflow", "") != workflow or not _is_failed_check(check):
            continue
        _, job = _check_run_and_job(check)
        try:
            found = failed_specs(gh.job_failed_log(job)) if job is not None else []
        except GhError:
            found = []
        if not found:
            return None
        specs.update(found)
    return specs


_FIX_MAX_COMMITS = 10
_CHANGED_PATHS_CAP = 300  # files GitHub's compare API returns
_SOURCE_RE = re.compile(r"\.(?:ts|tsx|js|jsx|mjs)$")
_TEST_SUPPORT_RE = re.compile(
    r"\.(?:it-spec|spec|test)\.|\.d\.ts$|\.config\.|test|mock|fixture|setup|__\w+__", re.IGNORECASE)


def _fix_specs(gh, pr: Optional[int], workflow: str, head: str) -> Optional[set]:
    """The specs that stand for a whole run of `workflow` on `head`, or None. They are the failed
    files of its last red run, when the PR merges into the integration base and every commit
    since touches only those files or source of the one app that failed
    (`pipeline.ci.fixRerunSources`). A merge may bring in only files the workflow does not cover.
    Anything unproved is None."""
    globs = PIPELINE["ci"].get("fixRerunSources") or ()
    if not globs or pr is None:
        return None
    base = gh.pr_view(pr, "baseRefName").get("baseRefName")
    spec = next((w for w in required_workflows(base) if w["workflow"] == workflow), None)
    if base != base_branch() or base == release_branch() or spec is None:
        return None
    touched, sha = set(), head
    for _ in range(_FIX_MAX_COMMITS):
        parents = gh.commit_parents(sha)
        if not parents:
            return None
        paths = gh.changed_paths(parents[0], sha)
        if len(paths) >= _CHANGED_PATHS_CAP:
            return None
        if len(parents) == 1:
            touched.update(paths)
        elif any(_workflow_covers(spec, p) for p in paths):
            return None
        sha = parents[0]
        checks = gh.commit_checks(sha)
        if not _carriable(checks, workflow):
            break
    else:
        return None
    if workflow_check_state(checks, workflow) != "failing":
        return None
    failures: dict = {}
    for check in checks:
        if check.get("workflow", "") != workflow or not _is_failed_check(check):
            continue
        _, job = _check_run_and_job(check)
        red = _turbo_failures(_log_lines(gh.job_failed_log(job))) if job is not None else None
        # Two red jobs: one may hide what the other never ran.
        if not red or failures:
            return None
        failures = red
    if not failures or not all(t["dir"] for t in failures.values()):
        return None
    failed = {posixpath.normpath(f"{t['dir']}/{f}") for t in failures.values() for f in t["files"]}
    app = next(iter(failures.values()))["dir"] + "/" if len(failures) == 1 else None

    def allowed(path: str) -> bool:
        if not any(_glob_matches(path, g) for g in globs):
            return False
        return path in failed or bool(app and path.startswith(app) and _SOURCE_RE.search(path)
                                      and not _TEST_SUPPORT_RE.search(path))
    if not touched or not all(map(allowed, touched)):
        return None
    return {f"{package}:{f}" for package, t in failures.items() for f in t["files"]}


def apply_deflakes(gh, checks: list, comments: list, head: Optional[str],
                   pr: Optional[int] = None) -> list:
    """`checks` with each unfinished or failing workflow that has a passing deflake on `head`
    counted as passing. A `sdlc:deflake` marker for that workflow and head is only the pointer
    (no fetch without one); its spec list is ignored. The gate re-reads the failed specs from the
    red jobs on `head`, or for a fix commit from the last red run before it (`_fix_specs`, needs
    `pr`), and needs a successful workflow_dispatch run on `head` whose `deflake: <specs>` title
    covers all of them. A red job naming no spec keeps the workflow red. Never raises.
    shortcut: a full rerun of the red run after the deflake is not re-checked; read run
    timestamps if that happens."""
    pointed = {m.group(1) for c in comments or []
               for m in _DEFLAKE_MARKER.finditer(c.get("body") or "")
               if m.group(2) == (head or "").lower()}
    wanted = [w for w in sorted(pointed) if workflow_check_state(checks, w) == "failing"
              or (pr is not None and _carriable(checks, w))]
    if not wanted:
        return checks
    try:
        runs = gh.dispatch_runs(head)
    except GhError:
        return checks
    out = checks
    for workflow in wanted:
        specs = _red_job_specs(gh, checks, workflow)
        if not specs and _carriable(checks, workflow):
            try:
                specs = _fix_specs(gh, pr, workflow, head)
            except GhError:
                specs = None
        if not specs:
            continue
        # A `run-name` replaces a run's `name`, so the workflow file identifies it.
        paths = {r.get("path") for r in runs
                 if r.get("name") == workflow and r.get("event") != "workflow_dispatch"}
        run = next((r for r in runs if r.get("event") == "workflow_dispatch"
                    and r.get("path") in paths and r.get("conclusion") == "success"
                    and (r.get("display_title") or "").startswith(DEFLAKE_TITLE_PREFIX)
                    and specs <= set(r["display_title"][len(DEFLAKE_TITLE_PREFIX):].split())),
                   None)
        if run:
            out = [c for c in out if c.get("workflow", "") != workflow] + [
                {"name": f"{workflow} (deflaked)", "state": "SUCCESS", "bucket": "pass",
                 "link": run.get("html_url", ""), "workflow": workflow,
                 "deflaked_specs": sorted(specs)}]
    return out


def _deflake_failed_specs(gh: GitHub, pr_number: int) -> dict:
    """`rerun-checks --failed-only`: per failing workflow, dispatch it on the PR's head branch
    with only the spec files its red jobs failed, and record a `sdlc:deflake` marker on the
    PR. A workflow whose failure names no spec file (setup, build) is `not_deflakable`; one
    whose red jobs were all cancelled gets its runs re-run whole instead (`rerun`). A fix commit
    that needs only the last red run's failed specs (`_fix_specs`) gets those."""
    view = gh.pr_view(pr_number, "headRefOid,headRefName,baseRefName")
    head, ref = view.get("headRefOid"), view.get("headRefName")
    # Only a required workflow is ever re-run whole: a cancelled deploy on the head SHA is not.
    required = {w["workflow"] for w in required_workflows(view.get("baseRefName"))}
    specs, unparsed, cancelled, failed_bucket = {}, set(), {}, set()
    checks = gh.pr_checks(pr_number)
    fixes = set()
    for workflow in sorted(required):
        mine = [c for c in checks if c.get("workflow", "") == workflow]
        if mine and _carriable(mine, workflow):
            try:
                fix = _fix_specs(gh, pr_number, workflow, head)
            except GhError:
                fix = None
            if fix:
                fixes.add(workflow)
                specs[workflow] = fix
    for check in checks:
        if not _is_failed_check(check):
            continue
        workflow = check.get("workflow") or check.get("name") or "?"
        if workflow in fixes:
            continue
        run, job = _check_run_and_job(check)
        if check.get("bucket") == "cancel":
            # A cancelled job's log names no spec: re-run its whole run instead.
            if run is not None and workflow in required:
                cancelled.setdefault(workflow, set()).add(run)
        else:
            failed_bucket.add(workflow)
        try:
            found = failed_specs(gh.job_failed_log(job)) if job is not None else []
        except GhError:
            found = []
        if not found:
            unparsed.add(workflow)
        specs.setdefault(workflow, set()).update(found)
    deflake, failed, rerun = [], [], []
    for workflow in sorted(set(cancelled) - failed_bucket):
        unparsed.discard(workflow)
        specs.pop(workflow, None)
        for run in sorted(cancelled[workflow]):
            try:
                gh.run_rerun_failed(run)
                rerun.append(run)
            except GhError as e:
                failed.append({"workflow": workflow, "run": run, "error": str(e)})
    for workflow in sorted(set(specs) - unparsed):
        listed = sorted(specs[workflow])
        try:
            gh.workflow_dispatch(workflow, ref, {"specs": " ".join(listed)})
            gh.pr_comment(pr_number, (
                f"Deflake: re-running only the failed spec files of **{workflow}** on "
                f"{(head or '')[:7]}: {', '.join(listed)}. When the re-run passes, merge-pr "
                f"counts the suite green; file one flake Bug per spec.\n\n"
                f'<!-- sdlc:deflake workflow="{workflow}" sha={head} specs={",".join(listed)} -->'))
            deflake.append({"workflow": workflow, "specs": listed})
        except GhError as e:
            failed.append({"workflow": workflow, "error": str(e)})
    return {"pr": pr_number, "head": head, "deflake": deflake, "rerun": rerun,
            "not_deflakable": sorted(unparsed), "failed": failed,
            "nothing_to_rerun": not specs and not rerun}


def cmd_rerun_checks(gh: GitHub, pr_number: int, failed_only: bool = False) -> dict:
    """Re-run the failed/cancelled jobs of every Actions run behind the PR head's failed
    checks (`gh run rerun <run> --failed`, once per run). A rerun that errors is reported in
    `failed`, never raised; only failing to resolve the PR raises. `failed_only`: re-run
    only the failed spec files instead (`_deflake_failed_specs`)."""
    if failed_only:
        return _deflake_failed_specs(gh, pr_number)
    head = gh.pr_view(pr_number, "headRefOid").get("headRefOid")
    runs = []
    for check in gh.pr_checks(pr_number):
        run, _ = _check_run_and_job(check)
        if _is_failed_check(check) and run is not None and run not in runs:
            runs.append(run)
    rerun, failed = [], []
    for run in runs:
        try:
            gh.run_rerun_failed(run)
            rerun.append(run)
        except GhError as e:
            failed.append({"run": run, "error": str(e)})
    return {"pr": pr_number, "head": head, "rerun": rerun, "failed": failed,
            "nothing_to_rerun": not runs}


def cmd_merge_pr(gh: GitHub, pr_number: int, issue: int, repo_path: str = ".",
                 run_id: Optional[str] = None, operator_confirmed: bool = False) -> dict:
    """Squash-merge the PR after its evidence and checks pass. Behind a base delta that needs
    re-attest it syncs the branch itself (`_sync_for_merge`): a PR no check covers merges in
    the same call, any other waits for the new head's checks (`synced`). A doc-only delta
    carries the attestation forward.
    Idempotent: an already-MERGED PR only gets the post-merge bookkeeping (`recovered`).
    Sets the terminal Stage/Pipeline Status fields on the closed issue.
    `run_id` books the terminal-unit count under that run, not whatever id last wrote the
    epic's run-state file (which may be a throwaway probe run's). A PR into a guarded release
    branch (`release_guarded`) merges only with `operator_confirmed`."""
    entry = next((i for i in gh.issue_list() if i["number"] == issue), None)
    if entry is not None and current_stage(entry) in DESIGN_STAGE_REVIEW:
        parent = phase_task_parent(gh, issue)
        if parent is not None and parent["kind"] == "epic":
            # `_finalize_merged_pr` would close it before create-lld-tasks/merge-lld-doc ran.
            return {"pr": pr_number, "issue": issue, "merged": False,
                    "reason": f"#{issue} is a phase-Task: its PR is a design PR -- use "
                              f"`merge-design-pr {pr_number} --issue {issue}` (skip-gate/"
                              f"waive-gate/finish-lld run it), never merge-pr"}
    if gh.pr_view(pr_number, fields="state").get("state") == "MERGED":
        return _finalize_merged_pr(gh, pr_number, issue, repo_path, integration_base(gh, issue),
                                   gh.pr_files(pr_number), {"recovered": True}, run_id=run_id)
    base = integration_base(gh, issue)
    pr_base = gh.pr_view(pr_number, fields="baseRefName").get("baseRefName")
    if pr_base and pr_base != base:
        # e.g. a standing child's PR opened into main before v0.4.5 gave its Epic `epic-<n>`.
        return {"pr": pr_number, "issue": issue, "merged": False, "pr_base": pr_base,
                "base": base,
                "reason": f"PR #{pr_number} targets `{pr_base}` but #{issue} integrates into "
                          f"`{base}` -- run `retarget-pr {issue} --repo-path <p>`, then "
                          f"`prepare-rework {issue}` and re-run merge-pr"}
    if release_guarded(base) and not operator_confirmed:
        return {"pr": pr_number, "issue": issue, "merged": False, "base": base,
                "needs_operator": True,
                "reason": f"`{base}` is the release branch: merging into it is the operator's "
                          f"call -- ask, then re-run with --operator-confirmed"}
    behind = gh.branch_behind_by(issue_branch(issue), base=base)
    # Before any sync: a unit without a clean review may still have a live agent on its branch.
    missing = missing_pipeline_evidence(gh.issue_view(issue).get("comments", []))
    carried_forward = {}
    if behind:
        base_delta = gh.base_delta_files(issue_branch(issue), base=base)
        if not base_delta_needs_reattest(base_delta):
            carried_forward = {"behind_base": behind, "base": base,
                               "base_delta_files": len(base_delta),
                               "carried_attestation_forward": True}
        elif not missing:
            stop = _sync_for_merge(gh, pr_number, issue, base, repo_path)
            if stop:
                return {"pr": pr_number, "issue": issue, "merged": False,
                        "behind_base": behind, "base": base, **stop}
            carried_forward = {"synced": True, "behind_base": behind, "base": base}
    if missing:
        return {"pr": pr_number, "issue": issue, "merged": False,
                "missing_evidence": missing,
                "reason": f"issue #{issue} is missing pipeline evidence on GitHub: "
                          f"{'; '.join(missing)}. The stage ran only if the thread says so -- "
                          f"a stage whose evidence lives in one session's memory reads to a "
                          f"resumed session as a stage that never ran. Post the stage's own "
                          f"exit comment and re-run its exit action (handoff-to-pr-review / "
                          f"record-pr-review), then re-run merge-pr"}
    # Head first: the merge is pinned to it, so a push after this point can only make the
    # merge fail, never land a commit whose checks were not the ones read below.
    view = gh.pr_view(pr_number, "comments,headRefOid")
    head = view.get("headRefOid")
    checks = apply_deflakes(gh, effective_checks(gh, pr_number), view.get("comments", []), head,
                            pr_number)
    files = gh.pr_files(pr_number)
    # `base` (integration_base) is the PR's base branch -- no extra field fetch needed.
    status, missing = merge_gate_status(files, checks, view.get("comments", []), head, base,
                                        _pr_deferred_suites(gh, issue_branch(issue), base))
    if status != "passed":
        detail = f" (no passing check or fresh local-ci attestation from: {', '.join(missing)})" if missing else ""
        hint = f" {_MISSING_WORKFLOW_HINT}" if status == "missing-checks" and missing else ""
        infra = enrich_failed_checks(gh, checks)
        failing = [c.get("name") or "?" for c in checks if _is_failed_check(c)]
        if failing:
            detail += f"; failing checks: {', '.join(failing)}"
        if infra:
            hint += f" {_infra_hint(pr_number)}"
        raise GhError(f"PR #{pr_number} checks not passed (status={status}){detail}{hint}")
    gh.pr_ready(pr_number)
    try:
        gh.pr_merge(pr_number, match_head=head)
    except GhError:
        # GitHub can answer 5xx after the squash already landed; only a PR still open failed.
        if gh.pr_view(pr_number, fields="state").get("state") != "MERGED":
            raise
    gh.pr_comment(pr_number, f"Auto-merged under the pipeline's scoped PR-merge override — "
                              f"see \"PRs merge automatically\" in the pipeline docs.")
    unverified = _unverified_suites(files, checks, view.get("comments", []), head, base)
    if unverified:
        carried_forward = {**carried_forward, "unverified_suites": unverified,
                           "unverified_hint": _UNVERIFIED_HINT}
    return _with_uncovered(_finalize_merged_pr(gh, pr_number, issue, repo_path, base, files,
                                               carried_forward, run_id=run_id), files, base)


_PR_HEAD_POLLS = 5


def _sync_for_merge(gh: GitHub, pr_number: int, issue: int, base: str,
                    repo_path: str) -> Optional[dict]:
    """Merge `base` into the reviewed PR's branch. None when merge-pr may go on at the new head:
    no check ran on the old one and no required suite covers the PR, so a sync stales nothing.
    Else why it stops: uncommitted work in the unit's worktree, a conflict, or the new head's
    checks."""
    branch, runner = issue_branch(issue), gh._run
    tree = worktree_path_for_branch(branch, runner=runner, base_repo=repo_path)
    if tree and runner(["git", "-C", tree, "status", "--porcelain",
                        "--untracked-files=no"]).strip():
        return {"synced": False, "worktree": tree,
                "reason": f"{tree} has uncommitted changes: an agent may still be working on "
                          f"`{branch}`. Resume it to commit or drop them, then re-run merge-pr"}
    checks = effective_checks(gh, pr_number)
    old_head = gh.pr_view(pr_number, "headRefOid").get("headRefOid")
    synced = cmd_sync_branch(gh, repo_path, issue, runner=runner, base=base)
    if not synced["synced"]:
        return {**{k: v for k, v in synced.items() if k not in ("issue", "unit", "branch")},
                "reason": synced.get("reason") or
                f"`{branch}` conflicts with `origin/{base}` -- resume development with the "
                f"conflicting files (references/parallelism.md, \"Git-conflict handling\")"}
    for _ in range(_PR_HEAD_POLLS):  # GitHub moves the PR's head shortly after the push
        view = gh.pr_view(pr_number, "comments,headRefOid")
        if view.get("headRefOid") != old_head:
            break
        time.sleep(1)
    awaiting = missing_required_workflows(gh.pr_files(pr_number), [], view.get("comments", []),
                                          view.get("headRefOid"), base,
                                          _pr_deferred_suites(gh, branch, base))
    if not checks and not awaiting:
        return None
    return {"synced": True, "awaiting_checks": awaiting,
            "reason": f"merged `{base}` into `{branch}` and pushed: the old checks ran on a "
                      f"stale base. Wait for the new head's checks (`prepare-rework {issue}` "
                      f"lists any suite to attest), then re-run merge-pr"}


_UNVERIFIED_HINT = ("these suites' workflows are scoped to other bases and nothing ran them "
                    "here: their first run is the epic PR's CI at close (a warning, not a gate)")


def _unverified_suites(files: list, checks: list, comments: list, head: Optional[str],
                       base: str) -> list:
    """Suites a PR into a base other than the integration base touches whose workflow does not
    apply to that base and that have neither a passing check nor an attestation at `head`."""
    if base == base_branch():
        return []
    attested = local_ci_suites_attested(comments, head)
    return sorted({w["suite"] for w in required_workflows(base)
                   if not _workflow_applies_to_base(w, base)
                   and any(_workflow_covers(w, p) for p in files)
                   and workflow_check_state(checks, w["workflow"]) != "passing"
                   and w["suite"] not in attested})


def _finalize_merged_pr(gh: GitHub, pr_number: int, issue: int, repo_path: str,
                        base: str, files: list, extra: dict,
                        run_id: Optional[str] = None) -> dict:
    """Post-merge bookkeeping: close an epic-branch child `Closes #<n>` didn't, the
    `Merged via` note, run-cap accounting and `cleanup_unit` (worktrees, branches)."""
    view = gh.issue_view(issue)
    issue_closed = view["state"] == "CLOSED"
    if not issue_closed:
        # `Closes #<n>` fires only on GitHub's default branch, which need not be the PR's base;
        # a merged-but-open issue would be re-delegated. Closing is idempotent.
        gh.issue_close(issue)
        issue_closed = True
    realised = []
    if issue_closed:
        cmd_mark_issue_closed(gh, issue)
        note = f"Merged via #{pr_number}."
        # A recovered re-run of the merge finds its note already posted.
        if not any((c.get("body") or "").strip() == note for c in view.get("comments") or []):
            gh.issue_comment(issue, note)
        realised = _close_realised_issues(gh, issue, view.get("body"), pr=pr_number)
    terminal = record_terminal_unit(gh, issue, run_id=run_id)
    cleanup = cleanup_unit(gh, issue, "issue", repo_path, gh._run, base=base)
    return _with_warnings(
        {"pr": pr_number, "issue": issue, "merged": True, "issue_closed": issue_closed,
         "config_changed": touches_pipeline_config(files),
         **extra,
         **({"run_terminal": terminal} if terminal else {}),
         **({"realised_closed": realised} if realised else {}),
         "worktree": cleanup.pop("worktree"), "cleanup": cleanup}, cleanup)


def _close_realised_issues(gh: GitHub, issue: int, body: Optional[str],
                           pr: Optional[int] = None) -> list:
    """Close every still-open issue `issue`'s body marks as realised, naming the Task and
    PR that delivered it (`Closes #<n>` never fires on an `epic-<n>` merge). Returns
    `[{issue, closed}]`; never counts toward the run cap."""
    out = []
    for old in realised_issues(body):
        if gh.issue_view(old)["state"] != "OPEN":
            out.append({"issue": old, "closed": False, "reason": "already closed"})
            continue
        via = f" (PR #{pr})" if pr else ""
        gh.issue_comment(old, f"✅ Realised by Task #{issue}{via} — closed by the pipeline.\n\n"
                              f"<!-- realised-by: {issue} pr:{pr or 'none'} @ {_utc_now_marker()} -->")
        gh.issue_close(old)
        cmd_mark_issue_closed(gh, old)
        out.append({"issue": old, "closed": True})
    return out


def _release_parked_unit(issue: int, base_repo: str, runner: Runner) -> dict:
    """A parked unit's `docker` resources (both unit prefixes, before the tree they may mount;
    best effort, as `cleanup_unit`) and its `worktree`."""
    out: dict = {}
    if _docker_cleanup_enabled():
        sweeps = []
        for unit in ("issue", "epic"):
            prefix = unit_docker_prefix(issue, unit)
            try:
                sweeps.append(docker_sweep(prefix, runner))
            except Exception as exc:  # parking must never fail on cleanup
                sweeps.append({"prefix": prefix, "errors": [str(exc)]})
        out["docker"] = sweeps
    out["worktree"] = _release_unit_worktree(issue, base_repo=base_repo, runner=runner)
    return out


def _release_unit_worktree(issue: int, base_repo: str = ".",
                            runner: Runner = _default_runner) -> dict:
    """Release whichever of `issue-<n>` / `epic-<n>` currently has a worktree (kept in the
    cloud; a resume reuses it)."""
    if cloud_skips_local_cleanup():
        return {"released": False, "skipped": "cloud"}
    for branch in (issue_branch(issue), epic_branch(issue)):
        result = release_worktree(branch, runner=runner, base_repo=base_repo)
        if result.get("released") or result.get("reason") != "no worktree":
            return {**result, "branch": branch}
    return {"released": False, "reason": "no worktree"}


# Load the later modules in order, then bind the names this one uses from them (see sdlc/__init__.py).
from . import issue_ops  # noqa: E402,F401
from .issue_ops import (  # noqa: E402
    _unit_of_branch, _with_warnings, cleanup_unit, cmd_mark_issue_closed,
)
