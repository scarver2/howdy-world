#!/usr/bin/env python3
# bin/stack.py
"""Read-only planning for selective stacked pull request merges."""
import argparse
import json
import subprocess
import sys


class Refusal(Exception):
    """The requested operation cannot be proven safe."""


def command(*args):
    result = subprocess.run(args, text=True, capture_output=True, check=False)
    if result.returncode:
        raise Refusal(f"{args[0]} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def select(numbers, only=None, through=None, start=None, end=None):
    if len(numbers) != len(set(numbers)) or not numbers:
        raise Refusal("Empty or duplicate stack membership")
    requested = only or ([through] if through is not None else [start, end])
    if any(n not in numbers for n in requested):
        raise Refusal("Selection contains a PR outside the stack")
    if only:
        if len(only) != len(set(only)):
            raise Refusal("Duplicate PR selection")
        return [n for n in numbers if n in only]
    if through is not None:
        return numbers[:numbers.index(through) + 1]
    a, b = numbers.index(start), numbers.index(end)
    if a > b:
        raise Refusal("--from must precede --to")
    return numbers[a:b + 1]


def plan(stack, selected):
    branches = stack["branches"]
    trunk = stack["trunk"]["name"] if isinstance(stack["trunk"], dict) else stack["trunk"]
    previous = trunk
    before, after, retarget, repairs = [], [], [], []
    parent = trunk
    for branch in branches:
        pr = branch.get("pr") or {}
        number = pr.get("number")
        name = branch["name"]
        if not number or branch.get("base") != previous:
            raise Refusal("Stack has missing PRs or a non-linear base chain")
        if pr.get("state", "").upper() != "OPEN" or branch.get("isQueued"):
            raise Refusal(f"PR #{number} is not open and unqueued")
        before.append({"number": number, "branch": name, "base": previous})
        if number not in selected:
            after.append({"number": number, "branch": name, "base": parent})
            if previous != parent:
                retarget.append({"number": number, "base": parent})
            # A collapsed ancestor may require a history repair after squash/rebase.
            if any(b["number"] in selected for b in before[:-1]):
                repairs.append({"number": number, "branch": name,
                                "reason": "ancestry must be checked after merge"})
            parent = name
        previous = name
    return {"schema_version": 1, "operation": "stack.merge",
            "selected": selected, "merge_order": selected, "before": before,
            "after": after, "retarget": retarget, "repairs": repairs,
            "warnings": ["Remote state and required checks must be revalidated before mutation."],
            "refusals": [], "receipt": None}


def snapshot():
    data = json.loads(command("gh", "stack", "view", "--json"))
    repo = json.loads(command("gh", "repo", "view", "--json", "nameWithOwner,defaultBranchRef"))
    fields = ("number,headRefName,headRefOid,baseRefName,baseRefOid,isDraft,"
              "state,reviewDecision,mergeStateStatus,mergeable,isCrossRepository,statusCheckRollup")
    for branch in data["branches"]:
        pr = branch.get("pr") or {}
        if not pr.get("number"):
            raise Refusal("Stack branch has no PR")
        remote = json.loads(command("gh", "pr", "view", str(pr["number"]),
                                    "--repo", repo["nameWithOwner"], "--json", fields))
        if remote["isCrossRepository"]:
            raise Refusal(f"PR #{pr['number']} comes from another repository")
        if remote["headRefName"] != branch["name"] or remote["baseRefName"] != branch.get("base"):
            raise Refusal(f"PR #{pr['number']} differs from local stack metadata")
        branch["remote"] = remote
    repo["worktrees"] = command("git", "worktree", "list", "--porcelain")
    repo["worktree_status"] = command("git", "status", "--porcelain")
    return data, repo


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="operation", required=True)
    merge = sub.add_parser("merge")
    group = merge.add_mutually_exclusive_group(required=True)
    group.add_argument("--only", type=int, nargs="+")
    group.add_argument("--through", type=int)
    group.add_argument("--from", dest="start", type=int)
    merge.add_argument("--to", dest="end", type=int)
    merge.add_argument("--dry-run", action="store_true")
    merge.add_argument("--plan", choices=["json"])
    merge.add_argument("--format", choices=["human", "json"], default="human")
    merge.add_argument("--quiet", action="store_true")
    sub.add_parser("verify")
    recover = sub.add_parser("recover")
    recover.add_argument("receipt")
    args = parser.parse_args()
    try:
        if args.operation == "recover":
            with open(args.receipt, encoding="utf-8") as f:
                receipt = json.load(f)
            if receipt.get("schema_version") != 1:
                raise Refusal("Unsupported receipt schema")
            print(json.dumps({"schema_version": 1, "dry_run": True,
                              "receipt": receipt}, indent=2))
            return 0
        stack, repo = snapshot()
        numbers = [(b.get("pr") or {}).get("number") for b in stack["branches"]]
        if args.operation == "verify":
            result = plan(stack, [])
        else:
            if (args.start is None) != (args.end is None):
                raise Refusal("--from and --to must be supplied together")
            selected = select(numbers, args.only, args.through, args.start, args.end)
            result = plan(stack, selected)
            if not (args.dry_run or args.plan):
                raise Refusal("Execution is unavailable until the transaction adapter is verified; use --dry-run")
        result["remote_snapshot"] = [b["remote"] for b in stack["branches"]]
        result["worktrees"] = repo["worktrees"]
        result["worktree_status"] = repo["worktree_status"]
        result["repository"] = repo["nameWithOwner"]
        result["default_branch"] = repo["defaultBranchRef"]["name"]
        print(json.dumps(result, indent=2))
        return 0
    except (Refusal, ValueError, KeyError, OSError) as exc:
        print(f"stack: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
