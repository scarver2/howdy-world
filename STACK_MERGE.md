<!-- STACK_MERGE.md -->
# Selective stack merge

The planner uses the [GitHub Stacks REST API](https://docs.github.com/en/rest/pulls/stacks) through authenticated `gh api`. It discovers the stack from the selected PR (or the current PR for verify), or accepts an explicit `--stack-number`. Stack order runs from trunk toward the top. Multi-PR plans explicitly show each bottom-up stage and its intended configured base after earlier collapses.

```bash
bin/github stack merge --only 104 --dry-run --merge-method squash
bin/github stack merge --through 104 --plan=json
bin/github stack merge --from 102 --to 104 --dry-run
bin/github stack verify --stack-number 42
bin/github stack merge --only 104 --yes --repair-branches
bin/github stack recover /path/to/receipt.json
bin/github stack recover /path/to/receipt.json --resume --yes --repair-branches
```

Always review the dry-run or JSON plan before approving execution. Interactive execution asks for confirmation. Noninteractive execution requires `--yes`; any possible descendant rewrite also requires `--repair-branches`. The transaction writes receipts under the Git common directory at `howdy/stack-transactions/`. A stage whose review or checks are outdated stops before subsequent mutations. Resume a verified checkpoint explicitly with `recover --resume`; an incomplete stage requires inspection first. If all repairs were recorded and relinking alone failed, `recover <stage-receipt> --relink --yes` re-verifies exact refs and patches before completing grouping.

The planner reports the requested selection, proposed surviving chain, retargets and possible ancestry repairs. It checks exact PR identities, predecessor SHAs, the paginated open-PR inventory and selected PR merge gates, including trusted independent approval on the exact head. It queries queue and auto-merge state before accepting the snapshot. Preflight records the selected merge method and effective branch rules, refuses queue-required targets or restricted rewrites, and refuses repositories configured to delete branches automatically. Use `--format=json` or `--plan=json` for machine-readable output. Out-of-stack dependents and mismatched snapshots are refused.

The transaction coordinator records intent, completed merges, backups and interruption details in an atomic receipt. Recovery is read-only by default, lists unconfirmed merge intents and exact inspection commands, and can describe lease-guarded backup restoration candidates. It cannot undo published merges. Receipt creation refuses to overwrite an existing transaction. The fictional #104 extraction is tested with actual local Git commits, squash, descendant rebase and patch verification using a simulated host. A separate disposable bare remote test exercises the repair helper’s actual detached-worktree rebase, patch verification, backup ref, and exact force-with-lease push.

The merge helper submits the captured head SHA to GitHub only after checking current refs, approval, CI, hold labels, repository settings and merge queue rules. It does not request any rules bypass. The native unstack and relink helpers recheck membership, exact refs and queue state and refuse partial or unexpected results. The single-layer transaction adapter combines these helpers with local Git backups, a selected merge-tree proof, descendant patch repairs, retargeting and final topology verification. The full fictional #104 extraction and bottom/top cases exercise the adapter against a disposable bare Git repository and simulated GitHub API, covering squash, merge-commit and rebase methods. The staged coordinator records each stage separately, compares every new snapshot with the preceding verified receipt, and stops before the next merge if changed context lacks fresh approval and completed checks. The CLI execution and recovery paths are wired and tested with mocked GitHub calls and isolated Git repositories. No live stack operation is performed by these tests. Independent review and qualification against an explicitly authorized real stacked PR fixture remain necessary before relying on this command for live work.
