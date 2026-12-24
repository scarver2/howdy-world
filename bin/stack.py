#!/usr/bin/env python3
# bin/stack.py
"""Read-only planning for selective stacked pull request merges."""
import argparse
import json
import os
import tempfile
from pathlib import Path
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


def run_transaction(plan, adapter, receipt_path, authorized=False, repair_authorized=False):
    """Coordinate a verified adapter. The adapter must enforce remote SHA guards.

    No production adapter is enabled by the CLI until its integration tests pass.
    """
    if not authorized:
        raise Refusal("Explicit transaction authorization required")
    if plan.get("repairs") and not repair_authorized:
        raise Refusal("Explicit branch repair authorization required")
    receipt = {"schema_version": 1, "plan": plan, "merged": [], "pending": list(plan["merge_order"]),
               "backup_refs": [], "events": [], "state": "preflight"}
    adapter.validate(plan)
    save_receipt(receipt_path, receipt)
    def record(event, **details):
        receipt["events"].append({"event": event, **details})
        save_receipt(receipt_path, receipt)
    try:
        # Backups precede any history changes or dissolution of stack metadata.
        receipt["backup_refs"] = adapter.backup(plan)
        record("backups")
        record("dissolve_intent")
        adapter.dissolve(plan)
        record("dissolved")
        for number in plan["merge_order"]:
            adapter.revalidate(number, plan)
            record("merge_intent", number=number)
            result = adapter.merge(number, plan)
            if not result.get("merged"):
                raise Refusal(f"Merge failed for #{number}")
            receipt["merged"].append(number)
            receipt["pending"].remove(number)
            record("merged", number=number, sha=result.get("sha"))
        record("repair_intent")
        adapter.repair_and_retarget(plan, repair_authorized)
        record("relink_intent")
        adapter.relink(plan)
        adapter.verify(plan)
        receipt["state"] = "complete"
        record("verified")
    except Exception as exc:
        receipt["state"] = "interrupted"
        # Do not persist exception text, which may contain credentials.
        record("interrupted", error_type=type(exc).__name__)
        raise Refusal("Transaction interrupted; inspect receipt and remote state before recovery") from exc
    return receipt


def repair_plan(branch, old_base, old_head, new_base, remote_head, backup_ref):
    """Return guarded commands for a proposed linear descendant repair."""
    if remote_head != old_head:
        raise Refusal("Remote branch moved since the snapshot")
    for sha in (old_base, old_head, new_base):
        if len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
            raise Refusal("Repair requires full commit SHAs")
    if not branch or branch.startswith("-") or not backup_ref.startswith("refs/howdy/backups/"):
        raise Refusal("Invalid branch or backup reference")
    return {
        "branch": branch, "expected_head": old_head, "old_base": old_base,
        "new_base": new_base, "backup_ref": backup_ref,
        "backup_command": ["git", "update-ref", backup_ref, old_head, "0" * 40],
        "rebase_command": ["git", "rebase", "--onto", new_base, old_base],
        "push_command": ["git", "push", "--force-with-lease=refs/heads/" + branch + ":" + old_head,
                         "origin", "HEAD:refs/heads/" + branch],
        "requires": ["explicit repair authorization", "clean worktree",
                     "verify patch identity before push"],
    }


def save_receipt(path, receipt):
    """Atomically persist a transaction journal outside disposable worktrees."""
    if receipt.get("schema_version") != 1:
        raise Refusal("Unsupported receipt schema")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(receipt, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def recovery_plan(receipt):
    """Describe recorded progress without performing any recovery mutations."""
    if receipt.get("schema_version") != 1:
        raise Refusal("Unsupported receipt schema")
    return {"schema_version": 1, "dry_run": True,
            "already_merged": receipt.get("merged", []),
            "backup_refs": receipt.get("backup_refs", []),
            "pending": receipt.get("pending", []),
            "warning": "Published merges cannot be automatically undone.",
            "receipt": receipt}


def patch_identity(base, head, cwd=None):
    """Fingerprint a surviving PR's patch across an ancestry rewrite."""
    for sha in (base, head):
        if len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
            raise Refusal("Patch comparison requires full commit SHAs")
    diff = subprocess.run(["git", "diff", "--binary", "--full-index", base, head, "--"],
                          cwd=cwd, capture_output=True, check=True).stdout
    result = subprocess.run(["git", "patch-id", "--stable"], input=diff,
                            capture_output=True, check=True).stdout.split()
    if not result:
        raise Refusal("Cannot verify an empty patch")
    return result[0].decode("ascii")


def verify_surviving_patch(old_base, old_head, new_base, new_head, cwd=None):
    before = patch_identity(old_base, old_head, cwd)
    after = patch_identity(new_base, new_head, cwd)
    if before != after:
        raise Refusal("Surviving patch changed; retain backup refs and stop")
    return {"before": before, "after": after, "verified": True}


def validate_remote(remote, branch, base):
    """Validate the remote identity before accepting a planning snapshot."""
    number = remote.get("number")
    if remote.get("isCrossRepository"):
        raise Refusal(f"PR #{number} comes from another repository")
    if remote.get("headRefName") != branch or remote.get("baseRefName") != base:
        raise Refusal(f"PR #{number} differs from local stack metadata")
    for field in ("headRefOid", "baseRefOid"):
        sha = remote.get(field, "")
        if len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
            raise Refusal(f"PR #{number} lacks a valid {field}")
    if remote.get("state") != "OPEN":
        raise Refusal(f"PR #{number} is not open")


def validate_merge_gate(remote, expected_head, expected_base):
    """Check snapshot freshness and explicit approval before any merge adapter runs."""
    if remote.get("headRefOid") != expected_head or remote.get("baseRefOid") != expected_base:
        raise Refusal("Remote head or base changed")
    if (remote.get("isDraft") or remote.get("state") != "OPEN"
            or remote.get("reviewDecision") != "APPROVED"
            or remote.get("mergeStateStatus") != "CLEAN"
            or remote.get("mergeable") != "MERGEABLE"):
        raise Refusal("PR is not approved and cleanly mergeable")
    checks = remote.get("statusCheckRollup") or []
    if not checks or any(
        (check.get("conclusion") or check.get("state")) != "SUCCESS"
        for check in checks
    ):
        raise Refusal("Checks are missing or not successful")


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
        validate_remote(remote, branch["name"], branch.get("base"))
        if remote["number"] != pr["number"]:
            raise Refusal("Remote PR number differs from stack metadata")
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
            print(json.dumps(recovery_plan(receipt), indent=2))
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
