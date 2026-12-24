<!-- STACK_MERGE.md -->
# Selective stack merge

The read-only planner uses the active `gh stack` stack. Stack order runs from trunk toward the top.

```bash
bin/github stack merge --only 104 --dry-run
bin/github stack merge --through 104 --plan=json
bin/github stack merge --from 102 --to 104 --dry-run
```

The planner reports the requested selection, proposed surviving chain, retargets and possible ancestry repairs. It records a snapshot of PR state and worktrees. Execution, transaction receipts, repair and recovery are not implemented yet. The command refuses execution.
