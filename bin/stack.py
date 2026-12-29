#!/usr/bin/env python3
# bin/stack.py
"""Guarded planning and execution for selective stacked pull request merges."""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
from contextlib import redirect_stdout
import hashlib
from uuid import uuid4
import json
import os
import re
import tempfile
from pathlib import Path
import subprocess
import sys
from urllib.parse import quote


class Refusal(Exception):
    """The requested operation cannot be proven safe."""
    exit_code = 4


class InvalidConfiguration(Refusal):
    exit_code = 2


class MissingPrerequisite(Refusal):
    exit_code = 3


class CheckFailure(Refusal):
    exit_code = 1


class Interrupted(Refusal):
    exit_code = 1

    def __init__(self, message, journal_failed=False):
        super().__init__(message)
        self.journal_failed = journal_failed


def require_publication_fence(fence, repository):
    """Require a provider that independently serializes remote repository writers.

    GitHub merge/retarget endpoints have no atomic expected-base precondition.
    A local lock or operator assertion cannot establish this control. No live
    provider is bundled; the CLI remains read-only until one is qualified.
    The simulated host supplies the test-only provider.
    """
    if fence is None or fence.assert_held(repository) is not True:
        raise Refusal("No verified repository-wide publication fence; live stack mutation refused")


def command(*args):
    try:
        result = subprocess.run(args, text=True, capture_output=True, check=False)
    except (FileNotFoundError, PermissionError) as exc:
        raise MissingPrerequisite(f"Required executable {args[0]} is unavailable") from exc
    if result.returncode:
        raise Refusal(f"{args[0]} command failed (exit {result.returncode}); inspect local authentication and prerequisites")
    return result.stdout.strip()


def select(numbers, only=None, through=None, start=None, end=None):
    if len(numbers) != len(set(numbers)) or not numbers:
        raise InvalidConfiguration("Empty or duplicate stack membership")
    requested = only or ([through] if through is not None else [start, end])
    if any(n not in numbers for n in requested):
        raise InvalidConfiguration("Selection contains a PR outside the stack")
    if only:
        if len(only) != len(set(only)):
            raise InvalidConfiguration("Duplicate PR selection")
        return [n for n in numbers if n in only]
    if through is not None:
        return numbers[:numbers.index(through) + 1]
    a, b = numbers.index(start), numbers.index(end)
    if a > b:
        raise InvalidConfiguration("--from must precede --to")
    return numbers[a:b + 1]


def selection_stages(trunk, entries, selected):
    """Plan each collapse against the surviving predecessor chain, bottom-up."""
    current = [dict(entry) for entry in entries]
    ordered = []
    for number in selected:
        index = next((i for i, e in enumerate(current) if e["number"] == number), None)
        if index is None:
            raise InvalidConfiguration("Selection stage is missing from the stack")
        target = current[index]
        after = [dict(e) for e in current if e["number"] != number]
        predecessor = trunk
        retarget = []
        for entry in after:
            if entry["base"] != predecessor:
                retarget.append({"number": entry["number"], "base": predecessor})
                entry["base"] = predecessor
            predecessor = entry["branch"]
        ordered.append({
            "number": number, "configured_base": target["base"],
            "before": [dict(e) for e in current], "after": after,
            "retarget": retarget,
            "possible_repairs": [e["number"] for e in current[index + 1:]],
            "fresh_snapshot_required": True,
        })
        current = after
    return ordered


def plan(stack, selected):
    branches = stack["branches"]
    trunk = stack["trunk"]["name"] if isinstance(stack["trunk"], dict) else stack["trunk"]
    numbers = [(b.get("pr") or {}).get("number") for b in branches]
    names = [b.get("name") for b in branches]
    if (not numbers or None in numbers or len(set(numbers)) != len(numbers)
            or None in names or len(set(names)) != len(names) or trunk in names):
        raise InvalidConfiguration("Missing or duplicate stack membership")
    if len(set(selected)) != len(selected) or any(n not in numbers for n in selected):
        raise InvalidConfiguration("Invalid selected PR membership")
    selected = [n for n in numbers if n in selected]
    previous = trunk
    before, after, retarget, repairs = [], [], [], []
    parent = trunk
    for branch in branches:
        pr = branch.get("pr") or {}
        number = pr.get("number")
        name = branch["name"]
        if not number or branch.get("base") != previous:
            raise InvalidConfiguration("Stack has missing PRs or a non-linear base chain")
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
            "stages": selection_stages(trunk, before, selected),
            "warnings": ["Remote state and required checks must be revalidated before mutation."],
            "refusals": [], "receipt": None}


def run_transaction(plan, adapter, receipt_path, authorized=False, repair_authorized=False):
    """Coordinate a verified adapter. The adapter must enforce remote SHA guards.

    The caller must authorize execution and any descendant repairs explicitly.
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
        receipt["events"].append({"event": event, "at": datetime.now(timezone.utc).isoformat(), **details})
        save_receipt(receipt_path, receipt)
    if hasattr(adapter, "set_recorder"):
        adapter.set_recorder(record)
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
        repair_result = adapter.repair_and_retarget(plan, repair_authorized)
        if repair_result is not None:
            receipt["repair_result"] = repair_result
            record("repairs_complete")
        record("relink_intent")
        relinked = adapter.relink(plan)
        if relinked is not None:
            receipt["relink_result"] = relinked
            record("relinked")
        verified = adapter.verify(plan)
        if verified is not None:
            receipt["verification"] = verified
        receipt["state"] = "complete"
        receipt["completed_at"] = datetime.now(timezone.utc).isoformat()
        record("verified")
    except Exception as exc:
        receipt["state"] = "interrupted"
        # Do not persist exception text, which may contain credentials.
        try:
            record("interrupted", error_type=type(exc).__name__)
        except Exception:
            raise Interrupted("Transaction interrupted and receipt persistence failed; inspect remote state and backup refs",
                              journal_failed=True) from exc
        raise Interrupted("Transaction interrupted; inspect receipt and remote state before recovery") from exc
    return receipt


def stage_context(rows):
    """Exact PR identities and configured base SHAs for checkpoint comparison."""
    return {p["number"]: (p["headRefName"], p["baseRefName"], p["headRefOid"], p["baseRefOid"])
            for p in rows}


def verified_context(stage, receipt):
    expected = {entry["number"]: entry for entry in stage["after"]}
    verified = receipt.get("verification", {}).get("survivors", [])
    if len(verified) != len(expected) or [p["number"] for p in verified] != list(expected):
        raise Refusal("Stage receipt does not verify every survivor in order")
    previous_head = None
    for row in verified:
        if (not full_sha(row["head"]) or not full_sha(row["base"])
                or (previous_head is not None and row["base"] != previous_head)):
            raise Refusal("Verified survivor refs do not form an exact chain")
        previous_head = row["head"]
    return {p["number"]: (expected[p["number"]]["branch"], expected[p["number"]]["base"],
                         p["head"], p["base"]) for p in verified}


def full_sha(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None


def validate_completed_patch_evidence(stage, result, expected, updated, merge_sha):
    """Require the recorded patch proof for each exact surviving context.

    A saved digest is consistency evidence, not authentication of a journal.
    Actual tree deltas are checked by the adapter before publication or relink.
    """
    proofs = result.get("repair_result")
    if not isinstance(proofs, list) or len(proofs) != len(stage["after"]):
        raise Refusal("Completed stage lacks patch verification for every survivor")
    target = stage["configured_base"]
    for entry, proof in zip(stage["after"], proofs):
        number = entry["number"]
        branch, base, head, base_sha = updated[number]
        if (not isinstance(proof, dict) or type(proof.get("number")) is not int
                or proof.get("number") != number or proof.get("branch") != branch
                or proof.get("base") != base or proof.get("head") != head
                or proof.get("base_sha") != base_sha or proof.get("verified") is not True):
            raise Refusal("Completed stage patch evidence differs from verified survivor context")
        if branch == target:
            # The surviving configured parent receives the selected patch, not
            # a rebase of its original delta. No other survivor gets this exception.
            if proof.get("kind") != "parent receives selected patch" or head != merge_sha:
                raise Refusal("Completed stage lacks the verified merged-parent result")
        else:
            before, after = proof.get("before"), proof.get("after")
            if ("kind" in proof or proof.get("proof") != "exact-tree-delta-sha256-v1"
                    or not isinstance(before, str) or re.fullmatch(r"[0-9a-f]{64}", before) is None
                    or after != before):
                raise Refusal("Completed stage lacks matching exact-tree patch digests")
            # The adapter never rewrites an unrelated branch with an unchanged base.
            if base_sha == expected[number][3] and head != expected[number][2]:
                raise Refusal("Completed stage rewrote a survivor with unchanged base")


def linear_history(rows, tip, base):
    """A nonempty exact first-parent chain from tip back to the captured base."""
    return (isinstance(rows, list) and bool(rows)
            and all(isinstance(row, list) and len(row) == 2
                    and all(full_sha(sha) for sha in row) for row in rows)
            and rows[0][0] == tip and len({row[0] for row in rows}) == len(rows)
            and all(row[0] != base for row in rows)
            and all(row[1] == following for row, following in
                    zip(rows, [row[0] for row in rows[1:]] + [base])))


def validate_merge_history_proof(proof, selected, method, merge_sha):
    """Check the exact-context shape of the recorded first-parent history."""
    base, head = selected["baseRefOid"], selected["headRefOid"]
    if (not isinstance(proof, dict) or proof.get("method") != method
            or proof.get("base") != base or proof.get("head") != head
            or proof.get("merge") != merge_sha or not full_sha(proof.get("tree"))
            or not all(full_sha(sha) for sha in (base, head, merge_sha))
            or merge_sha == base or base == head):
        raise Refusal("Merge history evidence differs from captured merge context")
    rows = proof.get("first_parent_history")
    if (not isinstance(rows, list) or not rows
            or any(not isinstance(row, list) or not row or not all(full_sha(sha) for sha in row)
                   for row in rows)
            or rows[0][0] != merge_sha or len({row[0] for row in rows}) != len(rows)
            or any(row[0] == base for row in rows)):
        raise Refusal("Merge history lacks a complete first-parent chain")
    if method == "merge":
        valid = rows == [[merge_sha, base, head]] and merge_sha != head
    elif method == "squash":
        valid = rows == [[merge_sha, base]]
    elif method == "rebase":
        valid = linear_history(rows, merge_sha, base)
    else:
        valid = False
    if not valid:
        raise Refusal("Merged result history does not preserve the captured base and requested merge method")
    if method == "rebase":
        source = proof.get("source_first_parent_history")
        pairs = proof.get("rebase_tree_pairs")
        if (not linear_history(source, head, base) or len(source) != len(rows)
                or not isinstance(pairs, list) or len(pairs) != len(rows)
                or any(not isinstance(pair, list) or len(pair) != 3
                       or pair[:2] != [old[0], new[0]] or not full_sha(pair[2])
                       for old, new, pair in zip(source, rows, pairs))
                or pairs[0][2] != proof["tree"]
                or any(a[2] == b[2] for a, b in zip(pairs, pairs[1:]))):
            raise Refusal("Rebase history lacks ordered per-commit tree equivalence evidence")


def original_history_trees(repository_path, history):
    """Read original commit headers independently of revision traversal metadata."""
    trees = []
    for row in history:
        result = subprocess.run(["git", "--no-replace-objects", "-C", str(repository_path),
                                 "cat-file", "commit", row[0]], capture_output=True, check=False)
        if result.returncode:
            raise Refusal("Cannot inspect original merge history commit object")
        header = result.stdout.partition(b"\n\n")[0]
        parents = [line[7:] for line in header.splitlines() if line.startswith(b"parent ")]
        if parents != [sha.encode("ascii") for sha in row[1:]]:
            raise Refusal("Merge history traversal differs from original commit parents")
        tree_headers = [line[5:] for line in header.splitlines() if line.startswith(b"tree ")]
        if len(tree_headers) != 1 or re.fullmatch(rb"[0-9a-f]{40}", tree_headers[0]) is None:
            raise Refusal("Cannot prove original commit tree")
        trees.append(tree_headers[0].decode("ascii"))
    return trees


def first_parent_history(repository_path, base, head):
    return [line.split() for line in git_at(
        repository_path, "rev-list", "--first-parent", "--parents", base + ".." + head
    ).splitlines()]


def rebase_source_history(repository_path, base, head):
    """Qualify only a linear, nonempty-change source sequence before publication."""
    if not all(full_sha(sha) for sha in (base, head)):
        raise Refusal("Rebase source requires exact commit SHAs")
    source = first_parent_history(repository_path, base, head)
    if not linear_history(source, head, base):
        raise Refusal("Rebase source is not a linear sequence on the captured base")
    trees = original_history_trees(repository_path, source)
    base_tree = git_at(repository_path, "rev-parse", base + "^{tree}")
    # A provider may drop empty commits during rebase; this implementation
    # cannot safely promise one-to-one preservation of that source sequence.
    if any(a == b for a, b in zip(trees, trees[1:] + [base_tree])):
        raise Refusal("Rebase source contains an empty commit; choose a supported method")
    return source, trees


def verify_merge_history(repository_path, selected, method, merge_sha):
    """Prove real Git tree and merge ancestry, including ordered rebase content."""
    base, head = selected["baseRefOid"], selected["headRefOid"]
    if not all(full_sha(sha) for sha in (base, head, merge_sha)):
        raise Refusal("Merge history requires exact commit SHAs")
    tree = git_at(repository_path, "rev-parse", merge_sha + "^{tree}")
    if tree != git_at(repository_path, "rev-parse", head + "^{tree}"):
        raise Refusal("Merged result tree differs from the selected head")
    git_at(repository_path, "merge-base", "--is-ancestor", base, head)
    history = first_parent_history(repository_path, base, merge_sha)
    proof = {"method": method, "base": base, "head": head, "merge": merge_sha,
             "tree": tree, "first_parent_history": history}
    if method == "rebase":
        source, source_trees = rebase_source_history(repository_path, base, head)
        if not linear_history(history, merge_sha, base):
            raise Refusal("Rebase result is not a linear sequence on the captured base")
        result_trees = original_history_trees(repository_path, history)
        # Both sequences start at the same exact base. Equal ordered complete
        # trees establish the exact content of every individual commit delta.
        if source_trees != result_trees:
            raise Refusal("Rebase changed, dropped, inserted or reordered commit trees")
        proof.update(source_first_parent_history=source,
                     rebase_tree_pairs=[[old[0], new[0], commit_tree]
                                        for old, new, commit_tree in zip(source, history, source_trees)])
    validate_merge_history_proof(proof, selected, method, merge_sha)
    # Revision traversal can be affected by local graft/shallow metadata.
    # Do not retain author information or commit messages in the journal.
    actual_trees = result_trees if method == "rebase" else original_history_trees(repository_path, history)
    if actual_trees[0] != tree:
        raise Refusal("Merge history traversal differs from original commit tree")
    return proof


def recorded_merge_history(plan, selected, events, merge_sha, repairs_index):
    verified = [i for i, e in enumerate(events) if e["event"] == "merge_history_verified"]
    merged = next(i for i, e in enumerate(events) if e["event"] == "merged")
    if len(verified) != 1 or not merged < verified[0] < repairs_index:
        raise Refusal("Receipt lacks unique merge history verification before completed repairs")
    proof = events[verified[0]].get("proof")
    validate_merge_history_proof(proof, selected, plan["merge_method"], merge_sha)
    return proof


def confirmed_merge_journal(events, number):
    """Establish a unique, chronological merge and completed-repair journal."""
    if (not isinstance(events, list) or not events
            or any(not isinstance(event, dict) or not isinstance(event.get("event"), str)
                   for event in events)):
        raise Refusal("Malformed transaction journal")
    stamps = [review_time(event.get("at")) for event in events]
    if any(stamp is None for stamp in stamps) or any(a > b for a, b in zip(stamps, stamps[1:])):
        raise Refusal("Transaction journal lacks chronological timezone-aware events")
    intents = [i for i, e in enumerate(events) if e["event"] == "merge_intent"]
    merges = [i for i, e in enumerate(events) if e["event"] == "merged"]
    repairs = [i for i, e in enumerate(events) if e["event"] == "repairs_complete"]
    if (len(intents) != 1 or len(merges) != 1 or len(repairs) != 1
            or not intents[0] < merges[0] < repairs[0]
            or any(type(events[i].get("number")) is not int or events[i]["number"] != number
                   for i in (intents[0], merges[0]))
            or not full_sha(events[merges[0]].get("sha"))):
        raise Refusal("Receipt lacks a unique confirmed merge and completed repairs")
    return events[merges[0]]["sha"], stamps, repairs[0]


def validate_recorded_merge_gate(plan, selected, events):
    """Revalidate the durable final gate, not just the earlier preflight projection."""
    number = selected["number"]
    intents = [i for i, e in enumerate(events) if e["event"] == "merge_intent"]
    gates = [i for i, e in enumerate(events) if e["event"] == "merge_gate"]
    merges = [i for i, e in enumerate(events) if e["event"] == "merged"]
    if (len(intents) != 1 or len(gates) != 1 or len(merges) != 1
            or not intents[0] < gates[0] < merges[0]):
        raise Refusal("Receipt lacks a unique final merge gate before confirmation")
    event = events[gates[0]]
    evidence = event.get("evidence")
    freshness = plan.get("fresh_context_since")
    if (type(event.get("number")) is not int or event["number"] != number
            or "fresh_context_since" not in event or event["fresh_context_since"] != freshness
            or not isinstance(evidence, dict) or evidence.get("repository") != plan["repository"]):
        raise Refusal("Recorded final merge gate differs from the authorized context")
    validate_pr_identity(evidence, number, selected["headRefName"], selected["headRefOid"],
                         selected["baseRefName"], selected["baseRefOid"], require_ready=True)
    validate_stage_gate(selected, selected, freshness)
    validate_stage_gate(evidence, selected, freshness)
    validate_gate_times(selected, events[intents[0]]["at"])
    validate_gate_times(evidence, event["at"])


def completed_stage_context(plan, stage, result, expected, stack_number, fresh_since=None):
    """Check terminal child evidence before advancing any parent checkpoint."""
    number = stage["number"]
    actual_plan = result.get("plan", {})
    snapshot = actual_plan["remote_snapshot"]
    if (result.get("schema_version") != 1 or result.get("state") != "complete"
            or result.get("merged") != [number] or result.get("pending") != []
            or actual_plan.get("repository") != plan["repository"]
            or actual_plan.get("default_branch") != plan["default_branch"]
            or actual_plan.get("stack_number") != stack_number
            or actual_plan.get("merge_method") != plan["merge_method"]
            or actual_plan.get("selected") != [number] or actual_plan.get("merge_order") != [number]
            or actual_plan.get("before") != stage["before"] or actual_plan.get("after") != stage["after"]
            or len(snapshot) != len(expected) or stage_context(snapshot) != expected):
        raise Refusal("Completed stage receipt does not prove authorized topology")
    if actual_plan.get("fresh_context_since") != fresh_since:
        raise Refusal("Completed stage receipt lacks the expected freshness boundary")
    selected = next(p for p in snapshot if p["number"] == number)
    if fresh_since is None:
        validate_merge_gate(selected, expected[number][2], expected[number][3])
    else:
        require_fresh_context(selected, fresh_since)
    events = result["events"]
    merge_sha, stamps, repairs_index = confirmed_merge_journal(events, number)
    validate_recorded_merge_gate(actual_plan, selected, events)
    recorded_merge_history(actual_plan, selected, events, merge_sha, repairs_index)
    verification = result["verification"]
    sha = verification.get("merge_sha")
    terminal = [i for i, e in enumerate(events) if e["event"] in {"verified", "recovery_verified"}]
    if (terminal != [len(events) - 1] or repairs_index >= terminal[0]
            or sha != merge_sha or verification.get("selected") != [number]):
        raise Refusal("Completed stage lacks unique terminal merge verification")
    completed = review_time(result.get("completed_at"))
    if completed is None or not stamps[-2] <= completed <= stamps[-1]:
        raise Refusal("Completed stage lacks a consistent time boundary for fresh checks")
    # The terminal verification event is sampled after completed_at by the
    # ordinary writer. A check/review in that gap is not proven fresh.
    boundary = stamps[-1].astimezone(timezone.utc).isoformat()
    updated = verified_context(stage, result)
    validate_completed_patch_evidence(stage, result, expected, updated, sha)
    # The selected merge must be reflected in the configured target's resulting
    # ref, even when the target is an interior survivor rather than the trunk.
    target = stage["configured_base"]
    if target == plan["default_branch"]:
        if updated and next(iter(updated.values()))[3] != sha:
            raise Refusal("Verified trunk base differs from the selected merge")
    elif not any(context[0] == target and context[2] == sha for context in updated.values()):
        raise Refusal("Verified interior base differs from the selected merge")
    # A terminal child must contain the independent final ref/queue evidence.
    # Older receipts or inconsistent saved observations require manual
    # inspection rather than advancing the parent to another mutation.
    ref_pairs = [(expected[number][0], expected[number][2]), (target, sha)]
    for branch, base, head, base_sha in updated.values():
        ref_pairs.extend([(branch, head), (base, base_sha)])
    final_refs = {}
    for name, tip in ref_pairs:
        if name in final_refs and final_refs[name] != tip:
            raise Refusal("Completed stage contains conflicting final branch identities")
        final_refs[name] = tip
    if (verification.get("branch_ref_verification") != final_refs
            or any(row.get("queue") != {"mergeQueueEntry": None, "autoMergeRequest": None}
                   for row in verification["survivors"])):
        raise Refusal("Completed stage lacks consistent final ref and queue verification")
    relink = result["relink_result"]
    next_stack = relink.get("stack_number")
    if (len(updated) > 1 and (relink.get("relinked") is not True
                              or type(next_stack) is not int or next_stack < 1)
            or len(updated) <= 1 and (relink.get("relinked") is not False or next_stack is not None)):
        raise Refusal("Completed stage lacks verified final grouping")
    return updated, next_stack, boundary


def staged_resume_checkpoint(plan, stages, receipt_path, observed_receipt=None):
    """Reconstruct a checkpoint, including one durable child not yet recorded by its parent.

    Read-only: the caller must authorize resume before persisting reconciliation.
    Any uncertain, invalid, out-of-order or missing journal remains a hard stop.
    """
    receipt_path = Path(receipt_path)
    if observed_receipt is None:
        with receipt_path.open(encoding="utf-8") as stream:
            receipt = json.load(stream)
    else:
        receipt = deepcopy(observed_receipt)
    if (receipt.get("schema_version") != 1 or receipt.get("operation") != "stack.staged_merge"
            or receipt.get("plan") != plan or stages != plan.get("stages")
            or plan["merge_order"] != plan["selected"]):
        raise Refusal("Staged receipt does not match the authorized plan")
    if receipt.get("state") not in {"interrupted", "complete", "checkpoint", "preflight", "resuming"}:
        raise Refusal("Transaction is not at a resumable checkpoint")
    count = len(receipt["merged"])
    if (count > len(stages) or receipt["merged"] != plan["selected"][:count]
            or receipt["pending"] != plan["selected"][count:]
            or (receipt["state"] == "complete" and receipt["pending"])):
        raise Refusal("Recorded merges differ from the requested selection")
    expected = stage_context(plan["remote_snapshot"])
    if len(expected) != len(plan["before"]) or len(plan["remote_snapshot"]) != len(expected):
        raise Refusal("Parent receipt lacks unique branch identities")
    allowed_children = {f"{receipt_path.stem}.stage-{index:03d}.json"
                        for index in range(1, len(stages) + 1)}
    if any(path.name.startswith(f"{receipt_path.stem}.stage-") and path.name.endswith(".json")
           and path.name not in allowed_children for path in receipt_path.parent.iterdir()):
        raise Refusal("Unexpected child journal outside the requested selection")
    fresh_since = {}
    stack_number = plan["stack_number"]
    recorded_count = count
    for index, stage in enumerate(stages, 1):
        number = stage["number"]
        stage_path = receipt_path.with_name(f"{receipt_path.stem}.stage-{index:03d}.json")
        checkpoint = next((entry for entry in reversed(receipt.get("stages", []))
                           if entry.get("number") == number), {})
        orphan = index == recorded_count + 1 and index > count and stage_path.exists()
        if index > count:
            if stage_path.exists():
                # Only one next child can have finished before the parent's
                # atomic checkpoint write. The last durable parent entry must
                # already authorize that exact stage's execution.
                if (not orphan or not receipt.get("stages") or checkpoint is not receipt["stages"][-1]
                        or checkpoint.get("state") != "executing"
                        or checkpoint.get("receipt_unreadable") or checkpoint.get("receipt_persistence_failed")):
                    raise Refusal("Unexpected stage receipt; inspect partial operation before resuming")
            else:
                if (checkpoint.get("state") in {"executing", "complete"}
                        or checkpoint.get("execution_started")
                        or (checkpoint.get("state") == "interrupted" and checkpoint.get("execution_started") is not False)
                        or checkpoint.get("receipt_unreadable") or checkpoint.get("receipt_persistence_failed")):
                    raise Refusal("Stage journal may be missing; inspect remote state before resuming")
                continue
        if not stage_path.exists():
            raise Refusal("Completed stage receipt is missing")
        try:
            with stage_path.open(encoding="utf-8") as stream:
                result = json.load(stream)
            updated, stack_number, boundary = completed_stage_context(plan, stage, result, expected, stack_number, fresh_since.get(number))
        except (OSError, ValueError, AttributeError, KeyError, TypeError) as exc:
            raise Refusal("Invalid completed stage journal; inspect before resuming") from exc
        for n, context in updated.items():
            if expected[n] != context:
                fresh_since[n] = boundary
        expected = updated
        if orphan:
            # Copy only terminal, validated child evidence; never execute or
            # re-merge this stage. The caller persists before continuing.
            count += 1
            receipt["merged"].append(number)
            receipt["pending"].remove(number)
            checkpoint["state"] = "complete"
            checkpoint["verified_survivors"] = result["verification"]["survivors"]
            checkpoint["reconciled_from_child"] = True
            receipt["verified_stack_number"] = stack_number
            receipt["state"] = "checkpoint"
    return receipt, count, expected, fresh_since, stack_number


def run_staged_transaction(plan, capture_stage, adapter_factory, receipt_path,
                           authorized=False, repair_authorized=False, resume=False):
    """Execute only planned layers, re-reading exact survivor context after each stage.

    An interrupted stage never triggers another mutation. A later stage with outdated
    approval or CI stops before the next unstack and leaves a durable receipt.
    """
    if not authorized:
        raise Refusal("Explicit transaction authorization required")
    if plan.get("refusals"):
        raise Refusal("Preflight contains unresolved refusals")
    stages = selection_stages(plan["default_branch"], plan["before"], plan["selected"])
    if stages != plan.get("stages") or plan["merge_order"] != plan["selected"]:
        raise Refusal("Stage topology differs from the preflight plan")
    if any(s["possible_repairs"] for s in stages) and not repair_authorized:
        raise Refusal("Explicit branch repair authorization required")
    receipt_path = Path(receipt_path)
    if resume:
        receipt, completed, expected, fresh_since, stack_number = staged_resume_checkpoint(plan, stages, receipt_path)
        if receipt["state"] == "complete":
            if receipt["pending"]:
                raise Refusal("Complete receipt still has pending selections")
            return receipt
        receipt["state"] = "resuming"
        save_receipt(receipt_path, receipt)
    else:
        receipt = {"schema_version": 1, "operation": "stack.staged_merge", "plan": plan,
                   "merged": [], "pending": list(plan["selected"]), "stages": [], "state": "preflight"}
        save_receipt(receipt_path, receipt, create=True)
        expected = stage_context(plan["remote_snapshot"])
        fresh_since = {}
        stack_number = plan["stack_number"]
        completed = 0
    for index, stage in enumerate(stages, 1):
        if index <= completed:
            continue
        number = stage["number"]
        stage_path = receipt_path.with_name(f"{receipt_path.stem}.stage-{index:03d}.json")
        checkpoint = {"number": number, "receipt": str(stage_path), "state": "checking",
                      "execution_started": False}
        receipt["stages"].append(checkpoint)
        save_receipt(receipt_path, receipt)
        started_stage = False
        try:
            if stage_path.exists():
                raise Refusal("Stage receipt already exists; inspect existing transaction")
            fresh = capture_stage(number, stack_number)
            if (fresh["repository"] != plan["repository"] or fresh["default_branch"] != plan["default_branch"]
                    or fresh["merge_method"] != plan["merge_method"] or fresh.get("stack_number") != stack_number
                    or fresh["selected"] != [number] or fresh["merge_order"] != [number]
                    or fresh["before"] != stage["before"] or fresh["after"] != stage["after"]):
                raise Refusal("Fresh stage topology differs from preflight")
            observed = stage_context(fresh["remote_snapshot"])
            if observed != expected:
                raise Refusal("Stage refs differ from verified checkpoint")
            if fresh.get("refusals"):
                raise Refusal("Fresh stage has unresolved checks or review gates")
            if number in fresh_since:
                remote = next(p for p in fresh["remote_snapshot"] if p["number"] == number)
                require_fresh_context(remote, fresh_since[number])
                fresh["fresh_context_since"] = fresh_since[number]
            checkpoint["state"] = "executing"
            checkpoint["execution_started"] = True
            save_receipt(receipt_path, receipt)
            started_stage = True
            result = run_transaction(fresh, adapter_factory(index, fresh), stage_path,
                                     authorized=True, repair_authorized=repair_authorized)
            if result["merged"] != [number] or result["state"] != "complete":
                raise Refusal("Stage did not complete exactly the selected merge")
            updated, next_stack, boundary = completed_stage_context(plan, stage, result, expected, stack_number, fresh_since.get(number))
            receipt["merged"].append(number)
            receipt["pending"].remove(number)
            checkpoint["state"] = "complete"
            for n, context in updated.items():
                if expected[n] != context:
                    fresh_since[n] = boundary
            expected = updated
            stack_number = next_stack
            checkpoint["verified_survivors"] = result["verification"]["survivors"]
            receipt["verified_stack_number"] = stack_number
            receipt["state"] = "checkpoint"
            save_receipt(receipt_path, receipt)
        except Exception as exc:
            if started_stage and stage_path.exists():
                try:
                    with stage_path.open(encoding="utf-8") as stream:
                        partial = json.load(stream)
                    if partial.get("merged") == [number] and number in receipt["pending"]:
                        receipt["merged"].append(number)
                        receipt["pending"].remove(number)
                except (OSError, ValueError):
                    checkpoint["receipt_unreadable"] = True
            checkpoint["state"] = "interrupted"
            checkpoint["error_type"] = type(exc).__name__
            receipt["state"] = "interrupted"
            journal_failed = getattr(exc, "journal_failed", False)
            if journal_failed:
                checkpoint["receipt_persistence_failed"] = True
            try:
                save_receipt(receipt_path, receipt)
            except Exception:
                journal_failed = True
            message = ("Staged transaction stopped and receipt persistence failed; inspect remote state and backup refs"
                       if journal_failed else "Staged transaction stopped; inspect receipts and re-plan explicitly")
            raise Interrupted(message, journal_failed=journal_failed) from exc
    receipt["state"] = "complete"
    save_receipt(receipt_path, receipt)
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
        # Local Git settings must not move other branches or publish tags.
        "rebase_command": ["git", "rebase", "--no-update-refs", "--onto", new_base, old_base],
        "push_command": ["git", "push", "--no-follow-tags", "--force-with-lease=refs/heads/" + branch + ":" + old_head,
                         "origin", "<verified-repair-head>:refs/heads/" + branch],
        "requires": ["explicit repair authorization", "clean worktree",
                     "verify patch identity before push"],
    }


def git_at(repository, *args):
    """Run Git against original objects without exposing remote URLs on failure."""
    try:
        result = subprocess.run(["git", "--no-replace-objects", "-C", str(repository), *args], capture_output=True,
                                text=True, check=False)
    except (FileNotFoundError, PermissionError) as exc:
        raise MissingPrerequisite("Required executable git is unavailable") from exc
    if result.returncode:
        raise Refusal(f"Git {args[0]} failed; inspect the repository before continuing")
    return result.stdout.strip()


def worktree_inventory(repository, git=git_at):
    """Read every registered worktree, preserving even whitespace in its path."""
    raw = git(repository, "worktree", "list", "--porcelain", "-z")
    worktrees = []
    for block in raw.split("\0\0"):
        if not block:
            continue
        fields = {}
        for line in block.split("\0"):
            if not line:
                continue
            key, _, value = line.partition(" ")
            if key in fields:
                raise Refusal("Duplicate worktree metadata field")
            fields[key] = value
        if "worktree" not in fields:
            raise Refusal("Incomplete worktree metadata")
        entry = {"path": fields["worktree"], "head": fields.get("HEAD"),
                 "branch": fields.get("branch"), "bare": "bare" in fields,
                 "prunable": "prunable" in fields, "locked": "locked" in fields,
                 "current": Path(fields["worktree"]).resolve() == Path(repository).resolve(),
                 "dirty": None}
        if not entry["bare"] and not entry["prunable"]:
            try:
                status = git(entry["path"], "--no-optional-locks", "status",
                             "--porcelain=v1", "--untracked-files=all")
                entry["dirty"] = bool(status)
            except Refusal:
                # A missing or unreadable worktree must not be treated as clean.
                pass
        worktrees.append(entry)
    if not worktrees or not any(w["current"] for w in worktrees):
        raise Refusal("Current worktree missing from worktree inventory")
    return worktrees


def worktree_refusals(worktrees, affected, trunk, rewrites=True):
    """Keep rewrites away from contributor worktrees and refuse dirty affected bases.

    Verification rewrites nothing, so it may run from a checked-out stack branch.
    """
    refs = {"refs/heads/" + name for name in affected}
    refusals = []
    for w in worktrees:
        affected_branch = w["branch"] in refs
        if not (w["current"] or affected_branch):
            continue
        if w["dirty"] is not False:
            refusals.append("Current or affected worktree is dirty or cannot be inspected")
        if rewrites and affected_branch and w["branch"] != "refs/heads/" + trunk:
            refusals.append("Affected non-trunk branch is checked out in a worktree")
    return list(dict.fromkeys(refusals))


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
                  backup_ref, authorized=False, on_push_intent=None, on_push_confirmed=None,
                  fence=None, publication_repository=None):
    """Repair one descendant in a disposable worktree and push with an exact lease.

    The caller owns the transaction receipt, topology and review revalidation.
    A failed comparison or push leaves the backup ref available.
    """
    if not authorized:
        raise Refusal("Explicit branch repair authorization required")
    if not publication_repository:
        raise Refusal("Repository identity is required for the publication fence")
    require_publication_fence(fence, publication_repository)
    # A fence for one repository must never authorize an origin for another.
    check_origin(repository, publication_repository)
    if branch in {"main", "master"} or branch == new_base_branch:
        raise Refusal("Refusing to rewrite trunk or replacement base")
    remote_head = remote_branch_head(repository, branch)
    proposal = repair_plan(branch, old_base, old_head, new_base, remote_head, backup_ref)
    git_at(repository, "check-ref-format", backup_ref)
    if remote_branch_head(repository, new_base_branch) != new_base:
        raise Refusal("Replacement base changed")
    worktrees = worktree_inventory(repository)
    # The base may itself be a surviving branch; keep its worktree untouched too.
    refusals = worktree_refusals(worktrees, {branch, new_base_branch}, new_base_branch)
    if refusals:
        raise Refusal("; ".join(refusals))
    git_at(repository, "merge-base", "--is-ancestor", old_base, old_head)
    git_at(repository, "cat-file", "-e", new_base + "^{commit}")
    ensure_backup_ref(repository, backup_ref, old_head)
    with tempfile.TemporaryDirectory(prefix="howdy-stack-repair-") as directory:
        worktree = Path(directory) / "checkout"
        git_at(repository, "worktree", "add", "--detach", str(worktree), old_head)
        try:
            git_at(worktree, *proposal["rebase_command"][1:])
            result_head = git_at(worktree, "rev-parse", "HEAD")
            verification = verify_surviving_patch(old_base, old_head, new_base,
                                                  result_head, worktree)
            # Worktree-specific Git configuration may differ from the caller's.
            check_origin(worktree, publication_repository)
            if (remote_branch_head(worktree, branch) != old_head
                    or remote_branch_head(worktree, new_base_branch) != new_base):
                raise Refusal("Remote head or replacement base changed during repair")
            if on_push_intent is not None:
                on_push_intent(result_head)
            # Journal persistence is a publication boundary, not a lock.
            check_origin(worktree, publication_repository)
            if (remote_branch_head(worktree, branch) != old_head
                    or remote_branch_head(worktree, new_base_branch) != new_base):
                raise Refusal("Remote head or replacement base changed after repair intent")
            refusals = worktree_refusals(worktree_inventory(repository),
                                         {branch, new_base_branch}, new_base_branch)
            if refusals:
                raise Refusal("; ".join(refusals))
            if (not full_sha(result_head)
                    or git_at(worktree, "rev-parse", "HEAD") != result_head
                    or git_at(worktree, "--no-optional-locks", "status",
                              "--porcelain=v1", "--untracked-files=all")):
                raise Refusal("Verified detached repair checkout changed after intent")
            # Never publish mutable HEAD, even if it moves during the push.
            push = [*proposal["push_command"][1:-1],
                    result_head + ":refs/heads/" + branch]
            check_origin(worktree, publication_repository)
            require_publication_fence(fence, publication_repository)
            git_at(worktree, *push)
            if on_push_confirmed is not None:
                on_push_confirmed(result_head)
            check_origin(worktree, publication_repository)
            if (remote_branch_head(worktree, branch) != result_head
                    or remote_branch_head(worktree, new_base_branch) != new_base):
                raise Refusal("Remote branch or replacement base differs after guarded push")
            return {**verification, "backup_ref": backup_ref, "head": result_head}
        finally:
            # Remove only the disposable worktree created by this invocation.
            git_at(repository, "worktree", "remove", "--force", str(worktree))


def ensure_backup_ref(repository, ref, sha):
    """Create a durable ref once, or verify the transaction's existing backup."""
    git_at(repository, "check-ref-format", ref)
    if not ref.startswith("refs/howdy/backups/"):
        raise Refusal("Invalid transaction backup namespace")
    existing = git_at(repository, "for-each-ref", "--format=%(refname) %(objectname)", ref)
    if existing:
        if existing != f"{ref} {sha}":
            raise Refusal("Backup ref already exists with different content")
    else:
        git_at(repository, "update-ref", ref, sha, "0" * 40)


def fetch_exact(repository, branch, expected_head):
    if remote_branch_head(repository, branch) != expected_head:
        raise Refusal(f"Branch {branch} changed before fetch")
    git_at(repository, "fetch", "--no-tags", "origin", "refs/heads/" + branch)
    if git_at(repository, "rev-parse", "FETCH_HEAD") != expected_head:
        raise Refusal(f"Fetched branch {branch} differs from captured head")
    git_at(repository, "cat-file", "-e", expected_head + "^{commit}")
    return expected_head


def check_origin(repository_path, repository):
    """Require the fetch and push origins to identify the inspected GitHub repository."""
    expected = {
        f"https://github.com/{repository}".casefold(),
        f"git@github.com:{repository}".casefold(),
        f"ssh://git@github.com/{repository}".casefold(),
    }
    for args in (("remote", "get-url", "--all", "origin"),
                 ("remote", "get-url", "--push", "--all", "origin")):
        values = git_at(repository_path, *args).splitlines()
        if not values:
            raise Refusal("Git origin has no configured destination")
        for url in values:
            value = url.casefold().rstrip("/")
            if value.endswith(".git"):
                value = value[:-4]
            if value not in expected:
                raise Refusal("Git origin has a destination outside the inspected GitHub repository")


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


def recovery_plan(receipt, receipt_path=None):
    """Describe recorded progress without performing any recovery mutations."""
    if receipt.get("schema_version") != 1:
        raise Refusal("Unsupported receipt schema")
    plan = receipt.get("plan", {})
    repository = plan.get("repository")
    events = receipt.get("events", [])
    merged = receipt.get("merged", [])
    unresolved = [e["number"] for e in events if e.get("event") == "merge_intent"
                  and e.get("number") not in merged]
    inspections = []
    if repository:
        for entry in plan.get("before", []):
            inspections.append(["gh", "pr", "view", str(entry["number"]), "--repo", repository,
                                "--json", "number,state,headRefOid,baseRefOid,baseRefName,mergeCommit"])
    backups = {e["number"]: e["ref"] for e in events if e.get("event") == "backup_created"}
    branches = {e["number"]: e["branch"] for e in plan.get("before", [])}
    restore = []
    repair_evidence = {}
    for event in events:
        if event.get("event") in {"repair_push_intent", "repair_push_confirmed", "repair_branch_verified"}:
            repair_evidence[event["number"]] = event
    for number, event in repair_evidence.items():
        if number not in backups or number not in branches:
            continue
        ref = "refs/heads/" + branches[number]
        if branches[number] == plan.get("default_branch"):
            continue
        # A receipt is evidence, not authorization. Never advertise a raw push
        # that would bypass the fence or use whatever `origin` resolves to later.
        # Preserve both sides of the proposed restoration for a future qualified
        # operator/provider to verify, including the original backup object.
        captured = [p for p in plan.get("remote_snapshot", []) if p.get("number") == number]
        original_head = (captured[0].get("headRefOid") if len(captured) == 1
                         and captured[0].get("headRefName") == branches[number] else None)
        if not isinstance(original_head, str) or not re.fullmatch(r"[0-9a-f]{40}", original_head):
            original_head = None
        restore.append({"number": number,
                        "outcome": "unknown" if event["event"] == "repair_push_intent" else "confirmed",
                        "repository": repository,
                        "branch_ref": ref,
                        "backup_ref": backups[number],
                        "expected_backup_head": original_head,
                        "expected_remote_head": event["head"],
                        "command": None,
                        "requires": "No direct push is authorized. Verify the captured repository, every effective "
                                    "fetch/push destination, the backup object and current branch/PR topology; "
                                    "require independent publication fence, branch protections and explicit "
                                    "restore authorization before any exact-lease restoration."})
    repair_results = receipt.get("repair_result", [])
    can_restore_group = (receipt.get("state") == "interrupted" and not merged and not unresolved
                         and any(e.get("event") == "dissolve_intent" for e in events))
    can_relink = (receipt.get("state") == "interrupted" and merged == plan.get("selected")
                  and bool(merged) and len(repair_results) == len(plan.get("after", []))
                  and all(p.get("verified") for p in repair_results))
    if can_relink:
        try:
            merge_sha, _, repairs_index = confirmed_merge_journal(events, merged[0])
            selected = next(pr for pr in plan["remote_snapshot"] if pr["number"] == merged[0])
            validate_recorded_merge_gate(plan, selected, events)
            recorded_merge_history(plan, selected, events, merge_sha, repairs_index)
        except (Refusal, KeyError, TypeError, StopIteration):
            can_relink = False
    commands = []
    evidence = []
    unknown = []
    reconciliation = []
    resume_refusal = None
    backup_refs = list(dict.fromkeys([*receipt.get("backup_refs", []), *backups.values()]))
    merged = list(merged)
    if receipt.get("operation") == "stack.staged_merge":
        # Derive child paths from the parent path, never follow paths supplied by a receipt.
        selected = plan.get("selected", [])
        checkpoints = {entry["number"]: entry for entry in receipt.get("stages", [])}
        for index, number in enumerate(selected, 1):
            path = (Path(receipt_path).with_name(f"{Path(receipt_path).stem}.stage-{index:03d}.json")
                    if receipt_path is not None else None)
            checkpoint = checkpoints.get(number, {})
            if path is None or not path.exists():
                if (number in merged or checkpoint.get("state") in {"complete", "executing"}
                        or checkpoint.get("execution_started")
                        or (checkpoint.get("state") == "interrupted" and checkpoint.get("execution_started") is not False)
                        or checkpoint.get("receipt_unreadable") or checkpoint.get("receipt_persistence_failed")):
                    unknown.append(number)
                    evidence.append({"number": number, "state": "missing or unreadable stage evidence"})
                continue
            try:
                with path.open(encoding="utf-8") as stream:
                    stage = json.load(stream)
                child_plan = stage["plan"]
                if (stage.get("schema_version") != 1 or stage.get("operation") == "stack.staged_merge"
                        or child_plan.get("repository") != repository or child_plan.get("selected") != [number]):
                    raise ValueError("Mismatched child receipt")
                child = recovery_plan(stage, path)
            except (OSError, ValueError, KeyError, TypeError, Refusal):
                unknown.append(number)
                evidence.append({"number": number, "receipt": str(path), "state": "invalid stage evidence"})
                continue
            merged.extend(n for n in child["already_merged"] if n not in merged)
            unresolved.extend(n for n in child["unconfirmed_merge_intents"] if n not in unresolved)
            backup_refs.extend(ref for ref in child["backup_refs"] if ref not in backup_refs)
            restore.extend(child["restore_candidates"])
            commands.extend(child["recovery_candidates"])
            evidence.append({"number": number, "receipt": str(path), "state": stage.get("state"),
                             "already_merged": child["already_merged"],
                             "unconfirmed_merge_intents": child["unconfirmed_merge_intents"],
                             "restore_candidates": child["restore_candidates"]})
            if stage.get("state") != "complete" or number not in receipt.get("merged", []):
                unknown.append(number)
        if (receipt_path is not None and receipt.get("pending") and not unresolved
                and receipt.get("state") in {"interrupted", "checkpoint", "preflight", "resuming"}):
            try:
                stages = selection_stages(plan["default_branch"], plan["before"], selected)
                recovered, _, _, _, _ = staged_resume_checkpoint(
                    plan, stages, receipt_path, observed_receipt=receipt)
                reconciliation = [n for n in recovered["merged"] if n not in receipt.get("merged", [])]
                unknown = [n for n in unknown if n not in reconciliation]
                if not unknown:
                    commands.append(["bin/github", "stack", "recover", str(receipt_path), "--resume",
                                     "--yes", "--repair-branches"])
            except (OSError, ValueError, AttributeError, KeyError, TypeError, Refusal):
                resume_refusal = "Parent and child journals do not prove a resumable checkpoint; inspect before proceeding."
    elif receipt_path is not None and (can_relink or can_restore_group):
        commands.append(["bin/github", "stack", "recover", str(receipt_path), "--relink", "--yes"])
    return {"schema_version": 1, "dry_run": True, "already_merged": merged,
            "unconfirmed_merge_intents": unresolved,
            "unknown_stage_outcomes": unknown,
            "parent_checkpoint_reconciliation": reconciliation,
            "resume_refusal": resume_refusal,
            "backup_refs": backup_refs,
            "pending": [n for n in receipt.get("pending", []) if n not in merged],
            "inspection_commands": inspections, "restore_candidates": restore,
            "recovery_candidates": commands, "stage_receipts": receipt.get("stages", []),
            "stage_evidence": evidence,
            "warning": "Published merges cannot be automatically undone. Re-read all refs, checks and reviews before recovery. Live mutation requires an independent publication fence.",
            "receipt": receipt}


def exact_tree_delta(base, head, cwd=None):
    """Return canonical path/mode/old-object/new-object records of a committed delta."""
    for sha in (base, head):
        if not isinstance(sha, str) or len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
            raise Refusal("Patch comparison requires full commit SHAs")
    # Patch-id deliberately ignores hunk positions, so an edit to a repeated
    # block can have the same identity even if it changed the wrong occurrence.
    # Raw tree deltas bind each path to its exact before/after object and mode.
    output = subprocess.run(["git", "--no-replace-objects", "diff-tree", "--no-commit-id",
                             "-r", "--raw", "-z", "--no-abbrev", "--no-renames",
                             "--no-relative", "--no-ext-diff", "--no-textconv",
                             "--ignore-submodules=none", base, head, "--"],
                            cwd=cwd, capture_output=True, check=True).stdout
    if not output:
        raise Refusal("Cannot verify an empty patch")
    fields = output.split(b"\0")
    if fields[-1] != b"" or (len(fields) - 1) % 2:
        raise Refusal("Unexpected raw tree delta format")
    records = {}
    for metadata, path in zip(fields[0:-1:2], fields[1:-1:2]):
        parts = metadata.split()
        if (len(parts) != 5 or not parts[0].startswith(b":")
                or parts[-1] not in {b"A", b"D", b"M", b"T"} or not path or path in records):
            raise Refusal("Unexpected raw tree delta record")
        records[path] = metadata
    return b"".join(records[path] + b"\0" + path + b"\0" for path in sorted(records))


def verify_surviving_patch(old_base, old_head, new_base, new_head, cwd=None):
    if not all(full_sha(sha) for sha in (old_base, old_head, new_base, new_head)):
        raise Refusal("Patch comparison requires full commit SHAs")
    repository = cwd if cwd is not None else Path.cwd()
    for base, head in ((old_base, old_head), (new_base, new_head)):
        try:
            git_at(repository, "merge-base", "--is-ancestor", base, head)
        except Refusal as exc:
            raise Refusal("Surviving patch lacks verified base ancestry") from exc
    before = exact_tree_delta(old_base, old_head, cwd)
    after = exact_tree_delta(new_base, new_head, cwd)
    if before != after:
        raise Refusal("Surviving patch changed or affected base objects differ; retain backup refs and stop")
    return {"before": hashlib.sha256(before).hexdigest(), "after": hashlib.sha256(after).hexdigest(),
            "proof": "exact-tree-delta-sha256-v1", "verified": True}


def validate_remote(remote, branch, base):
    """Validate the remote identity before accepting a planning snapshot."""
    number = remote.get("number")
    if remote.get("isCrossRepository") is not False:
        raise Refusal(f"PR #{number} comes from another repository or lacks explicit same-repository evidence")
    if remote.get("headRefName") != branch or remote.get("baseRefName") != base:
        raise Refusal(f"PR #{number} differs from local stack metadata")
    for field in ("headRefOid", "baseRefOid"):
        sha = remote.get(field, "")
        if not isinstance(sha, str) or len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
            raise Refusal(f"PR #{number} lacks a valid {field}")
    if remote.get("state") != "OPEN":
        raise Refusal(f"PR #{number} is not open")


def user_identity(user):
    """GitHub's stable node ID and case-folded login; no inferred identity."""
    if not isinstance(user, dict):
        return None
    login, node_id = user.get("login"), user.get("id")
    if (not isinstance(login, str) or not login or login != login.strip()
            or not isinstance(node_id, str) or not node_id or node_id != node_id.strip()):
        return None
    return login.casefold(), node_id


def latest_exact_approval(reviews, author, head, contributors):
    """Require trusted approval from neither the PR opener nor a commit contributor."""
    opener = user_identity(author)
    if opener is None:
        return False
    excluded_logins = {login for login, _ in contributors} | {opener[0]}
    excluded_ids = {node_id for _, node_id in contributors} | {opener[1]}
    latest, active = {}, {}
    trusted = {"OWNER", "MEMBER", "COLLABORATOR"}

    def observe(records, actor, review, stamp):
        previous = records.get(actor[1])
        if previous is not None:
            prior_actor, prior_review, prior_stamp, ambiguous = previous
            if stamp < prior_stamp:
                return
            if stamp == prior_stamp:
                ambiguous = ambiguous or actor != prior_actor or any(
                    review.get(key) != prior_review.get(key)
                    for key in ("state", "commit_id", "author_association"))
                records[actor[1]] = actor, review, stamp, ambiguous
                return
        records[actor[1]] = actor, review, stamp, False

    for review in reviews:
        if review.get("state") not in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
            continue
        actor = user_identity(review.get("user"))
        if actor is None:
            if review.get("author_association") in trusted:
                return False
            continue
        stamp = review_time(review.get("submitted_at"))
        if stamp is None:
            return False
        observe(latest, actor, review, stamp)
        # Dismissal changes a particular review's state; a different dismissed
        # review must not erase an outstanding trusted changes request. Only a
        # later trusted, non-dismissed approval can supersede that objection.
        if review.get("state") != "DISMISSED" and review.get("author_association") in trusted:
            observe(active, actor, review, stamp)
    if any(ambiguous for records in (latest, active) for _, _, _, ambiguous in records.values()):
        return False  # same latest observed instant, conflicting decisions
    if any(review["state"] == "CHANGES_REQUESTED" for _, review, _, _ in active.values()):
        return False
    return any(actor[0] not in excluded_logins and actor[1] not in excluded_ids
               and review["state"] == "APPROVED"
               and review.get("commit_id") == head
               and review.get("author_association") in trusted
               for actor, review, _, _ in latest.values())


def body_has_hold(body):
    """Recognize explicit, documented body-line holds, not arbitrary prose.

    Treat Markdown headings, lists, task markers, emphasis and safety icons
    as presentation. Ordinary quotes and code examples are not directives,
    but a GitHub alert may contain an explicit hold.
    """
    fence = None
    alert = False
    for line in body.splitlines():
        quote = re.match(r"^ {0,3}>[ \t]?(.*)$", line)
        if alert:
            if quote:
                line = quote.group(1)
            else:
                # An alert's code block cannot hide a later unquoted hold.
                alert = False
                fence = None
        elif fence is None and quote:
            alert = bool(re.fullmatch(r"\[!(?:NOTE|TIP|IMPORTANT|WARNING|CAUTION)\][ \t]*",
                                      quote.group(1), re.IGNORECASE))
            continue

        # As on GitHub, backtick fence info cannot contain a backtick and a
        # closing fence cannot contain a language name or other text.
        delimiter = re.match(r"^ {0,3}(`{3,}(?=[^`]*$)|~{3,})(.*)$", line)
        if delimiter:
            marker = delimiter.group(1)
            if fence is None:
                fence = marker
            elif (marker[0] == fence[0] and len(marker) >= len(fence)
                  and not delimiter.group(2).strip()):
                fence = None
            continue
        if fence or line.startswith(("    ", "\t")):
            continue

        # Strip one heading/list/task prefix and optional warning icon.
        marker = re.sub(r"^ {0,3}(?:#{1,6}[ \t]+)?"
                        r"(?:(?:[-*+]|[0-9]{1,9}[.)])[ \t]+(?:\[[ xX]\][ \t]+)?)?",
                        "", line)
        marker = re.sub(r"^[*_]*(?:(?:⛔|🚫|⚠)\ufe0f?[ \t]*)?[*_\[]*", "", marker).casefold()
        hold = r"(?:merge[- ]hold|hold|held|on[- ]hold)"
        directive = (r"(?:please,?[ \t]+[*_]*)?do[- ]not[- ]merge\b"
                     r"|(?:this |the )?(?:pr|pull request) is on[- ]hold\b"
                     r"|(?:status[*_]*[ \t]*:[ \t]*[*_]*[ \t]*)?" + hold
                     + r"(?=[ \t]*(?:[:\]*_.!–—-]|$))")
        # Emphasis may surround any words. Also test the original text because
        # closing emphasis can be what ends a marker, as in "**HOLD** wait".
        if any(re.match(directive, text) for text in (marker, re.sub(r"[*_]+", "", marker))):
            return True
    return False


def validate_hold_metadata(remote):
    """Never infer an absent or malformed hold field to mean no hold."""
    labels = remote.get("labels")
    if (not isinstance(remote.get("title"), str)
            or not isinstance(labels, list)
            or any(not isinstance(label, dict)
                   or not isinstance(label.get("name"), str)
                   or not label["name"].strip() for label in labels)
            or type(remote.get("body_hold")) is not bool):
        raise Refusal("Incomplete PR hold metadata; unable to establish hold state")


def capture_body_hold(remote):
    """Retain only the hold decision, never raw PR prose in plans or receipts."""
    body = remote.pop("body", None)
    if not isinstance(body, str):
        raise Refusal("Unable to establish PR body hold state")
    remote["body_hold"] = body_has_hold(body)
    validate_hold_metadata(remote)
    return remote


def has_hold(remote):
    validate_hold_metadata(remote)
    labels = {label["name"].casefold().replace("_", "-").replace(" ", "-")
              for label in remote["labels"]}
    title = remote["title"].casefold()
    words = title.replace("-", " ").replace("_", " ")
    # A leading "HOLD:" or "[held]" is a marker; "Hold the scroll position" is not.
    return (remote["body_hold"] is True
            or bool(labels & {"hold", "held", "on-hold", "do-not-merge", "blocked", "merge-hold"})
            or "do not merge" in words
            or re.search(r"\bon hold\b", words) is not None
            or re.match(r"[^\w]*(?:hold|held)\s*(?:[^\w\s]|$)", title) is not None)


def validate_merge_gate(remote, expected_head, expected_base):
    """Check snapshot freshness and explicit approval before any merge adapter runs."""
    if remote.get("headRefOid") != expected_head or remote.get("baseRefOid") != expected_base:
        raise Refusal("Remote head or base changed")
    if remote.get("isCrossRepository") is not False:
        raise Refusal("PR lacks explicit same-repository evidence")
    if (remote.get("isDraft") is not False or remote.get("state") != "OPEN"
            or remote.get("reviewDecision") != "APPROVED"):
        raise Refusal("PR is not open, ready and approved")
    if remote.get("queue") != {"mergeQueueEntry": None, "autoMergeRequest": None}:
        raise Refusal("PR queue or auto-merge state is active or unknown")
    validate_review_evidence(remote)
    if not latest_exact_approval(remote.get("reviews") or [],
                                 remote.get("author"),
                                 expected_head, contributor_identities(remote)):
        raise Refusal("No independent noncontributor approval on the exact head")
    if has_hold(remote):
        raise Refusal("PR has an explicit hold marker")
    checks = remote.get("statusCheckRollup") or []
    if not checks:
        raise CheckFailure("Checks are missing")
    if not isinstance(checks, list):
        raise CheckFailure("Check rollup has an invalid shape")
    blocking = []
    for check in checks:
        if not isinstance(check, dict):
            blocking.append("malformed check")
            continue
        kind = check.get("__typename")
        if kind == "CheckRun":
            passed = (check.get("status") == "COMPLETED"
                      and check.get("conclusion") == "SUCCESS" and "state" not in check)
            detail = f"{check.get('status') or 'UNKNOWN'}/{check.get('conclusion') or 'UNKNOWN'}"
        elif kind == "StatusContext":
            passed = (check.get("state") == "SUCCESS"
                      and "conclusion" not in check and "status" not in check)
            detail = check.get("state") or "UNKNOWN"
        else:
            passed, detail = False, "UNKNOWN CHECK TYPE"
        if not passed:
            blocking.append(f"{check.get('name') or check.get('context') or 'unnamed check'}: {detail}")
    if blocking:
        raise CheckFailure("Checks are not successful: " + "; ".join(blocking))
    validate_check_evidence(remote)
    if remote.get("mergeStateStatus") != "CLEAN" or remote.get("mergeable") != "MERGEABLE":
        raise Refusal("PR is not cleanly mergeable")


def at_or_after(value, boundary):
    observed, cutoff = review_time(value), review_time(boundary)
    return observed is not None and cutoff is not None and observed >= cutoff


def strictly_after(value, boundary):
    observed, cutoff = review_time(value), review_time(boundary)
    return observed is not None and cutoff is not None and observed > cutoff


def require_fresh_context(remote, boundary):
    """Require newly completed checks and approval after a changed base/head context."""
    validate_merge_gate(remote, remote["headRefOid"], remote["baseRefOid"])
    reviews = [r for r in remote.get("reviews", []) if strictly_after(r.get("submitted_at"), boundary)]
    if not latest_exact_approval(reviews, remote.get("author"),
                                 remote["headRefOid"], contributor_identities(remote)):
        raise Refusal("Fresh independent noncontributor approval required after stage context changed")
    for check in remote.get("statusCheckRollup", []):
        # Completion after the boundary does not prove that a job was started
        # against the refreshed context. A legacy commit status has only a
        # publication timestamp and cannot prove when its underlying job began.
        started, completed = check.get("startedAt"), check.get("completedAt")
        if (check.get("__typename") != "CheckRun"
                or not strictly_after(started, boundary) or not at_or_after(completed, started)):
            raise Refusal("Fresh checks must start and complete after stage context changed")


def validate_gate_times(remote, observed_at):
    """Successful recorded evidence must already have existed at its observed gate."""
    cutoff = review_time(observed_at)
    if cutoff is None:
        raise Refusal("Merge gate timestamp is missing or invalid")
    for review in remote["reviews"]:
        submitted = review.get("submitted_at")
        if review["state"] == "PENDING" and submitted is None:
            continue
        stamp = review_time(submitted)
        if stamp is None or stamp > cutoff:
            raise Refusal("Review timestamp is not proven at or before the merge gate")
    for check in remote["statusCheckRollup"]:
        started = review_time(check.get("startedAt"))
        if check["__typename"] == "CheckRun":
            completed = review_time(check.get("completedAt"))
            if started is None or completed is None or not started <= completed <= cutoff:
                raise CheckFailure("Check timing is not proven completed before the merge gate")
        elif started is None or started > cutoff:
            raise CheckFailure("Status publication is not proven at or before the merge gate")


def validate_stage_gate(remote, captured, fresh_since=None):
    """Retain the stage's freshness boundary at every later merge gate."""
    if fresh_since is None:
        validate_merge_gate(remote, captured["headRefOid"], captured["baseRefOid"])
    else:
        if remote.get("headRefOid") != captured["headRefOid"] or remote.get("baseRefOid") != captured["baseRefOid"]:
            raise Refusal("Remote head or base changed")
        require_fresh_context(remote, fresh_since)


def open_pr_inventory(repository, run=command):
    """Read every open PR, including head repository identity for shared branches."""
    rows = run("gh", "api", "--paginate",
               f"repos/{repository}/pulls?state=open&per_page=100",
               "--jq", ".[] | {number, baseRefName: .base.ref, headRefName: .head.ref, "
               "baseRepository: .base.repo.full_name, headRepository: .head.repo.full_name}")
    return [json.loads(row) for row in rows.splitlines()]


def validate_open_pr_inventory(repository, entries, open_prs):
    """Refuse dependencies and shared head refs even outside native stack metadata."""
    expected = {entry["number"]: entry for entry in entries}
    if len(expected) != len(entries):
        raise InvalidConfiguration("Duplicate stack member")
    branches = {entry["branch"] for entry in entries}
    affected_heads = branches | ({entries[0]["base"]} if entries else set())
    observed = {}
    repository = repository.casefold()
    for pr in open_prs:
        number = pr.get("number")
        base = pr.get("baseRefName")
        head = pr.get("headRefName")
        base_repo = pr.get("baseRepository")
        head_repo = pr.get("headRepository")
        if (type(number) is not int or number < 1 or number in observed
                or not isinstance(base, str) or not base or not isinstance(head, str) or not head
                or not isinstance(base_repo, str) or base_repo.casefold() != repository
                or "headRepository" not in pr
                or (head_repo is not None and not isinstance(head_repo, str))):
            raise InvalidConfiguration("Incomplete or duplicate open PR inventory")
        observed[number] = pr
        if number in expected:
            member = expected[number]
            if (head != member["branch"] or base != member["base"]
                    or not head_repo or head_repo.casefold() != repository):
                raise InvalidConfiguration("Open PR inventory disagrees with stack identity")
        elif base in branches:
            raise InvalidConfiguration(f"Out-of-stack dependent PR #{number} on an affected branch")
        elif head in affected_heads and (head_repo is None or head_repo.casefold() == repository):
            raise InvalidConfiguration(f"Out-of-stack PR #{number} shares an affected head branch")
    if not set(expected) <= set(observed):
        raise InvalidConfiguration("Open PR inventory is missing a stack member")


def validate_snapshot(stack, repository, selected, open_prs):
    """Check branch identities, base SHA continuity and out-of-stack dependents."""
    result = plan(stack, selected)
    trunk = stack["trunk"]["name"] if isinstance(stack["trunk"], dict) else stack["trunk"]
    if trunk != repository["defaultBranchRef"]["name"]:
        raise InvalidConfiguration("Stack trunk differs from repository default branch")
    validate_open_pr_inventory(repository["nameWithOwner"], result["before"], open_prs)
    result["open_pr_inventory"] = open_prs
    previous_head = None
    for branch in stack["branches"]:
        remote = branch["remote"]
        validate_remote(remote, branch["name"], branch["base"])
        if remote["number"] != branch["pr"]["number"]:
            raise Refusal("Remote PR number differs from stack metadata")
        if previous_head is not None and remote["baseRefOid"] != previous_head:
            raise Refusal("Stack base SHA differs from predecessor head")
        previous_head = remote["headRefOid"]
        if selected and has_hold(remote) and remote["number"] not in selected:
            result["refusals"].append(f"PR #{remote['number']}: held survivor would be affected by stack mutation")
        if remote["number"] in selected:
            try:
                validate_merge_gate(remote, remote["headRefOid"], remote["baseRefOid"])
            except Refusal as exc:
                message = f"PR #{remote['number']}: {exc}"
                result["refusals"].append(message)
                if isinstance(exc, CheckFailure):
                    result.setdefault("check_failures", []).append(message)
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
            # gh refuses --repo without a PR number, so let it resolve the current
            # branch, then require that PR to belong to the inspected repository.
            current = json.loads(run("gh", "pr", "view", "--json", "number,url"))
            anchor = current["number"]
            if not current["url"].casefold().endswith(f"/{repository}/pull/{anchor}".casefold()):
                raise Refusal("The current branch's PR belongs to another repository")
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


def stack_memberships(repository, number, run=command):
    listing = stack_api("--paginate", f"repos/{repository}/stacks?pull_request={number}&per_page=100",
                        "--jq", ".[] | .number", run=run)
    return tuple(int(line) for line in listing.splitlines())


def ungrouped_snapshot(repository, number, trunk, run=command):
    """Verify an intentionally ungrouped final layer after an earlier stage."""
    if stack_memberships(repository, number, run=run):
        raise Refusal("Expected final layer to be ungrouped")
    remote = remote_pr(repository, number, run=run)
    validate_remote(remote, remote["headRefName"], trunk)
    return {"number": None, "trunk": trunk, "branches": [
        {"name": remote["headRefName"], "base": trunk,
         "pr": {"number": number, "state": "open"},
         "native_head": remote["headRefOid"], "native_base": remote["baseRefOid"]}]}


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


def unstack_native(repository, captured, authorized=False, run=command, fence=None):
    """Dissolve only the observed stack. A partial unstack is a hard stop."""
    if not authorized:
        raise Refusal("Explicit unstack authorization required")
    require_publication_fence(fence, repository)
    observed = discover_stack(repository, number=captured["number"], run=run)
    if observed != captured:
        raise Refusal("Native stack changed before dissolution")
    for branch in observed["branches"]:
        number = branch["pr"]["number"]
        validate_pr_identity(read_pr_identity(repository, number, run=run), number,
                             branch["name"], branch["native_head"], branch["base"],
                             branch["native_base"])
        queue = queue_snapshot(repository, number, run=run)
        if (queue["headRefOid"] != branch["native_head"]
                or queue["baseRefOid"] != branch["native_base"]
                or queue["mergeQueueEntry"] is not None or queue["autoMergeRequest"] is not None):
            raise Refusal("Stack member changed or is queued before dissolution")
    require_named_refs(repository, [
        pair for branch in observed["branches"]
        for pair in ((branch["name"], branch["native_head"]),
                     (branch["base"], branch["native_base"]))], run=run)
    # Dissolution exposes every configured base, not just the next merge target.
    # Recheck at the low-level mutation boundary even for bottom extraction.
    trunk = observed["trunk"]
    rules = branch_rules(repository, trunk, run=run)
    protected = branch_protection(repository, trunk, run=run)
    for base in sorted({branch["base"] for branch in observed["branches"]}):
        refusal = inherited_policy_refusal(trunk, base, rules, protected)
        if refusal:
            raise Refusal(refusal)
    require_publication_fence(fence, repository)
    response = stack_api("--method", "POST",
                         f"repos/{repository}/stacks/{captured['number']}/unstack", run=run)
    if response:
        raise Refusal("Native stack was not fully dissolved; inspect the transaction")
    # An empty response is insufficient proof of the postcondition.
    for branch in observed["branches"]:
        number = branch["pr"]["number"]
        if stack_memberships(repository, number, run=run):
            raise Refusal("Stack member remains grouped after dissolution")
    return {"dissolved": True, "stack_number": captured["number"]}


def relink_native(repository, survivors, authorized=False, run=command, fence=None):
    """Create native grouping from the exact surviving PRs and verified refs."""
    if not authorized:
        raise Refusal("Explicit relink authorization required")
    require_publication_fence(fence, repository)
    if not survivors:
        return {"relinked": False, "reason": "No surviving PRs"}
    numbers = [entry["number"] for entry in survivors]
    if len(set(numbers)) != len(numbers) or any(type(n) is not int or n < 1 for n in numbers):
        raise Refusal("Invalid surviving PR list")
    prev = survivors[0]["base"]
    previous_head = None
    for entry in survivors:
        if entry["base"] != prev or (previous_head is not None and entry["base_sha"] != previous_head):
            raise Refusal("Surviving chain is non-linear")
        validate_pr_identity(read_pr_identity(repository, entry["number"], run=run),
                             entry["number"], entry["branch"], entry["head_sha"],
                             entry["base"], entry["base_sha"])
        queue = queue_snapshot(repository, entry["number"], run=run)
        if (queue["headRefOid"] != entry["head_sha"] or queue["baseRefOid"] != entry["base_sha"]
                or queue["mergeQueueEntry"] is not None or queue["autoMergeRequest"] is not None):
            raise Refusal("Surviving PR changed or is queued before relink")
        if stack_memberships(repository, entry["number"], run=run):
            raise Refusal("Survivor is already grouped; inspect membership before relink")
        prev = entry["branch"]
        previous_head = entry["head_sha"]
    require_named_refs(repository, [
        pair for entry in survivors
        for pair in ((entry["branch"], entry["head_sha"]),
                     (entry["base"], entry["base_sha"]))], run=run)
    if len(survivors) == 1:
        return {"relinked": False, "reason": "One verified ungrouped survivor"}
    args = ["--method", "POST", f"repos/{repository}/stacks"]
    for number in numbers:
        args.extend(["-F", f"pull_requests[]={number}"])
    require_publication_fence(fence, repository)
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


REVIEW_STATES = {"PENDING", "COMMENTED", "APPROVED", "CHANGES_REQUESTED", "DISMISSED"}
REVIEW_ASSOCIATIONS = {"COLLABORATOR", "CONTRIBUTOR", "FIRST_TIMER", "FIRST_TIME_CONTRIBUTOR",
                       "MANNEQUIN", "MEMBER", "NONE", "OWNER"}
REVIEW_FIELDS = {"id", "node_id", "user", "state", "commit_id", "author_association", "submitted_at"}


def review_time(value):
    """Return a timezone-aware observation, never invent a missing submission time."""
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is not None and stamp.utcoffset() is not None:
            return stamp
    except (AttributeError, TypeError, ValueError):
        pass
    return None


def valid_review_id(value):
    # GraphQL's fullDatabaseId (BigInt) may be serialized as a string.
    return type(value) is int and 0 < value < 2 ** 63


def validate_review_record(review):
    if (not isinstance(review, dict) or set(review) != REVIEW_FIELDS
            or not valid_review_id(review["id"])
            or not isinstance(review["node_id"], str) or not review["node_id"]
            or review["node_id"] != review["node_id"].strip()
            or not isinstance(review["state"], str) or review["state"] not in REVIEW_STATES
            or not isinstance(review["author_association"], str) or review["author_association"] not in REVIEW_ASSOCIATIONS
            or (review["user"] is not None and (user_identity(review["user"]) is None
                                                or set(review["user"]) != {"login", "id"}))
            or (review["commit_id"] is not None and not valid_commit_oid(review["commit_id"]))
            or (review["submitted_at"] is not None and review_time(review["submitted_at"]) is None)
            or (review["state"] != "PENDING" and review_time(review["submitted_at"]) is None)):
        raise Refusal("Malformed or incomplete PR review record")


def review_inventory_digest(reviews):
    data = json.dumps(reviews, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def validate_review_evidence(remote):
    """Refuse a review list without a complete, exact-context inventory proof."""
    snapshot = remote.get("reviewSnapshot")
    identity = snapshot.get("identity") if isinstance(snapshot, dict) else None
    repo = remote.get("repository")
    captured_repo = snapshot.get("repository") if isinstance(snapshot, dict) else None
    if (not isinstance(snapshot, dict) or snapshot.get("complete") is not True
            or not isinstance(identity, dict)
            or not isinstance(repo, str) or not repo or not isinstance(captured_repo, str)
            or captured_repo.casefold() != repo.casefold()
            or any(field not in identity or field not in remote or identity[field] != remote[field]
                   for field in CONTRIBUTOR_IDENTITY_FIELDS)
            or type(identity["number"]) is not int or identity["number"] < 1
            or not all(isinstance(identity[field], str) and identity[field]
                       for field in ("headRefName", "baseRefName"))
            or not all(valid_commit_oid(identity[field]) for field in ("headRefOid", "baseRefOid"))
            or snapshot.get("decision") != remote.get("reviewDecision")
            or snapshot.get("decision") != "APPROVED"
            or snapshot.get("state") != remote.get("state")
            or snapshot.get("state") != "OPEN"
            or snapshot.get("isDraft") is not remote.get("isDraft")
            or type(snapshot.get("isDraft")) is not bool
            or user_identity(snapshot.get("opener")) is None
            or user_identity(snapshot.get("opener")) != user_identity(remote.get("author"))):
        raise Refusal("Complete exact-context review inventory required")
    reviews = remote.get("reviews")
    count = snapshot.get("reviewCount")
    if not isinstance(reviews, list) or type(count) is not int or count < 1 or len(reviews) != count:
        raise Refusal("Incomplete PR review inventory")
    ids = set()
    nodes = set()
    for review in reviews:
        validate_review_record(review)
        if review["id"] in ids or review["node_id"] in nodes:
            raise Refusal("Duplicate PR review identity")
        ids.add(review["id"])
        nodes.add(review["node_id"])
    try:
        if snapshot.get("reviewsSha256") != review_inventory_digest(reviews):
            raise Refusal("PR review inventory differs from captured evidence")
    except (TypeError, ValueError) as exc:
        raise Refusal("Malformed saved review inventory") from exc


def review_snapshot(repository, remote, run=command):
    """Read every PR review, with identity and aggregate decision bound on each page."""
    owner, name = repository.split("/")
    if any(field not in remote for field in CONTRIBUTOR_IDENTITY_FIELDS):
        raise Refusal("Incomplete PR review inspection context")
    identity = {field: remote[field] for field in CONTRIBUTOR_IDENTITY_FIELDS}
    opener = user_identity(remote.get("author"))
    if opener is None:
        raise Refusal("Unable to establish PR opener identity")
    query = """query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
      repository(owner: $owner, name: $name) {
        nameWithOwner
        pullRequest(number: $number) {
          number headRefName headRefOid baseRefName baseRefOid
          reviewDecision state isDraft author { login ... on Node { id } }
          reviews(first: 100, after: $cursor) {
            totalCount pageInfo { hasNextPage endCursor }
            nodes { id fullDatabaseId state authorAssociation submittedAt
              author { login ... on Node { id } }
              commit { oid }
            }
          }
        }
      }
    }"""
    reviews = []
    ids, nodes_seen, cursors = set(), set(), set()
    count = cursor = None
    while True:
        args = ["gh", "api", "graphql", "-f", f"query={query}",
                "-f", f"owner={owner}", "-f", f"name={name}", "-F", f"number={identity['number']}"]
        if cursor is not None:
            args.extend(["-f", f"cursor={cursor}"])
        try:
            result = json.loads(run(*args))
            if result.get("errors"):
                raise Refusal("Unable to establish PR review inventory")
            repo = result["data"]["repository"]
            pr = repo["pullRequest"]
            if (repo["nameWithOwner"].casefold() != repository.casefold()
                    or any(pr.get(field) != identity[field] for field in CONTRIBUTOR_IDENTITY_FIELDS)
                    or pr["reviewDecision"] != remote.get("reviewDecision")
                    or pr["state"] != remote.get("state")
                    or pr["isDraft"] is not remote.get("isDraft")
                    or user_identity(pr["author"]) != opener):
                raise Refusal("PR identity or review state changed during review inspection")
            connection = pr["reviews"]
            total, page, nodes = connection["totalCount"], connection["pageInfo"], connection["nodes"]
            if (type(total) is not int or total < 1 or (count is not None and total != count)
                    or not isinstance(nodes, list) or not nodes or len(nodes) > 100
                    or type(page["hasNextPage"]) is not bool):
                raise Refusal("Incomplete or changed PR review inventory pagination")
            count = total
            for node in nodes:
                database_id = node["fullDatabaseId"]
                if isinstance(database_id, str) and re.fullmatch(r"[1-9][0-9]{0,18}", database_id):
                    database_id = int(database_id)
                author = node["author"]
                actor = user_identity(author)
                if author is not None and actor is None:
                    raise Refusal("Malformed PR reviewer identity")
                commit = node["commit"]
                if commit is not None and not valid_commit_oid(commit["oid"]):
                    raise Refusal("Malformed PR review commit identity")
                review = {"id": database_id, "node_id": node["id"],
                          "user": {"login": actor[0], "id": actor[1]} if actor else None,
                          "state": node["state"], "commit_id": commit["oid"] if commit is not None else None,
                          "author_association": node["authorAssociation"], "submitted_at": node["submittedAt"]}
                validate_review_record(review)
                if review["id"] in ids or review["node_id"] in nodes_seen:
                    raise Refusal("Duplicate PR review identity")
                ids.add(review["id"])
                nodes_seen.add(review["node_id"])
                reviews.append(review)
            if len(reviews) > count:
                raise Refusal("PR review inventory count changed during pagination")
            if not page["hasNextPage"]:
                break
            cursor = page["endCursor"]
            if (len(reviews) >= count or not isinstance(cursor, str) or not cursor or cursor in cursors):
                raise Refusal("Incomplete or repeated PR review page cursor")
            cursors.add(cursor)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise Refusal("Malformed PR review inventory response") from exc
    if len(reviews) != count:
        raise Refusal("PR review inventory pagination omitted reviews")
    proof = {"complete": True, "repository": repository, "identity": identity,
             "decision": remote.get("reviewDecision"), "state": remote.get("state"),
             "isDraft": remote.get("isDraft"), "opener": {"login": opener[0], "id": opener[1]},
             "reviewCount": count, "reviewsSha256": review_inventory_digest(reviews)}
    validate_review_evidence(dict(remote, repository=repository, reviews=reviews, reviewSnapshot=proof))
    return reviews, proof

CONTRIBUTOR_IDENTITY_FIELDS = ("number", "headRefName", "headRefOid", "baseRefName", "baseRefOid")


def valid_commit_oid(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None


def contributor_inventory_digest(commits):
    """Bind the exact normalized commit/actor projection to its captured evidence."""
    data = json.dumps(commits, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def contributor_identities(remote):
    """Require a complete exact-context projection, not a caller's unbound login list."""
    snapshot = remote.get("contributorSnapshot")
    if not isinstance(snapshot, dict) or snapshot.get("complete") is not True:
        raise Refusal("Complete PR contributor identity snapshot required")
    identity = snapshot.get("identity")
    repo = remote.get("repository")
    captured_repo = snapshot.get("repository")
    if (not isinstance(repo, str) or not repo or not isinstance(captured_repo, str)
            or captured_repo.casefold() != repo.casefold()
            or not isinstance(identity, dict)
            or any(field not in identity or field not in remote
                   or identity[field] != remote[field] for field in CONTRIBUTOR_IDENTITY_FIELDS)
            or type(identity["number"]) is not int or identity["number"] < 1
            or not all(isinstance(identity[field], str) and identity[field]
                       for field in ("headRefName", "baseRefName"))
            or not all(valid_commit_oid(identity[field]) for field in ("headRefOid", "baseRefOid"))):
        raise Refusal("Contributor identity snapshot belongs to a different PR context")
    commits = snapshot.get("commits")
    count = snapshot.get("commitCount")
    if not isinstance(commits, dict) or type(count) is not int or count < 1 or len(commits) != count:
        raise Refusal("Incomplete PR contributor commit set")
    if identity["headRefOid"] not in commits:
        raise Refusal("Contributor commit set lacks the exact head")
    result = set()
    for oid, actors in commits.items():
        if not valid_commit_oid(oid) or not isinstance(actors, list) or not actors:
            raise Refusal("Incomplete or malformed PR contributor identity")
        for actor in actors:
            actor_id = user_identity(actor)
            if actor_id is None:
                raise Refusal("Incomplete or malformed PR contributor identity")
            result.add(actor_id)
    try:
        if snapshot.get("commitsSha256") != contributor_inventory_digest(commits):
            raise Refusal("PR contributor inventory differs from captured evidence")
    except (TypeError, ValueError) as exc:
        raise Refusal("Malformed saved contributor inventory") from exc
    return result


def actor_identity(actor):
    """Retain only attributable GitHub account identifiers, never raw commit emails."""
    identity = user_identity(actor.get("user") if isinstance(actor, dict) else None)
    if identity is None:
        raise Refusal("PR commit contains an unresolved contributor identity")
    return identity


def contributor_snapshot(repository, remote, run=command):
    """Read all PR commits and author/coauthor identities, bound to every page's refs."""
    owner, name = repository.split("/")
    if any(field not in remote for field in CONTRIBUTOR_IDENTITY_FIELDS):
        raise Refusal("Incomplete PR contributor inspection context")
    identity = {field: remote[field] for field in CONTRIBUTOR_IDENTITY_FIELDS}
    query = """query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
      repository(owner: $owner, name: $name) {
        nameWithOwner
        pullRequest(number: $number) {
          number headRefName headRefOid baseRefName baseRefOid
          commits(first: 50, after: $cursor) {
            totalCount pageInfo { hasNextPage endCursor }
            nodes { commit {
              oid
              authors(first: 100) {
                totalCount pageInfo { hasNextPage }
                nodes { user { login id } }
              }
              committer { user { login id } }
            } }
          }
        }
      }
    }"""
    commits = {}
    count = None
    cursor = None
    seen_cursors = set()
    while True:
        args = ["gh", "api", "graphql", "-f", f"query={query}",
                "-f", f"owner={owner}", "-f", f"name={name}", "-F", f"number={identity['number']}"]
        if cursor is not None:
            args.extend(["-f", f"cursor={cursor}"])
        try:
            result = json.loads(run(*args))
            if result.get("errors"):
                raise Refusal("Unable to establish PR contributor identities")
            repo = result["data"]["repository"]
            pr = repo["pullRequest"]
            if (repo["nameWithOwner"].casefold() != repository.casefold()
                    or any(pr.get(field) != identity[field] for field in CONTRIBUTOR_IDENTITY_FIELDS)):
                raise Refusal("PR repository or refs changed during contributor inspection")
            connection = pr["commits"]
            total = connection["totalCount"]
            page = connection["pageInfo"]
            nodes = connection["nodes"]
            if (type(total) is not int or total < 1 or (count is not None and total != count)
                    or not isinstance(nodes, list) or not nodes or len(nodes) > 50
                    or type(page["hasNextPage"]) is not bool):
                raise Refusal("Incomplete or changed PR contributor commit pagination")
            count = total
            for node in nodes:
                commit = node["commit"]
                oid = commit["oid"]
                if not valid_commit_oid(oid) or oid in commits:
                    raise Refusal("Duplicate or invalid contributor commit OID")
                authors = commit["authors"]
                actors = authors["nodes"]
                # A commit with more than 100 attributed authors cannot be completely
                # established by this bounded nested query. Do not use partial evidence.
                if (not isinstance(actors, list) or not actors
                        or type(authors["totalCount"]) is not int
                        or authors["totalCount"] != len(actors) or len(actors) > 100
                        or authors["pageInfo"]["hasNextPage"] is not False):
                    raise Refusal("Incomplete PR commit author/coauthor identity set")
                identities = {actor_identity(actor) for actor in actors}
                identities.add(actor_identity(commit["committer"]))
                commits[oid] = [{"login": login, "id": node_id}
                                for login, node_id in sorted(identities)]
            if len(commits) > count:
                raise Refusal("PR contributor commit count changed during pagination")
            if not page["hasNextPage"]:
                break
            cursor = page["endCursor"]
            if (len(commits) >= count or not isinstance(cursor, str) or not cursor
                    or cursor in seen_cursors):
                raise Refusal("Invalid contributor commit pagination cursor")
            seen_cursors.add(cursor)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise Refusal("Malformed or incomplete PR contributor response") from exc
    snapshot = {"complete": True, "repository": repository, "identity": identity,
                "commitCount": count, "commits": commits,
                "commitsSha256": contributor_inventory_digest(commits)}
    contributor_identities(dict(remote, contributorSnapshot=snapshot))
    return snapshot


def check_inventory_digest(checks):
    """Hash the exact normalized list to detect mismatched saved evidence."""
    data = json.dumps(checks, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def validate_check_evidence(remote):
    """Refuse a green list that has no complete, exact-context inventory proof."""
    snapshot = remote.get("checkSnapshot")
    identity = snapshot.get("identity") if isinstance(snapshot, dict) else None
    repo = remote.get("repository")
    captured_repo = snapshot.get("repository") if isinstance(snapshot, dict) else None
    if (not isinstance(snapshot, dict) or snapshot.get("complete") is not True
            or not isinstance(identity, dict)
            or not isinstance(repo, str) or not repo or not isinstance(captured_repo, str)
            or captured_repo.casefold() != repo.casefold()
            or any(field not in identity or field not in remote or identity[field] != remote[field]
                   for field in CONTRIBUTOR_IDENTITY_FIELDS)
            or type(identity["number"]) is not int or identity["number"] < 1
            or not all(valid_commit_oid(identity[field]) for field in ("headRefOid", "baseRefOid"))
            or not all(isinstance(identity[field], str) and identity[field]
                       for field in ("headRefName", "baseRefName"))):
        raise CheckFailure("Complete exact-context check inventory required")
    checks = remote.get("statusCheckRollup")
    count = snapshot.get("contextCount")
    rollup_id = snapshot.get("rollupId")
    if (not isinstance(checks, list) or type(count) is not int or count < 1 or len(checks) != count
            or not isinstance(rollup_id, str) or not rollup_id):
        raise CheckFailure("Incomplete check inventory")
    ids = [check.get("id") if isinstance(check, dict) else None for check in checks]
    if not all(isinstance(node_id, str) and node_id for node_id in ids) or len(set(ids)) != count:
        raise CheckFailure("Duplicate or missing check identity")
    if snapshot.get("aggregateState") != "SUCCESS":
        raise CheckFailure("Exact-head check aggregate is not successful")
    try:
        if snapshot.get("contextsSha256") != check_inventory_digest(checks):
            raise CheckFailure("Check inventory differs from captured evidence")
    except (TypeError, ValueError) as exc:
        raise CheckFailure("Malformed saved check inventory") from exc


def check_snapshot(repository, remote, run=command):
    """Read every check on the exact PR head, verifying identity and completeness on each page."""
    owner, name = repository.split("/")
    if any(field not in remote for field in CONTRIBUTOR_IDENTITY_FIELDS):
        raise CheckFailure("Incomplete PR check inspection context")
    identity = {field: remote[field] for field in CONTRIBUTOR_IDENTITY_FIELDS}
    query = """query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
      repository(owner: $owner, name: $name) {
        nameWithOwner
        pullRequest(number: $number) {
          number headRefName headRefOid baseRefName baseRefOid
          commits(last: 1) {
            nodes { commit {
              oid
              statusCheckRollup {
                id state commit { oid }
                contexts(first: 100, after: $cursor) {
                  totalCount pageInfo { hasNextPage endCursor }
                  nodes {
                    __typename
                    ... on CheckRun { id name status conclusion startedAt completedAt detailsUrl
                      checkSuite { workflowRun { workflow { name } } } }
                    ... on StatusContext { id context state createdAt targetUrl }
                  }
                }
              }
            } }
          }
        }
      }
    }"""
    checks = []
    ids = set()
    seen_cursors = set()
    count = rollup_id = aggregate = cursor = None
    while True:
        args = ["gh", "api", "graphql", "-f", f"query={query}",
                "-f", f"owner={owner}", "-f", f"name={name}", "-F", f"number={identity['number']}"]
        if cursor is not None:
            args.extend(["-f", f"cursor={cursor}"])
        try:
            result = json.loads(run(*args))
            if result.get("errors"):
                raise CheckFailure("Unable to establish PR check inventory")
            repo = result["data"]["repository"]
            pr = repo["pullRequest"]
            if (repo["nameWithOwner"].casefold() != repository.casefold()
                    or any(pr.get(field) != identity[field] for field in CONTRIBUTOR_IDENTITY_FIELDS)):
                raise CheckFailure("PR repository or refs changed during check inspection")
            head_nodes = pr["commits"]["nodes"]
            if not isinstance(head_nodes, list) or len(head_nodes) != 1:
                raise CheckFailure("Unable to establish exact head check commit")
            commit = head_nodes[0]["commit"]
            if commit["oid"] != identity["headRefOid"]:
                raise CheckFailure("Check rollup belongs to a different commit")
            rollup = commit["statusCheckRollup"]
            if rollup is None:
                raise CheckFailure("Checks are missing")
            if rollup["commit"]["oid"] != identity["headRefOid"]:
                raise CheckFailure("Check rollup belongs to a different commit")
            node_id, state = rollup["id"], rollup["state"]
            connection = rollup["contexts"]
            total, page, nodes = connection["totalCount"], connection["pageInfo"], connection["nodes"]
            if (not isinstance(node_id, str) or not node_id
                    or state not in ("EXPECTED", "ERROR", "FAILURE", "PENDING", "SUCCESS")
                    or type(total) is not int or total < 1
                    or (count is not None and (total, node_id, state) != (count, rollup_id, aggregate))
                    or not isinstance(nodes, list) or not nodes or len(nodes) > 100
                    or type(page["hasNextPage"]) is not bool):
                raise CheckFailure("Incomplete or changed check inventory pagination")
            count, rollup_id, aggregate = total, node_id, state
            for node in nodes:
                check_id = node["id"]
                if not isinstance(check_id, str) or not check_id or check_id in ids:
                    raise CheckFailure("Duplicate or missing check identity")
                ids.add(check_id)
                kind = node["__typename"]
                if kind == "CheckRun":
                    if "state" in node or not isinstance(node["name"], str) or not node["name"]:
                        raise CheckFailure("Malformed CheckRun")
                    check = {field: node[field] for field in ("id", "__typename", "name", "status",
                             "conclusion", "startedAt", "completedAt", "detailsUrl")}
                    workflow = ((node.get("checkSuite") or {}).get("workflowRun") or {}).get("workflow") or {}
                    check["workflowName"] = workflow.get("name") or ""
                elif kind == "StatusContext":
                    if ("status" in node or "conclusion" in node
                            or not isinstance(node["context"], str) or not node["context"]):
                        raise CheckFailure("Malformed StatusContext")
                    check = {field: node[field] for field in ("id", "__typename", "context", "state", "targetUrl")}
                    # Preserve informational publication time, but never count it as a job start.
                    check["startedAt"] = node["createdAt"]
                else:
                    raise CheckFailure("Unknown check inventory type")
                checks.append(check)
            if len(checks) > count:
                raise CheckFailure("Check inventory count changed during pagination")
            if not page["hasNextPage"]:
                break
            cursor = page["endCursor"]
            if (len(checks) >= count or not isinstance(cursor, str) or not cursor or cursor in seen_cursors):
                raise CheckFailure("Incomplete or repeated check page cursor")
            seen_cursors.add(cursor)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise CheckFailure("Malformed check inventory response") from exc
    if len(checks) != count:
        raise CheckFailure("Check inventory pagination omitted contexts")
    proof = {"complete": True, "repository": repository, "identity": identity,
             "contextCount": count, "rollupId": rollup_id, "aggregateState": aggregate,
             "contextsSha256": check_inventory_digest(checks)}
    return checks, proof


REMOTE_FIELDS = ("number,headRefName,headRefOid,baseRefName,baseRefOid,isDraft,"
                 "state,reviewDecision,mergeStateStatus,mergeable,isCrossRepository,"
                 "statusCheckRollup,author,labels,title,body")


def remote_pr(repository, number, run=command):
    remote = json.loads(run("gh", "pr", "view", str(number), "--repo", repository,
                            "--json", REMOTE_FIELDS))
    if remote.get("number") != number:
        raise Refusal("Unexpected PR identity")
    capture_body_hold(remote)
    queue = queue_snapshot(repository, number, run=run)
    if (queue["headRefOid"] != remote["headRefOid"]
            or queue["baseRefOid"] != remote["baseRefOid"]):
        raise Refusal("PR SHA changed during queue inspection")
    if queue["mergeQueueEntry"] is not None or queue["autoMergeRequest"] is not None:
        raise Refusal("PR is queued or auto-merge is enabled")
    remote["queue"] = {"mergeQueueEntry": queue["mergeQueueEntry"],
                       "autoMergeRequest": queue["autoMergeRequest"]}
    remote["reviews"] = []
    remote["repository"] = repository
    # An unapproved PR cannot pass the merge gate; avoid querying commit actors
    # for hold-only/noneligible snapshots. Any approved snapshot must prove them.
    if remote.get("reviewDecision") == "APPROVED" and remote.get("state") == "OPEN":
        remote["reviews"], remote["reviewSnapshot"] = review_snapshot(repository, remote, run=run)
        remote["contributorSnapshot"] = contributor_snapshot(repository, remote, run=run)
        # gh pr view's exported list strips the per-page commit identity,
        # total count and node IDs. Never use that list as the merge gate.
        remote["statusCheckRollup"], remote["checkSnapshot"] = check_snapshot(repository, remote, run=run)
    return remote


def branch_rules(repository, branch, run=command):
    """Return effective rules, including organization rules for the branch."""
    path = f"repos/{repository}/rules/branches/{quote(branch, safe='')}?per_page=100"
    rows = stack_api("--paginate", path, "--jq", ".[]", run=run)
    return [json.loads(row) for row in rows.splitlines()]


def branch_protection(repository, branch, run=command):
    """Read the branch's protection flag, including classic protection.

    Even when detailed settings are unavailable, a protected branch is not
    eligible for a history rewrite. GitHub enforces target merge protections.
    """
    path = f"repos/{repository}/branches/{quote(branch, safe='')}"
    data = json.loads(run("gh", "api", path, "--jq", "{name, protected}"))
    if data.get("name") != branch or type(data.get("protected")) is not bool:
        raise Refusal("Unable to establish branch protection")
    return data["protected"]


def inherited_policy_refusal(trunk, target, rules, protected):
    """Do not dissolve inherited stack protection without proving policy parity.

    Native stacks apply trunk protection to all members. Direct interior merges
    after unstacking are governed by the configured target. A protected flag or
    rule listing does not prove classic rules, exemptions and required review
    contexts are equivalent. Until a qualified parity provider exists, refuse
    dissolution that exposes any interior base whenever the trunk has any
    observed protection, even when the next merge targets the trunk.
    """
    if target != trunk and (protected or rules):
        return (f"{target}: native stack inherits protection from {trunk}; "
                "cannot prove that unstacking preserves all inherited requirements")
    return None


def rewrite_restricted(rules, protected):
    return protected or any(rule.get("type") in {"non_fast_forward", "update"} for rule in rules)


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


def read_pr_identity(repository, number, run=command):
    return capture_body_hold(json.loads(run("gh", "pr", "view", str(number), "--repo", repository,
                                           "--json", "number,headRefName,headRefOid,baseRefName,baseRefOid,"
                                           "state,isDraft,isCrossRepository,labels,title,body")))


def validate_pr_identity(remote, number, branch, head, base, base_sha, require_ready=False):
    validate_remote(remote, branch, base)
    if remote.get("number") != number or remote["headRefOid"] != head or remote["baseRefOid"] != base_sha:
        raise Refusal("PR head or configured base changed at publication boundary")
    if require_ready and remote.get("isDraft") is not False:
        raise Refusal("PR readiness changed or is unknown at publication boundary")
    if has_hold(remote):
        raise Refusal(f"PR #{number} has an explicit hold marker at publication boundary")


def guarded_merge(repository, captured, method, authorized=False, run=command, fence=None, trunk=None,
                  fresh_since=None, record_gate=None):
    """Merge one approved head after fresh identity, queue, rules and review checks."""
    if not authorized:
        raise Refusal("Explicit merge authorization required")
    require_publication_fence(fence, repository)
    number = captured["number"]
    if type(number) is not int or number < 1:
        raise Refusal("Invalid PR number")
    def observe_gate():
        settings = repository_merge_settings(repository, run=run)
        validate_merge_method(settings, method)
        default_branch = (settings.get("defaultBranchRef") or {}).get("name")
        if not default_branch or (trunk is not None and trunk != default_branch):
            raise Refusal("Repository default branch is unknown or changed")
        target = captured["baseRefName"]
        rules = branch_rules(repository, target, run=run)
        if any(rule.get("type") == "merge_queue" for rule in rules):
            raise Refusal("Target requires merge queue; direct merge refused")
        trunk_rules, trunk_protected = None, None
        if target != default_branch:
            trunk_rules = branch_rules(repository, default_branch, run=run)
            trunk_protected = branch_protection(repository, default_branch, run=run)
            refusal = inherited_policy_refusal(default_branch, target, trunk_rules, trunk_protected)
            if refusal:
                raise Refusal(refusal)
        remote = remote_pr(repository, number, run=run)
        validate_remote(remote, captured["headRefName"], captured["baseRefName"])
        validate_stage_gate(remote, captured, fresh_since)
        validate_pr_identity(read_pr_identity(repository, number, run=run), number,
                             captured["headRefName"], captured["headRefOid"],
                             captured["baseRefName"], captured["baseRefOid"], require_ready=True)
        require_named_refs(repository, [(captured["headRefName"], captured["headRefOid"]),
                                        (captured["baseRefName"], captured["baseRefOid"])], run=run)
        validate_gate_times(remote, datetime.now(timezone.utc).isoformat())
        return remote, (settings, rules, trunk_rules, trunk_protected)

    remote, policy = observe_gate()
    require_publication_fence(fence, repository)
    if not callable(record_gate):
        raise Refusal("Durable final merge gate recorder required")
    record_gate(deepcopy(remote))
    # Receipt persistence is not a publication lock. Refuse if anything in
    # the recorded admission or observed policy changes while saving it.
    require_publication_fence(fence, repository)
    final_remote, final_policy = observe_gate()
    if final_remote != remote or final_policy != policy:
        raise Refusal("Merge gate evidence or repository policy changed after recording")
    require_publication_fence(fence, repository)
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


def retarget_pr(repository, number, branch, head, old_base, old_base_sha,
                new_base, new_base_sha, authorized=False, run=command, fence=None):
    if not authorized:
        raise Refusal("Explicit retarget authorization required")
    require_publication_fence(fence, repository)
    before = remote_pr(repository, number, run=run)
    if has_hold(before):
        raise Refusal("PR has an explicit hold marker; retarget refused")
    validate_remote(before, branch, old_base)
    if before["headRefOid"] != head or before["baseRefOid"] != old_base_sha:
        raise Refusal("PR changed before retarget")
    validate_pr_identity(read_pr_identity(repository, number, run=run), number,
                         branch, head, old_base, old_base_sha)
    require_named_refs(repository, [(branch, head), (old_base, old_base_sha),
                                    (new_base, new_base_sha)], run=run)
    require_publication_fence(fence, repository)
    response = json.loads(run("gh", "api", "--method", "PATCH",
                              f"repos/{repository}/pulls/{number}", "-f", f"base={new_base}"))
    if response.get("number") != number or response.get("base", {}).get("ref") != new_base:
        raise Refusal("GitHub did not confirm exact retarget")
    after = remote_pr(repository, number, run=run)
    validate_remote(after, branch, new_base)
    if after["headRefOid"] != head or after["baseRefOid"] != new_base_sha:
        raise Refusal("Retarget result differs from the verified head or base")
    return after


def verify_published_selection(repository, selected, merge_sha, run=command):
    """Before relink, prove the committed selection and its retained named refs."""
    number = selected.get("number")
    if (type(number) is not int or number < 1 or not full_sha(selected.get("headRefOid"))
            or not full_sha(merge_sha)):
        raise Refusal("Invalid selected merge receipt identity")
    remote = json.loads(run("gh", "pr", "view", str(number), "--repo", repository,
                            "--json", "number,state,headRefOid,mergeCommit"))
    if (not isinstance(remote, dict) or type(remote.get("number")) is not int or remote["number"] != number
            or remote.get("state") != "MERGED" or remote.get("headRefOid") != selected["headRefOid"]
            or not isinstance(remote.get("mergeCommit"), dict)
            or remote["mergeCommit"].get("oid") != merge_sha):
        raise Refusal("Published merge differs from receipt")
    if stack_memberships(repository, number, run=run):
        raise Refusal("Selected merged PR remains grouped")
    require_named_refs(repository, [(selected["headRefName"], selected["headRefOid"]),
                                    (selected["baseRefName"], merge_sha)], run=run)


class SingleExtractionAdapter:
    """Coordinate one selected layer through guarded merge and repair operations."""

    def __init__(self, repository_path, repository, transaction_id, run=command, fence=None):
        self.fence = fence
        self.path = repository_path
        self.repository = repository
        self.run = run
        if not transaction_id or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in transaction_id):
            raise Refusal("Invalid transaction identifier")
        self.transaction_id = transaction_id
        self.record = lambda *args, **kwargs: None
        self.merge_sha = None
        self.survivors = []
        self.native = None

    def set_recorder(self, recorder):
        self.record = recorder

    def _backup_name(self, number):
        return f"refs/howdy/backups/{self.transaction_id}/{number}"

    def _same_stack(self, plan):
        if plan["stack_number"] is None:
            if len(plan["remote_snapshot"]) != 1:
                raise Refusal("Ungrouped stage must contain one verified layer")
            observed = ungrouped_snapshot(self.repository, plan["remote_snapshot"][0]["number"],
                                          plan["default_branch"], run=self.run)
        else:
            observed = discover_stack(self.repository, number=plan["stack_number"], run=self.run)
        expected = [(p["number"], p["headRefName"], p["baseRefName"], p["headRefOid"], p["baseRefOid"])
                    for p in plan["remote_snapshot"]]
        actual = [(b["pr"]["number"], b["name"], b["base"], b["native_head"], b["native_base"])
                  for b in observed["branches"]]
        if actual != expected or observed["trunk"] != plan["default_branch"]:
            raise Refusal("Native stack differs from the transaction plan")
        return observed

    def _same_refs(self, plan):
        for remote in plan["remote_snapshot"]:
            if (remote_branch_head(self.path, remote["headRefName"]) != remote["headRefOid"]
                    or remote_branch_head(self.path, remote["baseRefName"]) != remote["baseRefOid"]):
                raise Refusal("Remote branch changed since preflight")

    def _check_worktrees(self, plan):
        affected = {p["headRefName"] for p in plan["remote_snapshot"]}
        affected.update(p["baseRefName"] for p in plan["remote_snapshot"])
        refusals = worktree_refusals(worktree_inventory(self.path), affected, plan["default_branch"])
        if refusals:
            raise Refusal("; ".join(refusals))

    def _check_inventory(self, entries):
        validate_open_pr_inventory(self.repository, entries, open_pr_inventory(self.repository, run=self.run))

    def _check_policy(self, plan):
        refreshed = inspect_constraints(self.repository, {**plan, "refusals": []}, plan["merge_method"], run=self.run)
        if refreshed["refusals"]:
            raise Refusal("Current repository rules refuse the operation: " + "; ".join(refreshed["refusals"]))

    def _check_survivor_holds(self, plan):
        for entry in plan["before"]:
            remote = remote_pr(self.repository, entry["number"], run=self.run)
            if has_hold(remote):
                raise Refusal(f"PR #{entry['number']} has an explicit hold marker; stack mutation refused")

    def validate(self, plan):
        require_publication_fence(self.fence, self.repository)
        if len(plan["selected"]) != 1 or plan["merge_order"] != plan["selected"]:
            raise Refusal("Execution currently requires exactly one selected layer")
        if plan.get("repository") != self.repository:
            raise Refusal("Plan repository differs from transaction repository")
        check_origin(self.path, self.repository)
        self._check_worktrees(plan)
        self.native = self._same_stack(plan)
        self._same_refs(plan)
        self._check_inventory(plan["before"])
        self._check_policy(plan)
        self._check_survivor_holds(plan)
        self.original = {p["number"]: p for p in plan["remote_snapshot"]}
        self.selected = self.original[plan["selected"][0]]
        remote = remote_pr(self.repository, self.selected["number"], run=self.run)
        validate_remote(remote, self.selected["headRefName"], self.selected["baseRefName"])
        validate_stage_gate(remote, self.selected, plan.get("fresh_context_since"))

    def backup(self, plan):
        refs = []
        for remote in plan["remote_snapshot"]:
            number = remote["number"]
            fetch_exact(self.path, remote["headRefName"], remote["headRefOid"])
            fetch_exact(self.path, remote["baseRefName"], remote["baseRefOid"])
            git_at(self.path, "merge-base", "--is-ancestor", remote["baseRefOid"], remote["headRefOid"])
            if plan["merge_method"] == "rebase" and number == self.selected["number"]:
                # Before changing native grouping, refuse source histories for
                # which an exact per-commit rebase proof cannot be established.
                rebase_source_history(self.path, remote["baseRefOid"], remote["headRefOid"])
            ref = self._backup_name(number)
            self.record("backup_intent", number=number, ref=ref, sha=remote["headRefOid"])
            ensure_backup_ref(self.path, ref, remote["headRefOid"])
            refs.append(ref)
            self.record("backup_created", number=number, ref=ref)
        return refs

    def dissolve(self, plan):
        require_publication_fence(self.fence, self.repository)
        self._check_worktrees(plan)
        self._same_refs(plan)
        if self._same_stack(plan) != self.native:
            raise Refusal("Native stack changed before unstack")
        self._check_inventory(plan["before"])
        self._check_policy(plan)
        self._check_survivor_holds(plan)
        # Backups and other reads can outlast a check or review refresh.
        # Revalidate every selected stage before even dissolving grouping,
        # with the freshness boundary applied additionally when present.
        self.revalidate(self.selected["number"], plan)
        if self.native["number"] is not None:
            require_publication_fence(self.fence, self.repository)
            unstack_native(self.repository, self.native, authorized=True, run=self.run, fence=self.fence)

    def revalidate(self, number, plan):
        if number != self.selected["number"]:
            raise Refusal("Attempted merge outside selection")
        self._check_worktrees(plan)
        self._same_refs(plan)
        remote = remote_pr(self.repository, number, run=self.run)
        validate_remote(remote, self.selected["headRefName"], self.selected["baseRefName"])
        validate_stage_gate(remote, self.selected, plan.get("fresh_context_since"))

    def merge(self, number, plan):
        if number != self.selected["number"]:
            raise Refusal("Attempted merge outside selection")
        self._check_inventory(plan["before"])
        self._check_survivor_holds(plan)
        for remote in plan["remote_snapshot"]:
            if stack_memberships(self.repository, remote["number"], run=self.run):
                raise Refusal("Stack member regrouped before merge")
        def record_gate(evidence):
            self.record("merge_gate", number=number, fresh_context_since=plan.get("fresh_context_since"),
                        evidence=evidence)
        result = guarded_merge(self.repository, self.selected, plan["merge_method"],
                               authorized=True, run=self.run, fence=self.fence, trunk=plan["default_branch"],
                               fresh_since=plan.get("fresh_context_since"), record_gate=record_gate)
        self.merge_sha = result["sha"]
        return result

    def repair_and_retarget(self, plan, authorized):
        old = self.selected
        if not self.merge_sha:
            raise Refusal("Missing confirmed merge result")
        if plan["repairs"] and not authorized:
            raise Refusal("Explicit repair authorization required")
        parent = old["baseRefName"]
        fetch_exact(self.path, parent, self.merge_sha)
        # Tree equality alone does not prove the captured target's history
        # survived. Journal the actual merge history before any survivor write.
        proof = verify_merge_history(self.path, old, plan["merge_method"], self.merge_sha)
        self.record("merge_history_verified", proof=proof)
        if remote_branch_head(self.path, old["headRefName"]) != old["headRefOid"]:
            raise Refusal("Selected branch changed or was removed")
        heads = {plan["default_branch"]: plan["remote_snapshot"][0]["baseRefOid"]}
        for p in plan["remote_snapshot"]:
            heads[p["headRefName"]] = p["headRefOid"]
        heads[parent] = self.merge_sha
        results = []
        self.survivors = []
        current_entries = [dict(e) for e in plan["before"] if e["number"] != old["number"]]
        self._check_inventory(current_entries)
        for entry in plan["after"]:
            number, branch, base = entry["number"], entry["branch"], entry["base"]
            original = self.original[number]
            old_head, old_base = original["headRefOid"], original["baseRefOid"]
            expected_head, new_base = heads[branch], heads[base]
            if remote_branch_head(self.path, branch) != expected_head or remote_branch_head(self.path, base) != new_base:
                raise Refusal("Survivor or replacement base changed")
            if branch == parent:
                proof = {"verified": True, "kind": "parent receives selected patch", "head": expected_head}
            elif old_base != new_base:
                # Check whether an unchanged branch already represents the intended patch.
                try:
                    git_at(self.path, "merge-base", "--is-ancestor", new_base, old_head)
                    proof = verify_surviving_patch(old_base, old_head, new_base, old_head, self.path)
                    proof["head"] = old_head
                except (Refusal, subprocess.CalledProcessError):
                    rules = branch_rules(self.repository, branch, run=self.run)
                    protected = branch_protection(self.repository, branch, run=self.run)
                    if rewrite_restricted(rules, protected):
                        raise Refusal("Branch rewrite is restricted")
                    self.record("repair_branch_intent", number=number, branch=branch,
                                old_head=old_head, new_base=new_base, backup_ref=self._backup_name(number))
                    def push_intent(result_head):
                        require_publication_fence(self.fence, self.repository)
                        self._check_inventory(current_entries)
                        if has_hold(remote_pr(self.repository, number, run=self.run)):
                            raise Refusal("Survivor acquired an explicit hold; repair refused")
                        check_origin(self.path, self.repository)
                        self.record("repair_push_intent", number=number, head=result_head,
                                    backup_ref=self._backup_name(number))
                    def push_confirmed(result_head):
                        self.record("repair_push_confirmed", number=number, head=result_head)
                    proof = repair_branch(self.path, branch, old_base, old_head, base, new_base,
                                          self._backup_name(number), authorized=authorized,
                                          on_push_intent=push_intent, on_push_confirmed=push_confirmed,
                                          fence=self.fence, publication_repository=self.repository)
                    self.record("repair_branch_verified", number=number, head=proof["head"])
                expected_head = proof["head"]
                heads[branch] = expected_head
            else:
                proof = verify_surviving_patch(old_base, old_head, new_base, expected_head, self.path)
                proof["head"] = expected_head
            if original["baseRefName"] != base:
                self._check_inventory(current_entries)
                self.record("retarget_pr_intent", number=number, base=base, head=expected_head)
                retarget_pr(self.repository, number, branch, expected_head,
                            original["baseRefName"], old_base, base, new_base,
                            authorized=authorized, run=self.run, fence=self.fence)
                self.record("retarget_pr_verified", number=number, base=base)
                next(e for e in current_entries if e["number"] == number)["base"] = base
            self.survivors.append({**entry, "head_sha": expected_head, "base_sha": new_base})
            results.append({"number": number, "branch": branch, "base": base,
                            "base_sha": new_base, **proof})
        return results

    def relink(self, plan):
        require_publication_fence(self.fence, self.repository)
        self._check_inventory(plan["after"])
        for entry in plan["after"]:
            if has_hold(remote_pr(self.repository, entry["number"], run=self.run)):
                raise Refusal(f"PR #{entry['number']} has an explicit hold marker; relink refused")
        verify_published_selection(self.repository, self.selected, self.merge_sha, run=self.run)
        self.relinked = relink_native(self.repository, self.survivors, authorized=True, run=self.run, fence=self.fence)
        return self.relinked

    def verify(self, plan):
        selected = json.loads(self.run("gh", "pr", "view", str(self.selected["number"]),
                                       "--repo", self.repository, "--json", "number,state,headRefOid,mergeCommit"))
        if (selected["number"] != self.selected["number"] or selected["state"] != "MERGED"
                or selected["headRefOid"] != self.selected["headRefOid"]
                or (selected.get("mergeCommit") or {}).get("oid") != self.merge_sha):
            raise Refusal("Selected PR's published merge could not be verified")
        self._check_inventory(plan["after"])
        verification = []
        expected_refs = [(self.selected["headRefName"], self.selected["headRefOid"]),
                         (self.selected["baseRefName"], self.merge_sha)]
        for entry in self.survivors:
            remote = remote_pr(self.repository, entry["number"], run=self.run)
            validate_pr_identity(remote, entry["number"], entry["branch"], entry["head_sha"],
                                 entry["base"], entry["base_sha"])
            verification.append({"number": entry["number"], "head": entry["head_sha"],
                                 "base": entry["base_sha"], "review": remote["reviewDecision"],
                                 "checks": remote["statusCheckRollup"], "queue": remote["queue"]})
            expected_refs.extend([(entry["branch"], entry["head_sha"]),
                                  (entry["base"], entry["base_sha"])])
        # A native stack's payload and per-PR listings are separate observations:
        # both must establish the final group, excluding the merged selection.
        group = verify_group_membership(self.repository, self.survivors, run=self.run)
        if stack_memberships(self.repository, selected["number"], run=self.run):
            raise Refusal("Selected merged PR remains grouped")
        if len(self.survivors) > 1:
            if (not self.relinked["relinked"] or group is None
                    or group != self.relinked["stack_number"]):
                raise Refusal("Verified native stack membership differs from surviving PRs")
            observed = discover_stack(self.repository, number=group, run=self.run)
            actual = [(b["pr"]["number"], b["name"], b["base"], b["native_head"], b["native_base"])
                      for b in observed["branches"]]
            expected = [(e["number"], e["branch"], e["base"], e["head_sha"], e["base_sha"])
                        for e in self.survivors]
            if observed["trunk"] != plan["default_branch"] or actual != expected:
                raise Refusal("Verified native stack differs from surviving PRs")
        elif self.relinked["relinked"] or group is not None:
            raise Refusal("Expected zero or one ungrouped survivor")
        # PR/native OIDs can lag named refs. Independently verify the selected
        # branch (retained for recovery), actual merge target and every survivor
        # before declaring completion, including the final zero-survivor stage.
        require_named_refs(self.repository, expected_refs, run=self.run)
        return {"selected": [selected["number"]], "merge_sha": self.merge_sha,
                "survivors": verification, "branch_ref_verification": dict(expected_refs),
                "fresh_review_required_on_changed_heads": True}



def verify_group_membership(repository, entries, run=command):
    memberships = [stack_memberships(repository, entry["number"], run=run) for entry in entries]
    if any(len(m) > 1 for m in memberships) or (any(memberships) and len(set(memberships)) != 1):
        raise Refusal("Partial or ambiguous native stack membership")
    return memberships[0][0] if memberships and memberships[0] else None


def verify_recovery_entries(repository, entries, run=command):
    """Independently establish exact PR, queue, inventory and named-ref evidence."""
    validate_open_pr_inventory(repository, entries, open_pr_inventory(repository, run=run))
    refs, queues = [], []
    for entry in entries:
        number, head, base_sha = entry["number"], entry["head_sha"], entry["base_sha"]
        validate_pr_identity(read_pr_identity(repository, number, run=run),
                             number, entry["branch"], head, entry["base"], base_sha)
        queue = queue_snapshot(repository, number, run=run)
        if (queue["headRefOid"] != head or queue["baseRefOid"] != base_sha
                or queue["mergeQueueEntry"] is not None or queue["autoMergeRequest"] is not None):
            raise Refusal("Recovery member changed or is queued")
        queues.append({"number": number, "mergeQueueEntry": queue["mergeQueueEntry"],
                       "autoMergeRequest": queue["autoMergeRequest"]})
        refs.extend([(entry["branch"], head), (entry["base"], base_sha)])
    require_named_refs(repository, refs, run=run)
    return {"branch_ref_verification": dict(refs), "queue_verification": queues}


def verify_or_restore_group(repository, entries, trunk, receipt, receipt_path, run=command, fence=None,
                            verify_selection=None):
    stack_number = verify_group_membership(repository, entries, run=run)
    if stack_number is None:
        verify_recovery_entries(repository, entries, run=run)
        if verify_selection is not None:
            verify_selection()
        receipt["events"].append({"event": "recovery_relink_intent", "at": datetime.now(timezone.utc).isoformat()})
        save_receipt(receipt_path, receipt)
        if verify_selection is not None:
            verify_selection()
        require_publication_fence(fence, repository)
        relinked = relink_native(repository, entries, authorized=True, run=run, fence=fence)
        stack_number = relinked.get("stack_number")
    else:
        relinked = {"relinked": True, "stack_number": stack_number}
    if stack_number is not None:
        native = discover_stack(repository, number=stack_number, run=run)
        actual = [(b["pr"]["number"], b["name"], b["base"], b["native_head"], b["native_base"]) for b in native["branches"]]
        expected = [(e["number"], e["branch"], e["base"], e["head_sha"], e["base_sha"]) for e in entries]
        if native["trunk"] != trunk or actual != expected:
            raise Refusal("Recovered stack does not match verified topology")
    elif len(entries) > 1:
        raise Refusal("Expected multiple PRs to be grouped")
    # A relink response or already-existing stack is not proof of the final
    # underlying refs, hold, queue or inventory. Recheck all of them and the
    # per-member listings before the caller records restored/completed state.
    evidence = verify_recovery_entries(repository, entries, run=run)
    if verify_group_membership(repository, entries, run=run) != stack_number:
        raise Refusal("Recovered stack membership changed during final verification")
    return {**relinked, **evidence}


def restore_unmerged_group(receipt, receipt_path, repository_path, run=command, fence=None):
    """Restore grouping only if a pre-merge interruption left every ref intact."""
    plan = receipt["plan"]
    events = receipt.get("events", [])
    if (receipt.get("state") != "interrupted" or receipt.get("merged")
            or any(e.get("event") == "merge_intent" for e in events)
            or not any(e.get("event") == "dissolve_intent" for e in events)):
        raise Refusal("Receipt does not prove an interruption before any merge attempt")
    repository = plan["repository"]
    check_origin(repository_path, repository)
    snapshots = {row["number"]: row for row in plan["remote_snapshot"]}
    if len(snapshots) != len(plan["before"]):
        raise Refusal("Receipt lacks the original stack snapshot")
    entries = []
    for entry in plan["before"]:
        captured = snapshots[entry["number"]]
        remote = remote_pr(repository, entry["number"], run=run)
        validate_remote(remote, entry["branch"], entry["base"])
        if stage_context([remote]) != stage_context([captured]):
            raise Refusal("Original PR changed since unstack")
        fetch_exact(repository_path, entry["branch"], captured["headRefOid"])
        fetch_exact(repository_path, entry["base"], captured["baseRefOid"])
        git_at(repository_path, "merge-base", "--is-ancestor", captured["baseRefOid"], captured["headRefOid"])
        entries.append({**entry, "head_sha": captured["headRefOid"], "base_sha": captured["baseRefOid"]})
    receipt["relink_result"] = verify_or_restore_group(
        repository, entries, plan["default_branch"], receipt, receipt_path, run=run, fence=fence)
    receipt["state"] = "restored"
    receipt["events"].append({"event": "original_group_restored", "at": datetime.now(timezone.utc).isoformat()})
    receipt["warning"] = "No selected PR was merged. Re-plan from current state; do not resume the interrupted merge."
    save_receipt(receipt_path, receipt)
    return receipt


def recover_relink(receipt, receipt_path, repository_path, authorized=False, run=command, fence=None):
    """Resume only verification and relinking after a fully recorded repair."""
    if not authorized:
        raise Refusal("Explicit recovery authorization required")
    plan = receipt["plan"]
    if receipt.get("state") in {"complete", "restored"}:
        return receipt
    require_publication_fence(fence, plan["repository"])
    if not receipt.get("merged"):
        return restore_unmerged_group(receipt, receipt_path, repository_path, run=run, fence=fence)
    if (receipt.get("state") != "interrupted" or receipt.get("merged") != plan["selected"]
            or len(plan["selected"]) != 1):
        raise Refusal("Receipt does not prove a completed single-layer merge")
    result = receipt.get("repair_result")
    if (not isinstance(result, list) or len(result) != len(plan["after"])
            or any(not isinstance(p, dict) or p.get("verified") is not True for p in result)):
        raise Refusal("Receipt lacks completed patch verification for all survivors")
    repository = plan["repository"]
    check_origin(repository_path, repository)
    original = {p["number"]: p for p in plan["remote_snapshot"]}
    selected = original[plan["selected"][0]]
    events = receipt.get("events", [])
    merge_sha, _, repairs_index = confirmed_merge_journal(events, selected["number"])
    validate_recorded_merge_gate(plan, selected, events)
    saved_history = recorded_merge_history(plan, selected, events, merge_sha, repairs_index)
    def verify_selection():
        verify_published_selection(repository, selected, merge_sha, run=run)
    verify_selection()
    fetch_exact(repository_path, selected["headRefName"], selected["headRefOid"])
    fetch_exact(repository_path, selected["baseRefName"], merge_sha)
    if verify_merge_history(repository_path, selected, plan["merge_method"], merge_sha) != saved_history:
        raise Refusal("Recorded merge history differs from recomputed Git evidence")
    survivors = []
    for entry, proof in zip(plan["after"], result):
        if any(proof.get(key) != entry[key] for key in ("number", "branch", "base")):
            raise Refusal("Recorded survivor topology differs from plan")
        head, base_sha = proof.get("head"), proof.get("base_sha")
        if not full_sha(head) or not full_sha(base_sha):
            raise Refusal("Recorded survivor lacks exact Git identities")
        remote = remote_pr(repository, entry["number"], run=run)
        validate_remote(remote, entry["branch"], entry["base"])
        if remote["headRefOid"] != head or remote["baseRefOid"] != base_sha:
            raise Refusal("Survivor changed since completed repair")
        fetch_exact(repository_path, entry["branch"], head)
        fetch_exact(repository_path, entry["base"], base_sha)
        old = original[entry["number"]]
        if entry["branch"] != selected["baseRefName"]:
            observed = verify_surviving_patch(old["baseRefOid"], old["headRefOid"],
                                              base_sha, head, repository_path)
            if any(proof.get(key) != observed[key] for key in ("before", "after", "proof")):
                raise Refusal("Recorded survivor patch digests differ from recomputed Git evidence")
        elif head != merge_sha:
            raise Refusal("Merged parent differs from captured merge")
        survivors.append({**entry, "head_sha": head, "base_sha": base_sha})
    updated = {e["number"]: (e["branch"], e["base"], e["head_sha"], e["base_sha"]) for e in survivors}
    validate_completed_patch_evidence({"after": plan["after"], "configured_base": selected["baseRefName"]},
                                      receipt, stage_context(plan["remote_snapshot"]), updated, merge_sha)
    verify_selection()
    relinked = verify_or_restore_group(repository, survivors, plan["default_branch"],
                                      receipt, receipt_path, run=run, fence=fence,
                                      verify_selection=verify_selection)
    adapter = SingleExtractionAdapter(repository_path, repository, "recovery", run=run)
    adapter.selected, adapter.merge_sha, adapter.survivors, adapter.relinked = selected, merge_sha, survivors, relinked
    receipt["verification"] = adapter.verify(plan)
    receipt["relink_result"] = relinked
    receipt["state"] = "complete"
    receipt["completed_at"] = datetime.now(timezone.utc).isoformat()
    receipt["events"].append({"event": "recovery_verified", "at": receipt["completed_at"]})
    save_receipt(receipt_path, receipt)
    return receipt


def read_named_commit(repository, name, run=command):
    """Read and validate a named branch ref rather than a cached PR base OID."""
    path = f"repos/{repository}/git/ref/heads/{quote(name, safe='/')}"
    try:
        data = json.loads(run("gh", "api", path))
    except MissingPrerequisite:
        raise
    except Refusal as exc:
        raise Refusal(f"Unable to read branch {name}; it may be deleted, or GitHub access failed") from exc
    obj = data.get("object") if isinstance(data, dict) else None
    sha = obj.get("sha") if isinstance(obj, dict) else None
    if (not isinstance(obj, dict) or data.get("ref") != "refs/heads/" + name
            or obj.get("type") != "commit" or not isinstance(sha, str)
            or len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha)):
        raise Refusal(f"Unable to verify exact branch ref identity: {name}")
    return sha


def require_named_refs(repository, refs, run=command):
    """Independently compare named branch tips immediately before publication."""
    expected = {}
    for name, sha in refs:
        if name in expected and expected[name] != sha:
            raise Refusal(f"Conflicting expected branch identities: {name}")
        expected[name] = sha
    for name, sha in expected.items():
        if read_named_commit(repository, name, run=run) != sha:
            raise Refusal(f"Named branch changed at publication boundary: {name}")


def verify_snapshot_refs(repository, remotes, run=command):
    """Read named Git refs directly; PR/native stack OIDs can lag branch tips.

    GitHub records a PR's base OID when its branch is pushed, not when the base
    advances. Return the observed tips and a message for each PR whose trunk
    base has moved; callers must treat those messages as plan refusals.

    These read-only observations detect disagreement, not an atomic snapshot or
    a publication fence. Mutation still requires an independently enforced fence.
    """
    heads = {remote["headRefName"]: remote["headRefOid"] for remote in remotes}
    observed = {}
    for name in sorted(set(heads) | {remote["baseRefName"] for remote in remotes}):
        sha = read_named_commit(repository, name, run=run)
        if name in heads and sha != heads[name]:
            raise Refusal(f"Branch ref changed since PR snapshot: {name}")
        observed[name] = sha
    stale = []
    for remote in remotes:
        number, base, recorded = remote["number"], remote["baseRefName"], remote["baseRefOid"]
        if recorded == observed[base]:
            continue
        if base in heads:
            raise Refusal(f"PR #{number}: recorded base differs from the head of {base}; "
                          "restack the branch on it and push")
        stale.append(f"PR #{number}: {base} has moved since the PR's base was recorded; "
                     "update the PR branch and push")
    return observed, stale


def snapshot(number=None, anchor=None, allow_ungrouped=False, run=command):
    try:
        run("gh", "auth", "status", "--hostname", "github.com")
    except Refusal as exc:
        raise MissingPrerequisite("Authenticated GitHub CLI access is required") from exc
    repo = json.loads(run("gh", "repo", "view", "--json", "nameWithOwner,defaultBranchRef"))
    if allow_ungrouped and number is None:
        data = ungrouped_snapshot(repo["nameWithOwner"], anchor, repo["defaultBranchRef"]["name"], run=run)
    else:
        data = discover_stack(repo["nameWithOwner"], number, anchor, run=run)
    for branch in data["branches"]:
        pr = branch.get("pr") or {}
        if not pr.get("number"):
            raise Refusal("Stack branch has no PR")
        remote = remote_pr(repo["nameWithOwner"], pr["number"], run=run)
        validate_remote(remote, branch["name"], branch.get("base"))
        if (remote["headRefOid"] != branch["native_head"]
                or remote["baseRefOid"] != branch["native_base"]):
            raise Refusal("Native stack and PR snapshot SHAs disagree")
        branch["remote"] = remote
    current = run("git", "rev-parse", "--show-toplevel")
    repo["worktrees"] = worktree_inventory(current, git=lambda path, *args: run("git", "-C", str(path), *args))
    repo["worktree_status"] = next(w["dirty"] for w in repo["worktrees"] if w["current"])
    repo["open_prs"] = open_pr_inventory(repo["nameWithOwner"], run=run)
    repo["branch_ref_snapshot"], repo["stale_bases"] = verify_snapshot_refs(
        repo["nameWithOwner"], [branch["remote"] for branch in data["branches"]], run=run)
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
    trunk = result.get("default_branch") or result["before"][0]["base"]
    default_branch = (settings.get("defaultBranchRef") or {}).get("name")
    if default_branch != trunk:
        result["refusals"].append("Repository default branch is unknown or differs from the stack trunk")
    selected = set(result["selected"])
    # Use the actual configured base at each stage, not bases that an earlier
    # selected merge will collapse before the later stage.
    targets = ({stage["configured_base"] for stage in result["stages"]} if result.get("stages")
               else {entry["base"] for entry in result["before"] if entry["number"] in selected})
    # Include branches that may be rewritten before their own selected stage,
    # not just branches surviving the entire transaction.
    rewrites = {entry["branch"] for entry in result["repairs"]}
    for stage in result.get("stages", []):
        possible = set(stage["possible_repairs"])
        rewrites.update(entry["branch"] for entry in stage["before"] if entry["number"] in possible)
    # Unstacking removes inherited protection for all members until grouping
    # is restored, including survivors and layers selected for later stages.
    exposed_bases = {entry["base"] for entry in result["before"]} if selected else set()
    inspected = targets | rewrites | exposed_bases | {trunk}
    result["branch_rules"] = {branch: branch_rules(repository, branch, run=run)
                              for branch in sorted(inspected)}
    result["branch_protection"] = {branch: branch_protection(repository, branch, run=run)
                                   for branch in sorted(inspected)}
    result["stack_trunk_protection"] = {"branch": trunk, "rules": result["branch_rules"][trunk],
                                         "protected": result["branch_protection"][trunk]}
    for branch in sorted(targets):
        if any(rule.get("type") == "merge_queue" for rule in result["branch_rules"][branch]):
            result["refusals"].append(f"{branch}: merge queue required")
    for branch in sorted(targets | exposed_bases):
        refusal = inherited_policy_refusal(trunk, branch, result["branch_rules"][trunk],
                                           result["branch_protection"][trunk])
        if refusal:
            result["refusals"].append(refusal)
    for branch in rewrites:
        if rewrite_restricted(result["branch_rules"][branch], result["branch_protection"][branch]):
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
    for stage in result.get("stages", []):
        print(f"Stage #{stage['number']} into {stage['configured_base']} (fresh snapshot required)")
    if result.get("remote_snapshot"):
        print("Captured PR heads and bases:")
        for remote in result["remote_snapshot"]:
            print(f"  #{remote['number']} head={remote['headRefOid']} base={remote['baseRefOid']}"
                  f" review={remote.get('reviewDecision')} mergeable={remote.get('mergeable')}"
                  f" draft={remote.get('isDraft')} queue=clear")
            for check in remote.get("statusCheckRollup") or []:
                name = check.get("name") or check.get("context") or "check"
                print(f"    {name}: {check.get('conclusion') or check.get('state') or 'UNKNOWN'}")
    if isinstance(result.get("worktrees"), list):
        print("Local worktrees:")
        for worktree in result["worktrees"]:
            status = ("dirty" if worktree["dirty"] else "clean") if worktree["dirty"] is not None else "unknown"
            print(f"  {worktree['path']} ({worktree.get('branch') or 'detached'}): {status}")
    for branch, rules in result.get("branch_rules", {}).items():
        print(f"  Rules for {branch}: protected={result.get('branch_protection', {}).get(branch)}, "
              + ", ".join(rule.get("type", "unknown") for rule in rules))
    if result.get("worktree_status"):
        print("Current worktree has changes; see JSON plan.")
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


def build_preflight(stack, repo, selected, method=None, run=command):
    result = validate_snapshot(stack, repo, selected, repo["open_prs"])
    result["default_branch"] = repo["defaultBranchRef"]["name"]
    if method is not None:
        result = inspect_constraints(repo["nameWithOwner"], result, method, run=run)
    result["remote_snapshot"] = [b["remote"] for b in stack["branches"]]
    result["branch_ref_snapshot"] = repo["branch_ref_snapshot"]
    result["refusals"].extend(repo["stale_bases"])
    result["worktrees"] = repo["worktrees"]
    result["worktree_status"] = repo["worktree_status"]
    if isinstance(repo["worktrees"], list):
        affected = {p["headRefName"] for p in result["remote_snapshot"]}
        affected.update(p["baseRefName"] for p in result["remote_snapshot"])
        result["refusals"].extend(worktree_refusals(repo["worktrees"], affected,
                                                     repo["defaultBranchRef"]["name"],
                                                     rewrites=method is not None))
    result["repository"] = repo["nameWithOwner"]
    result["stack_number"] = stack["number"]
    result["default_branch"] = repo["defaultBranchRef"]["name"]
    if method is not None:
        result["publication_fence"] = "required; no live provider configured"
        result["warnings"].append("Live mutation requires an independently enforced publication fence")
    else:
        result["warnings"].append("Verify covers topology, commit continuity and worktrees only; "
                                  "approvals, checks, holds and patches were not evaluated")
    return result


def make_receipt_path(repository_path):
    common = Path(git_at(repository_path, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    transaction_id = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S").lower() + "-" + uuid4().hex
    return common / "howdy" / "stack-transactions" / (transaction_id + ".json"), transaction_id


def execute_plan(result, receipt_path, transaction_id, repository_path, repair_authorized,
                 run=command, resume=False, fence=None):
    """Execute the captured plan with per-stage snapshots and isolated adapters."""
    require_publication_fence(fence, result["repository"])
    def capture(number, stack_number):
        stack, repo = snapshot(stack_number, number, allow_ungrouped=stack_number is None, run=run)
        return build_preflight(stack, repo, [number], result["merge_method"], run=run)

    def adapter(index, stage):
        return SingleExtractionAdapter(repository_path, result["repository"],
                                       f"{transaction_id}-{index:03d}", run=run, fence=fence)
    return run_staged_transaction(result, capture, adapter, receipt_path,
                                  authorized=True, repair_authorized=repair_authorized, resume=resume)


def preflight_exit_code(result):
    refusals = result.get("refusals", [])
    if not refusals:
        return 0
    return 1 if set(refusals) <= set(result.get("check_failures", [])) else 4


def actions_error(message):
    if os.environ.get("GITHUB_ACTIONS", "").casefold() == "true":
        escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print(f"::error::{escaped}", file=sys.stderr)


def report_error(operation, code, message, as_json=False, result=None):
    print(f"stack: {message}", file=sys.stderr)
    actions_error(message)
    if as_json:
        payload = dict(result or {"schema_version": 1, "operation": "stack." + operation,
                                  "refusals": [], "warnings": [], "receipt": None})
        payload["exit_code"] = code
        payload["error"] = message
        print(json.dumps(payload, indent=2))
    return code


def authorize_execution(result, yes, repair_branches, quiet=False):
    if result["refusals"]:
        if preflight_exit_code(result) == 1:
            raise CheckFailure("Preflight checks did not pass")
        raise Refusal("Preflight contains unresolved refusals")
    if any(stage["possible_repairs"] for stage in result.get("stages", [])) and not repair_branches:
        raise Refusal("Run a dry-run and explicitly authorize repairs with --repair-branches")
    if yes:
        return
    if not sys.stdin.isatty():
        raise Refusal("Noninteractive execution requires --yes after reviewing the plan")
    answer = input("Execute only the planned PR merges and repairs? Type yes to continue: ")
    if answer.strip().casefold() != "yes":
        raise Refusal("Transaction was not authorized")


def json_requested(argv):
    return ("--format=json" in argv or "--plan=json" in argv or
            any(a in {"--format", "--plan"} and b == "json" for a, b in zip(argv, argv[1:])) or
            bool(argv and argv[0] == "recover"))


class StackArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        if json_requested(sys.argv[1:]):
            raise InvalidConfiguration("Invalid command arguments; see --help")
        super().error(message)


def main(fence=None):
    parser = StackArgumentParser()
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
    merge.add_argument("--yes", action="store_true")
    merge.add_argument("--repair-branches", action="store_true")
    verify = sub.add_parser("verify")
    verify.add_argument("--stack-number", type=int)
    verify.add_argument("--format", choices=["human", "json"], default="human")
    verify.add_argument("--quiet", action="store_true")
    recover = sub.add_parser("recover")
    recover.add_argument("receipt")
    recovery_action = recover.add_mutually_exclusive_group()
    recovery_action.add_argument("--resume", action="store_true")
    recovery_action.add_argument("--relink", action="store_true")
    recover.add_argument("--yes", action="store_true")
    recover.add_argument("--repair-branches", action="store_true")
    try:
        args = parser.parse_args()
    except InvalidConfiguration as exc:
        operation = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] in {"merge", "verify", "recover"} else "unknown"
        return report_error(operation, 2, str(exc), as_json=True)
    as_json = getattr(args, "format", None) == "json" or getattr(args, "plan", None) == "json" or args.operation == "recover"
    result = None
    try:
        if args.operation == "recover":
            with open(args.receipt, encoding="utf-8") as f:
                receipt = json.load(f)
            if not isinstance(receipt, dict) or not isinstance(receipt.get("plan"), dict):
                raise InvalidConfiguration("Receipt is not a stack transaction receipt")
            if not (args.resume or args.relink):
                print(json.dumps(recovery_plan(receipt, args.receipt), indent=2))
                return 0
            if args.resume and receipt.get("operation") != "stack.staged_merge":
                raise Refusal("Resume requires a staged parent receipt")
            result = receipt["plan"]
            repository_path = Path(command("git", "rev-parse", "--show-toplevel"))
            common = Path(git_at(repository_path, "rev-parse", "--path-format=absolute", "--git-common-dir"))
            receipt_path = Path(args.receipt).resolve()
            if receipt_path.parent != (common / "howdy" / "stack-transactions").resolve():
                raise Refusal("Receipt is outside this repository's transaction directory")
            check_origin(repository_path, result["repository"])
            if args.relink:
                if not args.yes:
                    raise Refusal("Relink recovery requires --yes after reviewing the receipt")
                recovered = recover_relink(receipt, receipt_path, repository_path, authorized=True, fence=fence)
                print(json.dumps(recovered, indent=2))
                return 0
            with redirect_stdout(sys.stderr):
                print_plan(result)
                authorize_execution(result, args.yes, args.repair_branches)
            resumed = execute_plan(result, receipt_path, receipt_path.stem, repository_path,
                                   args.repair_branches, resume=True, fence=fence)
            print(json.dumps(resumed, indent=2))
            return 0
        anchor = None
        if args.operation == "merge":
            if (args.start is None) != (args.end is None):
                raise InvalidConfiguration("--from and --to must be supplied together")
            anchor = args.only[0] if args.only else args.through or args.start
        stack, repo = snapshot(args.stack_number, anchor)
        numbers = [(b.get("pr") or {}).get("number") for b in stack["branches"]]
        method = None
        if args.operation == "verify":
            selected = []
        else:
            selected = select(numbers, args.only, args.through, args.start, args.end)
            method = args.merge_method
        result = build_preflight(stack, repo, selected, method)
        if args.operation == "verify" or args.dry_run or args.plan:
            code = preflight_exit_code(result)
            result["exit_code"] = code
            print_plan(result, as_json=as_json, quiet=args.quiet)
            if code:
                actions_error("Stack preflight refused; inspect the plan")
            return code
        # Plan first, then obtain explicit authorization before creating a receipt or touching Git.
        with redirect_stdout(sys.stderr):
            print_plan(result, quiet=args.quiet and args.yes)
            authorize_execution(result, args.yes, args.repair_branches)
        require_publication_fence(fence, result["repository"])
        repository_path = Path(command("git", "rev-parse", "--show-toplevel"))
        receipt_path, transaction_id = make_receipt_path(repository_path)
        result["receipt"] = str(receipt_path)
        try:
            receipt = execute_plan(result, receipt_path, transaction_id, repository_path,
                                   args.repair_branches, fence=fence)
        except Refusal as exc:
            diagnostic = str(exc) if isinstance(exc, Interrupted) else "Transaction stopped"
            return report_error(args.operation, 1, f"{diagnostic}. Inspect receipt: {receipt_path}",
                                as_json, result)
        if as_json:
            print(json.dumps(receipt, indent=2))
        elif not args.quiet:
            print("Merged: " + ", ".join(f"#{n}" for n in receipt["merged"]))
            print(f"Verified receipt: {receipt_path}")
        return 0
    except Refusal as exc:
        return report_error(args.operation, exc.exit_code, str(exc), as_json, result)
    except (ValueError, KeyError, OSError, TypeError, AttributeError):
        # Raw subprocess/remote payload errors may include sensitive data.
        return report_error(args.operation, 2, "Invalid or unreadable configuration or snapshot", as_json, result)


if __name__ == "__main__":
    sys.exit(main())
