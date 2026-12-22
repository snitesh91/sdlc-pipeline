# Release Epic

An Epic labelled `release` ships `pipeline.integrationBase` to `pipeline.releaseBranch`
through its own branch `release-<n>`. The operator opens it; it is the only unit they start.

## Loop

Run `release-step <n> --repo-path <p>` and act on `action`; repeat until `ask-operator-merge`.

| `action` | Do |
|---|---|
| `wait` | Open Initiatives or parentless non-standing Epics still target the integration base. The command adds `blockedBy` edges to them. End the run. The operator can add `release:ship-now` to ship what is there. |
| `fix` | Drive the listed fix Tasks. Children of the Release Epic branch from and merge into `release-<n>`. |
| `run-checks` | Run each `missing` check on `release-<n>` at `sha`, then `record-release-check <n> --check <c> --outcome pass\|fail --sha <sha> --summary "<one line>"`. |
| `fix-failures` | File one Task per failed check under the Release Epic (decision rules as in development). The new head re-runs every check. |
| `wait-before-merge` | Open Tasks labelled `release:before-merge` must close first. Tell the operator. |
| `ask-operator-merge` | Ask the operator once: PR, `sha`, `overrides`, `infra_roots`. On yes: `merge-release <n> --operator-confirmed --repo-path <p>`. |

## Checks

- `security`: a `CONSULT: security` worker reviews the diff `releaseBranch...release-<n>`.
- `backward-compat`: schema, API and stored-data changes against live data; every migration
  has a rollback. Breaking changes fail; this check takes no override.
- `suite`: `pipeline.checkLevels.release` in the `release-<n>` worktree (full e2e, full IT,
  full Validate). Run it at its full scope; never ci-local on a PR into the release branch.
- An operator override: `record-release-check ... --outcome fail --override-reason "<their words>"`.
  Record only a reason the operator gave.

## Merge

- `merge-release` refuses without `--operator-confirmed`. It merges with a merge commit pinned
  to the checked SHA; a moved head is refused (`release-step` again).
- Then it merges the release branch back into the integration base, checks that origin holds
  the result (`back_merged`) and closes the Epic. On `back_merged: false` the Epic stays open.
  A back-merge `conflict` → `references/parallelism.md`, "Git-conflict handling", then re-run.
- `action: ask-deploy`: ask the operator whether to deploy. Never dispatch a deploy.
- Stage or device checks the operator runs after the deploy are release items
  (`references/verification-rules.md`, "Local stack only"); list them in the ask.
- List the doc and policy wording changed since the last release in the ask. The operator
  reviews wording here, not at a gate.
