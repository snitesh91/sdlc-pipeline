"""A turbo suite's failed specs re-run alone: `failed_specs` on a turbo log, and the fix-commit
rule (`_fix_specs`) of `apply_deflakes`, merge-pr and `rerun-checks --failed-only`. The log
lines are excerpts of real runs."""
import pytest

import sdlc_next as s

WF, WF_PATH = "Kipsa Validate", ".github/workflows/kipsa-validate.yml"
NPM = "/work/_tool/node/24.21.0/arm64/bin/npm run test:ci exited (1)"
SPEC = "kipsa-mobile:src/records/photos/PhotosScreen.test.tsx"
SPEC_PATH = "apps/kipsa-mobile/src/records/photos/PhotosScreen.test.tsx"
SOURCE = "apps/kipsa-mobile/src/records/photos/PhotosScreen.tsx"


def _task(package, *lines, task="test:ci", where=None):
    where = where or f"apps/{package}"
    return [f"{package}:{task}: {l}" for l in lines] + [
        f"{package}#{task}:  ERROR  command (/work/monorepo/monorepo/{where}) {NPM}"]


def _npm(package, command, script="test:ci"):
    return [f"> {package}@0.1.0 {script}", f"> {command}", ""]


MOBILE = _task("kipsa-mobile", *_npm("kipsa-mobile", "jest --coverage --maxWorkers=2"),
               "FAIL android src/records/photos/PhotosScreen.test.tsx (6.236 s)",
               "Summary of all failing tests",
               "FAIL src/records/photos/PhotosScreen.test.tsx (8.012 s)",
               "Test Suites: 1 failed, 280 passed, 281 total")
API = _task("kipsa-api", *_npm("kipsa-api", "jest --coverage --maxWorkers=2"),
            "FAIL src/copy/off-screen.sweep.spec.ts", "FAIL copy/off-screen.sweep.spec.ts",
            "Test Suites: 1 failed, 400 passed, 401 total")


def _web(chain, *output):
    return _task("kipsa-web", *_npm("kipsa-web", "npm run test:coverage"),
                 *_npm("kipsa-web", chain, "test:coverage"),
                 *_npm("kipsa-web", "vitest run --no-file-parallelism list-left-speed",
                       "test:speed"), *output)


WEB_FAIL = (" FAIL  src/plans/PlansScreen.test.tsx > PlansScreen focus > Try again",
            " Test Files  1 failed | 296 passed (297)")
SPEED_PASS = " Test Files  1 passed (1)"
WEB_LAST = "npm run test:speed && node --test scripts/*.test.mjs && vitest run --coverage"


def _turbo(tasks, failed, ok=62, total=63):
    lines = tasks + ["", f" Tasks:    {ok} successful, {total} total",
                     f"Failed:    {failed}", " ERROR  run failed: command  exited (1)"]
    return "".join(f"validate\tTest\t2026-12-22T08:30:48.2560579Z \x1b[31m{l}\x1b[39m\n"
                   for l in lines)


MOBILE_LOG = _turbo(MOBILE, "kipsa-mobile#test:ci")


# ---- failed_specs on a turbo log ----

@pytest.mark.parametrize("log,specs", [
    (MOBILE_LOG, [SPEC]),
    (_turbo(API, "kipsa-api#test:ci"), ["kipsa-api:src/copy/off-screen.sweep.spec.ts"]),
    (_turbo(MOBILE + API, "kipsa-api#test:ci, kipsa-mobile#test:ci", ok=61),
     ["kipsa-api:src/copy/off-screen.sweep.spec.ts", SPEC]),
    (_turbo(_web(WEB_LAST, SPEED_PASS, *WEB_FAIL), "kipsa-web#test:ci"),
     ["kipsa-web:src/plans/PlansScreen.test.tsx"]),
    (_turbo(_task("@data-alchemist/kipsa-shared",
                  *_npm("@data-alchemist/kipsa-shared", "vitest run --coverage", "test"),
                  " FAIL  src/export/builder.test.ts > startExport > x",
                  " Test Files  1 failed | 194 passed (195)", task="test",
                  where="packages/kipsa-shared"), "@data-alchemist/kipsa-shared#test"),
     ["@data-alchemist/kipsa-shared:src/export/builder.test.ts"]),
])
def test_a_complete_red_turbo_run_names_its_specs_by_package(log, specs):
    assert s.failed_specs(log) == specs


@pytest.mark.parametrize("log", [
    pytest.param(_turbo(API, "kipsa-api#test:ci", ok=59), id="three-tasks-killed"),
    pytest.param(MOBILE_LOG.replace("Failed:  ", "Broken:  "), id="no-failed-line"),
    pytest.param(MOBILE_LOG.replace(" Tasks:  ", " Task:  "), id="no-task-count"),
    pytest.param(_turbo(MOBILE, "kipsa-mobile#test:ci, kipsa-web#lint", ok=61), id="lint-failed"),
    pytest.param(_turbo(MOBILE, "kipsa-mobile#test:ci, kipsa-web#test:ci", ok=61),
                 id="a-failed-task-names-no-spec"),
    pytest.param(MOBILE_LOG.replace("1 failed, 280", "2 failed, 279"), id="a-file-is-not-named"),
    pytest.param(MOBILE_LOG.replace("281 total", "281 of 300 total"), id="jest-stopped-early"),
    pytest.param(MOBILE_LOG.replace("Summary of all failing tests",
                 'Jest: "global" coverage threshold for functions (85%) not met: 84.32%'),
                 id="coverage-threshold"),
    pytest.param(_turbo(_web(WEB_LAST, SPEED_PASS, *WEB_FAIL, "     Errors  1 error"),
                        "kipsa-web#test:ci"), id="vitest-unhandled-error"),
    pytest.param(_turbo(_web(WEB_LAST, " FAIL  src/content/list-left-speed.test.ts > x",
                             " Test Files  1 failed (1)"), "kipsa-web#test:ci"),
                 id="first-of-a-chain-failed"),
    pytest.param(_turbo(_web("npm run test:speed && vitest run --coverage "
                             "&& node --test scripts/*.test.mjs", SPEED_PASS, *WEB_FAIL),
                        "kipsa-web#test:ci"), id="tests-chained-after-the-failure"),
])
def test_an_incomplete_red_turbo_run_names_no_spec(log):
    assert s.failed_specs(log) == []


# ---- the fix-commit rule ----

HEAD, FIX1, RED, MAIN = "d" * 40, "c" * 40, "b" * 40, "e" * 40


def _check(bucket, job=111, run=11):
    return {"name": "validate", "state": bucket.upper(), "bucket": bucket, "workflow": WF,
            "link": f"https://github.com/o/r/actions/runs/{run}/job/{job}"}


def _dispatched(specs=SPEC, conclusion="success", path=WF_PATH):
    title = f"deflake: {specs}"
    return {"name": title, "display_title": title, "conclusion": conclusion, "html_url": "u",
            "event": "workflow_dispatch", "path": path}


class Gh:
    """HEAD <- FIX1 <- RED: the whole run is red on RED, and unfinished on the later heads."""

    def __init__(self, changed=(SOURCE,), base="development", log=MOBILE_LOG, head="pending",
                 runs=None, parents=None, red=None, broken=()):
        self.base, self.logs, self.broken = base, {111: log}, broken
        self.changed = {HEAD: list(changed), FIX1: [SPEC_PATH]}
        self.parents = {HEAD: [FIX1], FIX1: [RED], RED: ["a" * 40], **(parents or {})}
        self.checks = {HEAD: [_check(head)], FIX1: [_check("cancel")],
                       RED: red or [_check("fail")]}
        self.runs = [{"name": WF, "display_title": "PR", "conclusion": None, "html_url": "r",
                      "event": "pull_request", "path": WF_PATH}] + (
                         [_dispatched()] if runs is None else runs)
        self.dispatched, self.comments = [], []

    def __getattribute__(self, name):
        if name in object.__getattribute__(self, "__dict__").get("broken", ()):
            raise s.GhError(f"{name}: HTTP 502")
        return object.__getattribute__(self, name)

    def pr_view(self, pr, fields=""):
        return {"headRefOid": HEAD, "headRefName": "issue-7", "baseRefName": self.base}

    def pr_checks(self, pr):
        return self.checks[HEAD]

    def commit_checks(self, sha):
        return self.checks.get(sha, [])

    def commit_parents(self, sha):
        return self.parents.get(sha, [])

    def changed_paths(self, base, head):
        assert base == self.parents[head][0]
        return self.changed[head]

    def job_failed_log(self, job):
        return self.logs[job]

    def dispatch_runs(self, sha):
        return self.runs

    def workflow_dispatch(self, workflow, ref, inputs):
        self.dispatched.append((workflow, ref, inputs))

    def pr_comment(self, pr, body):
        self.comments.append(body)


@pytest.fixture(autouse=True)
def _config(monkeypatch):
    monkeypatch.setitem(s.PIPELINE, "integrationBase", "development")
    monkeypatch.setitem(s.PIPELINE, "releaseBranch", "main")
    monkeypatch.setitem(s.PIPELINE["ci"], "fixRerunSources", ["apps/*/src/*"])
    monkeypatch.setattr(s, "REQUIRED_WORKFLOWS", (
        {"workflow": WF, "prefixes": ("apps/kipsa-", "packages/"), "files": (),
         "excludeGlobs": (), "bases": ()},))


MARKER = [{"body": f'<!-- sdlc:deflake workflow="{WF}" sha={HEAD} specs={SPEC} -->'}]


def _state(gh, pr=42):
    return s.workflow_check_state(s.apply_deflakes(gh, gh.pr_checks(42), MARKER, HEAD, pr), WF)


MERGE = {HEAD: [FIX1, MAIN]}


@pytest.mark.parametrize("gh", [
    pytest.param(Gh(), id="source-of-the-failed-app"),
    pytest.param(Gh([SPEC_PATH]), id="the-failed-spec"),
    pytest.param(Gh(head="cancel"), id="whole-run-cancelled"),
    pytest.param(Gh(["docs/a.md", "apps/bookshaw-web/src/a.ts"], parents=MERGE),
                 id="merge-of-files-the-workflow-does-not-cover"),
    pytest.param(Gh([SPEC_PATH], log=_turbo(
        MOBILE + API, "kipsa-api#test:ci, kipsa-mobile#test:ci", ok=61),
        runs=[_dispatched(f"kipsa-api:src/copy/off-screen.sweep.spec.ts {SPEC}")]),
        id="two-apps-failed-and-only-specs-changed"),
])
def test_the_failed_specs_stand_for_the_whole_run(gh):
    assert _state(gh) == "passing"


@pytest.mark.parametrize("path", [
    "packages/kipsa-ui/src/a.ts", "package-lock.json", "turbo.json",
    ".github/workflows/kipsa-validate.yml", "apps/kipsa-mobile/package.json",
    "apps/kipsa-mobile/jest.config.js", "apps/kipsa-mobile/src/jest.setup.ts",
    "apps/kipsa-mobile/src/testing/render.tsx", "apps/kipsa-mobile/src/__mocks__/a.ts",
    "apps/kipsa-mobile/src/records/Other.test.tsx", "apps/kipsa-mobile/src/copy.json",
    "apps/kipsa-web/src/a.ts", "apps/kipsa-mobile-e2e/src/a.ts", "docs/a.md",
])
def test_any_other_changed_file_needs_the_whole_run(path):
    assert _state(Gh([SOURCE, path])) == "pending"


@pytest.mark.parametrize("gh", [
    pytest.param(Gh(base="main"), id="into-the-release-branch"),
    pytest.param(Gh(base="epic-9"), id="into-an-epic"),
    pytest.param(Gh(["packages/kipsa-ui/src/a.ts"], parents=MERGE), id="merge-of-covered-files"),
    pytest.param(Gh([SOURCE], log=_turbo(
        MOBILE + API, "kipsa-api#test:ci, kipsa-mobile#test:ci", ok=61),
        runs=[_dispatched(f"kipsa-api:src/copy/off-screen.sweep.spec.ts {SPEC}")]),
        id="two-apps-failed-and-source-changed"),
    pytest.param(Gh(log=_turbo(MOBILE, "kipsa-mobile#test:ci", ok=59)), id="incomplete-red-run"),
    pytest.param(Gh(log=MOBILE_LOG.replace("ERROR  command", "command")), id="app-dir-unknown"),
    pytest.param(Gh(red=[_check("fail"), _check("fail")]), id="two-red-jobs"),
    pytest.param(Gh(red=[_check("pass")]), id="last-run-was-green"),
    pytest.param(Gh(parents={FIX1: []}), id="no-red-run"),
    pytest.param(Gh(parents={FIX1: [FIX1]}), id="too-many-commits"),
    pytest.param(Gh([f"apps/kipsa-mobile/src/{i}.ts" for i in range(300)]), id="list-at-its-cap"),
    pytest.param(Gh(runs=[]), id="no-specs-run"),
    pytest.param(Gh(runs=[_dispatched(conclusion="failure")]), id="specs-run-failed"),
    pytest.param(Gh(runs=[_dispatched(conclusion=None)]), id="specs-run-unfinished"),
    pytest.param(Gh(runs=[_dispatched("kipsa-mobile:src/b.test.ts")]), id="other-specs-ran"),
    pytest.param(Gh(runs=[_dispatched(path="other.yml")]), id="another-workflow"),
    *[pytest.param(Gh(broken=(call,)), id=f"{call}-fails") for call in (
        "commit_parents", "changed_paths", "commit_checks", "job_failed_log", "dispatch_runs")],
])
def test_an_unproved_fix_needs_the_whole_run(gh):
    assert _state(gh) == "pending"


def test_a_failed_whole_run_on_the_fix_is_never_hidden():
    gh = Gh()
    gh.checks[HEAD] = [_check("fail", 222)]
    gh.logs[222] = _turbo(API, "kipsa-api#test:ci")
    assert _state(gh) == "failing"


def test_the_rule_is_off_without_config_or_a_pr(monkeypatch):
    assert _state(Gh(), pr=None) == "pending"
    monkeypatch.setitem(s.PIPELINE["ci"], "fixRerunSources", [])
    assert _state(Gh()) == "pending"


def test_the_same_commit_deflake_works_on_a_turbo_log():
    gh = Gh(base="main")
    gh.checks[HEAD] = [_check("fail")]
    assert _state(gh) == "passing"
    gh.logs[111] = _turbo(MOBILE, "kipsa-mobile#test:ci", ok=59)
    assert _state(gh) == "failing"


# ---- rerun-checks --failed-only on a fix commit ----

@pytest.mark.parametrize("bucket", ["pending", "cancel"])
def test_failed_only_dispatches_the_last_red_runs_specs(bucket):
    gh = Gh(head=bucket)
    result = s.cmd_rerun_checks(gh, 42, failed_only=True)
    assert result["deflake"] == [{"workflow": WF, "specs": [SPEC]}] and result["rerun"] == []
    assert gh.dispatched == [(WF, "issue-7", {"specs": SPEC})]
    assert s._DEFLAKE_MARKER.search(gh.comments[0]).groups() == (WF, HEAD, SPEC)


def test_failed_only_dispatches_nothing_for_a_fix_that_does_not_qualify():
    gh = Gh(["packages/kipsa-ui/src/a.ts"])
    assert s.cmd_rerun_checks(gh, 42, failed_only=True)["deflake"] == []
    assert gh.dispatched == []


def test_changed_paths_lists_a_renames_old_path():
    calls = []
    gh = s.GitHub(runner=lambda argv: calls.append(argv) or "b.ts\na.ts\n")
    assert gh.changed_paths("x", "y") == ["b.ts", "a.ts"]
    assert "compare/x...y" in calls[0][2] and "previous_filename" in calls[0][-1]
