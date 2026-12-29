<!-- STACK_MERGE.md -->
# Selective stack merge planner

`bin/github stack` shows what merging selected layers of a
[GitHub native PR stack](https://docs.github.com/en/pull-requests/get-started/about-stacked-prs)
would involve, and what stands in the way. **It only reads.** It cannot merge, push, retarget or
regroup pull requests. Live execution is a separate piece of work.

```bash
bin/github stack merge --only 104 --dry-run              # one layer
bin/github stack merge --only 102 104 --dry-run          # several, in stack order
bin/github stack merge --through 104 --plan=json         # from the bottom up to 104
bin/github stack merge --from 102 --to 104 --dry-run --merge-method rebase
bin/github stack verify                                  # the current branch's stack
bin/github stack verify --stack-number 42 --format=json
```

`merge` needs `--dry-run` or `--plan=json`; without one it refuses with exit code 4. The default
merge method is `squash`. The command needs Python 3.9 or later and a signed-in GitHub CLI (`gh`).

## What a plan shows

- The stack from the trunk up, with each PR's exact head and base commit.
- The merges in order, bottom first, and the branch each one goes into.
- The stack that would remain, which PRs would be retargeted, and which branches may need their
  history repaired afterwards.
- Checks on the selected PRs, including skipped and neutral ones.
- Every blocker found, not just the first.

`verify` checks only the stack's order and commits. It does not judge approvals, checks or holds.

## Blockers

These appear in a complete plan, with a non-zero exit code:

- **PR state:** draft, queued, auto-merge enabled, not mergeable, or a trunk that has moved since
  the PR was last pushed.
- **Review:** no approval of the exact head by a trusted reviewer (owner, member or collaborator)
  who neither opened the PR nor contributed a commit; an outstanding change request; or a review
  decision other than approved. GitHub gives no decision when the repository does not require
  reviews, and that alone is not a blocker.
- **Unknown contributor:** a commit whose author, co-author or committer has no GitHub account.
  The planner does not guess who it was, so it cannot confirm that an approval is independent.
  Commits made by GitHub itself, and by Dependabot, count only with GitHub's valid signature.
- **Checks:** missing, pending, cancelled or failed. Skipped and neutral checks pass, as they do on GitHub.
- **Holds:** on a selected PR, or on any other PR in the stack.
- **Repository rules:** the repository or a target branch's rules do not allow the merge method, a merge queue is required, merged branches
  are deleted automatically, or a branch that may need repair cannot be rewritten.
- **A protected trunk:** GitHub applies the trunk's rules to every layer of a stack. Taking a layer
  out would drop them from the other layers, so any stack of two or more layers is blocked.

## Refusals

No plan is shown when it could not be trusted: the PR is in no stack or in several, the chain is not
linear, a PR comes from a fork, a PR outside the stack uses one of its branches, a recorded base
differs from the layer below, or something changed while it was being read. Run it again, or restack
and push.

Draft, hold, review decision, queue and mergeability are read again at the end, and a change refuses
the plan. The reads are still not one snapshot. Older-style branch protection shows only as
"protected", so a merge method it forbids is not reported. A plan describes the moment it was made and does not reserve anything.

## Marking a hold

Use a label (`hold`, `held`, `on-hold`, `do-not-merge`, `blocked` or `merge-hold`), a title such as
`HOLD: …` or one containing "do not merge" or "on hold", or a line of its own in the description:

- `HOLD:`, `HELD`, `On hold:`, `Merge hold:` or `Status: HOLD`
- `Do not merge`, `Please do not merge yet` or `This PR is on hold`

Upper or lower case, headings, lists, task items, emphasis and a leading ⛔, 🚫 or ⚠️ are all fine,
and so is a line inside a GitHub alert such as `> [!WARNING]`. Ordinary prose, quotes and code are
ignored, so use a label or title when in doubt. Descriptions are never printed.

## Output and exit codes

Human output is the default. `--format=json` (or `--plan=json`) prints a plan with
`schema_version` 1, or an object with `error` and `exit_code`. `--quiet` drops the banner, and
prints nothing when nothing blocks; JSON is always printed. In GitHub Actions, failures also produce an error annotation.

| Code | Meaning |
|---|---|
| 0 | Nothing blocks the plan |
| 1 | Only checks block it |
| 2 | Wrong usage, or an unsupported or ambiguous stack |
| 3 | `gh` is missing or not signed in |
| 4 | Other blockers, or no trustworthy plan could be made |

## What it touches

Every external command is a `gh` read. The planner runs no Git command itself, writes no files and
fetches no objects. `gh` runs local Git reads of its own to find the repository and current branch.

Tests: `python3 -m unittest discover -s bin/tests -p test_stack.py`
