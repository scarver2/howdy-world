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
from urllib.parse import quote


class Refusal(Exception):
    """The requested operation cannot be proven safe."""


def command(*args):
    result = subprocess.run(args, text=True, capture_output=True, check=False)
    if result.returncode:
        raise Refusal(f"{args[0]} command failed (exit {result.returncode}); inspect local authentication and prerequisites")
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
    numbers = [(b.get("pr") or {}).get("number") for b in branches]
    names = [b.get("name") for b in branches]
    if (not numbers or None in numbers or len(set(numbers)) != len(numbers)
            or None in names or len(set(names)) != len(names) or trunk in names):
        raise Refusal("Missing or duplicate stack membership")
    if len(set(selected)) != len(selected) or any(n not in numbers for n in selected):
        raise Refusal("Invalid selected PR membership")
    selected = [n for n in numbers if n in selected]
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
    if plan.get("refusals"):
        raise Refusal("Preflight contains unresolved refusals")
    if plan.get("repairs") and not repair_authorized:
        raise Refusal("Explicit branch repair authorization required")
    receipt = {"schema_version": 1, "plan": plan, "merged": [], "pending": list(plan["merge_order"]),
               "backup_refs": [], "events": [], "state": "preflight"}
    adapter.validate(plan)
    save_receipt(receipt_path, receipt, create=True)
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
        if not isinstance(sha, str) or len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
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


def git_at(repository, *args):
    """Run Git without exposing remote URLs or command output in failures."""
    result = subprocess.run(["git", "-C", str(repository), *args], capture_output=True,
                            text=True, check=False)
    if result.returncode:
        raise Refusal(f"Git {args[0]} failed; inspect the repository before continuing")
    return result.stdout.strip()


def remote_branch_head(repository, branch):
    ref = "refs/heads/" + branch
    git_at(repository, "check-ref-format", ref)
    rows = git_at(repository, "ls-remote", "--exit-code", "--heads", "origin", ref).splitlines()
    if len(rows) != 1:
        raise Refusal("Expected exactly one remote branch")
    sha, observed_ref = rows[0].split()
    if observed_ref != ref:
        raise Refusal("Remote branch identity differs from requested ref")
    return sha


def repair_branch(repository, branch, old_base, old_head, new_base_branch, new_base,
                  backup_ref, authorized=False):
    """Repair one descendant in a disposable worktree and push with an exact lease.

    The caller owns the transaction receipt, topology and review revalidation.
    A failed comparison or push leaves the backup ref available.
    """
    if not authorized:
        raise Refusal("Explicit branch repair authorization required")
    if branch in {"main", "master"} or branch == new_base_branch:
        raise Refusal("Refusing to rewrite trunk or replacement base")
    remote_head = remote_branch_head(repository, branch)
    proposal = repair_plan(branch, old_base, old_head, new_base, remote_head, backup_ref)
    git_at(repository, "check-ref-format", backup_ref)
    if remote_branch_head(repository, new_base_branch) != new_base:
        raise Refusal("Replacement base changed")
    if git_at(repository, "status", "--porcelain"):
        raise Refusal("Current worktree is dirty")
    affected = "branch refs/heads/" + branch
    if affected in git_at(repository, "worktree", "list", "--porcelain").splitlines():
        raise Refusal("Repair branch is checked out in a worktree")
    git_at(repository, "merge-base", "--is-ancestor", old_base, old_head)
    git_at(repository, "cat-file", "-e", new_base + "^{commit}")
    git_at(repository, *proposal["backup_command"][1:])
    with tempfile.TemporaryDirectory(prefix="howdy-stack-repair-") as directory:
        worktree = Path(directory) / "checkout"
        git_at(repository, "worktree", "add", "--detach", str(worktree), old_head)
        try:
            git_at(worktree, *proposal["rebase_command"][1:])
            result_head = git_at(worktree, "rev-parse", "HEAD")
            verification = verify_surviving_patch(old_base, old_head, new_base,
                                                  result_head, worktree)
            if (remote_branch_head(worktree, branch) != old_head
                    or remote_branch_head(worktree, new_base_branch) != new_base):
                raise Refusal("Remote head or replacement base changed during repair")
            git_at(worktree, *proposal["push_command"][1:])
            if remote_branch_head(worktree, branch) != result_head:
                raise Refusal("Remote branch differs after guarded push")
            return {**verification, "backup_ref": backup_ref, "head": result_head}
        finally:
            # Remove only the disposable worktree created by this invocation.
            git_at(repository, "worktree", "remove", "--force", str(worktree))


def save_receipt(path, receipt, create=False):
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
        if create:
            try:
                os.link(temporary, path)
            except FileExistsError as exc:
                raise Refusal("Receipt already exists; recover or use a new transaction") from exc
        else:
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
        if not isinstance(sha, str) or len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
            raise Refusal("Patch comparison requires full commit SHAs")
    diff = subprocess.run(["git", "diff", "--binary", "--full-index", base, head, "--"],
                          cwd=cwd, capture_output=True, check=True).stdout
    result = subprocess.run(["git", "patch-id", "--verbatim"], input=diff,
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
        if not isinstance(sha, str) or len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
            raise Refusal(f"PR #{number} lacks a valid {field}")
    if remote.get("state") != "OPEN":
        raise Refusal(f"PR #{number} is not open")


def latest_exact_approval(reviews, author, head):
    """Require an independent, trusted approval on the captured commit."""
    latest = {}
    for review in sorted(reviews, key=lambda item: (item.get("submitted_at") or "", item["id"])):
        reviewer = (review.get("user") or {}).get("login")
        if reviewer and review.get("state") in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
            latest[reviewer.casefold()] = review
    return bool(author) and any(
        name != author.casefold()
        and review["state"] == "APPROVED"
        and review.get("commit_id") == head
        and review.get("author_association") in {"OWNER", "MEMBER", "COLLABORATOR"}
        for name, review in latest.items()
    )


def validate_merge_gate(remote, expected_head, expected_base):
    """Check snapshot freshness and explicit approval before any merge adapter runs."""
    if remote.get("headRefOid") != expected_head or remote.get("baseRefOid") != expected_base:
        raise Refusal("Remote head or base changed")
    if (remote.get("isDraft") or remote.get("state") != "OPEN"
            or remote.get("reviewDecision") != "APPROVED"
            or remote.get("mergeStateStatus") != "CLEAN"
            or remote.get("mergeable") != "MERGEABLE"):
        raise Refusal("PR is not approved and cleanly mergeable")
    if not latest_exact_approval(remote.get("reviews") or [],
                                 (remote.get("author") or {}).get("login") or "",
                                 expected_head):
        raise Refusal("No independent approval on the exact head")
    labels = {label["name"].casefold().replace("_", "-").replace(" ", "-")
              for label in remote.get("labels", [])}
    if labels & {"hold", "held", "do-not-merge", "blocked", "merge-hold"}:
        raise Refusal("PR has a hold label")
    checks = remote.get("statusCheckRollup") or []
    if not checks or any(
        (check.get("conclusion") or check.get("state")) != "SUCCESS"
        for check in checks
    ):
        raise Refusal("Checks are missing or not successful")


def validate_snapshot(stack, repository, selected, open_prs):
    """Check branch identities, base SHA continuity and out-of-stack dependents."""
    result = plan(stack, selected)
    trunk = stack["trunk"]["name"] if isinstance(stack["trunk"], dict) else stack["trunk"]
    if trunk != repository["defaultBranchRef"]["name"]:
        raise Refusal("Stack trunk differs from repository default branch")
    branch_map = {b["name"]: b for b in stack["branches"]}
    numbers = {b["pr"]["number"] for b in stack["branches"]}
    inventory = {p["number"]: p["baseRefName"] for p in open_prs}
    if len(inventory) != len(open_prs) or any(
        inventory.get(b["pr"]["number"]) != b["base"] for b in stack["branches"]
    ):
        raise Refusal("Open PR inventory disagrees with stack metadata")
    for pr in open_prs:
        if pr.get("baseRefName") in branch_map and pr.get("number") not in numbers:
            raise Refusal("Out-of-stack dependent on an affected branch")
    previous_head = None
    for branch in stack["branches"]:
        remote = branch["remote"]
        validate_remote(remote, branch["name"], branch["base"])
        if remote["number"] != branch["pr"]["number"]:
            raise Refusal("Remote PR number differs from stack metadata")
        if previous_head is not None and remote["baseRefOid"] != previous_head:
            raise Refusal("Stack base SHA differs from predecessor head")
        previous_head = remote["headRefOid"]
        if remote["number"] in selected:
            try:
                validate_merge_gate(remote, remote["headRefOid"], remote["baseRefOid"])
            except Refusal as exc:
                result["refusals"].append(f"PR #{remote['number']}: {exc}")
    result["remote_snapshot"] = [b["remote"] for b in stack["branches"]]
    return result


STACK_API_VERSION = "2026-03-10"


def stack_api(*args, run=command):
    """Use GitHub's documented stack endpoints through the authenticated CLI."""
    return run("gh", "api", "-H", "Accept: application/vnd.github+json",
               "-H", f"X-GitHub-Api-Version: {STACK_API_VERSION}", *args)


def discover_stack(repository, number=None, anchor=None, run=command):
    """Read one authoritative native stack without depending on gh-stack."""
    if number is None:
        if anchor is None:
            anchor = json.loads(run("gh", "pr", "view", "--repo", repository,
                                    "--json", "number"))["number"]
        if type(anchor) is not int or anchor < 1:
            raise Refusal("Invalid anchor PR number")
        listing = stack_api("--paginate", f"repos/{repository}/stacks?pull_request={anchor}&per_page=100",
                            "--jq", ".[] | .number", run=run)
        numbers = [int(line) for line in listing.splitlines()]
        if len(numbers) != 1:
            raise Refusal("Anchor PR does not identify exactly one native stack")
        number = numbers[0]
    if type(number) is not int or number < 1:
        raise Refusal("Invalid native stack number")
    native = json.loads(stack_api(f"repos/{repository}/stacks/{number}", run=run))
    return normalize_native_stack(native, number, anchor)


def normalize_native_stack(native, number, anchor=None):
    if native.get("number") != number or native.get("open") is not True:
        raise Refusal("Native stack identity changed or is closed")
    trunk = native["base"]["ref"]
    branches = []
    for pr in native["pull_requests"]:
        if pr.get("state") != "open" or pr.get("merged_at") is not None:
            raise Refusal("Native stack contains a closed or merged PR")
        branches.append({
            "name": pr["head"]["ref"], "base": pr["base"]["ref"],
            "pr": {"number": pr["number"], "state": pr["state"]},
            "native_head": pr["head"]["sha"], "native_base": pr["base"]["sha"],
        })
    if anchor is not None and anchor not in [b["pr"]["number"] for b in branches]:
        raise Refusal("Anchor disappeared from native stack")
    data = {"number": number, "trunk": trunk, "branches": branches}
    plan(data, [])
    return data


def unstack_native(repository, captured, authorized=False, run=command):
    """Dissolve only the observed stack. A partial unstack is a hard stop."""
    if not authorized:
        raise Refusal("Explicit unstack authorization required")
    observed = discover_stack(repository, number=captured["number"], run=run)
    if observed != captured:
        raise Refusal("Native stack changed before dissolution")
    for branch in observed["branches"]:
        queue = queue_snapshot(repository, branch["pr"]["number"], run=run)
        if (queue["headRefOid"] != branch["native_head"]
                or queue["baseRefOid"] != branch["native_base"]
                or queue["mergeQueueEntry"] is not None or queue["autoMergeRequest"] is not None):
            raise Refusal("Stack member changed or is queued before dissolution")
    response = stack_api("--method", "POST",
                         f"repos/{repository}/stacks/{captured['number']}/unstack", run=run)
    # GitHub returns 204 with no payload only when every member is detached.
    if response:
        raise Refusal("Native stack was not fully dissolved; inspect the transaction")
    return {"dissolved": True, "stack_number": captured["number"]}


def relink_native(repository, survivors, authorized=False, run=command):
    """Create native grouping from the exact surviving PRs and verified refs."""
    if not authorized:
        raise Refusal("Explicit relink authorization required")
    if len(survivors) < 2:
        return {"relinked": False, "reason": "Fewer than two surviving PRs"}
    numbers = [entry["number"] for entry in survivors]
    if len(set(numbers)) != len(numbers) or any(type(n) is not int or n < 1 for n in numbers):
        raise Refusal("Invalid surviving PR list")
    prev = survivors[0]["base"]
    previous_head = None
    for entry in survivors:
        if entry["base"] != prev or (previous_head is not None and entry["base_sha"] != previous_head):
            raise Refusal("Surviving chain is non-linear")
        remote = json.loads(run("gh", "pr", "view", str(entry["number"]),
                                "--repo", repository, "--json",
                                "number,headRefName,headRefOid,baseRefName,baseRefOid,state,isCrossRepository"))
        validate_remote(remote, entry["branch"], entry["base"])
        if (remote["number"] != entry["number"] or remote["headRefOid"] != entry["head_sha"]
                or remote["baseRefOid"] != entry["base_sha"]):
            raise Refusal("Surviving PR changed before relink")
        queue = queue_snapshot(repository, entry["number"], run=run)
        if (queue["headRefOid"] != entry["head_sha"] or queue["baseRefOid"] != entry["base_sha"]
                or queue["mergeQueueEntry"] is not None or queue["autoMergeRequest"] is not None):
            raise Refusal("Surviving PR changed or is queued before relink")
        prev = entry["branch"]
        previous_head = entry["head_sha"]
    args = ["--method", "POST", f"repos/{repository}/stacks"]
    for number in numbers:
        args.extend(["-F", f"pull_requests[]={number}"])
    native = json.loads(stack_api(*args, run=run))
    result = normalize_native_stack(native, native["number"])
    actual = [(b["pr"]["number"], b["name"], b["base"], b["native_head"], b["native_base"])
              for b in result["branches"]]
    expected = [(e["number"], e["branch"], e["base"], e["head_sha"], e["base_sha"]) for e in survivors]
    if actual != expected:
        raise Refusal("Relink response differs from verified surviving chain")
    return {"relinked": True, "stack_number": result["number"], "pull_requests": numbers}


def queue_snapshot(repository, number, run=command):
    """Read queue and auto-merge state directly; missing fields fail closed."""
    owner, name = repository.split("/")
    query = """query($owner: String!, $name: String!, $number: Int!) {
      repository(owner: $owner, name: $name) {
        pullRequest(number: $number) {
          number headRefOid baseRefOid
          mergeQueueEntry { id }
          autoMergeRequest(includeStack: true) { enabledAt }
        }
      }
    }"""
    result = json.loads(run("gh", "api", "graphql", "-f", f"query={query}",
                            "-f", f"owner={owner}", "-f", f"name={name}",
                            "-F", f"number={number}"))
    if result.get("errors"):
        raise Refusal("Unable to establish queue and auto-merge state")
    pr = result["data"]["repository"]["pullRequest"]
    if not pr or pr.get("number") != number or not {"mergeQueueEntry", "autoMergeRequest"} <= pr.keys():
        raise Refusal("Incomplete queue state")
    return pr


def review_snapshot(repository, number, run=command):
    rows = run("gh", "api", "--paginate",
               f"repos/{repository}/pulls/{number}/reviews?per_page=100",
               "--jq", ".[] | {id, user: {login: .user.login}, state, commit_id, author_association, submitted_at}")
    return [json.loads(row) for row in rows.splitlines()]


REMOTE_FIELDS = ("number,headRefName,headRefOid,baseRefName,baseRefOid,isDraft,"
                 "state,reviewDecision,mergeStateStatus,mergeable,isCrossRepository,"
                 "statusCheckRollup,author,labels")


def remote_pr(repository, number, run=command):
    remote = json.loads(run("gh", "pr", "view", str(number), "--repo", repository,
                            "--json", REMOTE_FIELDS))
    if remote.get("number") != number:
        raise Refusal("Unexpected PR identity")
    queue = queue_snapshot(repository, number, run=run)
    if (queue["headRefOid"] != remote["headRefOid"]
            or queue["baseRefOid"] != remote["baseRefOid"]):
        raise Refusal("PR SHA changed during queue inspection")
    if queue["mergeQueueEntry"] is not None or queue["autoMergeRequest"] is not None:
        raise Refusal("PR is queued or auto-merge is enabled")
    remote["reviews"] = review_snapshot(repository, number, run=run)
    return remote


def branch_rules(repository, branch, run=command):
    """Return effective rules, including organization rules for the branch."""
    path = f"repos/{repository}/rules/branches/{quote(branch, safe='')}?per_page=100"
    rows = stack_api("--paginate", path, "--jq", ".[]", run=run)
    return [json.loads(row) for row in rows.splitlines()]


def repository_merge_settings(repository, run=command):
    fields = ("nameWithOwner,defaultBranchRef,deleteBranchOnMerge,"
              "mergeCommitAllowed,squashMergeAllowed,rebaseMergeAllowed")
    result = json.loads(run("gh", "repo", "view", repository, "--json", fields))
    if result.get("nameWithOwner", "").casefold() != repository.casefold():
        raise Refusal("Repository identity mismatch")
    return result


def validate_merge_method(settings, method):
    field = {"merge": "mergeCommitAllowed", "squash": "squashMergeAllowed",
             "rebase": "rebaseMergeAllowed"}.get(method)
    if not field or settings.get(field) is not True:
        raise Refusal("Selected merge method is unavailable")
    if settings.get("deleteBranchOnMerge") is not False:
        raise Refusal("Automatic branch deletion is enabled or unknown")


def guarded_merge(repository, captured, method, authorized=False, run=command):
    """Merge one approved head after fresh identity, queue, rules and review checks."""
    if not authorized:
        raise Refusal("Explicit merge authorization required")
    number = captured["number"]
    if type(number) is not int or number < 1:
        raise Refusal("Invalid PR number")
    settings = repository_merge_settings(repository, run=run)
    validate_merge_method(settings, method)
    rules = branch_rules(repository, captured["baseRefName"], run=run)
    if any(rule.get("type") == "merge_queue" for rule in rules):
        raise Refusal("Target requires merge queue; direct merge refused")
    remote = remote_pr(repository, number, run=run)
    validate_remote(remote, captured["headRefName"], captured["baseRefName"])
    validate_merge_gate(remote, captured["headRefOid"], captured["baseRefOid"])
    response = json.loads(run("gh", "api", "--method", "PUT",
                              f"repos/{repository}/pulls/{number}/merge",
                              "-f", f"sha={captured['headRefOid']}",
                              "-f", f"merge_method={method}"))
    if response.get("merged") is not True:
        raise Refusal("GitHub did not confirm merge")
    sha = response.get("sha")
    if not isinstance(sha, str) or len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
        raise Refusal("Merge response lacks a valid resulting SHA; inspect receipt")
    return {"merged": True, "sha": sha}


def snapshot(number=None, anchor=None):
    repo = json.loads(command("gh", "repo", "view", "--json", "nameWithOwner,defaultBranchRef"))
    data = discover_stack(repo["nameWithOwner"], number, anchor)
    for branch in data["branches"]:
        pr = branch.get("pr") or {}
        if not pr.get("number"):
            raise Refusal("Stack branch has no PR")
        remote = remote_pr(repo["nameWithOwner"], pr["number"])
        validate_remote(remote, branch["name"], branch.get("base"))
        if (remote["headRefOid"] != branch["native_head"]
                or remote["baseRefOid"] != branch["native_base"]):
            raise Refusal("Native stack and PR snapshot SHAs disagree")
        branch["remote"] = remote
    repo["worktrees"] = command("git", "worktree", "list", "--porcelain")
    repo["worktree_status"] = command("git", "status", "--porcelain")
    # Paginate the open PR inventory. A bounded, truncated list cannot prove topology.
    rows = command("gh", "api", "--paginate",
                   f"repos/{repo['nameWithOwner']}/pulls?state=open&per_page=100",
                   "--jq", ".[] | {number, baseRefName: .base.ref}")
    repo["open_prs"] = [json.loads(row) for row in rows.splitlines()]
    return data, repo


def inspect_constraints(repository, result, method, run=command):
    """Include effective rules and merge method in the read-only plan."""
    settings = repository_merge_settings(repository, run=run)
    result["merge_method"] = method
    result["repository_merge_settings"] = settings
    try:
        validate_merge_method(settings, method)
    except Refusal as exc:
        result["refusals"].append(str(exc))
    selected = set(result["selected"])
    targets = {entry["base"] for entry in result["before"] if entry["number"] in selected}
    rewrites = {entry["branch"] for entry in result["repairs"]}
    result["branch_rules"] = {branch: branch_rules(repository, branch, run=run)
                              for branch in sorted(targets | rewrites)}
    for branch in targets:
        if any(rule.get("type") == "merge_queue" for rule in result["branch_rules"][branch]):
            result["refusals"].append(f"{branch}: merge queue required")
    for branch in rewrites:
        if any(rule.get("type") in {"non_fast_forward", "update"} for rule in result["branch_rules"][branch]):
            result["refusals"].append(f"{branch}: branch rewrite restricted")
    return result


def print_plan(result, as_json=False, quiet=False):
    if as_json:
        print(json.dumps(result, indent=2))
        return
    if quiet and not result.get("refusals"):
        return
    print(f"Stack #{result.get('stack_number', '?')} in {result.get('repository', '?')}")
    print("Merge order: " + ", ".join(f"#{n}" for n in result["merge_order"]))
    print(f"Merge method: {result.get('merge_method', 'not selected')}")
    print("Before:")
    for entry in result["before"]:
        print(f"  #{entry['number']} {entry['branch']} -> {entry['base']}")
    print("Survivors:")
    for entry in result["after"]:
        print(f"  #{entry['number']} {entry['branch']} -> {entry['base']}")
    for entry in result["retarget"]:
        print(f"Retarget #{entry['number']} to {entry['base']}")
    for entry in result["repairs"]:
        print(f"Inspect ancestry for #{entry['number']} ({entry['branch']})")
    for warning in result.get("warnings", []):
        print(f"Warning: {warning}")
    for refusal in result.get("refusals", []):
        print(f"Refusal: {refusal}")
    print("Read-only plan; no changes made.")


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
    merge.add_argument("--stack-number", type=int)
    merge.add_argument("--merge-method", choices=["merge", "squash", "rebase"], default="squash")
    verify = sub.add_parser("verify")
    verify.add_argument("--stack-number", type=int)
    verify.add_argument("--format", choices=["human", "json"], default="human")
    verify.add_argument("--quiet", action="store_true")
    recover = sub.add_parser("recover")
    recover.add_argument("receipt")
    args = parser.parse_args()
    try:
        if args.operation == "recover":
            with open(args.receipt, encoding="utf-8") as f:
                receipt = json.load(f)
            print(json.dumps(recovery_plan(receipt), indent=2))
            return 0
        anchor = None
        if args.operation == "merge":
            if (args.start is None) != (args.end is None):
                raise Refusal("--from and --to must be supplied together")
            anchor = args.only[0] if args.only else args.through or args.start
        stack, repo = snapshot(args.stack_number, anchor)
        numbers = [(b.get("pr") or {}).get("number") for b in stack["branches"]]
        if args.operation == "verify":
            result = validate_snapshot(stack, repo, [], repo["open_prs"])
        else:
            selected = select(numbers, args.only, args.through, args.start, args.end)
            result = validate_snapshot(stack, repo, selected, repo["open_prs"])
            result = inspect_constraints(repo["nameWithOwner"], result, args.merge_method)
            if not (args.dry_run or args.plan):
                raise Refusal("Execution is unavailable until the transaction adapter is verified; use --dry-run")
        result["remote_snapshot"] = [b["remote"] for b in stack["branches"]]
        result["worktrees"] = repo["worktrees"]
        result["worktree_status"] = repo["worktree_status"]
        result["repository"] = repo["nameWithOwner"]
        result["stack_number"] = stack["number"]
        result["default_branch"] = repo["defaultBranchRef"]["name"]
        print_plan(result, as_json=args.format == "json" or getattr(args, "plan", None) == "json",
                   quiet=args.quiet)
        return 2 if result.get("refusals") else 0
    except (Refusal, ValueError, KeyError, OSError) as exc:
        print(f"stack: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
