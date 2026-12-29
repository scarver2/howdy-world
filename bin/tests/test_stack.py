#!/usr/bin/env python3
# bin/tests/test_stack.py
import importlib.util
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("stack", pathlib.Path(__file__).parents[1] / "stack.py")
stack = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stack)


def inventory_entry(number, head, base, head_repo="example/repo"):
    return {"number": number, "headRefName": head, "baseRefName": base,
            "headRepository": head_repo, "baseRepository": "example/repo"}


def fixture_user(login):
    return {"login": login, "id": "user-" + login.casefold()}


def fixture_review_evidence(remote):
    # Explicit no-hold metadata for synthetic, already-projected PR snapshots.
    remote.setdefault("title", "")
    remote.setdefault("labels", [])
    remote.setdefault("body_hold", False)
    remote.setdefault("isCrossRepository", False)
    remote.setdefault("isDraft", False)
    remote.setdefault("queue", {"mergeQueueEntry": None, "autoMergeRequest": None})
    reviews = remote.get("reviews", [])
    remote["reviews"] = [
        dict(review, node_id=f"fixture-review-{review['id']}",
             submitted_at=review.get("submitted_at", "2026-12-26T12:30:00Z"))
        for review in reviews]
    remote["reviewSnapshot"] = {
        "complete": True, "repository": remote.get("repository", "example/repo"),
        "identity": {key: remote[key] for key in stack.CONTRIBUTOR_IDENTITY_FIELDS},
        "decision": remote.get("reviewDecision"), "state": remote.get("state"),
        "isDraft": remote.get("isDraft", False), "opener": remote["author"],
        "reviewCount": len(reviews), "reviewsSha256": stack.review_inventory_digest(remote["reviews"])}
    return remote


def review_node(review):
    return {"id": review.get("node_id", f"fixture-review-{review['id']}"),
            "fullDatabaseId": str(review["id"]), "state": review["state"],
            "authorAssociation": review["author_association"], "author": review["user"],
            "submittedAt": review.get("submitted_at", "2026-12-26T12:30:00Z"),
            "commit": {"oid": review["commit_id"]} if review.get("commit_id") else None}


def review_page(remote, nodes=None, total=None, has_next=False, cursor=None, repository="example/repo"):
    if nodes is None:
        nodes = [review_node(review) for review in remote.get("reviews", [])]
    pr = {key: remote[key] for key in stack.CONTRIBUTOR_IDENTITY_FIELDS}
    pr.update(reviewDecision=remote["reviewDecision"], state=remote["state"],
              isDraft=remote.get("isDraft", False), author=remote["author"])
    pr["reviews"] = {"totalCount": len(nodes) if total is None else total,
                     "pageInfo": {"hasNextPage": has_next, "endCursor": cursor}, "nodes": nodes}
    return {"data": {"repository": {"nameWithOwner": repository, "pullRequest": pr}}}


def is_review_query(args):
    return any("reviews(first: 100" in arg for arg in args if arg.startswith("query="))


def fixture_check_evidence(remote):
    checks = remote.get("statusCheckRollup")
    if not isinstance(checks, list):
        return remote
    # Only synthetic test fixtures mint synthetic check IDs. The real path
    # receives stable IDs and totalCount directly from GitHub.
    remote["statusCheckRollup"] = [dict(check, id=f"fixture-check-{i}")
                                  if isinstance(check, dict) else check for i, check in enumerate(checks)]
    remote["checkSnapshot"] = {
        "complete": True, "repository": remote.get("repository", "example/repo"),
        "identity": {key: remote[key] for key in stack.CONTRIBUTOR_IDENTITY_FIELDS},
        "contextCount": len(checks), "rollupId": "fixture-rollup", "aggregateState": "SUCCESS",
        "contextsSha256": stack.check_inventory_digest(remote["statusCheckRollup"])}
    return remote


def check_context(i, **fields):
    return dict({"__typename": "CheckRun", "id": f"check-{i}", "name": f"ci-{i}",
                 "status": "COMPLETED", "conclusion": "SUCCESS",
                 "startedAt": "2026-12-26T12:15:00Z", "completedAt": "2026-12-26T12:30:00Z",
                 "detailsUrl": None, "checkSuite": None}, **fields)


def check_page(remote, nodes=None, total=None, has_next=False, cursor=None,
               aggregate="SUCCESS", repository="example/repo"):
    if nodes is None:
        nodes = []
        for i, check in enumerate(remote.get("statusCheckRollup", [])):
            if check["__typename"] == "StatusContext":
                node = {"id": f"check-{i}", "__typename": "StatusContext", "context": "external",
                        "state": "SUCCESS", "createdAt": check.get("startedAt"), "targetUrl": None}
                node.update(check)
            else:
                # Keep omitted fixture timestamps null rather than infer fresh timing.
                node = check_context(i, startedAt=None, completedAt=None)
                node.update(check)
            nodes.append(node)
    pr = {key: remote[key] for key in stack.CONTRIBUTOR_IDENTITY_FIELDS}
    rollup = {"id": "rollup", "state": aggregate, "commit": {"oid": remote["headRefOid"]},
              "contexts": {"totalCount": len(nodes) if total is None else total,
                           "pageInfo": {"hasNextPage": has_next, "endCursor": cursor}, "nodes": nodes}}
    pr["commits"] = {"nodes": [{"commit": {"oid": remote["headRefOid"], "statusCheckRollup": rollup}}]}
    return {"data": {"repository": {"nameWithOwner": repository, "pullRequest": pr}}}


def is_check_query(args):
    return any("contexts(first: 100" in arg for arg in args if arg.startswith("query="))


def fixture_contributors(remote, logins=("author",)):
    remote["repository"] = "example/repo"
    remote["contributorSnapshot"] = {
        "complete": True, "repository": "example/repo",
        "identity": {field: remote[field] for field in
                     ("number", "headRefName", "headRefOid", "baseRefName", "baseRefOid")},
        "commitCount": 1, "commits": {remote["headRefOid"]: [fixture_user(login) for login in logins]}}
    remote["contributorSnapshot"]["commitsSha256"] = stack.contributor_inventory_digest(
        remote["contributorSnapshot"]["commits"])
    return fixture_check_evidence(fixture_review_evidence(remote))


def actor(login):
    return {"user": fixture_user(login) if login is not None else None}


def contributor_node(oid, logins=("author",), committer="author"):
    return {"commit": {"oid": oid, "authors": {"totalCount": len(logins),
            "pageInfo": {"hasNextPage": False}, "nodes": [actor(login) for login in logins]},
            "committer": actor(committer)}}


def contributor_page(remote, nodes=None, total=None, has_next=False, cursor=None,
                     repository="example/repo"):
    if nodes is None:
        nodes = [contributor_node(remote["headRefOid"])]
    pr = {key: remote[key] for key in
          ("number", "headRefName", "headRefOid", "baseRefName", "baseRefOid")}
    pr["commits"] = {"totalCount": len(nodes) if total is None else total,
                     "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                     "nodes": nodes}
    return {"data": {"repository": {"nameWithOwner": repository, "pullRequest": pr}}}


def is_contributor_query(args):
    return any("commits(first:" in arg for arg in args if arg.startswith("query="))


class FixtureFence:
    """The simulated host serializes its writers for the fixture only."""
    def __init__(self, held=True):
        self.held = held

    def assert_held(self, repository):
        return self.held and repository == "example/repo"


def allow_fixture_origin(test, origin):
    """Allow only the fixture's own bare repository, never another destination."""
    def check(path, repository):
        if repository != "example/repo":
            raise stack.Refusal("Fixture repository identity differs")
        for arguments in (("remote", "get-url", "--all", "origin"),
                          ("remote", "get-url", "--push", "--all", "origin")):
            if stack.git_at(path, *arguments).splitlines() != [str(origin)]:
                raise stack.Refusal("Fixture origin has a destination outside the inspected repository")
    guard = patch.object(stack, "check_origin", side_effect=check)
    guard.start()
    test.addCleanup(guard.stop)


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.numbers = [101, 102, 103, 104, 105]
        self.stack = {"trunk": "main", "branches": []}
        base = "main"
        for n in self.numbers:
            branch = f"feature/{n}"
            self.stack["branches"].append({"name": branch, "base": base,
                                           "pr": {"number": n, "state": "OPEN"}})
            base = branch

    def test_selection(self):
        self.assertEqual(stack.select(self.numbers, only=[105, 102]), [102, 105])
        self.assertEqual(stack.select(self.numbers, through=103), [101, 102, 103])
        self.assertEqual(stack.select(self.numbers, start=102, end=104), [102, 103, 104])
        with self.assertRaises(stack.Refusal):
            stack.select(self.numbers, start=104, end=102)
        with self.assertRaises(stack.Refusal):
            stack.select(self.numbers, only=[999])

    def test_interior_selection(self):
        result = stack.plan(self.stack, [104])
        self.assertEqual(result["retarget"], [{"number": 105, "base": "feature/103"}])
        self.assertEqual([b["number"] for b in result["after"]], [101, 102, 103, 105])

    def test_ambiguous_chain_refused(self):
        self.stack["branches"][2]["base"] = "main"
        with self.assertRaises(stack.Refusal):
            stack.plan(self.stack, [103])

    def test_remote_identity_and_sha(self):
        remote = dict(number=104, headRefName="feature/104", baseRefName="feature/103",
                      headRefOid="a" * 40, baseRefOid="b" * 40, state="OPEN", isCrossRepository=False)
        stack.validate_remote(remote, "feature/104", "feature/103")
        for change in ({"headRefOid": "abc"}, {"baseRefName": "main"},
                       {"isCrossRepository": True}, {"state": "CLOSED"}):
            with self.assertRaises(stack.Refusal):
                stack.validate_remote(dict(remote, **change), "feature/104", "feature/103")

    def test_independent_changes_requested_blocks_other_approval(self):
        reviews = [
            {"id": 1, "user": fixture_user("reviewer"), "state": "APPROVED",
             "commit_id": "a" * 40, "author_association": "MEMBER", "submitted_at": "2026-12-26T12:00:00Z"},
            {"id": 2, "user": fixture_user("other"), "state": "CHANGES_REQUESTED",
             "commit_id": "b" * 40, "author_association": "COLLABORATOR", "submitted_at": "2026-12-26T12:01:00Z"},
        ]
        self.assertFalse(stack.latest_exact_approval(reviews, fixture_user("author"), "a" * 40, {("author", "user-author")}))
        reviews.append(dict(reviews[1], id=3, state="DISMISSED", submitted_at="2026-12-26T12:02:00Z"))
        self.assertFalse(stack.latest_exact_approval(reviews, fixture_user("author"), "a" * 40, {("author", "user-author")}))
        reviews[1] = dict(reviews[1], state="DISMISSED")
        self.assertTrue(stack.latest_exact_approval(reviews, fixture_user("author"), "a" * 40, {("author", "user-author")}))

    def test_merge_gate_rejects_stale_and_unapproved(self):
        remote = dict(number=104, headRefName="feature/104", baseRefName="main",
                      headRefOid="a" * 40, baseRefOid="b" * 40, state="OPEN",
                      reviewDecision="APPROVED", mergeStateStatus="CLEAN",
                      mergeable="MERGEABLE", statusCheckRollup=[{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS"}],
                      author=fixture_user("author"), reviews=[{"id": 1, "user": fixture_user("reviewer"),
                      "state": "APPROVED", "commit_id": "a" * 40, "author_association": "MEMBER"}])
        fixture_contributors(remote)
        stack.validate_merge_gate(remote, "a" * 40, "b" * 40)
        for change in ({"headRefOid": "c" * 40}, {"baseRefOid": "c" * 40},
                       {"isDraft": True}, {"reviewDecision": "REVIEW_REQUIRED"},
                       {"statusCheckRollup": []}, {"statusCheckRollup": [{"__typename": "StatusContext", "state": "PENDING"}]}):
            with self.assertRaises(stack.Refusal):
                stack.validate_merge_gate(dict(remote, **change), "a" * 40, "b" * 40)

    def test_merge_gate_refuses_incomplete_readiness_and_queue_evidence(self):
        remote = fixture_contributors(dict(number=104, headRefName="feature/104", baseRefName="main",
                      headRefOid="a" * 40, baseRefOid="b" * 40, state="OPEN",
                      reviewDecision="APPROVED", mergeStateStatus="CLEAN", mergeable="MERGEABLE",
                      statusCheckRollup=[{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS"}],
                      author=fixture_user("author"), reviews=[{"id": 1, "user": fixture_user("reviewer"),
                      "state": "APPROVED", "commit_id": "a" * 40, "author_association": "MEMBER"}]))
        stack.validate_merge_gate(remote, "a" * 40, "b" * 40)
        for field in ("isCrossRepository", "isDraft", "queue"):
            with self.subTest(missing=field):
                incomplete = dict(remote)
                incomplete.pop(field)
                with self.assertRaises(stack.Refusal):
                    stack.validate_merge_gate(incomplete, "a" * 40, "b" * 40)
        for field, value in (
                ("isCrossRepository", None), ("isCrossRepository", 0), ("isCrossRepository", True),
                ("isDraft", None), ("isDraft", 0),
                ("queue", None), ("queue", {}), ("queue", {"mergeQueueEntry": None}),
                ("queue", {"mergeQueueEntry": {"id": "queued"}, "autoMergeRequest": None}),
                ("queue", {"mergeQueueEntry": None, "autoMergeRequest": {"enabledAt": "2026-12-26T12:00:00Z"}})):
            with self.subTest(field=field, value=value), self.assertRaises(stack.Refusal):
                stack.validate_merge_gate(dict(remote, **{field: value}), "a" * 40, "b" * 40)

    def test_merge_gate_requires_typed_completed_successful_checks(self):
        remote = fixture_contributors(dict(number=104, headRefName="feature/104", baseRefName="main",
                      headRefOid="a" * 40, baseRefOid="b" * 40, state="OPEN",
                      reviewDecision="APPROVED", mergeStateStatus="CLEAN",
                      mergeable="MERGEABLE", author=fixture_user("author"),
                      reviews=[{"id": 1, "user": fixture_user("reviewer"),
                                "state": "APPROVED", "commit_id": "a" * 40,
                                "author_association": "MEMBER"}]))
        completed = {"__typename": "CheckRun", "name": "CI", "status": "COMPLETED",
                     "conclusion": "SUCCESS"}
        legacy = {"__typename": "StatusContext", "context": "external", "state": "SUCCESS"}
        remote["statusCheckRollup"] = [completed, legacy]
        fixture_check_evidence(remote)
        stack.validate_merge_gate(remote, "a" * 40, "b" * 40)
        invalid = [
            dict(completed, status="IN_PROGRESS"),
            dict(completed, status="QUEUED"),
            dict(completed, status=None),
            {k: v for k, v in completed.items() if k != "status"},
            dict(completed, conclusion="", state="SUCCESS"),
            dict(completed, conclusion=None, state="SUCCESS"),
            dict(completed, conclusion="NEUTRAL"),
            dict(completed, state="PENDING"),
            dict(completed, __typename="Unknown"),
            {"name": "missing type", "conclusion": "SUCCESS"},
            dict(legacy, state="PENDING", conclusion="SUCCESS"),
            dict(legacy, status="QUEUED"),
            {"context": "unknown", "state": "SUCCESS"},
            dict(legacy, __typename="Unknown"),
            None,
        ]
        for check in invalid:
            with self.subTest(check=check):
                remote["statusCheckRollup"] = [completed, check]
                fixture_check_evidence(remote)
                with self.assertRaises(stack.CheckFailure):
                    stack.validate_merge_gate(remote, "a" * 40, "b" * 40)
        for rollup in ("not-a-list", {"check": completed}):
            with self.subTest(rollup=rollup):
                remote["statusCheckRollup"] = rollup
                with self.assertRaises(stack.CheckFailure):
                    stack.validate_merge_gate(remote, "a" * 40, "b" * 40)

class CheckInventoryTests(unittest.TestCase):
    def setUp(self):
        self.head, self.base = "a" * 40, "b" * 40
        self.remote = fixture_contributors(dict(number=104, headRefName="feature/104",
            headRefOid=self.head, baseRefName="main", baseRefOid=self.base, state="OPEN",
            reviewDecision="APPROVED", mergeStateStatus="CLEAN", mergeable="MERGEABLE",
            author=fixture_user("author"), reviews=[{"id": 1, "user": fixture_user("reviewer"),
            "state": "APPROVED", "commit_id": self.head, "author_association": "MEMBER",
            "submitted_at": "2026-12-26T12:30:00Z"}], statusCheckRollup=[check_context(0)]))

    def capture(self, pages):
        calls = []
        def run(*args):
            self.assertEqual(args[:3], ("gh", "api", "graphql"))
            self.assertTrue(is_check_query(args))
            query = next(arg for arg in args if arg.startswith("query="))
            self.assertIn("headRefName headRefOid baseRefName baseRefOid", query)
            self.assertIn("statusCheckRollup", query)
            self.assertIn("id state commit { oid }", query)
            self.assertIn("totalCount pageInfo { hasNextPage endCursor }", query)
            calls.append(args)
            return json.dumps(pages[len(calls) - 1])
        checks, proof = stack.check_snapshot("example/repo", self.remote, run=run)
        self.assertEqual(len(calls), len(pages))
        return dict(self.remote, statusCheckRollup=checks, checkSnapshot=proof), calls

    def test_unbound_green_list_refuses_without_snapshot(self):
        remote = dict(self.remote)
        remote.pop("checkSnapshot")
        with self.assertRaisesRegex(stack.CheckFailure, "exact-context check inventory"):
            stack.validate_merge_gate(remote, self.head, self.base)

    def test_all_pages_expose_late_failed_check_and_prove_exact_count(self):
        first = [check_context(i) for i in range(100)]
        last = check_context(100, conclusion="FAILURE")
        pages = [check_page(self.remote, first, total=101, has_next=True, cursor="opaque"),
                 check_page(self.remote, [last], total=101)]
        remote, calls = self.capture(pages)
        self.assertNotIn("cursor=opaque", calls[0])
        self.assertIn("cursor=opaque", calls[1])
        self.assertEqual(len(remote["statusCheckRollup"]), 101)
        self.assertEqual(remote["checkSnapshot"]["contextCount"], 101)
        with self.assertRaisesRegex(stack.CheckFailure, "ci-100"):
            stack.validate_merge_gate(remote, self.head, self.base)
        # A complete, green, typed inventory can satisfy both gates.
        pages[1] = check_page(self.remote, [check_context(100)], total=101)
        remote, _ = self.capture(pages)
        stack.validate_merge_gate(remote, self.head, self.base)
        stack.require_fresh_context(remote, "2026-12-26T12:00:00Z")

    def test_paginated_check_commit_identity_and_completeness_fail_closed(self):
        first = check_page(self.remote, [check_context(0)], total=2, has_next=True, cursor="next")
        second = check_page(self.remote, [check_context(1)], total=2)
        def pr(page): return page["data"]["repository"]["pullRequest"]
        def commit(page): return pr(page)["commits"]["nodes"][0]["commit"]
        def rollup(page): return commit(page)["statusCheckRollup"]
        def conn(page): return rollup(page)["contexts"]
        changes = (
            lambda p: p.update(errors=[{"message": "partial result"}]),
            lambda p: p["data"]["repository"].update(nameWithOwner="other/repo"),
            lambda p: pr(p).update(number=105),
            lambda p: pr(p).update(headRefOid="c" * 40),
            lambda p: pr(p).update(baseRefOid="c" * 40),
            lambda p: pr(p).update(headRefName="other"),
            lambda p: pr(p).update(baseRefName="other"),
            lambda p: commit(p).update(oid="c" * 40),
            lambda p: rollup(p)["commit"].update(oid="c" * 40),
            lambda p: rollup(p).update(id="different-rollup"),
            lambda p: rollup(p).update(state="PENDING"),
            lambda p: conn(p).update(totalCount=3),
            lambda p: conn(p).update(nodes=[]),
            lambda p: conn(p)["nodes"][0].update(id="check-0"),
            lambda p: conn(p)["nodes"][0].pop("id"),
            lambda p: conn(p)["nodes"][0].update(__typename="Other"),
            lambda p: conn(p)["nodes"][0].update(state="SUCCESS"),
            lambda p: conn(p)["pageInfo"].update(hasNextPage=True, endCursor="next"),
            lambda p: pr(p)["commits"].update(nodes=[]),
            lambda p: commit(p).update(statusCheckRollup=None),
        )
        for change in changes:
            bad = json.loads(json.dumps(second))
            change(bad)
            with self.subTest(bad=bad), self.assertRaises(stack.CheckFailure):
                self.capture([first, bad])
        with self.assertRaisesRegex(stack.CheckFailure, "omitted"):
            self.capture([check_page(self.remote, [check_context(0)], total=2)])
        # A shrinking count can otherwise conceal a removed failed context.
        shrinking = check_page(self.remote, [check_context(0)], total=3, has_next=True, cursor="next")
        with self.assertRaisesRegex(stack.CheckFailure, "pagination"):
            self.capture([shrinking, second])
        # A repeated cursor before reaching count must also stop.
        a = check_page(self.remote, [check_context(0)], total=3, has_next=True, cursor="same")
        b = check_page(self.remote, [check_context(1)], total=3, has_next=True, cursor="same")
        with self.assertRaisesRegex(stack.CheckFailure, "cursor"):
            self.capture([a, b])

    def test_green_list_without_bound_complete_inventory_is_not_merge_evidence(self):
        valid, _ = self.capture([check_page(self.remote, [check_context(0), check_context(1)])])
        stack.validate_merge_gate(valid, self.head, self.base)
        modifications = (
            lambda r: r.pop("checkSnapshot"),
            lambda r: r["checkSnapshot"].update(complete=False),
            lambda r: r["checkSnapshot"].update(repository="other/repo"),
            lambda r: r["checkSnapshot"]["identity"].update(headRefOid="c" * 40),
            lambda r: r["checkSnapshot"]["identity"].update(baseRefOid="c" * 40),
            lambda r: r["checkSnapshot"]["identity"].update(number=105),
            lambda r: r["checkSnapshot"]["identity"].update(headRefName="other"),
            lambda r: r["checkSnapshot"]["identity"].update(baseRefName="other"),
            lambda r: r["checkSnapshot"].update(contextCount=3),
            lambda r: r["checkSnapshot"].update(rollupId=""),
            lambda r: r["checkSnapshot"].update(aggregateState="PENDING"),
            lambda r: r["statusCheckRollup"].pop(),
            lambda r: r["statusCheckRollup"][1].update(id="check-0"),
            lambda r: r["statusCheckRollup"][1].pop("id"),
            lambda r: r["statusCheckRollup"][1].update(id="different-check"),
            lambda r: r["statusCheckRollup"][1].update(startedAt="2026-12-26T12:20:00Z"),
            lambda r: r["checkSnapshot"].pop("contextsSha256"),
        )
        for modify in modifications:
            remote = json.loads(json.dumps(valid))
            modify(remote)
            with self.subTest(remote=remote), self.assertRaises(stack.CheckFailure):
                stack.validate_merge_gate(remote, self.head, self.base)

    def test_legacy_status_context_is_bound_but_not_fresh_job_evidence(self):
        legacy = {"__typename": "StatusContext", "id": "external", "context": "external",
                  "state": "SUCCESS", "createdAt": "2026-12-26T12:30:00Z", "targetUrl": None}
        remote, _ = self.capture([check_page(self.remote, [check_context(0), legacy])])
        stack.validate_merge_gate(remote, self.head, self.base)
        with self.assertRaisesRegex(stack.Refusal, "Fresh checks must start and complete"):
            stack.require_fresh_context(remote, "2026-12-26T12:00:00Z")


class ReviewInventoryTests(unittest.TestCase):
    def setUp(self):
        self.head, self.base = "a" * 40, "b" * 40
        self.approval = {"id": 1, "user": fixture_user("reviewer"), "state": "APPROVED",
                         "commit_id": self.head, "author_association": "MEMBER",
                         "submitted_at": "2026-12-26T12:30:00Z"}
        self.remote = fixture_contributors(dict(number=104, headRefName="feature/104",
            headRefOid=self.head, baseRefName="main", baseRefOid=self.base, state="OPEN",
            reviewDecision="APPROVED", mergeStateStatus="CLEAN", mergeable="MERGEABLE", isDraft=False,
            author=fixture_user("author"), reviews=[self.approval], statusCheckRollup=[check_context(0)]))

    def gate(self, remote):
        stack.validate_merge_gate(remote, self.head, self.base)
        stack.require_fresh_context(remote, "2026-12-26T12:00:00Z")

    def capture(self, pages):
        calls = []
        def run(*args):
            self.assertEqual(args[:3], ("gh", "api", "graphql"))
            self.assertTrue(is_review_query(args))
            query = next(arg for arg in args if arg.startswith("query="))
            self.assertIn("headRefName headRefOid baseRefName baseRefOid", query)
            self.assertIn("reviewDecision state isDraft author", query)
            self.assertIn("totalCount pageInfo { hasNextPage endCursor }", query)
            self.assertIn("id fullDatabaseId state authorAssociation submittedAt", query)
            self.assertIn("commit { oid }", query)
            calls.append(args)
            return json.dumps(pages[len(calls) - 1])
        reviews, proof = stack.review_snapshot("example/repo", self.remote, run=run)
        self.assertEqual(len(calls), len(pages))
        return dict(self.remote, reviews=reviews, reviewSnapshot=proof), calls

    def test_unbound_approval_is_not_review_evidence(self):
        self.gate(self.remote)
        remote = dict(self.remote)
        remote.pop("reviewSnapshot")
        with self.assertRaisesRegex(stack.Refusal, "exact-context review"):
            self.gate(remote)

    def test_complete_pages_expose_late_trusted_objection(self):
        first = [review_node(self.approval)] + [
            review_node(dict(self.approval, id=i, user=fixture_user(f"commenter-{i}"),
                             state="COMMENTED")) for i in range(2, 101)]
        late = review_node(dict(self.approval, id=101, state="CHANGES_REQUESTED",
                                user=fixture_user("objector")))
        pages = [review_page(self.remote, first, total=101, has_next=True, cursor="opaque"),
                 review_page(self.remote, [late], total=101)]
        remote, calls = self.capture(pages)
        self.assertNotIn("cursor=opaque", calls[0])
        self.assertIn("cursor=opaque", calls[1])
        self.assertEqual(len(remote["reviews"]), 101)
        self.assertEqual(remote["reviewSnapshot"]["reviewCount"], 101)
        with self.assertRaisesRegex(stack.Refusal, "noncontributor approval"):
            self.gate(remote)
        late["state"] = "DISMISSED"  # that very review is now dismissed
        remote, _ = self.capture(pages)
        self.gate(remote)

    def test_pagination_and_review_state_integrity_fail_closed(self):
        first_review = review_node(self.approval)
        second_review = review_node(dict(self.approval, id=2, state="COMMENTED"))
        first = review_page(self.remote, [first_review], total=2, has_next=True, cursor="next")
        second = review_page(self.remote, [second_review], total=2)
        def pr(page): return page["data"]["repository"]["pullRequest"]
        def conn(page): return pr(page)["reviews"]
        def node(page): return conn(page)["nodes"][0]
        modifications = (
            lambda p: p.update(errors=[{"message": "partial result"}]),
            lambda p: p["data"]["repository"].update(nameWithOwner="other/repo"),
            lambda p: pr(p).update(number=105),
            lambda p: pr(p).update(headRefName="other"),
            lambda p: pr(p).update(baseRefName="other"),
            lambda p: pr(p).update(headRefOid="c" * 40),
            lambda p: pr(p).update(baseRefOid="c" * 40),
            lambda p: pr(p).update(reviewDecision="REVIEW_REQUIRED"),
            lambda p: pr(p).update(state="CLOSED"),
            lambda p: pr(p).update(isDraft=True),
            lambda p: pr(p).update(author=fixture_user("other")),
            lambda p: conn(p).update(totalCount=3),
            lambda p: conn(p).update(nodes=[]),
            lambda p: node(p).update(id=first_review["id"]),
            lambda p: node(p).update(fullDatabaseId=first_review["fullDatabaseId"]),
            lambda p: node(p).update(fullDatabaseId=True),
            lambda p: node(p).update(fullDatabaseId="00"),
            lambda p: node(p).update(fullDatabaseId=str(2 ** 63)),
            lambda p: node(p).pop("id"),
            lambda p: node(p).update(state="UNKNOWN"),
            lambda p: node(p).update(state=[]),
            lambda p: node(p).update(authorAssociation="UNKNOWN"),
            lambda p: node(p).update(author={"login": "reviewer"}),
            lambda p: node(p).update(commit={"oid": "bad"}),
            lambda p: node(p).update(commit={"oid": None}),
            lambda p: node(p).pop("commit"),
            lambda p: node(p).update(submittedAt=None),
            lambda p: node(p).update(submittedAt="not-a-time"),
            lambda p: conn(p)["pageInfo"].update(hasNextPage=True, endCursor="next"),
        )
        for modification in modifications:
            bad = json.loads(json.dumps(second))
            modification(bad)
            with self.subTest(bad=bad), self.assertRaises(stack.Refusal):
                self.capture([first, bad])
        with self.assertRaisesRegex(stack.Refusal, "omitted"):
            self.capture([review_page(self.remote, [first_review], total=2)])
        with self.assertRaisesRegex(stack.Refusal, "cursor"):
            self.capture([review_page(self.remote, [first_review], total=3, has_next=True, cursor="same"),
                          review_page(self.remote, [second_review], total=3, has_next=True, cursor="same")])
        with self.assertRaisesRegex(stack.Refusal, "pagination"):
            self.capture([review_page(self.remote, [first_review] * 101)])
        remote, _ = self.capture([first, second])
        self.gate(remote)

    def test_captured_review_evidence_refuses_omission_or_replacement(self):
        valid, _ = self.capture([review_page(self.remote, [review_node(self.approval),
            review_node(dict(self.approval, id=2, state="COMMENTED"))])])
        self.gate(valid)
        modifications = (
            lambda r: r.pop("reviewSnapshot"),
            lambda r: r["reviewSnapshot"].update(complete=False),
            lambda r: r["reviewSnapshot"].update(repository="other/repo"),
            lambda r: r["reviewSnapshot"]["identity"].update(headRefOid="c" * 40),
            lambda r: r["reviewSnapshot"]["identity"].update(baseRefOid="c" * 40),
            lambda r: r["reviewSnapshot"]["identity"].update(headRefName="other"),
            lambda r: r["reviewSnapshot"]["identity"].update(baseRefName="other"),
            lambda r: r["reviewSnapshot"]["identity"].update(number=105),
            lambda r: r["reviewSnapshot"].update(decision="REVIEW_REQUIRED"),
            lambda r: r["reviewSnapshot"].update(state="CLOSED"),
            lambda r: r["reviewSnapshot"].update(isDraft=True),
            lambda r: r["reviewSnapshot"].update(opener=fixture_user("other")),
            lambda r: r["reviewSnapshot"].update(reviewCount=4),
            lambda r: r["reviews"].pop(),
            lambda r: r["reviews"][1].update(state="APPROVED"),
            lambda r: r["reviews"][1].update(submitted_at="2026-12-26T13:00:00Z"),
            lambda r: r["reviews"][1].update(user=fixture_user("other")),
            lambda r: r["reviews"][1].update(node_id=r["reviews"][0]["node_id"]),
            lambda r: r["reviewSnapshot"].pop("reviewsSha256"),
        )
        for modification in modifications:
            remote = json.loads(json.dumps(valid))
            modification(remote)
            for gate in (lambda: stack.validate_merge_gate(remote, self.head, self.base),
                         lambda: stack.require_fresh_context(remote, "2026-12-26T12:00:00Z")):
                with self.subTest(remote=remote), self.assertRaises(stack.Refusal):
                    gate()

    def test_unrelated_dismissal_cannot_erase_a_distinct_objection(self):
        objector = dict(self.approval, id=2, state="CHANGES_REQUESTED", user=fixture_user("objector"))
        dismissed = dict(objector, id=3, state="DISMISSED", submitted_at="2026-12-26T12:31:00Z")
        remote, _ = self.capture([review_page(self.remote, [review_node(r) for r in
            (self.approval, objector, dismissed)])])
        with self.assertRaisesRegex(stack.Refusal, "noncontributor approval"):
            self.gate(remote)
        # A later non-dismissed trusted approval from the same identity
        # supersedes the objection. An untrusted approval cannot do so.
        approval = dict(objector, id=4, state="APPROVED", submitted_at="2026-12-26T12:32:00Z")
        untrusted = dict(approval, author_association="CONTRIBUTOR")
        remote, _ = self.capture([review_page(self.remote, [review_node(r) for r in
            (self.approval, objector, dismissed, untrusted)])])
        with self.assertRaisesRegex(stack.Refusal, "noncontributor approval"):
            self.gate(remote)
        remote, _ = self.capture([review_page(self.remote, [review_node(r) for r in
            (self.approval, objector, dismissed, approval)])])
        self.gate(remote)

    def test_conflicting_same_instant_review_order_is_not_inferred_from_ids(self):
        objection = dict(self.approval, id=2, state="CHANGES_REQUESTED")
        for reviews in ([self.approval, objection], [objection, self.approval]):
            remote, _ = self.capture([review_page(self.remote, [review_node(r) for r in reviews])])
            with self.assertRaisesRegex(stack.Refusal, "noncontributor approval"):
                self.gate(remote)
        late = dict(self.approval, id=3, submitted_at="2026-12-26T12:31:00Z")
        remote, _ = self.capture([review_page(self.remote, [review_node(r) for r in
            (objection, late, self.approval)])])
        self.gate(remote)

    def test_unknown_trusted_reviewer_identity_cannot_be_ignored(self):
        unresolved = review_node(dict(self.approval, id=2, state="CHANGES_REQUESTED", user=None))
        remote, _ = self.capture([review_page(self.remote, [review_node(self.approval), unresolved])])
        with self.assertRaisesRegex(stack.Refusal, "noncontributor approval"):
            self.gate(remote)


class PatchTests(unittest.TestCase):
    def test_merge_history_methods_prove_actual_parents(self):
        with tempfile.TemporaryDirectory() as directory:
            def git(*args):
                return subprocess.check_output(["git", "-C", directory, *args],
                                               stderr=subprocess.DEVNULL).decode().strip()
            git("init")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            git("commit", "--allow-empty", "-m", "base")
            base = git("rev-parse", "HEAD")
            pathlib.Path(directory, "feature").write_text("first")
            git("add", "feature")
            git("commit", "-m", "first")
            first = git("rev-parse", "HEAD")
            pathlib.Path(directory, "feature").write_text("second")
            git("commit", "-am", "second")
            head = git("rev-parse", "HEAD")
            tree = git("rev-parse", head + "^{tree}")
            first_tree = git("rev-parse", first + "^{tree}")
            selected = {"baseRefOid": base, "headRefOid": head}
            merge = git("commit-tree", tree, "-p", base, "-p", head, "-m", "merge")
            squash = git("commit-tree", tree, "-p", base, "-m", "squash")
            rebased_first = git("commit-tree", first_tree, "-p", base, "-m", "rebased first")
            rebase = git("commit-tree", tree, "-p", rebased_first, "-m", "rebased second")
            for method, result, expected in (
                    ("merge", merge, [[merge, base, head]]),
                    ("squash", squash, [[squash, base]]),
                    ("rebase", rebase, [[rebase, rebased_first], [rebased_first, base]])):
                proof = stack.verify_merge_history(directory, selected, method, result)
                self.assertEqual(proof["first_parent_history"], expected)
                self.assertEqual(proof["tree"], tree)
            reversed_merge = git("commit-tree", tree, "-p", head, "-p", base, "-m", "reversed")
            for method, result in (("merge", squash), ("merge", reversed_merge),
                                   ("squash", merge), ("squash", rebase), ("rebase", merge)):
                with self.subTest(method=method, result=result), self.assertRaises(stack.Refusal):
                    stack.verify_merge_history(directory, selected, method, result)

    def test_rebase_requires_ordered_per_commit_tree_equivalence(self):
        # Same final tree and a valid linear base chain alone are insufficient.
        with tempfile.TemporaryDirectory() as directory:
            def git(*args):
                return subprocess.check_output(["git", "-C", directory, *args],
                                               stderr=subprocess.DEVNULL).decode().strip()
            git("init")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            git("commit", "--allow-empty", "-m", "base")
            base = git("rev-parse", "HEAD")
            path = pathlib.Path(directory, "feature")
            path.write_text("first")
            git("add", "feature")
            git("commit", "-m", "first")
            first = git("rev-parse", "HEAD")
            path.write_text("second")
            git("commit", "-am", "second")
            head = git("rev-parse", "HEAD")
            tree = git("rev-parse", head + "^{tree}")
            first_tree = git("rev-parse", first + "^{tree}")
            selected = {"baseRefOid": base, "headRefOid": head}
            # Correct final tree with only one commit (a squash), or two
            # commits whose intermediate tree is not the captured first tree.
            collapsed = git("commit-tree", tree, "-p", base, "-m", "collapsed")
            bad_first = git("commit-tree", tree, "-p", base, "-m", "wrong first")
            bad_final = git("commit-tree", tree, "-p", bad_first, "-m", "wrong second")
            extra = git("commit-tree", tree, "-p", bad_final, "-m", "extra")
            for result in (collapsed, bad_final, extra):
                with self.subTest(result=result), self.assertRaises(stack.Refusal):
                    stack.verify_merge_history(directory, selected, "rebase", result)
            correct_first = git("commit-tree", first_tree, "-p", base, "-m", "rebased first")
            correct_final = git("commit-tree", tree, "-p", correct_first, "-m", "rebased second")
            proof = stack.verify_merge_history(directory, selected, "rebase", correct_final)
            self.assertEqual(proof["source_first_parent_history"], [[head, first], [first, base]])
            self.assertEqual(proof["rebase_tree_pairs"], [
                [head, correct_final, tree], [first, correct_first, first_tree]])
            # Saved proof must bind every pair to the exact source/result chain.
            for corrupt in (
                    lambda p: p.pop("rebase_tree_pairs"),
                    lambda p: p["rebase_tree_pairs"].pop(),
                    lambda p: p["rebase_tree_pairs"].reverse(),
                    lambda p: p["rebase_tree_pairs"][0].__setitem__(2, first_tree),
                    lambda p: p["source_first_parent_history"][0].__setitem__(1, base),
                    lambda p: p["rebase_tree_pairs"][1].__setitem__(0, head)):
                changed = json.loads(json.dumps(proof))
                corrupt(changed)
                with self.assertRaises(stack.Refusal):
                    stack.validate_merge_history_proof(changed, selected, "rebase", correct_final)

    def test_rebased_patch_and_changed_patch(self):
        with tempfile.TemporaryDirectory() as directory:
            def git(*args):
                return subprocess.check_output(["git", "-C", directory, *args],
                                               stderr=subprocess.DEVNULL).decode().strip()
            def commit(name, content):
                pathlib.Path(directory, name).write_text(content)
                git("add", name)
                git("commit", "-m", name)
                return git("rev-parse", "HEAD")
            git("init")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            base = commit("base", "base")
            head = commit("feature", "feature")
            git("checkout", "--detach", base)
            new_base = commit("other", "other")
            git("cherry-pick", head)
            new_head = git("rev-parse", "HEAD")
            self.assertTrue(stack.verify_surviving_patch(base, head, new_base, new_head, directory)["verified"])
            changed = commit("feature", "changed")
            with self.assertRaises(stack.Refusal):
                stack.verify_surviving_patch(base, head, new_base, changed, directory)

    def test_same_tree_delta_with_disconnected_head_refuses(self):
        with tempfile.TemporaryDirectory() as directory:
            def git(*args):
                return subprocess.check_output(["git", "-C", directory, *args],
                                               stderr=subprocess.DEVNULL).decode().strip()
            git("init")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            git("commit", "--allow-empty", "-m", "base")
            base = git("rev-parse", "HEAD")
            pathlib.Path(directory, "feature").write_text("feature")
            git("add", "feature")
            git("commit", "-m", "feature")
            head = git("rev-parse", "HEAD")
            unrelated = git("commit-tree", git("rev-parse", head + "^{tree}"), "-m", "orphan")
            self.assertEqual(stack.exact_tree_delta(base, head, directory),
                             stack.exact_tree_delta(base, unrelated, directory))
            with self.assertRaises(stack.Refusal):
                stack.verify_surviving_patch(base, head, base, unrelated, directory)
            with self.assertRaises(stack.Refusal):
                stack.verify_surviving_patch(base, unrelated, base, head, directory)

    def test_identical_hunk_at_wrong_occurrence_does_not_verify(self):
        with tempfile.TemporaryDirectory() as directory:
            def git(*args):
                return subprocess.check_output(["git", "-C", directory, *args],
                                               stderr=subprocess.DEVNULL).decode().strip()
            def commit(content):
                pathlib.Path(directory, "repeated").write_text(content)
                git("add", "repeated")
                git("commit", "-m", "fixture")
                return git("rev-parse", "HEAD")
            git("init")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            block = "context A\ncontext B\ncontext C\nold\ncontext D\ncontext E\ncontext F\n"
            original = "first\n" + block + "separator\n" + block + "last\n"
            base = commit(original)
            head = commit(original.replace("old\n", "new\n", 1))
            git("checkout", "--detach", base)
            offset = original.rindex("old\n")
            wrong = commit(original[:offset] + original[offset:].replace("old\n", "new\n", 1))
            self.assertNotEqual(git("rev-parse", head + "^{tree}"), git("rev-parse", wrong + "^{tree}"))
            with self.assertRaisesRegex(stack.Refusal, "Surviving patch changed"):
                stack.verify_surviving_patch(base, head, base, wrong, directory)

    def test_changed_base_object_requires_explicit_reconciliation(self):
        with tempfile.TemporaryDirectory() as directory:
            def git(*args):
                return subprocess.check_output(["git", "-C", directory, *args],
                                               stderr=subprocess.DEVNULL).decode().strip()
            def commit(content):
                pathlib.Path(directory, "shared").write_text(content)
                git("add", "shared")
                git("commit", "-m", "fixture")
                return git("rev-parse", "HEAD")
            git("init")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            original = "base line\n" + "context\n" * 10 + "old\n"
            base = commit(original)
            head = commit(original.replace("old\n", "new\n"))
            git("checkout", "--detach", base)
            new_base = commit(original.replace("base line\n", "other base line\n"))
            git("cherry-pick", head)
            new_head = git("rev-parse", "HEAD")
            # Even a clean cherry-pick is not exact object-delta evidence when an
            # affected input object changed; require manual reconciliation instead.
            with self.assertRaisesRegex(stack.Refusal, "affected base objects differ"):
                stack.verify_surviving_patch(base, head, new_base, new_head, directory)

    def test_textconv_cannot_hide_changed_survivor_blob(self):
        with tempfile.TemporaryDirectory() as directory:
            def git(*args):
                return subprocess.check_output(["git", "-C", directory, *args],
                                               stderr=subprocess.DEVNULL).decode().strip()
            def commit(files):
                for name, content in files.items():
                    pathlib.Path(directory, name).write_text(content)
                    git("add", name)
                git("commit", "-m", "fixture")
                return git("rev-parse", "HEAD")
            git("init")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            base = commit({".gitattributes": "masked diff=mask\n", "masked": "original\n",
                           "visible": "original\n"})
            head = commit({"masked": "expected\n", "visible": "shared change\n"})
            git("checkout", "--detach", base)
            new_base = commit({"unrelated": "other\n"})
            git("cherry-pick", head)
            new_head = git("rev-parse", "HEAD")
            changed = commit({"masked": "wrong contents\n"})
            # The custom display driver hides both actual masked-file changes.
            git("config", "diff.mask.textconv", "true")
            self.assertEqual(git("diff", base, head, "--", "masked"), "")
            self.assertTrue(stack.verify_surviving_patch(base, head, new_base, new_head, directory)["verified"])
            with self.assertRaisesRegex(stack.Refusal, "Surviving patch changed"):
                stack.verify_surviving_patch(base, head, new_base, changed, directory)

    def test_replacement_ref_cannot_substitute_commit_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            def git(*args):
                return subprocess.check_output(["git", "-C", directory, *args],
                                               stderr=subprocess.DEVNULL).decode().strip()
            def commit(content):
                pathlib.Path(directory, "feature").write_text(content)
                git("add", "feature")
                git("commit", "-m", "fixture")
                return git("rev-parse", "HEAD")
            git("init")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            base = commit("original\n")
            head = commit("expected\n")
            git("checkout", "--detach", base)
            changed = commit("wrong contents\n")
            original_tree = git("rev-parse", changed + "^{tree}")
            git("replace", changed, head)
            self.assertEqual(git("rev-parse", changed + "^{tree}"), git("rev-parse", head + "^{tree}"))
            self.assertEqual(stack.git_at(directory, "rev-parse", changed + "^{tree}"), original_tree)
            with self.assertRaisesRegex(stack.Refusal, "Surviving patch changed"):
                stack.verify_surviving_patch(base, head, base, changed, directory)

    def test_submodule_ignore_cannot_hide_changed_gitlink(self):
        with tempfile.TemporaryDirectory() as directory:
            def git(*args):
                return subprocess.check_output(["git", "-C", directory, *args],
                                               stderr=subprocess.DEVNULL).decode().strip()
            def commit_link(oid, text):
                git("update-index", "--add", "--cacheinfo", "160000," + oid + ",module")
                pathlib.Path(directory, "visible").write_text(text)
                git("add", "visible")
                git("commit", "-m", "fixture")
                return git("rev-parse", "HEAD")
            git("init")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            base = commit_link("a" * 40, "original\n")
            head = commit_link("b" * 40, "shared change\n")
            git("checkout", "--detach", base)
            changed = commit_link("c" * 40, "shared change\n")
            git("config", "diff.ignoreSubmodules", "all")
            self.assertEqual(git("diff", base, head, "--", "module"), "")
            with self.assertRaisesRegex(stack.Refusal, "Surviving patch changed"):
                stack.verify_surviving_patch(base, head, base, changed, directory)

class ReceiptTests(unittest.TestCase):
    def test_receipt_round_trip_and_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory, "transactions", "receipt.json")
            receipt = {"schema_version": 1, "merged": [104], "backup_refs": ["refs/howdy/backup"],
                       "pending": [105]}
            stack.save_receipt(path, receipt)
            import json
            loaded = json.loads(path.read_text())
            self.assertEqual(loaded, receipt)
            plan = stack.recovery_plan(loaded)
            self.assertTrue(plan["dry_run"])
            self.assertEqual(plan["already_merged"], [104])
            with self.assertRaises(stack.Refusal):
                stack.recovery_plan({"schema_version": 2})

class RepairPlanTests(unittest.TestCase):
    def test_guarded_repair(self):
        plan = stack.repair_plan("feature/105", "a" * 40, "b" * 40,
                                 "c" * 40, "b" * 40, "refs/howdy/backups/run/105")
        self.assertIn("--force-with-lease=refs/heads/feature/105:" + "b" * 40,
                      plan["push_command"])
        self.assertEqual(plan["push_command"][-1], "<verified-repair-head>:refs/heads/feature/105")
        with self.assertRaises(stack.Refusal):
            stack.repair_plan("feature/105", "a" * 40, "b" * 40,
                              "c" * 40, "d" * 40, "refs/howdy/backups/run/105")

class TransactionTests(unittest.TestCase):
    def test_failure_stops_and_preserves_partial_merge(self):
        class Adapter:
            def __init__(self):
                self.calls = []
            def validate(self, plan):
                pass
            def backup(self, plan):
                return ["refs/howdy/backups/run/104"]
            def dissolve(self, plan):
                pass
            def revalidate(self, number, plan):
                self.calls.append(number)
                if number == 105:
                    raise stack.Refusal("stale head")
            def merge(self, number, plan):
                return {"merged": True, "sha": "a" * 40}
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory, "receipt.json")
            adapter = Adapter()
            plan = {"merge_order": [104, 105, 106], "repairs": []}
            with self.assertRaises(stack.Refusal):
                stack.run_transaction(plan, adapter, path)
            self.assertFalse(path.exists())
            with self.assertRaises(stack.Refusal):
                stack.run_transaction(plan, adapter, path, authorized=True)
            import json
            receipt = json.loads(path.read_text())
            self.assertEqual(receipt["merged"], [104])
            self.assertEqual(receipt["pending"], [105, 106])
            self.assertEqual(receipt["state"], "interrupted")
            self.assertEqual(adapter.calls, [104, 105])


class SnapshotTests(unittest.TestCase):
    setUp = PlannerTests.setUp

    def test_snapshot_checks_topology_and_gates(self):
        repository = {"defaultBranchRef": {"name": "main"}, "nameWithOwner": "example/repo"}
        previous = "0" * 40
        inventory = []
        for i, branch in enumerate(self.stack["branches"], 1):
            head = str(i) * 40
            branch["remote"] = dict(number=branch["pr"]["number"],
                                    headRefName=branch["name"], baseRefName=branch["base"],
                                    headRefOid=head, baseRefOid=previous, state="OPEN",
                                    reviewDecision="APPROVED", mergeStateStatus="CLEAN",
                                    mergeable="MERGEABLE", statusCheckRollup=[{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS"}],
                                    author=fixture_user("author"), reviews=[{"id": i, "user": fixture_user("reviewer"),
                                    "state": "APPROVED", "commit_id": head, "author_association": "MEMBER"}])
            fixture_contributors(branch["remote"])
            inventory.append(inventory_entry(branch["pr"]["number"], branch["name"], branch["base"]))
            previous = head
        result = stack.validate_snapshot(self.stack, repository, [104], inventory)
        self.assertEqual(result["refusals"], [])
        self.stack["branches"][4]["remote"]["title"] = "Review canary (do not merge)"
        held = stack.validate_snapshot(self.stack, repository, [104], inventory)
        self.assertIn("held survivor", held["refusals"][0])
        self.stack["branches"][4]["remote"]["title"] = ""
        with self.assertRaises(stack.Refusal):
            stack.validate_snapshot(self.stack, repository, [104],
                                    inventory + [inventory_entry(999, "outside", "feature/104")])
        with self.assertRaises(stack.Refusal):
            stack.validate_snapshot(self.stack, repository, [104], inventory[:-1])
        remote = self.stack["branches"][3]["remote"]
        remote["reviewDecision"] = "REVIEW_REQUIRED"
        result = stack.validate_snapshot(self.stack, repository, [104], inventory)
        self.assertEqual(len(result["refusals"]), 1)
        remote["baseRefOid"] = "9" * 40
        with self.assertRaises(stack.Refusal):
            stack.validate_snapshot(self.stack, repository, [104], inventory)


class InteriorExtractionTests(unittest.TestCase):
    """Exercise the fictional #104 extraction with real local commits and a fake host."""

    def test_squash_interior_and_verify_survivors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            repo = root / "repo"
            repo.mkdir()
            def git(*args):
                return subprocess.check_output(["git", "-C", str(repo), *args],
                                               stderr=subprocess.DEVNULL).decode().strip()
            git("init", "-b", "main")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            git("commit", "--allow-empty", "-m", "trunk")
            data = {"trunk": "main", "branches": []}
            heads = {}
            bases = {}
            parent = "main"
            for number in range(101, 111):
                name = f"feature/{number}"
                bases[number] = git("rev-parse", parent)
                git("checkout", "-b", name)
                (repo / f"feature-{number}").write_text(f"feature {number}\n")
                git("add", f"feature-{number}")
                git("commit", "-m", f"feature {number}")
                heads[number] = git("rev-parse", "HEAD")
                data["branches"].append({"name": name, "base": parent,
                                         "pr": {"number": number, "state": "OPEN"}})
                parent = name
            plan = stack.plan(data, [104])
            class Adapter:
                def __init__(self):
                    self.metadata = list(range(101, 111))
                    self.repaired = {}
                def validate(self, plan):
                    for number in heads:
                        if git("rev-parse", f"feature/{number}") != heads[number]:
                            raise stack.Refusal("Fixture head changed")
                def backup(self, plan):
                    refs = []
                    for number, head in heads.items():
                        ref = f"refs/howdy/backups/test/{number}"
                        git("update-ref", ref, head, "0" * 40)
                        refs.append(ref)
                    return refs
                def dissolve(self, plan):
                    self.metadata = []
                def revalidate(self, number, plan):
                    if number != 104 or git("rev-parse", "feature/104") != heads[104]:
                        raise stack.Refusal("Unexpected merge target")
                    if git("rev-parse", "feature/103") != bases[104]:
                        raise stack.Refusal("Unexpected merge base")
                def merge(self, number, plan):
                    git("checkout", "feature/103")
                    git("merge", "--squash", f"feature/{number}")
                    git("commit", "-m", "squash 104")
                    return {"merged": True, "sha": git("rev-parse", "HEAD")}
                def repair_and_retarget(self, plan, authorized):
                    if not authorized:
                        raise stack.Refusal("Repair not authorized")
                    for number in range(105, 111):
                        branch = f"feature/{number}"
                        parent = "feature/103" if number == 105 else f"feature/{number - 1}"
                        new_base = git("rev-parse", parent)
                        git("checkout", branch)
                        git("rebase", "--onto", new_base, bases[number])
                        new_head = git("rev-parse", "HEAD")
                        self.repaired[number] = stack.verify_surviving_patch(
                            bases[number], heads[number], new_base, new_head, repo)
                def relink(self, plan):
                    self.metadata = [entry["number"] for entry in plan["after"]]
                def verify(self, plan):
                    if self.metadata != [101, 102, 103, 105, 106, 107, 108, 109, 110]:
                        raise stack.Refusal("Unexpected survivors")
                    if len(self.repaired) != 6:
                        raise stack.Refusal("Missing verification")
                    for entry in plan["after"]:
                        git("merge-base", "--is-ancestor", entry["base"], entry["branch"])
            adapter = Adapter()
            receipt_path = root / "receipt.json"
            receipt = stack.run_transaction(plan, adapter, receipt_path,
                                            authorized=True, repair_authorized=True)
            self.assertEqual(receipt["merged"], [104])
            self.assertEqual(receipt["pending"], [])
            self.assertEqual(receipt["state"], "complete")
            self.assertEqual(git("rev-parse", "feature/104"), heads[104])
            self.assertEqual(git("rev-parse", "refs/howdy/backups/test/105"), heads[105])
            self.assertEqual(git("show", "feature/103:feature-104"), "feature 104")
            self.assertEqual(git("rev-parse", "feature/101"), heads[101])
            self.assertEqual(git("rev-parse", "feature/102"), heads[102])
            self.assertTrue(all(v["verified"] for v in adapter.repaired.values()))
            with self.assertRaises(stack.Refusal):
                stack.save_receipt(receipt_path, {"schema_version": 1}, create=True)

class GuardedRepairIntegrationTests(unittest.TestCase):
    def test_push_to_isolated_bare_remote(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            repo = root / "repo"
            origin = root / "origin.git"
            repo.mkdir()
            subprocess.run(["git", "init", "--bare", str(origin)], check=True,
                           capture_output=True)
            def git(*args):
                return subprocess.check_output(["git", "-C", str(repo), *args],
                                               stderr=subprocess.DEVNULL).decode().strip()
            git("init", "-b", "main")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            git("remote", "add", "origin", str(origin))
            git("commit", "--allow-empty", "-m", "base")
            old_base = git("rev-parse", "HEAD")
            git("checkout", "-b", "descendant")
            (repo / "feature").write_text("feature\n")
            git("add", "feature")
            git("commit", "-m", "feature")
            old_head = git("rev-parse", "HEAD")
            git("checkout", "main")
            (repo / "other").write_text("other\n")
            git("add", "other")
            git("commit", "-m", "new base")
            new_base = git("rev-parse", "HEAD")
            git("push", "origin", "main", "descendant")
            git("branch", "alias", old_head)
            git("tag", "-a", "unpublished", "-m", "not for publication", new_base)
            git("config", "rebase.updateRefs", "true")
            git("config", "push.followTags", "true")
            allow_fixture_origin(self, origin)
            backup = "refs/howdy/backups/test/descendant"
            with self.assertRaises(stack.Refusal):
                stack.repair_branch(repo, "descendant", old_base, old_head, "main",
                                    new_base, backup)
            self.assertEqual(stack.remote_branch_head(repo, "descendant"), old_head)
            self.assertEqual(git("for-each-ref", "refs/howdy/backups"), "")
            result = stack.repair_branch(repo, "descendant", old_base, old_head, "main",
                                         new_base, backup, authorized=True, fence=FixtureFence(),
                                         publication_repository="example/repo")
            self.assertTrue(result["verified"])
            self.assertNotEqual(result["head"], old_head)
            self.assertEqual(stack.remote_branch_head(repo, "descendant"), result["head"])
            self.assertEqual(git("rev-parse", backup), old_head)
            self.assertEqual(git("rev-parse", "alias"), old_head)
            self.assertEqual(git("ls-remote", "--tags", "origin"), "")
            with self.assertRaises(stack.Refusal):
                stack.repair_branch(repo, "descendant", old_base, old_head, "main",
                                    new_base, backup + "-stale", authorized=True, fence=FixtureFence(),
                                    publication_repository="example/repo")
            self.assertEqual(stack.remote_branch_head(repo, "descendant"), result["head"])

class WorktreeAndConflictTests(unittest.TestCase):
    def fixture(self, directory, conflict=False, allow_local_origin=True):
        root = pathlib.Path(directory)
        repo = root / "repo"
        origin = root / "origin.git"
        repo.mkdir()
        subprocess.run(["git", "init", "--bare", str(origin)], check=True,
                       capture_output=True)
        def git(*args):
            return stack.git_at(repo, *args)
        git("init", "-b", "main")
        git("config", "user.name", "Fixture")
        git("config", "user.email", "fixture@example.invalid")
        git("remote", "add", "origin", str(origin))
        (repo / "source").write_text("base\n")
        git("add", "source")
        git("commit", "-m", "base")
        old_base = git("rev-parse", "HEAD")
        git("checkout", "-b", "feature")
        (repo / "source").write_text("feature\n")
        git("commit", "-am", "feature")
        old_head = git("rev-parse", "HEAD")
        git("checkout", "main")
        if conflict:
            (repo / "source").write_text("replacement\n")
            git("commit", "-am", "conflict")
        else:
            git("commit", "--allow-empty", "-m", "replacement")
        new_base = git("rev-parse", "HEAD")
        git("push", "origin", "main", "feature")
        if allow_local_origin:
            allow_fixture_origin(self, origin)
        return repo, old_base, old_head, new_base

    def move_replacement_base(self, repo, new_base):
        origin = repo.parent / "origin.git"
        tree = stack.git_at(origin, "rev-parse", new_base + "^{tree}")
        moved = stack.git_at(origin, "-c", "user.name=Fixture", "-c",
                             "user.email=fixture@example.invalid", "commit-tree",
                             tree, "-p", new_base, "-m", "concurrent base movement")
        stack.git_at(origin, "update-ref", "refs/heads/main", moved, new_base)
        return moved

    def edit_detached_checkout(self, checkout):
        stack.git_at(checkout, "commit", "--allow-empty", "-m", "unverified local commit")
        return stack.git_at(checkout, "rev-parse", "HEAD")

    def test_repair_refuses_moved_base_after_intent(self):
        with tempfile.TemporaryDirectory() as directory:
            repo, old_base, old_head, new_base = self.fixture(directory)
            confirmed = []
            ref = "refs/howdy/backups/test/base-intent"
            with self.assertRaises(stack.Refusal):
                stack.repair_branch(repo, "feature", old_base, old_head, "main", new_base,
                                    ref, authorized=True,
                                    on_push_intent=lambda _: self.move_replacement_base(repo, new_base),
                                    on_push_confirmed=confirmed.append, fence=FixtureFence(),
                                    publication_repository="example/repo")
            self.assertEqual(confirmed, [])
            self.assertEqual(stack.remote_branch_head(repo, "feature"), old_head)
            self.assertEqual(stack.git_at(repo, "rev-parse", ref), old_head)

    def test_repair_refuses_changed_detached_head_after_intent(self):
        with tempfile.TemporaryDirectory() as directory:
            repo, old_base, old_head, new_base = self.fixture(directory)
            ref = "refs/howdy/backups/test/changed-head"
            confirmed = []
            def change_head(_):
                checkout = next(w["path"] for w in stack.worktree_inventory(repo) if not w["current"])
                self.edit_detached_checkout(checkout)
            with self.assertRaises(stack.Refusal):
                stack.repair_branch(repo, "feature", old_base, old_head, "main", new_base,
                                    ref, authorized=True, on_push_intent=change_head,
                                    on_push_confirmed=confirmed.append, fence=FixtureFence(),
                                    publication_repository="example/repo")
            self.assertEqual(confirmed, [])
            self.assertEqual(stack.remote_branch_head(repo, "feature"), old_head)
            self.assertEqual(stack.git_at(repo, "rev-parse", ref), old_head)

    def test_repair_push_uses_verified_sha_even_if_head_changes_at_push(self):
        with tempfile.TemporaryDirectory() as directory:
            repo, old_base, old_head, new_base = self.fixture(directory)
            ref = "refs/howdy/backups/test/pinned-source"
            intents, confirmed, pushes = [], [], []
            real_git = stack.git_at
            def git(repository, *args):
                if args[0] == "push":
                    self.edit_detached_checkout(repository)
                    pushes.append(args[-1])
                return real_git(repository, *args)
            with patch.object(stack, "git_at", side_effect=git):
                result = stack.repair_branch(
                    repo, "feature", old_base, old_head, "main", new_base, ref,
                    authorized=True, on_push_intent=intents.append,
                    on_push_confirmed=confirmed.append, fence=FixtureFence(),
                    publication_repository="example/repo")
            self.assertEqual(intents, [result["head"]])
            self.assertEqual(confirmed, intents)
            self.assertEqual(pushes, [result["head"] + ":refs/heads/feature"])
            self.assertEqual(stack.remote_branch_head(repo, "feature"), result["head"])

    def test_repair_reports_partial_push_if_base_moves_at_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            repo, old_base, old_head, new_base = self.fixture(directory)
            confirmed = []
            ref = "refs/howdy/backups/test/base-confirmation"
            def confirm(head):
                confirmed.append(head)
                self.move_replacement_base(repo, new_base)
            with self.assertRaises(stack.Refusal):
                stack.repair_branch(repo, "feature", old_base, old_head, "main", new_base,
                                    ref, authorized=True, on_push_confirmed=confirm,
                                    fence=FixtureFence(), publication_repository="example/repo")
            self.assertEqual(len(confirmed), 1)
            self.assertEqual(stack.remote_branch_head(repo, "feature"), confirmed[0])
            self.assertEqual(stack.git_at(repo, "rev-parse", ref), old_head)

    def test_repair_refuses_origin_redirect_at_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            repo, old_base, old_head, new_base = self.fixture(directory)
            ref = "refs/howdy/backups/test/redirect-confirmation"
            origin = repo.parent / "origin.git"
            other = repo.parent / "other.git"
            confirmed = []
            def confirm(head):
                confirmed.append(head)
                subprocess.run(["git", "clone", "--bare", str(origin), str(other)],
                               check=True, capture_output=True)
                stack.git_at(repo, "remote", "set-url", "origin", str(other))
            with self.assertRaisesRegex(stack.Refusal, "destination outside"):
                stack.repair_branch(repo, "feature", old_base, old_head, "main", new_base,
                                    ref, authorized=True, on_push_confirmed=confirm,
                                    fence=FixtureFence(), publication_repository="example/repo")
            self.assertEqual(len(confirmed), 1)
            self.assertEqual(stack.git_at(origin, "rev-parse", "refs/heads/feature"), confirmed[0])
            self.assertEqual(stack.git_at(repo, "rev-parse", ref), old_head)

    def test_repair_refuses_new_dirty_affected_worktree_after_intent(self):
        with tempfile.TemporaryDirectory() as directory:
            repo, old_base, old_head, new_base = self.fixture(directory)
            ref = "refs/howdy/backups/test/dirty-after-intent"
            def dirty(_):
                (repo / "uncommitted").write_text("preserve this work")
            with self.assertRaises(stack.Refusal):
                stack.repair_branch(repo, "feature", old_base, old_head, "main", new_base,
                                    ref, authorized=True, on_push_intent=dirty,
                                    fence=FixtureFence(), publication_repository="example/repo")
            self.assertEqual(stack.remote_branch_head(repo, "feature"), old_head)
            self.assertEqual((repo / "uncommitted").read_text(), "preserve this work")

    def test_inventory_and_dirty_linked_worktree_preflight(self):
        with tempfile.TemporaryDirectory() as directory:
            repo, old_base, old_head, new_base = self.fixture(directory)
            # git reports resolved paths; macOS's default TMPDIR is under a symlink.
            linked = pathlib.Path(directory).resolve() / "linked checkout"
            stack.git_at(repo, "worktree", "add", str(linked), "feature")
            clean = stack.worktree_inventory(repo)
            self.assertEqual(len(stack.worktree_refusals(clean, {"feature"}, "main")), 1)
            self.assertEqual(stack.worktree_refusals(clean, {"feature"}, "main", rewrites=False), [])
            (linked / "uncommitted").write_text("unsaved work\n")
            self.assertEqual(len(stack.worktree_refusals(stack.worktree_inventory(repo), {"feature"},
                                                         "main", rewrites=False)), 1)
            before = stack.worktree_inventory(repo)
            self.assertEqual(len(before), 2)
            self.assertTrue(next(w["dirty"] for w in before if w["path"] == str(linked)))
            refusals = stack.worktree_refusals(before, {"main", "feature"}, "main")
            self.assertEqual(len(refusals), 2)
            self.assertEqual(stack.worktree_refusals(before, {"main"}, "main"), [])
            with self.assertRaises(stack.Refusal):
                stack.repair_branch(repo, "feature", old_base, old_head, "main", new_base,
                                    "refs/howdy/backups/test/dirty", authorized=True, fence=FixtureFence(),
                                    publication_repository="example/repo")
            self.assertEqual(stack.remote_branch_head(repo, "feature"), old_head)
            self.assertEqual(stack.git_at(repo, "for-each-ref", "refs/howdy/backups"), "")
            self.assertEqual((linked / "uncommitted").read_text(), "unsaved work\n")
            # The trunk may be checked out elsewhere, but cannot be dirty.
            (repo / "uncommitted").write_text("trunk work\n")
            from_linked = stack.worktree_inventory(linked)
            self.assertTrue(stack.worktree_refusals(from_linked, {"main"}, "main"))

    def test_direct_repair_requires_fence_before_any_remote_or_backup_change(self):
        with tempfile.TemporaryDirectory() as directory:
            repo, old_base, old_head, new_base = self.fixture(directory)
            ref = "refs/howdy/backups/test/unfenced"
            for options in ({}, {"publication_repository": "example/repo"},
                            {"publication_repository": "wrong/repo", "fence": FixtureFence()}):
                with self.subTest(options=options), self.assertRaisesRegex(stack.Refusal, "publication fence"):
                    stack.repair_branch(repo, "feature", old_base, old_head, "main", new_base,
                                        ref, authorized=True, **options)
            self.assertEqual(stack.remote_branch_head(repo, "feature"), old_head)
            self.assertEqual(stack.git_at(repo, "for-each-ref", "refs/howdy/backups"), "")

    def test_repair_refuses_if_fence_lost_after_push_intent(self):
        with tempfile.TemporaryDirectory() as directory:
            repo, old_base, old_head, new_base = self.fixture(directory)
            ref = "refs/howdy/backups/test/fence-lost"
            fence = FixtureFence()
            intents, confirmations = [], []
            def lose_fence(new_head):
                intents.append(new_head)
                fence.held = False
            with self.assertRaisesRegex(stack.Refusal, "publication fence"):
                stack.repair_branch(repo, "feature", old_base, old_head, "main", new_base,
                                    ref, authorized=True, on_push_intent=lose_fence,
                                    on_push_confirmed=confirmations.append,
                                    fence=fence, publication_repository="example/repo")
            self.assertEqual(len(intents), 1)
            self.assertEqual(confirmations, [])
            self.assertEqual(stack.remote_branch_head(repo, "feature"), old_head)
            self.assertEqual(stack.git_at(repo, "rev-parse", ref), old_head)
            self.assertEqual(len(stack.worktree_inventory(repo)), 1)

    def test_direct_repair_refuses_origin_outside_fenced_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            repo, old_base, old_head, new_base = self.fixture(directory, allow_local_origin=False)
            with self.assertRaisesRegex(stack.Refusal, "destination outside"):
                stack.repair_branch(repo, "feature", old_base, old_head, "main", new_base,
                                    "refs/howdy/backups/test/wrong-origin", authorized=True,
                                    fence=FixtureFence(), publication_repository="example/repo")
            self.assertEqual(stack.remote_branch_head(repo, "feature"), old_head)
            self.assertEqual(stack.git_at(repo, "for-each-ref", "refs/howdy/backups"), "")

    def test_repair_refuses_added_push_destination_after_intent(self):
        with tempfile.TemporaryDirectory() as directory:
            repo, old_base, old_head, new_base = self.fixture(directory)
            origin = pathlib.Path(directory) / "origin.git"
            other = pathlib.Path(directory) / "other.git"
            subprocess.run(["git", "clone", "--bare", str(origin), str(other)],
                           check=True, capture_output=True)
            ref = "refs/howdy/backups/test/changed-origin"
            intents, confirmations = [], []
            def add_destination(new_head):
                intents.append(new_head)
                stack.git_at(repo, "remote", "set-url", "--add", "--push", "origin", str(origin))
                stack.git_at(repo, "remote", "set-url", "--add", "--push", "origin", str(other))
            with self.assertRaisesRegex(stack.Refusal, "destination outside"):
                stack.repair_branch(repo, "feature", old_base, old_head, "main", new_base,
                                    ref, authorized=True, on_push_intent=add_destination,
                                    on_push_confirmed=confirmations.append,
                                    fence=FixtureFence(), publication_repository="example/repo")
            self.assertEqual(len(intents), 1)
            self.assertEqual(confirmations, [])
            self.assertEqual(stack.git_at(origin, "rev-parse", "refs/heads/feature"), old_head)
            self.assertEqual(stack.git_at(other, "rev-parse", "refs/heads/feature"), old_head)
            self.assertEqual(stack.git_at(repo, "rev-parse", ref), old_head)
            self.assertEqual(len(stack.worktree_inventory(repo)), 1)

    def test_push_intent_outlives_failure_after_actual_push(self):
        with tempfile.TemporaryDirectory() as directory:
            repo, old_base, old_head, new_base = self.fixture(directory)
            ref = "refs/howdy/backups/test/uncertain-push"
            intents = []
            def interrupted(new_head):
                raise stack.Refusal("simulated persistence failure after push")
            with self.assertRaisesRegex(stack.Refusal, "persistence failure after push"):
                stack.repair_branch(repo, "feature", old_base, old_head, "main", new_base,
                                    ref, authorized=True, on_push_intent=intents.append,
                                    on_push_confirmed=interrupted, fence=FixtureFence(),
                                    publication_repository="example/repo")
            self.assertEqual(len(intents), 1)
            self.assertNotEqual(intents[0], old_head)
            self.assertEqual(stack.remote_branch_head(repo, "feature"), intents[0])
            self.assertEqual(stack.git_at(repo, "rev-parse", ref), old_head)
            self.assertEqual(len(stack.worktree_inventory(repo)), 1)

    def test_rebase_conflict_preserves_backup_and_remote(self):
        with tempfile.TemporaryDirectory() as directory:
            repo, old_base, old_head, new_base = self.fixture(directory, conflict=True)
            ref = "refs/howdy/backups/test/conflict"
            with self.assertRaisesRegex(stack.Refusal, "Git rebase failed"):
                stack.repair_branch(repo, "feature", old_base, old_head, "main", new_base,
                                    ref, authorized=True, fence=FixtureFence(), publication_repository="example/repo")
            self.assertEqual(stack.remote_branch_head(repo, "feature"), old_head)
            self.assertEqual(stack.git_at(repo, "rev-parse", ref), old_head)
            self.assertEqual(len(stack.worktree_inventory(repo)), 1)
            self.assertEqual((repo / "source").read_text(), "replacement\n")
            self.assertEqual(stack.git_at(repo, "status", "--porcelain"), "")


class NativeStackTests(unittest.TestCase):
    def test_read_only_api_discovery_and_topology(self):
        import json
        calls = []
        native = {"number": 42, "open": True, "base": {"ref": "main"},
                  "pull_requests": [
                      {"number": 101, "state": "open", "merged_at": None,
                       "head": {"ref": "a", "sha": "a" * 40},
                       "base": {"ref": "main", "sha": "0" * 40}},
                      {"number": 102, "state": "open", "merged_at": None,
                       "head": {"ref": "b", "sha": "b" * 40},
                       "base": {"ref": "a", "sha": "a" * 40}},
                  ]}
        def run(*args):
            calls.append(args)
            if "--paginate" in args:
                return "42"
            return json.dumps(native)
        result = stack.discover_stack("example/repo", anchor=102, run=run)
        self.assertEqual(result["number"], 42)
        self.assertEqual([b["pr"]["number"] for b in result["branches"]], [101, 102])
        self.assertTrue(all("-X" not in c for c in calls))
        native["pull_requests"][1]["base"]["ref"] = "main"
        with self.assertRaises(stack.Refusal):
            stack.discover_stack("example/repo", number=42, run=run)
        native["pull_requests"][1]["base"]["ref"] = "a"
        with self.assertRaises(stack.Refusal):
            stack.discover_stack("example/repo", number=42, anchor=999, run=run)

    def test_current_branch_pr_is_the_default_anchor(self):
        native = {"number": 42, "open": True, "base": {"ref": "main"}, "pull_requests": [
            {"number": 101, "state": "open", "merged_at": None,
             "head": {"ref": "a", "sha": "a" * 40}, "base": {"ref": "main", "sha": "0" * 40}}]}
        url = "https://github.com/Example/Repo/pull/101"

        def run(*args):
            if args[:3] == ("gh", "pr", "view"):
                # Like gh: --repo without a PR number is an argument error.
                if "--repo" in args:
                    raise stack.Refusal("argument required when using the --repo flag")
                return json.dumps({"number": 101, "url": url})
            return "42" if "--paginate" in args else json.dumps(native)

        self.assertEqual(stack.discover_stack("example/repo", run=run)["number"], 42)
        url = "https://github.com/other/example/repo-fork/pull/101"
        with self.assertRaisesRegex(stack.Refusal, "another repository"):
            stack.discover_stack("example/repo", run=run)

    def test_hold_markers(self):
        for label in ("on-hold", "On Hold", "on_hold", "hold", "held", "blocked", "do not merge", "merge-hold"):
            self.assertTrue(stack.has_hold({"labels": [{"name": label}], "title": "Add endpoint", "body_hold": False}), label)
        for title in ("HOLD: wait for owner", "[HOLD] Add endpoint", "[held] Add endpoint", "Hold - wait",
                      "HOLD", "Add endpoint (on hold)", "On-hold: add endpoint", "chore: canary (do not merge)"):
            self.assertTrue(stack.has_hold({"labels": [], "title": title, "body_hold": False}), title)
        for title in ("Hold the scroll position", "Raise the threshold: 5", "Add household endpoint", ""):
            self.assertFalse(stack.has_hold({"labels": [{"name": "ruby"}], "title": title, "body_hold": False}), title)

    def test_explicit_body_markers_are_detected_and_redacted(self):
        for body in ("**Merge hold: live publication safety is not qualified.**",
                     "## DO NOT MERGE until owner approval",
                     "- [HOLD] Wait for owner",
                     "On-hold: awaiting G3"):
            with self.subTest(body=body):
                remote = stack.capture_body_hold({"body": body, "labels": [], "title": "Add endpoint"})
                self.assertTrue(stack.has_hold(remote))
                self.assertNotIn("body", remote)
                self.assertIs(remote["body_hold"], True)
        for body in ("This does not change the retirement hold for another PR.",
                     "Hold the scroll position", "> HOLD: cited text",
                     "```text\nHOLD: example\n```", "    HOLD: code", ""):
            with self.subTest(body=body):
                remote = stack.capture_body_hold({"body": body, "labels": [], "title": "Add endpoint"})
                self.assertFalse(stack.has_hold(remote))
                self.assertNotIn("body", remote)
        for remote in ({}, {"body": None}, {"body": []}):
            with self.assertRaisesRegex(stack.Refusal, "body hold state"):
                stack.capture_body_hold(remote)

    def test_hold_metadata_is_not_inferred_from_omitted_or_malformed_fields(self):
        complete = {"title": "Add endpoint", "labels": [], "body_hold": False}
        self.assertFalse(stack.has_hold(complete))
        for field, invalid in (("title", None), ("labels", None), ("labels", ""),
                               ("labels", [{}]), ("labels", [{"name": None}]),
                               ("body_hold", None), ("body_hold", "false"), ("body_hold", 0)):
            with self.subTest(field=field, invalid=invalid):
                with self.assertRaises(stack.Refusal):
                    stack.has_hold(dict(complete, **{field: invalid}))
        for field in complete:
            with self.subTest(missing=field):
                incomplete = dict(complete)
                incomplete.pop(field)
                with self.assertRaises(stack.Refusal):
                    stack.has_hold(incomplete)

    def test_code_fences_do_not_hide_a_visible_body_hold(self):
        for body, held in (("```cmd``` is new\n\n**Merge hold:** wait", True),
                           ("```\n```bash\n```\n\nHOLD: wait", True),
                           ("```\nexample\n```\nHOLD: wait", True),
                           ("```text\nHOLD: example\n```", False),
                           ("```\n```bash\nHOLD: example\n```", False),
                           ("~~~\nHOLD: example\n~~~", False)):
            with self.subTest(body=body):
                self.assertIs(stack.body_has_hold(body), held)

    def test_common_explicit_hold_wording_is_recognized(self):
        for body in ("Please do not merge yet.", "Please, **do not merge** this branch.",
                     "This PR is on hold.", "The pull request is on hold pending review.",
                     "Status: HOLD", "**Status:** HOLD", "**Status**: **HELD**",
                     "1. HOLD: wait", "2) **Merge hold:** wait",
                     "- [ ] HOLD: wait", "- [x] Please do not merge yet.",
                     "⛔ HOLD: wait", "⚠️ **Do not merge**", "🚫 Do not merge",
                     "This PR is **on hold**", "**This PR** is _on hold_ for now",
                     "Do **not** merge", "**⛔ HOLD:** wait", "**⚠️ Do not merge**",
                     "**HOLD** wait for the owner", "Status: **HOLD** until review",
                     "Hold.", "HELD!",
                     "> [!WARNING]\n> Do not merge", "> [!CAUTION]\n> **Merge hold:** wait"):
            with self.subTest(body=body):
                remote = stack.capture_body_hold({"body": body, "labels": [], "title": "Add endpoint"})
                self.assertTrue(stack.has_hold(remote))
                self.assertNotIn("body", remote)

    def test_hold_wording_ignores_ordinary_prose_quotes_and_code(self):
        for body in ("Please check the merge hold wording.",
                     "This PR adds on-hold detection.", "Status: completed",
                     "1. Hold the scroll position", "- [ ] Review merge hold tests",
                     "> Please do not merge yet.", "> [!NOTE]\n> The hold policy is documented.",
                     "**Hold the scroll position**", "> As the review said:\n> HOLD: wait",
                     "> [!NOTE]\n> Tested.\n\n> As the review said:\n> HOLD: wait",
                     "```text\nPlease do not merge yet.\n```",
                     "> [!WARNING]\n> ```text\n> HOLD: example\n> ```",
                     "```text\n> [!WARNING]\n> HOLD: example\n```"):
            with self.subTest(body=body):
                self.assertFalse(stack.body_has_hold(body))

    def test_alert_code_cannot_hide_a_later_hold(self):
        for body in ("> [!WARNING]\n> ```text\n> HOLD: example\n> ```\n> HOLD: wait",
                     "> [!WARNING]\n> ```text\n> example\n\n**Merge hold:** wait",
                     "> [!WARNING]\n> A note about testing.\n\nPlease do not merge yet.",
                     "```text\n> [!WARNING]\n> example\n```\nHOLD: wait"):
            with self.subTest(body=body):
                self.assertTrue(stack.body_has_hold(body))

    def test_malformed_receipts_are_reported_not_raised(self):
        for body in ("[]", '"text"', "null", "{}", '{"plan": "text"}', "not json",
                     '{"schema_version": 1, "plan": {}, "events": ["text"]}'):
            with tempfile.TemporaryDirectory() as directory:
                receipt = pathlib.Path(directory) / "receipt.json"
                receipt.write_text(body)
                result = subprocess.run([sys.executable, str(stack.__file__), "recover", str(receipt)],
                                        text=True, capture_output=True)
                self.assertEqual(result.returncode, 2, body + result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(json.loads(result.stdout)["exit_code"], 2)

    def test_exact_approval_rejects_stale_self_or_dismissed(self):
        review = {"id": 1, "user": fixture_user("reviewer"), "state": "APPROVED",
                  "commit_id": "a" * 40, "author_association": "MEMBER", "submitted_at": "2026-12-26T12:00:00Z"}
        self.assertTrue(stack.latest_exact_approval([review], fixture_user("author"), "a" * 40, {("author", "user-author")}))
        self.assertFalse(stack.latest_exact_approval([review], fixture_user("reviewer"), "a" * 40, {("author", "user-author")}))
        self.assertFalse(stack.latest_exact_approval([review], fixture_user("author"), "b" * 40, {("author", "user-author")}))
        dismissed = dict(review, id=2, state="DISMISSED", submitted_at="2026-12-26T12:01:00Z")
        self.assertFalse(stack.latest_exact_approval([review, dismissed], fixture_user("author"), "a" * 40, {("author", "user-author")}))

    def test_queue_snapshot_refuses_incomplete_data(self):
        import json
        payload = {"data": {"repository": {"pullRequest": {"number": 104,
                   "mergeQueueEntry": None, "autoMergeRequest": None}}}}
        def run(*args):
            return json.dumps(payload)
        self.assertIsNone(stack.queue_snapshot("example/repo", 104, run=run)["mergeQueueEntry"])
        del payload["data"]["repository"]["pullRequest"]["mergeQueueEntry"]
        with self.assertRaises(stack.Refusal):
            stack.queue_snapshot("example/repo", 104, run=run)


class ContributorGateTests(unittest.TestCase):
    def setUp(self):
        self.head, self.base = "a" * 40, "b" * 40
        self.remote = dict(number=104, repository="example/repo", headRefName="feature/104", baseRefName="main",
                           headRefOid=self.head, baseRefOid=self.base, state="OPEN",
                           reviewDecision="APPROVED", mergeStateStatus="CLEAN", mergeable="MERGEABLE",
                           author=fixture_user("opener"),
                           statusCheckRollup=[{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS", "startedAt": "2026-12-26T12:15:00Z",
                                               "completedAt": "2026-12-26T12:30:00Z"}],
                           reviews=[{"id": 1, "user": fixture_user("reviewer"), "state": "APPROVED",
                                     "commit_id": self.head, "author_association": "COLLABORATOR",
                                     "submitted_at": "2026-12-26T12:30:00Z"}])
        fixture_review_evidence(self.remote)
        fixture_check_evidence(self.remote)

    def capture(self, pages):
        calls = []
        def run(*args):
            self.assertEqual(args[:3], ("gh", "api", "graphql"))
            self.assertTrue(is_contributor_query(args))
            query = next(arg for arg in args if arg.startswith("query="))
            self.assertIn("headRefName headRefOid baseRefName baseRefOid", query)
            self.assertIn("authors(first: 100)", query)
            self.assertIn("nodes { user { login id } }", query)
            self.assertIn("committer { user { login id } }", query)
            calls.append(args)
            return json.dumps(pages[len(calls) - 1])
        result = stack.contributor_snapshot("example/repo", self.remote, run=run)
        self.assertEqual(len(calls), len(pages))
        return result, calls

    def validate_both(self, remote):
        stack.validate_merge_gate(remote, self.head, self.base)
        stack.require_fresh_context(remote, "2026-12-26T12:00:00Z")

    def test_review_snapshot_projects_global_node_id_without_raw_identity(self):
        def run(*args):
            self.assertTrue(is_review_query(args))
            query = next(arg for arg in args if arg.startswith("query="))
            self.assertIn("author { login ... on Node { id } }", query)
            self.assertIn("fullDatabaseId", query)
            self.assertNotIn("email", query)
            self.assertNotIn("body", query)
            return json.dumps(review_page(self.remote))
        reviews, proof = stack.review_snapshot("example/repo", self.remote, run=run)
        self.assertEqual(reviews, self.remote["reviews"])
        self.assertEqual(proof["reviewsSha256"], stack.review_inventory_digest(reviews))

    def test_all_paginated_commit_authors_and_committers_are_excluded(self):
        earlier = contributor_node("c" * 40, ("older", "ReViEwEr"), "rebuilder")
        current = contributor_node(self.head, ("author", "second"), "committer")
        pages = [contributor_page(self.remote, [earlier], total=2, has_next=True, cursor="opaque"),
                 contributor_page(self.remote, [current], total=2)]
        snapshot, calls = self.capture(pages)
        self.assertNotIn("cursor=opaque", calls[0])
        self.assertIn("cursor=opaque", calls[1])
        remote = dict(self.remote, contributorSnapshot=snapshot)
        self.assertEqual(stack.contributor_identities(remote),
                         {(login, "user-" + login) for login in
                          ("older", "reviewer", "rebuilder", "author", "second", "committer")})
        for gate in (lambda: stack.validate_merge_gate(remote, self.head, self.base),
                     lambda: stack.require_fresh_context(remote, "2026-12-26T12:00:00Z")):
            with self.assertRaisesRegex(stack.Refusal, "noncontributor approval"):
                gate()
        independent = dict(remote["reviews"][0], id=2, user=fixture_user("independent"))
        remote["reviews"] = remote["reviews"] + [independent]
        fixture_review_evidence(remote)
        self.validate_both(remote)
        # A contributor's outstanding trusted objection still prevents a merge.
        remote["reviews"].append(dict(remote["reviews"][0], id=3, state="CHANGES_REQUESTED"))
        fixture_review_evidence(remote)
        with self.assertRaises(stack.Refusal):
            self.validate_both(remote)

    def test_captured_contributor_actor_inventory_cannot_be_removed_or_substituted(self):
        node = contributor_node(self.head, ("author", "reviewer"), "committer")
        snapshot, _ = self.capture([contributor_page(self.remote, [node])])
        captured = dict(self.remote, contributorSnapshot=snapshot)
        with self.assertRaisesRegex(stack.Refusal, "noncontributor"):
            self.validate_both(captured)
        def remove_reviewer(proof):
            proof["commits"][self.head] = [actor for actor in proof["commits"][self.head]
                                         if actor["login"] != "reviewer"]
        def replace_reviewer(proof):
            actors = proof["commits"][self.head]
            actors[actors.index(fixture_user("reviewer"))] = fixture_user("someone-else")
        self.assertEqual(snapshot["commitsSha256"], stack.contributor_inventory_digest(snapshot["commits"]))
        for change in (remove_reviewer, replace_reviewer,
                       lambda proof: proof.pop("commitsSha256"),
                       lambda proof: proof.update(commitsSha256="0" * 64)):
            remote = json.loads(json.dumps(captured))
            change(remote["contributorSnapshot"])
            with self.subTest(change=change):
                for gate in (lambda: stack.validate_merge_gate(remote, self.head, self.base),
                             lambda: stack.require_fresh_context(remote, "2026-12-26T12:00:00Z")):
                    with self.assertRaises(stack.Refusal):
                        gate()

    def test_stable_account_id_excludes_renamed_contributor_or_opener(self):
        node = contributor_node(self.head, ("old-login",), "committer")
        node["commit"]["authors"]["nodes"][0]["user"]["id"] = "user-reviewer"
        snapshot, _ = self.capture([contributor_page(self.remote, [node])])
        remote = dict(self.remote, contributorSnapshot=snapshot)
        with self.assertRaisesRegex(stack.Refusal, "noncontributor"):
            self.validate_both(remote)
        remote["reviews"] = [dict(self.remote["reviews"][0], user={"login": "renamed-opener",
                                                                "id": "user-opener"})]
        fixture_review_evidence(remote)
        with self.assertRaisesRegex(stack.Refusal, "noncontributor"):
            self.validate_both(remote)
        remote["reviews"] = [dict(self.remote["reviews"][0], user={"login": "no-stable-id"})]
        fixture_review_evidence(remote)
        with self.assertRaisesRegex(stack.Refusal, "Malformed or incomplete PR review"):
            self.validate_both(remote)

    def test_renamed_reviewer_changes_request_supersedes_old_approval_by_node_id(self):
        remote = fixture_contributors(dict(self.remote))
        self.validate_both(remote)
        remote["reviews"] = remote["reviews"] + [
            dict(remote["reviews"][0], id=2, user={"login": "renamed-reviewer", "id": "user-reviewer"},
                 state="CHANGES_REQUESTED")]
        fixture_review_evidence(remote)
        with self.assertRaises(stack.Refusal):
            self.validate_both(remote)
        # Unknown stable ID for a trusted change request cannot be treated as absent.
        remote["reviews"] = [remote["reviews"][0],
                             dict(remote["reviews"][1], user={"login": "unknown"})]
        fixture_review_evidence(remote)
        with self.assertRaises(stack.Refusal):
            self.validate_both(remote)

    def test_initial_and_changed_context_refuse_missing_or_stale_contributor_snapshot(self):
        valid = fixture_contributors(dict(self.remote))
        self.validate_both(valid)
        for modification in (
                lambda r: r.pop("contributorSnapshot"),
                lambda r: r["contributorSnapshot"].update(complete=False),
                lambda r: r["contributorSnapshot"].update(repository="other/repo"),
                lambda r: r["contributorSnapshot"]["identity"].update(baseRefOid="f" * 40),
                lambda r: r["contributorSnapshot"]["identity"].update(headRefOid="f" * 40),
                lambda r: r["contributorSnapshot"]["identity"].update(number=105),
                lambda r: r["contributorSnapshot"]["identity"].update(baseRefName="other"),
                lambda r: r["contributorSnapshot"].update(commitCount=2),
                lambda r: r["contributorSnapshot"].update(commits={"c" * 40: ["author"]}),
                lambda r: r["contributorSnapshot"]["commits"].update({self.head: [None]})):
            remote = json.loads(json.dumps(valid))
            modification(remote)
            for gate in (lambda: stack.validate_merge_gate(remote, self.head, self.base),
                         lambda: stack.require_fresh_context(remote, "2026-12-26T12:00:00Z")):
                with self.assertRaises(stack.Refusal):
                    gate()

    def test_cannot_reuse_prior_approval_for_new_context_or_contributor_only_fresh_review(self):
        remote = fixture_contributors(dict(self.remote), ("author", "fresh-writer"))
        # A genuinely independent older approval may satisfy the ordinary gate,
        # but a contributor's new approval cannot satisfy the changed-context gate.
        remote["reviews"] = [dict(self.remote["reviews"][0], submitted_at="2026-12-26T11:00:00Z"),
                             dict(self.remote["reviews"][0], id=2, user=fixture_user("fresh-writer"))]
        fixture_review_evidence(remote)
        stack.validate_merge_gate(remote, self.head, self.base)
        with self.assertRaisesRegex(stack.Refusal, "Fresh independent noncontributor"):
            stack.require_fresh_context(remote, "2026-12-26T12:00:00Z")

    def test_refresh_requires_check_start_and_completion_not_just_publication(self):
        remote = fixture_contributors(dict(self.remote))
        good = remote["statusCheckRollup"][0]
        self.validate_both(remote)
        for stale in (
                dict(good, startedAt="2026-12-26T11:59:59Z"),
                dict(good, startedAt=None),
                dict(good, completedAt=None),
                dict(good, completedAt="2026-12-26T12:14:59Z"),
                dict(good, startedAt="not-a-timestamp"),
                {"__typename": "StatusContext", "state": "SUCCESS", "startedAt": "2026-12-26T12:30:00Z"},
                {"__typename": "StatusContext", "state": "SUCCESS", "startedAt": "2026-12-26T12:30:00Z",
                 "completedAt": "2026-12-26T12:31:00Z"}):
            with self.subTest(stale=stale):
                # An ordinary exact-head approval may have passed, while the
                # changed-context gate must refuse even one unproven check.
                remote["statusCheckRollup"] = [good, stale]
                fixture_check_evidence(remote)
                stack.validate_merge_gate(remote, self.head, self.base)
                with self.assertRaisesRegex(stack.Refusal, "Fresh checks must start and complete"):
                    stack.require_fresh_context(remote, "2026-12-26T12:00:00Z")

    def test_incomplete_or_unattributed_author_data_never_establishes_snapshot(self):
        values = [
            contributor_node(self.head, (None,)),
            contributor_node(self.head, ("author",), None),
            contributor_node(self.head, ()),
            contributor_node(self.head),
            contributor_node(self.head),
            contributor_node(self.head)]
        values[5]["commit"]["authors"]["nodes"][0]["user"].pop("id")
        values[3]["commit"]["authors"]["pageInfo"]["hasNextPage"] = True
        values[4]["commit"]["authors"]["totalCount"] = 2
        for node in values:
            with self.subTest(node=node), self.assertRaises(stack.Refusal):
                self.capture([contributor_page(self.remote, [node])])
        for malformed in ({"errors": [{"message": "no access"}]}, {},
                          contributor_page(self.remote, []),
                          contributor_page(self.remote, [contributor_node("c" * 40)]),
                          contributor_page(self.remote, [contributor_node(self.head)], total=2)):
            with self.subTest(malformed=malformed), self.assertRaises(stack.Refusal):
                self.capture([malformed])

    def test_pagination_refuses_changed_context_count_duplicate_or_cursor_cycle(self):
        first = contributor_page(self.remote, [contributor_node("c" * 40)],
                                 total=2, has_next=True, cursor="next")
        second = contributor_page(self.remote, [contributor_node(self.head)], total=2)
        cases = [
            contributor_page(dict(self.remote, headRefOid="d" * 40), total=2),
            contributor_page(dict(self.remote, baseRefOid="d" * 40), total=2),
            contributor_page(dict(self.remote, baseRefName="other"), total=2),
            contributor_page(dict(self.remote, number=999), total=2),
            contributor_page(self.remote, total=2, repository="other/repo"),
            contributor_page(self.remote, total=3),
            contributor_page(self.remote, [contributor_node("c" * 40)], total=2),
            contributor_page(self.remote, [contributor_node(self.head)], total=2,
                             has_next=True, cursor="next"),
        ]
        for page in cases:
            with self.subTest(page=page), self.assertRaises(stack.Refusal):
                self.capture([first, page])
        with self.assertRaises(stack.Refusal):
            self.capture([contributor_page(self.remote, [contributor_node(self.head)],
                                          total=2, has_next=True, cursor=None)])
        good_first = contributor_page(self.remote, [contributor_node("c" * 40)],
                                      total=2, has_next=True, cursor="unique")
        self.capture([good_first, second])
        cyclic_first = contributor_page(self.remote, [contributor_node("c" * 40)],
                                         total=3, has_next=True, cursor="repeated")
        cyclic_second = contributor_page(self.remote, [contributor_node("d" * 40)],
                                          total=3, has_next=True, cursor="repeated")
        with self.assertRaisesRegex(stack.Refusal, "pagination cursor"):
            self.capture([cyclic_first, cyclic_second])

class NativeMutationTests(unittest.TestCase):
    def setUp(self):
        self.native = {"number": 42, "open": True, "base": {"ref": "main"},
                       "pull_requests": [
                           {"number": 101, "state": "open", "merged_at": None,
                            "head": {"ref": "a", "sha": "a" * 40},
                            "base": {"ref": "main", "sha": "0" * 40}},
                           {"number": 102, "state": "open", "merged_at": None,
                            "head": {"ref": "b", "sha": "b" * 40},
                            "base": {"ref": "a", "sha": "a" * 40}},
                       ]}
        self.writes = []
        self.partial = False
        self.queued = False
        self.detached = False
        self.leave_grouped = False
        self.bodies = {}
        self.trunk_rules = []
        self.trunk_protected = False
        self.tips = {"main": "0" * 40, "a": "a" * 40, "b": "b" * 40}

    def fake(self, *args):
        import json
        if args[:2] == ("gh", "api") and "/git/ref/heads/" in args[2]:
            name = args[2].split("/git/ref/heads/", 1)[1]
            return json.dumps({"ref": "refs/heads/" + name,
                               "object": {"type": "commit", "sha": self.tips[name]}})
        if "graphql" in args:
            number = int(next(a.split("=")[1] for a in args if a.startswith("number=")))
            pr = next(p for p in self.native["pull_requests"] if p["number"] == number)
            return json.dumps({"data": {"repository": {"pullRequest": {
                "number": number, "headRefOid": pr["head"]["sha"], "baseRefOid": pr["base"]["sha"],
                "mergeQueueEntry": {"id": "queued"} if self.queued else None,
                "autoMergeRequest": None}}}})
        if args[:3] == ("gh", "pr", "view"):
            number = int(args[3])
            pr = next(p for p in self.native["pull_requests"] if p["number"] == number)
            return json.dumps({"number": number, "headRefName": pr["head"]["ref"],
                               "headRefOid": pr["head"]["sha"], "baseRefName": pr["base"]["ref"],
                               "baseRefOid": pr["base"]["sha"], "state": "OPEN", "isCrossRepository": False,
                               "labels": [], "title": "", "body": self.bodies.get(number, "")})
        if any("/rules/branches/" in a for a in args):
            return "\n".join(json.dumps(rule) for rule in self.trunk_rules)
        if "repos/example/repo/branches/main" in args:
            return json.dumps({"name": "main", "protected": self.trunk_protected})
        if any("/stacks?pull_request=" in a for a in args):
            return "" if self.detached else "42"
        if "--method" in args:
            self.writes.append(args)
            if any(a.endswith("/unstack") for a in args):
                if not self.partial and not self.leave_grouped:
                    self.detached = True
                return json.dumps(self.native) if self.partial else ""
            self.detached = False
        return json.dumps(self.native)

    def test_unstack_stops_on_changed_or_partial_state(self):
        initial = stack.discover_stack("example/repo", number=42, run=self.fake)
        with self.assertRaises(stack.Refusal):
            stack.unstack_native("example/repo", initial, run=self.fake)
        self.queued = True
        with self.assertRaises(stack.Refusal):
            stack.unstack_native("example/repo", initial, authorized=True, run=self.fake, fence=FixtureFence())
        self.queued = False
        self.assertEqual(self.writes, [])
        self.partial = True
        with self.assertRaises(stack.Refusal):
            stack.unstack_native("example/repo", initial, authorized=True, run=self.fake, fence=FixtureFence())
        self.assertEqual(len(self.writes), 1)
        self.partial = False
        self.leave_grouped = True
        with self.assertRaisesRegex(stack.Refusal, "remains grouped"):
            stack.unstack_native("example/repo", initial, authorized=True, run=self.fake, fence=FixtureFence())
        self.leave_grouped = False
        self.assertTrue(stack.unstack_native("example/repo", initial, authorized=True,
                                             run=self.fake, fence=FixtureFence())["dissolved"])

    def test_dissolution_refuses_inherited_policy_even_before_bottom_merge(self):
        initial = stack.discover_stack("example/repo", number=42, run=self.fake)
        for protected, rules in ((True, []), (False, [{"type": "required_status_checks"}])):
            with self.subTest(protected=protected, rules=rules):
                self.trunk_protected, self.trunk_rules = protected, rules
                with self.assertRaisesRegex(stack.Refusal, "inherits protection"):
                    stack.unstack_native("example/repo", initial, authorized=True,
                                         run=self.fake, fence=FixtureFence())
                self.assertEqual(self.writes, [])
                self.assertFalse(self.detached)

    def test_relink_exact_survivors(self):
        entries = [{"number": p["number"], "branch": p["head"]["ref"],
                    "head_sha": p["head"]["sha"], "base": p["base"]["ref"],
                    "base_sha": p["base"]["sha"]} for p in self.native["pull_requests"]]
        with self.assertRaises(stack.Refusal):
            stack.relink_native("example/repo", entries, run=self.fake)
        bad = [dict(entries[0], head_sha="9" * 40), entries[1]]
        with self.assertRaises(stack.Refusal):
            stack.relink_native("example/repo", bad, authorized=True, run=self.fake, fence=FixtureFence())
        self.assertEqual(self.writes, [])
        with self.assertRaisesRegex(stack.Refusal, "already grouped"):
            stack.relink_native("example/repo", entries, authorized=True, run=self.fake, fence=FixtureFence())
        self.assertEqual(self.writes, [])
        self.detached = True
        result = stack.relink_native("example/repo", entries, authorized=True, run=self.fake, fence=FixtureFence())
        self.assertEqual(result["pull_requests"], [101, 102])
        self.assertIn("pull_requests[]=101", self.writes[0])
        self.assertIn("pull_requests[]=102", self.writes[0])

    def test_native_unstack_and_relink_refuse_body_only_hold(self):
        initial = stack.discover_stack("example/repo", number=42, run=self.fake)
        entries = [{"number": p["number"], "branch": p["head"]["ref"],
                    "head_sha": p["head"]["sha"], "base": p["base"]["ref"],
                    "base_sha": p["base"]["sha"]} for p in self.native["pull_requests"]]
        self.bodies[entries[-1]["number"]] = "**Merge hold: no live publication.**"
        with self.assertRaisesRegex(stack.Refusal, "explicit hold marker"):
            stack.unstack_native("example/repo", initial, authorized=True, run=self.fake,
                                 fence=FixtureFence())
        self.detached = True
        with self.assertRaisesRegex(stack.Refusal, "explicit hold marker"):
            stack.relink_native("example/repo", entries, authorized=True, run=self.fake,
                                fence=FixtureFence())
        self.assertEqual(self.writes, [])

    def test_unstack_and_relink_refuse_stale_named_base_even_if_native_and_pr_agree(self):
        initial = stack.discover_stack("example/repo", number=42, run=self.fake)
        entries = [{"number": p["number"], "branch": p["head"]["ref"],
                    "head_sha": p["head"]["sha"], "base": p["base"]["ref"],
                    "base_sha": p["base"]["sha"]} for p in self.native["pull_requests"]]
        self.tips["main"] = "9" * 40
        with self.assertRaisesRegex(stack.Refusal, "publication boundary: main"):
            stack.unstack_native("example/repo", initial, authorized=True, run=self.fake,
                                 fence=FixtureFence())
        self.detached = True
        with self.assertRaisesRegex(stack.Refusal, "publication boundary: main"):
            stack.relink_native("example/repo", entries, authorized=True, run=self.fake,
                                fence=FixtureFence())
        self.assertEqual(self.writes, [])

class GuardedMergeTests(unittest.TestCase):
    def setUp(self):
        self.remote = {"number": 104, "headRefName": "feature/104",
                       "baseRefName": "feature/103", "headRefOid": "a" * 40,
                       "baseRefOid": "b" * 40, "isDraft": False, "state": "OPEN",
                       "isCrossRepository": False, "reviewDecision": "APPROVED",
                       "mergeStateStatus": "CLEAN", "mergeable": "MERGEABLE",
                       "statusCheckRollup": [{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS",
                                               "startedAt": "2026-12-26T12:15:00Z", "completedAt": "2026-12-26T12:30:00Z"}],
                       "author": fixture_user("author"), "labels": [], "title": "", "body": ""}
        self.captured = dict(self.remote)
        self.settings = {"nameWithOwner": "example/repo", "deleteBranchOnMerge": False,
                         "squashMergeAllowed": True, "defaultBranchRef": {"name": "main"}}
        self.rules = []
        self.trunk_rules = []
        self.trunk_protected = False
        self.review = {"id": 1, "user": fixture_user("reviewer"), "state": "APPROVED",
                       "commit_id": "a" * 40, "author_association": "MEMBER"}
        self.commit_actors = ("author",)
        self.commit_committer = "author"
        self.writes = []
        self.queued = False
        self.response = {"merged": True, "sha": "c" * 40}
        self.fence = FixtureFence()
        self.pr_reads = 0
        self.drift_final_base = False
        self.independent_check_page = None
        self.independent_review_page = None
        self.tips = {"feature/104": "a" * 40, "feature/103": "b" * 40, "main": "0" * 40}

    def fake(self, *args):
        import json
        if args[:2] == ("gh", "api") and "/git/ref/heads/" in args[2]:
            name = args[2].split("/git/ref/heads/", 1)[1]
            return json.dumps({"ref": "refs/heads/" + name,
                               "object": {"type": "commit", "sha": self.tips[name]}})
        if args[:3] == ("gh", "repo", "view"):
            return json.dumps(self.settings)
        if args[:3] == ("gh", "pr", "view"):
            self.pr_reads += 1
            if self.drift_final_base and self.pr_reads > 1:
                return json.dumps(dict(self.remote, baseRefOid="e" * 40))
            return json.dumps(self.remote)
        if "graphql" in args:
            if is_review_query(args):
                return json.dumps(self.independent_review_page or review_page(self.remote, [review_node(self.review)]))
            if is_check_query(args):
                return json.dumps(self.independent_check_page or check_page(self.remote))
            if is_contributor_query(args):
                node = contributor_node(self.remote["headRefOid"], self.commit_actors, self.commit_committer)
                return json.dumps(contributor_page(self.remote, [node]))
            return json.dumps({"data": {"repository": {"pullRequest": {
                "number": 104, "headRefOid": self.remote["headRefOid"],
                "baseRefOid": self.remote["baseRefOid"], "autoMergeRequest": None,
                "mergeQueueEntry": {"id": "entry"} if self.queued else None}}}})
        if any("/rules/branches/" in a for a in args):
            rules = self.trunk_rules if any("/rules/branches/main?" in a for a in args) else self.rules
            return "\n".join(json.dumps(rule) for rule in rules)
        if any("/branches/main" in a for a in args):
            return json.dumps({"name": "main", "protected": self.trunk_protected})
        if "--method" in args:
            self.writes.append(args)
            return json.dumps(self.response)
        raise AssertionError("Unexpected command")

    def merge(self, authorized=True, fresh_since=None, record_gate=lambda evidence: None):
        return stack.guarded_merge("example/repo", self.captured, "squash",
                                   authorized=authorized, run=self.fake, fence=self.fence,
                                   fresh_since=fresh_since, record_gate=record_gate)

    def test_final_gate_must_be_recorded_before_merge_and_fence_rechecked(self):
        with self.assertRaisesRegex(stack.Refusal, "recorder required"):
            self.merge(record_gate=None)
        self.assertEqual(self.writes, [])
        def failing(evidence):
            self.assertEqual(self.writes, [])
            self.assertEqual(evidence["headRefOid"], self.captured["headRefOid"])
            raise OSError("receipt write failure")
        with self.assertRaises(OSError):
            self.merge(record_gate=failing)
        self.assertEqual(self.writes, [])
        def expired(evidence):
            self.fence.held = False
        with self.assertRaisesRegex(stack.Refusal, "publication fence"):
            self.merge(record_gate=expired)
        self.assertEqual(self.writes, [])
        self.fence.held = True
        records = []
        def persisted(evidence):
            self.assertFalse(self.writes)
            records.append(evidence)
        self.merge(record_gate=persisted)
        self.assertEqual(len(records), 1)
        self.assertEqual(len(self.writes), 1)
        stack.validate_merge_gate(records[0], self.captured["headRefOid"], self.captured["baseRefOid"])

    def test_final_merge_refuses_state_drift_while_gate_is_persisted(self):
        # The provider's head-only expected SHA cannot guard a concurrent
        # base move, nor can it establish that recorded gate evidence is current.
        for field in ("named head", "named base", "retarget", "hold", "draft",
                      "approval revoked", "check failed", "queue", "new review",
                      "new green check", "new contributor", "merge method",
                      "branch deletion", "queue rule", "trunk protection"):
            with self.subTest(field=field):
                self.setUp()
                recorded = []
                def persist(evidence):
                    self.assertEqual(self.writes, [])
                    recorded.append(evidence)
                    if field == "named head":
                        self.tips["feature/104"] = "e" * 40
                    elif field == "named base":
                        self.tips["feature/103"] = "e" * 40
                    elif field == "retarget":
                        self.remote["baseRefName"] = "main"
                    elif field == "hold":
                        self.remote["body"] = "**Do not merge**"
                    elif field == "draft":
                        self.remote["isDraft"] = True
                    elif field == "approval revoked":
                        self.review["state"] = "DISMISSED"
                    elif field == "check failed":
                        self.remote["statusCheckRollup"][0]["conclusion"] = "FAILURE"
                    elif field == "queue":
                        self.queued = True
                    elif field == "new review":
                        self.review["id"] = 2
                    elif field == "new green check":
                        self.independent_check_page = check_page(
                            self.remote, [check_context(2)])
                    elif field == "new contributor":
                        self.commit_actors = ("author", "another")
                    elif field == "merge method":
                        self.settings["squashMergeAllowed"] = False
                    elif field == "branch deletion":
                        self.settings["deleteBranchOnMerge"] = True
                    elif field == "queue rule":
                        self.rules = [{"type": "merge_queue"}]
                    elif field == "trunk protection":
                        self.trunk_protected = True
                with self.assertRaises(stack.Refusal):
                    self.merge(record_gate=persist)
                self.assertEqual(len(recorded), 1)
                self.assertEqual(self.writes, [])

    def test_final_merge_refuses_valid_but_different_policy_after_gate_persistence(self):
        recorded = []
        def persist(evidence):
            recorded.append(evidence)
            # Still not a queue or inherited-policy violation, but the
            # original admission is no longer the policy observed at write.
            self.rules = [{"type": "required_status_checks"}]
        with self.assertRaisesRegex(stack.Refusal, "changed after recording"):
            self.merge(record_gate=persist)
        self.assertEqual(len(recorded), 1)
        self.assertEqual(self.writes, [])

    def test_final_merge_rechecks_fence_after_reobserving_recorded_gate(self):
        persisted = []
        def record(evidence):
            persisted.append(evidence)
        def run(*args):
            result = self.fake(*args)
            if persisted and any("/git/ref/heads/" in arg for arg in args):
                self.fence.held = False
            return result
        with self.assertRaisesRegex(stack.Refusal, "publication fence"):
            stack.guarded_merge("example/repo", self.captured, "squash",
                                authorized=True, run=run, fence=self.fence,
                                record_gate=record)
        self.assertEqual(len(persisted), 1)
        self.assertEqual(self.writes, [])

    def test_final_merge_refuses_impossible_observation_times_before_write(self):
        for field in ("review", "check_start", "check_complete", "reversed_check", "missing_check"):
            with self.subTest(field=field):
                self.setUp()
                check = self.remote["statusCheckRollup"][0]
                if field == "review":
                    self.review["submitted_at"] = "2099-01-01T00:00:00Z"
                elif field == "check_start":
                    check.update(startedAt="2099-01-01T00:00:00Z", completedAt="2099-01-01T00:00:01Z")
                elif field == "check_complete":
                    check["completedAt"] = "2099-01-01T00:00:00Z"
                elif field == "reversed_check":
                    check.update(startedAt="2026-12-26T12:30:00Z", completedAt="2026-12-26T12:29:00Z")
                else:
                    check["completedAt"] = None
                with self.assertRaises(stack.Refusal):
                    self.merge()
                self.assertEqual(self.writes, [])

    def test_final_merge_refuses_incomplete_review_even_with_green_gate(self):
        self.independent_review_page = review_page(self.remote, [review_node(self.review)], total=2)
        with self.assertRaisesRegex(stack.Refusal, "omitted reviews"):
            self.merge()
        self.assertEqual(self.writes, [])
        objection = review_node(dict(self.review, id=2, state="CHANGES_REQUESTED",
                                      user=fixture_user("objector")))
        self.independent_review_page = review_page(self.remote, [review_node(self.review), objection])
        with self.assertRaisesRegex(stack.Refusal, "noncontributor approval"):
            self.merge()
        self.assertEqual(self.writes, [])

    def test_final_merge_does_not_trust_green_pr_view_when_bound_inventory_fails(self):
        self.independent_check_page = check_page(self.remote, [check_context(1, conclusion="FAILURE")])
        with self.assertRaisesRegex(stack.CheckFailure, "ci-1"):
            self.merge()
        self.assertEqual(self.writes, [])

    def test_final_merge_refuses_incomplete_check_even_with_success_conclusion(self):
        # The captured plan was green; the fresh remote at the merge gate is not.
        self.remote["statusCheckRollup"] = [
            dict(self.captured["statusCheckRollup"][0], status="IN_PROGRESS")]
        with self.assertRaisesRegex(stack.CheckFailure, "IN_PROGRESS/SUCCESS"):
            self.merge()
        self.assertEqual(self.writes, [])

    def test_final_merge_refuses_replaced_fresh_review_or_checks(self):
        boundary = "2026-12-26T12:00:00Z"
        fresh = "2026-12-26T12:30:00Z"
        old = "2026-12-26T11:59:59Z"
        check = {"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS", "startedAt": fresh, "completedAt": fresh}
        self.review["submitted_at"] = old
        self.remote["statusCheckRollup"] = [check]
        with self.assertRaisesRegex(stack.Refusal, "Fresh independent"):
            self.merge(fresh_since=boundary)
        self.assertEqual(self.writes, [])
        self.review["submitted_at"] = fresh
        self.remote["statusCheckRollup"] = [dict(check, startedAt=old)]
        with self.assertRaisesRegex(stack.Refusal, "Fresh checks"):
            self.merge(fresh_since=boundary)
        self.assertEqual(self.writes, [])
        self.remote["statusCheckRollup"] = [check]
        self.assertTrue(self.merge(fresh_since=boundary)["merged"])
        self.assertEqual(len(self.writes), 1)

    def test_final_merge_requires_strictly_later_review_and_check_start(self):
        boundary = "2026-12-26T12:00:00Z"
        equal = "2026-12-26T06:00:00-06:00"
        later = "2026-12-26T12:30:00Z"
        for field in ("review", "check"):
            with self.subTest(field=field):
                self.setUp()
                self.review["submitted_at"] = equal if field == "review" else later
                self.remote["statusCheckRollup"] = [{
                    "__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS",
                    "startedAt": equal if field == "check" else later, "completedAt": later}]
                with self.assertRaisesRegex(stack.Refusal, "Fresh"):
                    self.merge(fresh_since=boundary)
                self.assertEqual(self.writes, [])
                self.review["submitted_at"] = later
                self.remote["statusCheckRollup"][0]["startedAt"] = later
                self.assertTrue(self.merge(fresh_since=boundary)["merged"])
                self.assertEqual(len(self.writes), 1)

    def test_missing_fence_and_final_base_drift_refuse(self):
        self.fence.held = False
        with self.assertRaisesRegex(stack.Refusal, "publication fence"):
            self.merge()
        self.assertEqual(self.writes, [])
        self.fence.held = True
        self.drift_final_base = True
        with self.assertRaisesRegex(stack.Refusal, "publication boundary"):
            self.merge()
        self.assertEqual(self.writes, [])

    def test_retarget_final_base_drift_refuses(self):
        self.drift_final_base = True
        with self.assertRaisesRegex(stack.Refusal, "publication boundary"):
            stack.retarget_pr("example/repo", 104, "feature/104", "a" * 40,
                              "feature/103", "b" * 40, "main", "0" * 40,
                              authorized=True, run=self.fake, fence=self.fence)
        self.assertEqual(self.writes, [])

    def test_merge_refuses_stale_named_base_even_if_pr_reports_expected_oid(self):
        self.tips["feature/103"] = "e" * 40
        with self.assertRaisesRegex(stack.Refusal, "publication boundary: feature/103"):
            self.merge()
        self.assertEqual(self.writes, [])

    def test_retarget_refuses_stale_named_replacement_base_before_patch(self):
        self.tips["main"] = "e" * 40
        with self.assertRaisesRegex(stack.Refusal, "publication boundary: main"):
            stack.retarget_pr("example/repo", 104, "feature/104", "a" * 40,
                              "feature/103", "b" * 40, "main", "0" * 40,
                              authorized=True, run=self.fake, fence=self.fence)
        self.assertEqual(self.writes, [])

    def test_merge_refuses_moved_named_head_even_if_pr_reports_expected_oid(self):
        self.tips["feature/104"] = "e" * 40
        with self.assertRaisesRegex(stack.Refusal, "publication boundary: feature/104"):
            self.merge()
        self.assertEqual(self.writes, [])

    def test_retarget_refuses_moved_named_head_or_old_base_before_patch(self):
        for name in ("feature/104", "feature/103"):
            with self.subTest(name=name), patch.dict(self.tips, {name: "e" * 40}):
                with self.assertRaisesRegex(stack.Refusal, f"publication boundary: {name}"):
                    stack.retarget_pr("example/repo", 104, "feature/104", "a" * 40,
                                      "feature/103", "b" * 40, "main", "0" * 40,
                                      authorized=True, run=self.fake, fence=self.fence)
        self.assertEqual(self.writes, [])

    def test_conflicting_expected_identities_refuse_before_any_read(self):
        def unexpected(*args):
            self.fail("A conflicting request must not reach GitHub")
        with self.assertRaisesRegex(stack.Refusal, "Conflicting expected branch identities: main"):
            stack.require_named_refs("example/repo", [("main", "0" * 40), ("main", "1" * 40)],
                                     run=unexpected)

    def test_inherited_trunk_policy_refuses_interior_merge_despite_green_checks(self):
        for rules, protected in (([], True), ([{"type": "required_status_checks"}], False)):
            self.trunk_rules, self.trunk_protected = rules, protected
            with self.assertRaisesRegex(stack.Refusal, "inherits protection"):
                self.merge()
        self.assertEqual(self.writes, [])

    def test_merge_uses_expected_head_and_no_bypass(self):
        with self.assertRaises(stack.Refusal):
            self.merge(authorized=False)
        self.assertEqual(self.writes, [])
        result = self.merge()
        self.assertEqual(result["sha"], "c" * 40)
        self.assertIn("sha=" + "a" * 40, self.writes[0])
        self.assertIn("merge_method=squash", self.writes[0])
        self.assertFalse(any("bypass" in a or "admin" in a for a in self.writes[0]))

    def test_stale_unapproved_or_held_pr_refuses_without_write(self):
        for changed in ({"headRefOid": "d" * 40}, {"baseRefOid": "d" * 40},
                        {"reviewDecision": "REVIEW_REQUIRED"},
                        {"labels": [{"name": "DO NOT MERGE"}]},
                        {"body": "**Merge hold: live publication not qualified.**"},
                        {"statusCheckRollup": [{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "FAILURE"}]},
                        {"isDraft": True}, {"state": "CLOSED"}, {"state": "MERGED"}):
            self.remote = dict(self.captured, **changed)
            with self.assertRaises(stack.Refusal):
                self.merge()
        self.remote = self.captured.copy()
        self.review["commit_id"] = "d" * 40
        with self.assertRaises(stack.Refusal):
            self.merge()
        self.assertEqual(self.writes, [])

    def test_contributor_or_unknown_identity_refuses_guarded_merge_without_write(self):
        for actors, committer in ((("author", "ReViEwEr"), "author"),
                                  (("author",), "reviewer"),
                                  ((None,), "author"), (("author",), None)):
            with self.subTest(actors=actors, committer=committer):
                self.commit_actors, self.commit_committer = actors, committer
                with self.assertRaisesRegex(stack.Refusal, "noncontributor approval|unresolved contributor"):
                    self.merge()
                self.assertEqual(self.writes, [])

    def test_guarded_merge_refuses_omitted_or_null_hold_metadata(self):
        for field in ("labels", "title"):
            for missing in (True, False):
                with self.subTest(field=field, missing=missing):
                    self.remote = self.captured.copy()
                    if missing:
                        self.remote.pop(field)
                    else:
                        self.remote[field] = None
                    with self.assertRaises(stack.Refusal):
                        self.merge()
                    self.assertEqual(self.writes, [])

    def test_final_identity_read_refuses_omitted_hold_metadata_after_green_gate(self):
        original = self.fake
        for field in ("labels", "title"):
            self.pr_reads = 0
            with self.subTest(field=field):
                def incomplete_final_read(*args):
                    result = original(*args)
                    if args[:3] == ("gh", "pr", "view") and self.pr_reads > 1:
                        incomplete = json.loads(result)
                        incomplete.pop(field)
                        return json.dumps(incomplete)
                    return result
                with patch.object(self, "fake", side_effect=incomplete_final_read):
                    with self.assertRaises(stack.Refusal):
                        self.merge()
                self.assertEqual(self.writes, [])

    def test_guarded_merge_refuses_omitted_or_malformed_ready_identity(self):
        for field in ("isCrossRepository", "isDraft"):
            for value in ("missing", None, 0):
                with self.subTest(field=field, value=value):
                    self.writes.clear()
                    self.remote = self.captured.copy()
                    if value == "missing":
                        self.remote.pop(field)
                    else:
                        self.remote[field] = value
                    with self.assertRaises(stack.Refusal):
                        self.merge()
                    self.assertEqual(self.writes, [])

    def test_final_identity_read_refuses_unknown_or_changed_ready_identity(self):
        original = self.fake
        for field in ("isCrossRepository", "isDraft"):
            for value in ("missing", None, 0, True):
                self.pr_reads = 0
                with self.subTest(field=field, value=value):
                    self.writes.clear()
                    def changed_final_read(*args):
                        result = original(*args)
                        if args[:3] == ("gh", "pr", "view") and self.pr_reads > 1:
                            changed = json.loads(result)
                            if value == "missing":
                                changed.pop(field)
                            else:
                                changed[field] = value
                            return json.dumps(changed)
                        return result
                    with patch.object(self, "fake", side_effect=changed_final_read):
                        with self.assertRaises(stack.Refusal):
                            self.merge()
                    self.assertEqual(self.writes, [])

    def test_remote_read_retains_boolean_hold_not_body(self):
        self.remote["body"] = "**Merge hold: private fixture text.**"
        projected = stack.remote_pr("example/repo", 104, run=self.fake)
        self.assertTrue(stack.has_hold(projected))
        self.assertNotIn("body", projected)
        self.assertNotIn("private fixture text", json.dumps(projected))
        self.remote.pop("body")
        with self.assertRaisesRegex(stack.Refusal, "body hold state"):
            stack.remote_pr("example/repo", 104, run=self.fake)

    def test_retarget_refuses_body_only_hold(self):
        self.remote["body"] = "**Merge hold: do not retarget.**"
        with self.assertRaisesRegex(stack.Refusal, "explicit hold marker"):
            stack.retarget_pr("example/repo", 104, "feature/104", "a" * 40,
                              "feature/103", "b" * 40, "main", "0" * 40,
                              authorized=True, run=self.fake, fence=self.fence)
        self.assertEqual(self.writes, [])

    def test_queue_rules_and_branch_deletion_refuse(self):
        self.rules = [{"type": "merge_queue"}]
        with self.assertRaises(stack.Refusal):
            self.merge()
        self.rules = []
        self.queued = True
        with self.assertRaises(stack.Refusal):
            self.merge()
        self.queued = False
        self.settings["deleteBranchOnMerge"] = True
        with self.assertRaises(stack.Refusal):
            self.merge()
        self.assertEqual(self.writes, [])

    def test_failed_merge_response_stops(self):
        self.response = {"merged": False, "message": "branch protection"}
        with self.assertRaises(stack.Refusal):
            self.merge()
        self.assertEqual(len(self.writes), 1)


class ConstraintTests(unittest.TestCase):
    def test_method_and_rules_preflight(self):
        from unittest.mock import patch
        data = {"selected": [104], "before": [{"number": 104, "base": "feature/103"}],
                "repairs": [{"number": 105, "branch": "feature/105"}], "refusals": [],
                "default_branch": "main"}
        settings = {"squashMergeAllowed": True, "deleteBranchOnMerge": False,
                    "defaultBranchRef": {"name": "main"}}
        with patch.object(stack, "repository_merge_settings", return_value=settings), patch.object(
            stack, "branch_rules", side_effect=lambda repo, branch, **kw:
            [{"type": "merge_queue"}] if branch == "feature/103" else
            [{"type": "non_fast_forward"}] if branch == "feature/105" else []
        ), patch.object(stack, "branch_protection", return_value=False):
            result = stack.inspect_constraints("example/repo", data, "squash")
        self.assertEqual(result["merge_method"], "squash")
        self.assertEqual(len(result["refusals"]), 2)

    def test_protected_intermediate_rewrite_refuses(self):
        from unittest.mock import patch
        data = {"selected": [101, 102], "before": [
                    {"number": 101, "base": "main", "branch": "feature/101"},
                    {"number": 102, "base": "feature/101", "branch": "feature/102"}],
                "repairs": [], "refusals": []}
        data["stages"] = stack.selection_stages("main", data["before"], data["selected"])
        settings = {"squashMergeAllowed": True, "deleteBranchOnMerge": False,
                    "defaultBranchRef": {"name": "main"}}
        with patch.object(stack, "repository_merge_settings", return_value=settings), patch.object(
            stack, "branch_rules", return_value=[]
        ), patch.object(stack, "branch_protection",
                        side_effect=lambda repo, branch, **kwargs: branch == "feature/102"):
            result = stack.inspect_constraints("example/repo", data, "squash")
        self.assertEqual(result["branch_protection"]["feature/102"], True)
        self.assertIn("feature/102: branch rewrite restricted", result["refusals"])

    def test_preflight_preserves_inherited_trunk_rules(self):
        from unittest.mock import patch
        rows = [{"number": 101, "branch": "feature/101", "base": "main"},
                {"number": 102, "branch": "feature/102", "base": "feature/101"}]
        settings = {"squashMergeAllowed": True, "deleteBranchOnMerge": False,
                    "defaultBranchRef": {"name": "main"}}
        with patch.object(stack, "repository_merge_settings", return_value=settings), patch.object(
            stack, "branch_rules", return_value=[]
        ), patch.object(stack, "branch_protection",
                        side_effect=lambda repo, branch, **kwargs: branch == "main"):
            interior = {"selected": [102], "before": rows, "repairs": [], "refusals": []}
            result = stack.inspect_constraints("example/repo", interior, "squash")
            self.assertTrue(result["stack_trunk_protection"]["protected"])
            self.assertIn("inherits protection", result["refusals"][0])
            for selection in ([101], [101, 102]):
                with self.subTest(selection=selection):
                    prefix = {"selected": selection, "before": rows, "repairs": [], "refusals": [],
                              "stages": stack.selection_stages("main", rows, selection)}
                    result = stack.inspect_constraints("example/repo", prefix, "squash")
                    self.assertTrue(any("inherits protection" in r for r in result["refusals"]))
            singleton = {"selected": [101], "before": rows[:1], "repairs": [], "refusals": [],
                         "stages": stack.selection_stages("main", rows[:1], [101])}
            self.assertEqual(stack.inspect_constraints("example/repo", singleton, "squash")["refusals"], [])

    def test_branch_protection_projection_must_be_complete(self):
        import json
        def fake(*args):
            self.assertIn("repos/example/repo/branches/feature%2F102", args)
            return json.dumps({"name": "feature/102", "protected": True})
        self.assertTrue(stack.branch_protection("example/repo", "feature/102", run=fake))
        with self.assertRaises(stack.Refusal):
            stack.branch_protection("example/repo", "feature/102",
                                    run=lambda *args: '{"name": "feature/102"}')

    def test_print_plan_formats(self):
        import contextlib
        import io
        import json
        result = {"stack_number": 42, "repository": "example/repo",
                  "merge_order": [104], "before": [], "after": [], "retarget": [],
                  "repairs": [], "refusals": [], "merge_method": "squash"}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            stack.print_plan(result, as_json=True)
        self.assertEqual(json.loads(out.getvalue())["merge_order"], [104])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            stack.print_plan(result, quiet=True)
        self.assertEqual(out.getvalue(), "")
        result["refusals"] = ["Queue required"]
        with contextlib.redirect_stdout(out):
            stack.print_plan(result, quiet=True)
        self.assertIn("Refusal: Queue required", out.getvalue())


class SingleExtractionAdapterTests(unittest.TestCase):
    """Exercise the production-shaped adapter using actual Git and a simulated GitHub API."""

    def test_interior_extraction_and_receipt_with_real_local_remote(self):
        self.exercise(104, "squash")

    def test_bottom_extraction_with_merge_commit(self):
        self.exercise(101, "merge")

    def test_top_extraction_with_rebase(self):
        self.exercise(110, "rebase")

    def test_noncontiguous_real_stages_recover_orphan_then_require_fresh_gate(self):
        self.exercise(102, "squash", staged_selection=[102, 104], layers=5, staged_orphan=True)

    def test_real_bounded_contiguous_stages_preserve_unselected_layers(self):
        selection = stack.select([101, 102, 103, 104], start=102, end=103)
        self.exercise(102, "squash", staged_selection=selection, layers=4)

    def test_real_stages_through_top_collapse_to_zero_survivors(self):
        selection = stack.select([101, 102, 103], through=103)
        self.exercise(101, "squash", staged_selection=selection, layers=3)

    def test_same_tree_wrong_merge_history_stops_before_relink(self):
        # An inconsistent simulated host reports a same-tree merge result
        # that lost the captured target history. No more remote writes follow.
        self.exercise(110, "squash", invalid_merge_history=True)

    def test_rebase_wrong_intermediate_tree_stops_before_relink(self):
        self.exercise(110, "rebase", invalid_merge_history="rebase", multi_commit_rebase=True)

    def test_rebase_multiple_commits_preserve_ordered_trees(self):
        self.exercise(110, "rebase", multi_commit_rebase=True)

    def test_non_linear_rebase_source_refused_before_unstack(self):
        self.exercise(110, "rebase", multi_commit_rebase=True, non_linear_rebase=True)

    def test_empty_rebase_source_commit_refused_before_unstack(self):
        self.exercise(110, "rebase", multi_commit_rebase=True, empty_rebase=True)

    def test_rebase_receipt_intermediate_tree_recomputed_before_relink(self):
        self.exercise(110, "rebase", multi_commit_rebase=True, interrupt_relink=True,
                      postmerge_recovery_drift="rebase_intermediate_tree")

    def test_recovery_relinks_after_interruption(self):
        self.exercise(104, "squash", interrupt_relink=True)

    def test_postmerge_recovery_refuses_retained_selected_ref_drift(self):
        self.exercise(104, "squash", interrupt_relink=True, postmerge_recovery_drift="selected_ref")

    def test_postmerge_recovery_refuses_wrong_selected_pr_identity(self):
        self.exercise(104, "squash", interrupt_relink=True, postmerge_recovery_drift="selected_number")

    def test_postmerge_recovery_refuses_selected_pr_still_grouped(self):
        self.exercise(104, "squash", interrupt_relink=True, postmerge_recovery_drift="selected_group")

    def test_postmerge_recovery_refuses_forged_matching_patch_digests(self):
        self.exercise(104, "squash", interrupt_relink=True, postmerge_recovery_drift="patch_digest")

    def test_postmerge_recovery_refuses_missing_completed_repair_event(self):
        self.exercise(104, "squash", interrupt_relink=True, postmerge_recovery_drift="missing_repair_event")

    def test_postmerge_recovery_refuses_reversed_journal_timestamp(self):
        self.exercise(104, "squash", interrupt_relink=True, postmerge_recovery_drift="reversed_timestamp")

    def test_postmerge_recovery_recomputes_recorded_merge_history(self):
        self.exercise(104, "squash", interrupt_relink=True, postmerge_recovery_drift="history_tree")

    def test_postmerge_recovery_refuses_missing_durable_final_merge_gate(self):
        self.exercise(104, "squash", interrupt_relink=True, postmerge_recovery_drift="missing_gate")

    def test_restore_original_group_after_premerge_interruption(self):
        self.exercise(104, "squash", interrupt_before_merge=True)

    def test_original_group_recovery_refuses_stale_named_ref_after_relink(self):
        self.exercise(104, "squash", interrupt_before_merge=True, recovery_drift="ref")

    def test_original_group_recovery_refuses_new_hold_after_relink(self):
        self.exercise(104, "squash", interrupt_before_merge=True, recovery_drift="hold")

    def test_original_group_recovery_refuses_new_queue_after_relink(self):
        self.exercise(104, "squash", interrupt_before_merge=True, recovery_drift="queue")

    def test_original_group_recovery_rechecks_inventory_when_relink_already_succeeded(self):
        self.exercise(104, "squash", interrupt_before_merge=True, recovery_drift="already_grouped_inventory")

    def test_new_trunk_protection_after_backup_refuses_before_unstack(self):
        self.exercise(104, "squash", before_unstack_drift="policy")

    def test_new_trunk_protection_after_backup_refuses_bottom_extraction(self):
        self.exercise(101, "merge", before_unstack_drift="policy")

    def test_new_shared_head_after_backup_refuses_before_unstack(self):
        self.exercise(104, "squash", before_unstack_drift="inventory")

    def test_new_survivor_hold_after_backup_refuses_before_unstack(self):
        self.exercise(104, "squash", before_unstack_drift="hold")

    def test_new_body_hold_after_backup_refuses_before_unstack(self):
        self.exercise(104, "squash", before_unstack_drift="body_hold")

    def test_initial_review_revoked_after_backup_refuses_before_unstack(self):
        self.exercise(104, "squash", before_unstack_drift="initial_review")

    def test_initial_check_failure_after_backup_refuses_before_unstack(self):
        self.exercise(101, "merge", before_unstack_drift="initial_checks")

    def test_changed_context_check_drift_after_backup_refuses_before_unstack(self):
        self.exercise(104, "squash", before_unstack_drift="fresh_checks")

    def test_changed_context_check_drift_after_unstack_refuses_before_merge_intent(self):
        self.exercise(104, "squash", late_gate_drift="after_unstack")

    def test_changed_context_check_drift_at_final_merge_refuses_write(self):
        self.exercise(104, "squash", late_gate_drift="after_revalidate")

    def test_final_verification_refuses_stale_pr_and_native_ref_metadata(self):
        self.exercise(104, "squash", after_relink_drift="named_ref")

    def test_final_verification_refuses_inconsistent_survivor_membership(self):
        self.exercise(104, "squash", after_relink_drift="survivor_membership")

    def test_final_verification_refuses_selected_member_still_grouped(self):
        self.exercise(104, "squash", after_relink_drift="selected_membership")

    def test_final_verification_refuses_new_survivor_hold(self):
        self.exercise(104, "squash", after_relink_drift="hold")

    def test_terminal_stage_without_survivors_verifies_retained_head_and_target(self):
        # The last layer is ungrouped; no surviving PR can supply the merge
        # target identity. Its captured head and actual merge SHA still matter.
        head, merged = "1" * 40, "2" * 40
        refs = {"feature/104": head, "main": merged}
        adapter = stack.SingleExtractionAdapter(".", "example/repo", "fixture",
            run=lambda *args: json.dumps({"number": 104, "state": "MERGED",
                                          "headRefOid": head, "mergeCommit": {"oid": merged}}))
        adapter.selected = {"number": 104, "headRefName": "feature/104", "headRefOid": head,
                            "baseRefName": "main"}
        adapter.merge_sha = merged
        adapter.relinked = {"relinked": False}
        plan = {"after": [], "default_branch": "main"}
        with patch.object(stack, "open_pr_inventory", return_value=[]), \
                patch.object(stack, "stack_memberships", return_value=()), \
                patch.object(stack, "read_named_commit", side_effect=lambda repo, name, run: refs[name]):
            for name in refs:
                with self.subTest(branch=name):
                    expected = refs[name]
                    refs[name] = "3" * 40
                    with self.assertRaisesRegex(stack.Refusal, "Named branch changed"):
                        adapter.verify(plan)
                    refs[name] = expected
            self.assertEqual(adapter.verify(plan)["branch_ref_verification"], refs)

    def exercise(self, selected, merge_method, interrupt_relink=False, interrupt_before_merge=False,
                 before_unstack_drift=None, late_gate_drift=None, after_relink_drift=None,
                 recovery_drift=None, postmerge_recovery_drift=None,
                 staged_selection=None, layers=10, staged_orphan=False, invalid_merge_history=False,
                 multi_commit_rebase=False, non_linear_rebase=False, empty_rebase=False):
        import json
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            repo = root / "repo"
            origin = root / "origin.git"
            repo.mkdir()
            subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)

            def git(*args, cwd=repo):
                return subprocess.check_output(["git", "-C", str(cwd), *args],
                                               stderr=subprocess.DEVNULL).decode().strip()

            git("init", "-b", "main")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            git("remote", "add", "origin", str(origin))
            git("commit", "--allow-empty", "-m", "trunk")
            branches = {}
            base = "main"
            for number in range(101, 101 + layers):
                branch = f"feature/{number}"
                git("checkout", "-b", branch)
                (repo / f"layer-{number}").write_text(f"layer {number}\n")
                git("add", f"layer-{number}")
                git("commit", "-m", f"layer {number}")
                if number == selected and multi_commit_rebase:
                    (repo / f"extra-{number}").write_text(f"extra {number}\n")
                    git("add", f"extra-{number}")
                    git("commit", "-m", f"extra {number}")
                    if empty_rebase:
                        git("commit", "--allow-empty", "-m", "empty source commit")
                    if non_linear_rebase:
                        head = git("rev-parse", "HEAD")
                        merge = git("commit-tree", git("rev-parse", head + "^{tree}"),
                                    "-p", head, "-p", git("rev-parse", base), "-m", "nonlinear source")
                        git("reset", "--hard", merge)
                branches[number] = {"branch": branch, "base": base, "state": "OPEN",
                                    "head": git("rev-parse", "HEAD")}
                base = branch
            git("checkout", "main")
            git("push", "--all", "origin")

            def remote_head(name):
                return git("rev-parse", "refs/heads/" + name, cwd=origin)

            initial = {n: (remote_head(p["branch"]), remote_head(p["base"])) for n, p in branches.items()}

            class Host:
                def __init__(self):
                    self.members = list(branches)
                    self.stack_number = 42
                    self.writes = []
                    self.interrupt_relink = interrupt_relink
                    self.trunk_protected = False
                    self.check_started = "2026-12-26T12:30:00Z"
                    self.approved_context = dict(initial)
                    self.fresh_stamps = {}
                    self.merge_requests = []
                    self.review_revoked = False
                    self.check_failed = False
                    self.extra_inventory = []
                    self.held = set()
                    self.body_held = set()
                    self.queued = set()

                def refresh_gate(self, number, stamp=None):
                    p = branches[number]
                    self.approved_context[number] = (remote_head(p["branch"]), remote_head(p["base"]))
                    self.fresh_stamps[number] = stamp or stack.datetime.now(stack.timezone.utc).isoformat()

                def pr(self, number):
                    p = branches[number]
                    head, base_sha = remote_head(p["branch"]), remote_head(p["base"])
                    unchanged = (head, base_sha) == self.approved_context[number]
                    fresh_stamp = self.fresh_stamps.get(number)
                    return {"number": number, "headRefName": p["branch"], "headRefOid": head,
                            "baseRefName": p["base"], "baseRefOid": base_sha,
                            "state": p["state"], "isDraft": False, "isCrossRepository": False,
                            "reviewDecision": "APPROVED" if unchanged and not (number == selected and self.review_revoked) else "REVIEW_REQUIRED",
                            "mergeStateStatus": "CLEAN", "mergeable": "MERGEABLE",
                            "labels": [{"name": "hold"}] if number in self.held else [], "author": fixture_user("author"),
                            "title": "", "body": "**Merge hold: no live publication.**" if number in self.body_held else "",
                            "statusCheckRollup": [{"__typename": "CheckRun", "status": "COMPLETED" if unchanged else "QUEUED", "conclusion": ("FAILURE" if number == selected and self.check_failed else "SUCCESS") if unchanged else "",
                                                   "startedAt": fresh_stamp or self.check_started,
                                                   "completedAt": fresh_stamp or "2026-12-26T12:30:00Z"}],
                            "mergeCommit": {"oid": p["merge"]} if "merge" in p else None}

                def native(self):
                    return {"number": self.stack_number, "open": True, "base": {"ref": "main"},
                            "pull_requests": [
                                {"number": n, "state": "open", "merged_at": None,
                                 "head": {"ref": branches[n]["branch"], "sha": remote_head(branches[n]["branch"])},
                                 "base": {"ref": branches[n]["base"], "sha": remote_head(branches[n]["base"])}}
                                for n in self.members]}

                def fake(self, *args):
                    if args[:3] == ("gh", "auth", "status"):
                        return ""
                    if args == ("git", "rev-parse", "--show-toplevel"):
                        return str(repo)
                    if args[:2] == ("git", "-C"):
                        # All registered fixture worktrees must be local to the
                        # disposable repository. No real shell/remote access.
                        if pathlib.Path(args[2]).resolve() != repo.resolve():
                            raise AssertionError("Unexpected worktree in fixture")
                        return stack.git_at(repo, *args[3:])
                    if args[:2] == ("gh", "api") and "/git/ref/heads/" in args[2]:
                        from urllib.parse import unquote
                        branch = unquote(args[2].split("/git/ref/heads/", 1)[1])
                        return json.dumps({"ref": "refs/heads/" + branch,
                                           "object": {"type": "commit", "sha": remote_head(branch)}})
                    if args[:3] == ("gh", "repo", "view"):
                        return json.dumps({"nameWithOwner": "example/repo", "defaultBranchRef": {"name": "main"},
                                           "deleteBranchOnMerge": False, "squashMergeAllowed": True,
                                           "mergeCommitAllowed": True, "rebaseMergeAllowed": True})
                    if args[:3] == ("gh", "pr", "view"):
                        return json.dumps(self.pr(int(args[3])))
                    if "graphql" in args:
                        number = int(next(a.split("=")[1] for a in args if a.startswith("number=")))
                        p = self.pr(number)
                        if is_review_query(args):
                            return json.dumps(review_page(p, [review_node({
                                "id": number, "user": fixture_user("reviewer"), "state": "APPROVED",
                                "commit_id": self.approved_context[number][0], "author_association": "MEMBER",
                                "submitted_at": self.fresh_stamps.get(number, "2026-12-26T12:30:00Z")})]))
                        if is_check_query(args):
                            return json.dumps(check_page(p))
                        if is_contributor_query(args):
                            return json.dumps(contributor_page(p))
                        return json.dumps({"data": {"repository": {"pullRequest": {
                            "number": number, "headRefOid": p["headRefOid"], "baseRefOid": p["baseRefOid"],
                            "mergeQueueEntry": {"id": "fixture-entry"} if number in self.queued else None,
                            "autoMergeRequest": None}}}})
                    if any("/pulls?state=open" in a for a in args):
                        rows = [inventory_entry(n, p["branch"], p["base"])
                                for n, p in branches.items() if p["state"] == "OPEN"]
                        return "\n".join(json.dumps(row) for row in rows + self.extra_inventory)
                    if any("/rules/branches/" in a for a in args):
                        return ""
                    if any("/branches/" in a for a in args):
                        from urllib.parse import unquote
                        branch = unquote(next(a.split("/branches/")[1] for a in args if "/branches/" in a))
                        return json.dumps({"name": branch, "protected": self.trunk_protected and branch == "main"})
                    if "--method" in args:
                        method = args[args.index("--method") + 1]
                        path = args[args.index("--method") + 2]
                        self.writes.append((method, path))
                        if path.endswith("/unstack"):
                            self.members = []
                            return ""
                        if path.endswith("/merge"):
                            number = int(path.split("/pulls/")[1].split("/")[0])
                            p = branches[number]
                            self.assert_expected_head(args, number)
                            head = remote_head(p["branch"])
                            self.merge_requests.append((number, head, p["base"], remote_head(p["base"])))
                            if invalid_merge_history:
                                # Both commits exist in the disposable bare repo.
                                # The tree is exactly the proposed selected tree,
                                # but the target history is deliberately missing.
                                target = p["base"]
                                captured_base = remote_head(target)
                                wrong_parent = git("rev-parse", captured_base + "^", cwd=origin)
                                if invalid_merge_history == "rebase":
                                    wrong_parent = git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                                                       "commit-tree", git("rev-parse", head + "^{tree}", cwd=origin),
                                                       "-p", captured_base, "-m", "wrong intermediate", cwd=origin)
                                tree = git("rev-parse", head + "^{tree}", cwd=origin)
                                sha = git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                                          "commit-tree", tree, "-p", wrong_parent, "-m", "bad hosted result", cwd=origin)
                                git("update-ref", "refs/heads/" + target, sha, captured_base, cwd=origin)
                                p["state"], p["merge"] = "MERGED", sha
                                return json.dumps({"merged": True, "sha": sha})
                            with tempfile.TemporaryDirectory() as tmp:
                                worktree = pathlib.Path(tmp) / "merge"
                                git("worktree", "add", "--detach", str(worktree), remote_head(p["base"]))
                                try:
                                    if merge_method == "merge":
                                        git("merge", "--no-ff", "-m", f"merge {number}", head, cwd=worktree)
                                    elif merge_method == "rebase":
                                        for commit in git("rev-list", "--reverse", remote_head(p["base"]) + ".." + head).splitlines():
                                            git("cherry-pick", "--no-commit", commit, cwd=worktree)
                                            git("commit", "-m", f"rebased {number} {commit[:7]}", cwd=worktree)
                                    else:
                                        git("merge", "--squash", head, cwd=worktree)
                                        git("commit", "-m", f"squash {number}", cwd=worktree)
                                    sha = git("rev-parse", "HEAD", cwd=worktree)
                                    git("push", "origin", "HEAD:refs/heads/" + p["base"], cwd=worktree)
                                finally:
                                    git("worktree", "remove", "--force", str(worktree))
                            p["state"], p["merge"] = "MERGED", sha
                            return json.dumps({"merged": True, "sha": sha})
                        if method == "PATCH":
                            number = int(path.split("/pulls/")[1])
                            new_base = next(a.split("=", 1)[1] for a in args if a.startswith("base="))
                            branches[number]["base"] = new_base
                            return json.dumps({"number": number, "base": {"ref": new_base}})
                        if path.endswith("/stacks"):
                            if self.interrupt_relink:
                                self.interrupt_relink = False
                                raise stack.Refusal("simulated relink failure before mutation")
                            self.members = [int(a.split("=")[1]) for a in args if a.startswith("pull_requests[]=")]
                            self.stack_number += 1
                            return json.dumps(self.native())
                    if any("/stacks?pull_request=" in a for a in args):
                        number = int(next(a.split("pull_request=")[1].split("&")[0]
                                          for a in args if "pull_request=" in a))
                        return str(self.stack_number) if number in self.members else ""
                    if any("/stacks/" in a for a in args):
                        return json.dumps(self.native())
                    raise AssertionError(f"Unexpected mocked command: {args}")

                def assert_expected_head(self, args, number):
                    if "sha=" + self.approved_context[number][0] not in args:
                        raise AssertionError("Merge omitted expected head")
                    if self.approved_context[number] != (remote_head(branches[number]["branch"]), remote_head(branches[number]["base"])):
                        raise AssertionError("Merge did not match refreshed exact approved context")

            host = Host()
            if staged_selection:
                allow_fixture_origin(self, origin)
                fence = FixtureFence()
                initial_refs = {name: remote_head(name) for name in ["main"] + [p["branch"] for p in branches.values()]}
                native, repo_info = stack.snapshot(42, staged_selection[0], run=host.fake)
                plan = stack.build_preflight(native, repo_info, staged_selection, merge_method, run=host.fake)
                self.assertEqual(plan["refusals"], [])
                self.assertEqual(host.writes, [])
                self.assertEqual({name: remote_head(name) for name in initial_refs}, initial_refs)
                self.assertEqual(plan["merge_order"], staged_selection)
                path = root / "staged.json"
                def execute(resume=False):
                    return stack.execute_plan(plan, path, "fixture-stage", repo, True,
                                              run=host.fake, resume=resume, fence=fence)
                if staged_orphan:
                    # Lose the parent checkpoint write after the real first
                    # child is durably complete. Native grouping and actual
                    # Git repairs have already happened; resume must not replay.
                    original_save = stack.save_receipt
                    def crash_on_parent_checkpoint(destination, receipt, *args, **kwargs):
                        if pathlib.Path(destination) == path and receipt.get("state") == "checkpoint":
                            raise KeyboardInterrupt("fixture crash")
                        return original_save(destination, receipt, *args, **kwargs)
                    with patch.object(stack, "save_receipt", side_effect=crash_on_parent_checkpoint):
                        with self.assertRaises(KeyboardInterrupt):
                            execute()
                    parent = json.loads(path.read_text())
                    self.assertEqual(parent["merged"], [])
                    self.assertEqual(parent["stages"][-1]["state"], "executing")
                    writes = list(host.writes)
                    refs = {name: remote_head(name) for name in initial_refs}
                    report = stack.recovery_plan(parent, path)
                    self.assertEqual(report["parent_checkpoint_reconciliation"], [staged_selection[0]])
                    self.assertTrue(any("--resume" in cmd for cmd in report["recovery_candidates"]))
                    self.assertEqual(host.writes, writes)
                    self.assertEqual({name: remote_head(name) for name in initial_refs}, refs)
                    # The recovered checkpoint becomes durable, but the old
                    # second approval/check cannot authorize another write.
                    with self.assertRaises(stack.Interrupted):
                        execute(resume=True)
                    self.assertEqual(host.writes, writes)
                    self.assertEqual({name: remote_head(name) for name in initial_refs}, refs)
                else:
                    with self.assertRaises(stack.Interrupted):
                        execute()
                for index, completed_number in enumerate(staged_selection[:-1], 1):
                    parent = json.loads(path.read_text())
                    self.assertEqual(parent["merged"], staged_selection[:index])
                    self.assertEqual(parent["pending"], staged_selection[index:])
                    self.assertEqual(parent["stages"][-1]["execution_started"], False)
                    child_path = root / f"staged.stage-{index:03d}.json"
                    child = json.loads(child_path.read_text())
                    self.assertEqual(child["state"], "complete")
                    self.assertEqual(child["merged"], [completed_number])
                    self.assertEqual([r[0] for r in host.merge_requests], staged_selection[:index])
                    self.assertFalse((root / f"staged.stage-{index+1:03d}.json").exists())
                    self.assertEqual(child["verification"]["branch_ref_verification"],
                                     {name: remote_head(name) for name in child["verification"]["branch_ref_verification"]})
                    # Require a new exact-context approval and successful check
                    # independently timestamped after the terminal evidence.
                    next_number = staged_selection[index]
                    self.assertNotEqual(host.approved_context[next_number],
                                        (remote_head(branches[next_number]["branch"]), remote_head(branches[next_number]["base"])))
                    current_survivors = [n for n in branches if n not in staged_selection[:index]]
                    if len(current_survivors) == 1:
                        self.assertEqual(host.members, [])
                        self.assertEqual(child["relink_result"], {"relinked": False, "reason": "One verified ungrouped survivor"})
                    if staged_orphan and index == 1:
                        # Even green, independently approved exact-current
                        # context is stale if its evidence predates the boundary.
                        writes = list(host.writes)
                        refs = {name: remote_head(name) for name in initial_refs}
                        host.refresh_gate(next_number, "2026-12-26T12:30:00Z")
                        stale = host.pr(next_number)
                        self.assertEqual(stale["reviewDecision"], "APPROVED")
                        self.assertEqual(stale["statusCheckRollup"][0]["conclusion"], "SUCCESS")
                        with self.assertRaises(stack.Interrupted):
                            execute(resume=True)
                        self.assertEqual(host.writes, writes)
                        self.assertEqual({name: remote_head(name) for name in initial_refs}, refs)
                        self.assertFalse((root / f"staged.stage-{index+1:03d}.json").exists())
                    host.refresh_gate(next_number)
                    if index == len(staged_selection) - 1:
                        result = execute(resume=True)
                    else:
                        with self.assertRaises(stack.Interrupted):
                            execute(resume=True)
                self.assertEqual(result["state"], "complete")
                self.assertEqual(result["merged"], staged_selection)
                self.assertEqual(result["pending"], [])
                self.assertEqual([r[0] for r in host.merge_requests], staged_selection)
                survivors = [n for n in branches if n not in staged_selection]
                self.assertEqual(host.members, survivors if len(survivors) > 1 else [])
                self.assertEqual([n for n,p in branches.items() if p["state"] == "OPEN"], survivors)
                self.assertEqual([n for n,p in branches.items() if p["state"] == "MERGED"], staged_selection)
                self.assertEqual(set(git("for-each-ref", "--format=%(refname:short)", "refs/heads", cwd=origin).splitlines()),
                                 set(initial_refs))
                previous = "main"
                expected_paths = {"main": []}
                for n in branches:
                    if n in staged_selection:
                        expected_paths[previous].append(f"layer-{n}")
                    else:
                        self.assertEqual(branches[n]["base"], previous)
                        previous = branches[n]["branch"]
                        expected_paths[previous] = [f"layer-{n}"]
                previous = None
                for name, paths in expected_paths.items():
                    observed_paths = (git("ls-tree", "--name-only", remote_head(name), cwd=origin).splitlines()
                                      if previous is None else
                                      git("diff", "--name-only", remote_head(previous), remote_head(name), cwd=origin).splitlines())
                    self.assertEqual(sorted(observed_paths), sorted(paths))
                    for file in paths:
                        self.assertEqual(git("show", f"{remote_head(name)}:{file}", cwd=origin),
                                         "layer " + file.split("-")[1])
                    previous = name
                for index, request in enumerate(host.merge_requests, 1):
                    number, head, target, base = request
                    child = json.loads((root / f"staged.stage-{index:03d}.json").read_text())
                    selected_snapshot = next(row for row in child["plan"]["remote_snapshot"] if row["number"] == number)
                    gate = next(event for event in child["events"] if event["event"] == "merge_gate")
                    self.assertEqual((selected_snapshot["headRefOid"], selected_snapshot["baseRefName"],
                                      selected_snapshot["baseRefOid"]), (head, target, base))
                    self.assertEqual(remote_head(branches[number]["branch"]), head)
                    self.assertEqual(gate["evidence"]["headRefOid"], head)
                    if index > 1:
                        self.assertTrue(stack.strictly_after(gate["evidence"]["reviews"][0]["submitted_at"],
                                                           child["plan"]["fresh_context_since"]))
                        self.assertTrue(stack.strictly_after(gate["evidence"]["statusCheckRollup"][0]["startedAt"],
                                                           child["plan"]["fresh_context_since"]))
                    for row, backup in zip(child["plan"]["remote_snapshot"], child["backup_refs"]):
                        self.assertEqual(git("rev-parse", backup), row["headRefOid"])
                writes = list(host.writes)
                self.assertEqual(execute(resume=True), result)
                self.assertEqual(host.writes, writes)
                return
            native = stack.discover_stack("example/repo", number=42, run=host.fake)
            for b in native["branches"]:
                b["remote"] = stack.remote_pr("example/repo", b["pr"]["number"], run=host.fake)
            config = {"defaultBranchRef": {"name": "main"}, "nameWithOwner": "example/repo"}
            inventory = [inventory_entry(n, p["branch"], p["base"]) for n, p in branches.items()]
            plan = stack.validate_snapshot(native, config, [selected], inventory)
            plan.update(repository="example/repo", stack_number=42, default_branch="main", merge_method=merge_method)
            if before_unstack_drift == "fresh_checks" or late_gate_drift:
                plan["fresh_context_since"] = "2026-12-26T12:00:00Z"
            fence = FixtureFence()
            adapter = stack.SingleExtractionAdapter(repo, "example/repo", "fixture-transaction", host.fake, fence=fence)
            # The fixture's origin is a temporary bare repository, never a live GitHub remote.
            with patch.object(stack, "check_origin"):
                if non_linear_rebase or empty_rebase:
                    with self.assertRaises(stack.Interrupted):
                        stack.run_transaction(plan, adapter, root / "receipt.json",
                                              authorized=True, repair_authorized=True)
                    journal = json.loads((root / "receipt.json").read_text())
                    self.assertEqual(journal["merged"], [])
                    self.assertEqual(host.writes, [])
                    self.assertEqual(host.members, list(branches))
                    self.assertEqual(initial, {n: (remote_head(p["branch"]), remote_head(p["base"]))
                                               for n, p in branches.items()})
                    return
                if invalid_merge_history:
                    with self.assertRaises(stack.Interrupted):
                        stack.run_transaction(plan, adapter, root / "receipt.json",
                                              authorized=True, repair_authorized=True)
                    journal = json.loads((root / "receipt.json").read_text())
                    self.assertEqual(journal["state"], "interrupted")
                    self.assertEqual(journal["merged"], [selected])
                    self.assertEqual(journal["pending"], [])
                    self.assertNotIn("verification", journal)
                    self.assertFalse(any(e["event"] == "repairs_complete" for e in journal["events"]))
                    self.assertEqual(host.members, [])
                    self.assertEqual(host.writes, [("POST", "repos/example/repo/stacks/42/unstack"),
                                                  ("PUT", f"repos/example/repo/pulls/{selected}/merge")])
                    target = branches[selected]["base"]
                    result = remote_head(target)
                    self.assertEqual(git("rev-parse", result + "^{tree}", cwd=origin),
                                     git("rev-parse", initial[selected][0] + "^{tree}", cwd=origin))
                    if invalid_merge_history == "rebase":
                        self.assertEqual(git("rev-parse", result + "^^", cwd=origin), initial[selected][1])
                        self.assertEqual(git("rev-parse", result + "~2^{tree}", cwd=origin),
                                         git("rev-parse", initial[selected][1] + "^{tree}", cwd=origin))
                        self.assertNotEqual(git("rev-parse", result + "^" + "^{tree}", cwd=origin),
                                            git("rev-parse", initial[selected][0] + "^" + "^{tree}", cwd=origin))
                    else:
                        self.assertNotEqual(git("rev-parse", result + "^", cwd=origin), initial[selected][1])
                    for n, row in branches.items():
                        if row["branch"] != target:
                            self.assertEqual(remote_head(row["branch"]), initial[n][0])
                    self.assertFalse(stack.recovery_plan(journal, root / "receipt.json")["recovery_candidates"])
                    return
                if before_unstack_drift:
                    backup = adapter.backup
                    def backup_then_drift(plan):
                        refs = backup(plan)
                        if before_unstack_drift == "policy":
                            host.trunk_protected = True
                        elif before_unstack_drift == "inventory":
                            host.extra_inventory = [inventory_entry(999, "feature/105", "main")]
                        elif before_unstack_drift == "body_hold":
                            host.body_held.add(105)
                        elif before_unstack_drift == "fresh_checks":
                            host.check_started = "2026-12-26T11:59:59Z"
                        elif before_unstack_drift == "initial_review":
                            host.review_revoked = True
                        elif before_unstack_drift == "initial_checks":
                            host.check_failed = True
                        else:
                            host.held.add(105)
                        return refs
                    with patch.object(adapter, "backup", side_effect=backup_then_drift):
                        with self.assertRaises(stack.Interrupted):
                            stack.run_transaction(plan, adapter, root / "receipt.json",
                                                  authorized=True, repair_authorized=True)
                    journal = json.loads((root / "receipt.json").read_text())
                    self.assertEqual(journal["merged"], [])
                    self.assertEqual(host.writes, [])
                    self.assertEqual(host.members, list(branches))
                    self.assertEqual(initial, {n: (remote_head(p["branch"]), remote_head(p["base"]))
                                               for n, p in branches.items()})
                    return
                if late_gate_drift:
                    dissolve, revalidate = adapter.dissolve, adapter.revalidate
                    def dissolve_then_drift(plan):
                        dissolve(plan)
                        host.check_started = "2026-12-26T11:59:59Z"
                    def revalidate_then_drift(number, plan):
                        revalidate(number, plan)
                        if not host.members:
                            host.check_started = "2026-12-26T11:59:59Z"
                    target, replacement = (("dissolve", dissolve_then_drift) if late_gate_drift == "after_unstack"
                                           else ("revalidate", revalidate_then_drift))
                    with patch.object(adapter, target, side_effect=replacement):
                        with self.assertRaises(stack.Interrupted):
                            stack.run_transaction(plan, adapter, root / "receipt.json",
                                                  authorized=True, repair_authorized=True)
                    journal = json.loads((root / "receipt.json").read_text())
                    self.assertEqual(journal["merged"], [])
                    intents = [e for e in journal["events"] if e["event"] == "merge_intent"]
                    self.assertEqual(bool(intents), late_gate_drift == "after_revalidate")
                    self.assertEqual(len(host.writes), 1)
                    self.assertTrue(host.writes[0][1].endswith("/unstack"))
                    self.assertEqual(initial, {n: (remote_head(p["branch"]), remote_head(p["base"]))
                                               for n, p in branches.items()})
                    return
                if after_relink_drift:
                    relink = adapter.relink
                    def relink_then_drift(plan):
                        outcome = relink(plan)
                        # Model lagging PR/native snapshots while the independently
                        # read named ref or per-member stack listing has changed.
                        if after_relink_drift == "named_ref":
                            cached_prs = {n: host.pr(n) for n in branches}
                            cached_native = host.native()
                            host.pr = lambda n: cached_prs[n]
                            host.native = lambda: cached_native
                            # Actual ref change on the disposable bare remote, not
                            # merely a mocked ref value. The merge remains published.
                            target = branches[selected]["base"]
                            git("update-ref", "refs/heads/" + target,
                                initial[selected][0], cwd=origin)
                            self.assertNotEqual(remote_head(target), adapter.merge_sha)
                        elif after_relink_drift in {"survivor_membership", "selected_membership"}:
                            cached_native = host.native()
                            host.native = lambda: cached_native
                            if after_relink_drift == "survivor_membership":
                                host.members.remove(105)
                            else:
                                host.members.append(selected)
                        elif after_relink_drift == "hold":
                            host.body_held.add(105)
                        else:
                            self.fail("Unknown final-verification fixture")
                        return outcome
                    with patch.object(adapter, "relink", side_effect=relink_then_drift):
                        with self.assertRaises(stack.Interrupted):
                            stack.run_transaction(plan, adapter, root / "receipt.json",
                                                  authorized=True, repair_authorized=True)
                    journal = json.loads((root / "receipt.json").read_text())
                    self.assertEqual(journal["state"], "interrupted")
                    self.assertEqual(journal["merged"], [selected])
                    self.assertNotIn("completed_at", journal)
                    self.assertNotIn("verification", journal)
                    self.assertFalse(any(e["event"] == "verified" for e in journal["events"]))
                    self.assertEqual([p for p in host.writes if p[1].endswith("/merge")],
                                     [("PUT", f"repos/example/repo/pulls/{selected}/merge")])
                    self.assertEqual(host.writes[-1], ("POST", "repos/example/repo/stacks"))
                    return
                if interrupt_before_merge:
                    revalidate = adapter.revalidate
                    def gate_drift_after_dissolution(number, plan):
                        if not host.members:
                            raise stack.Refusal("Simulated gate drift")
                        return revalidate(number, plan)
                    with patch.object(adapter, "revalidate", side_effect=gate_drift_after_dissolution):
                        with self.assertRaises(stack.Refusal):
                            stack.run_transaction(plan, adapter, root / "receipt.json",
                                                  authorized=True, repair_authorized=True)
                    interrupted = json.loads((root / "receipt.json").read_text())
                    self.assertEqual(interrupted["merged"], [])
                    self.assertEqual(host.members, [])
                    self.assertTrue(stack.recovery_plan(interrupted, root / "receipt.json")["recovery_candidates"])
                    unsafe = dict(interrupted, events=interrupted["events"] + [{"event": "merge_intent", "number": selected}])
                    with self.assertRaises(stack.Refusal):
                        stack.recover_relink(unsafe, root / "receipt.json", repo,
                                             authorized=True, run=host.fake, fence=fence)
                    if recovery_drift:
                        relink = stack.relink_native
                        original_pr, original_native = host.pr, host.native
                        def relink_then_drift(*args, **kwargs):
                            outcome = relink(*args, **kwargs)
                            if recovery_drift == "ref":
                                cached_prs = {n: host.pr(n) for n in branches}
                                cached_native = host.native()
                                host.pr = lambda n: cached_prs[n]
                                host.native = lambda: cached_native
                                # Actual disposable bare ref changed after the
                                # successful relink; GitHub metadata lags.
                                git("update-ref", "refs/heads/feature/105",
                                    initial[104][0], cwd=origin)
                            elif recovery_drift == "hold":
                                host.body_held.add(105)
                            elif recovery_drift == "queue":
                                host.queued.add(105)
                            elif recovery_drift == "already_grouped_inventory":
                                raise stack.Refusal("Mocked lost acknowledgment after native relink")
                            else:
                                self.fail("Unknown recovery regression")
                            return outcome
                        with patch.object(stack, "relink_native", side_effect=relink_then_drift):
                            with self.assertRaises(stack.Refusal):
                                stack.recover_relink(interrupted, root / "receipt.json", repo,
                                                     authorized=True, run=host.fake, fence=fence)
                        interrupted = json.loads((root / "receipt.json").read_text())
                        self.assertEqual(interrupted["state"], "interrupted")
                        self.assertEqual(interrupted["merged"], [])
                        self.assertFalse(any(e["event"] == "original_group_restored"
                                             for e in interrupted["events"]))
                        self.assertEqual(host.members, list(branches))
                        self.assertEqual(host.writes, [("POST", "repos/example/repo/stacks/42/unstack"),
                                                       ("POST", "repos/example/repo/stacks")])
                        if recovery_drift == "already_grouped_inventory":
                            host.extra_inventory = [inventory_entry(999, "feature/105", "main")]
                            with self.assertRaises(stack.Refusal):
                                stack.recover_relink(interrupted, root / "receipt.json", repo,
                                                     authorized=True, run=host.fake, fence=fence)
                            interrupted = json.loads((root / "receipt.json").read_text())
                            self.assertEqual(interrupted["state"], "interrupted")
                            self.assertEqual(len(host.writes), 2)
                        # Remove fixture drift, then independently confirm the
                        # already-grouped original chain without another write.
                        if recovery_drift == "ref":
                            git("update-ref", "refs/heads/feature/105",
                                initial[105][0], cwd=origin)
                        host.pr, host.native = original_pr, original_native
                        host.body_held.clear()
                        host.queued.clear()
                        host.extra_inventory = []
                    receipt = stack.recover_relink(interrupted, root / "receipt.json", repo,
                                                   authorized=True, run=host.fake, fence=fence)
                    self.assertEqual(receipt["state"], "restored")
                    self.assertEqual(receipt["merged"], [])
                    self.assertEqual(receipt["pending"], [selected])
                    self.assertEqual(host.members, list(branches))
                    if recovery_drift:
                        self.assertEqual(len(host.writes), 2)
                    self.assertEqual(receipt["relink_result"]["branch_ref_verification"],
                                     {name: remote_head(name) for name in ["main"] +
                                      [p["branch"] for p in branches.values()]})
                    self.assertEqual(receipt["relink_result"]["queue_verification"],
                                     [{"number": n, "mergeQueueEntry": None, "autoMergeRequest": None}
                                      for n in branches])
                    self.assertEqual([p for p in host.writes if p[1].endswith("/merge")], [])
                    self.assertEqual(initial, {n: (remote_head(p["branch"]), remote_head(p["base"]))
                                               for n, p in branches.items()})
                    writes = len(host.writes)
                    stack.recover_relink(receipt, root / "receipt.json", repo,
                                         authorized=True, run=host.fake, fence=fence)
                    self.assertEqual(len(host.writes), writes)
                    return
                if interrupt_relink:
                    with self.assertRaises(stack.Refusal):
                        stack.run_transaction(plan, adapter, root / "receipt.json",
                                              authorized=True, repair_authorized=True)
                    interrupted = json.loads((root / "receipt.json").read_text())
                    self.assertEqual(interrupted["state"], "interrupted")
                    self.assertEqual(interrupted["merged"], [selected])
                    self.assertEqual(host.members, [])
                    if postmerge_recovery_drift:
                        path = root / "receipt.json"
                        valid_receipt = path.read_bytes()
                        original_pr, original_fake = host.pr, host.fake
                        selected_branch = branches[selected]["branch"]
                        selected_head = remote_head(selected_branch)
                        if postmerge_recovery_drift == "selected_ref":
                            # A PR's cached head can remain unchanged even while its
                            # retained named Git ref has drifted.
                            git("update-ref", f"refs/heads/{selected_branch}",
                                initial[selected][1], cwd=origin)
                            host.pr = lambda number: dict(original_pr(number), headRefOid=selected_head) if number == selected else original_pr(number)
                        elif postmerge_recovery_drift == "selected_number":
                            host.pr = lambda number: dict(original_pr(number), number=999) if number == selected else original_pr(number)
                        elif postmerge_recovery_drift == "selected_group":
                            def grouped_selected(*args):
                                if any(f"/stacks?pull_request={selected}&" in arg for arg in args):
                                    return "999"
                                return original_fake(*args)
                            host.fake = grouped_selected
                        elif postmerge_recovery_drift == "patch_digest":
                            proof = next(p for p in interrupted["repair_result"] if "before" in p)
                            old_digest = proof["before"]
                            other_digest = "f" * 64 if old_digest != "f" * 64 else "0" * 64
                            proof.update(before=other_digest, after=other_digest)
                            stack.save_receipt(path, interrupted)
                        elif postmerge_recovery_drift == "history_tree":
                            event = next(e for e in interrupted["events"] if e["event"] == "merge_history_verified")
                            original_tree = event["proof"]["tree"]
                            event["proof"]["tree"] = "f" * 40 if original_tree != "f" * 40 else "e" * 40
                            stack.save_receipt(path, interrupted)
                        elif postmerge_recovery_drift == "rebase_intermediate_tree":
                            event = next(e for e in interrupted["events"] if e["event"] == "merge_history_verified")
                            event["proof"]["rebase_tree_pairs"][1][2] = "f" * 40 if event["proof"]["rebase_tree_pairs"][1][2] != "f" * 40 else "e" * 40
                            stack.save_receipt(path, interrupted)
                        elif postmerge_recovery_drift == "missing_repair_event":
                            interrupted["events"] = [e for e in interrupted["events"] if e["event"] != "repairs_complete"]
                            stack.save_receipt(path, interrupted)
                        elif postmerge_recovery_drift == "missing_gate":
                            interrupted["events"] = [e for e in interrupted["events"] if e["event"] != "merge_gate"]
                            stack.save_receipt(path, interrupted)
                        elif postmerge_recovery_drift == "reversed_timestamp":
                            intent = next(e for e in interrupted["events"] if e["event"] == "merge_intent")
                            intent["at"] = "2099-01-01T00:00:00Z"
                            stack.save_receipt(path, interrupted)
                        else:
                            self.fail("Unknown recovery fixture drift")
                        if postmerge_recovery_drift in {"missing_repair_event", "reversed_timestamp", "missing_gate"}:
                            self.assertFalse(stack.recovery_plan(interrupted, path)["recovery_candidates"])
                        before_writes = list(host.writes)
                        before_receipt = path.read_bytes()
                        with self.assertRaises(stack.Refusal):
                            stack.recover_relink(interrupted, path, repo,
                                                 authorized=True, run=host.fake, fence=fence)
                        self.assertEqual(host.writes, before_writes)
                        self.assertEqual(host.members, [])
                        self.assertEqual(path.read_bytes(), before_receipt)
                        # Once the simulated drift is removed, normal recovery
                        # must be possible without replaying the selected merge.
                        if postmerge_recovery_drift == "selected_ref":
                            git("update-ref", f"refs/heads/{selected_branch}", selected_head, cwd=origin)
                        host.pr, host.fake = original_pr, original_fake
                        path.write_bytes(valid_receipt)
                        interrupted = json.loads(valid_receipt)
                    receipt = stack.recover_relink(interrupted, root / "receipt.json", repo,
                                                   authorized=True, run=host.fake, fence=fence)
                    writes = len(host.writes)
                    stack.recover_relink(receipt, root / "receipt.json", repo,
                                         authorized=True, run=host.fake, fence=fence)
                    self.assertEqual(len(host.writes), writes)
                else:
                    receipt = stack.run_transaction(plan, adapter, root / "receipt.json",
                                                    authorized=True, repair_authorized=True)
            self.assertEqual(receipt["merged"], [selected])
            self.assertEqual(receipt["state"], "complete")
            if multi_commit_rebase:
                proof = next(e["proof"] for e in receipt["events"] if e["event"] == "merge_history_verified")
                self.assertEqual(len(proof["rebase_tree_pairs"]), 2)
                self.assertEqual(proof, stack.verify_merge_history(repo, adapter.selected, "rebase", proof["merge"]))
            self.assertEqual(host.members, [n for n in range(101, 111) if n != selected])
            self.assertEqual([p for p in host.writes if p[1].endswith("/merge")],
                             [("PUT", f"repos/example/repo/pulls/{selected}/merge")])
            self.assertEqual(remote_head(f"feature/{selected}"), initial[selected][0])
            parent = "main" if selected == 101 else f"feature/{selected - 1}"
            if selected < 110:
                self.assertEqual(branches[selected + 1]["base"], parent)
            self.assertEqual(git("show", f"refs/heads/{parent}:layer-{selected}", cwd=origin),
                             f"layer {selected}")
            self.assertEqual(len(receipt["backup_refs"]), 10)
            self.assertTrue(receipt["verification"]["fresh_review_required_on_changed_heads"])
            self.assertEqual(receipt["verification"]["branch_ref_verification"],
                             {name: remote_head(name) for name in ["main"] +
                              [p["branch"] for p in branches.values()]})
            self.assertTrue(all(p["queue"] == {"mergeQueueEntry": None, "autoMergeRequest": None}
                                for p in receipt["verification"]["survivors"]))
            if selected < 110 and merge_method == "squash":
                self.assertTrue(any(e["event"] == "repair_branch_verified" for e in receipt["events"]))
                events = [e["event"] for e in receipt["events"]]
                self.assertLess(events.index("repair_push_intent"), events.index("repair_push_confirmed"))
                self.assertLess(events.index("repair_push_confirmed"), events.index("repair_branch_verified"))
            if selected == 110:
                self.assertFalse(any(e["event"] == "repair_branch_verified" for e in receipt["events"]))
            self.assertEqual(json.loads((root / "receipt.json").read_text()), receipt)
            # The real adapter produced terminal evidence on a disposable Git
            # remote. Reconstruct a crashed parent with precisely that child
            # journal, and prove reconciliation cannot replay the merge.
            parent_path = root / "parent.json"
            child_path = root / "parent.stage-001.json"
            stack.save_receipt(child_path, receipt, create=True)
            parent = {"schema_version": 1, "operation": "stack.staged_merge", "plan": plan,
                      "merged": [], "pending": [selected], "state": "preflight",
                      "stages": [{"number": selected, "state": "executing", "receipt": str(child_path)}]}
            stack.save_receipt(parent_path, parent, create=True)
            expected_writes = list(host.writes)
            if selected == 104 and merge_method == "squash" and not interrupt_relink:
                valid_child = child_path.read_bytes()
                damaged_child = json.loads(valid_child)
                parent_proof = next(p for p in damaged_child["repair_result"]
                                    if p["branch"] == f"feature/{selected - 1}")
                self.assertEqual(parent_proof["kind"], "parent receives selected patch")
                parent_proof.pop("kind")
                stack.save_receipt(child_path, damaged_child)
                rejected = stack.recovery_plan(parent, parent_path)
                self.assertEqual(rejected["parent_checkpoint_reconciliation"], [])
                self.assertFalse(any("--resume" in cmd for cmd in rejected["recovery_candidates"]))
                self.assertEqual(host.writes, expected_writes)
                child_path.write_bytes(valid_child)
            report = stack.recovery_plan(parent, parent_path)
            self.assertEqual(report["parent_checkpoint_reconciliation"], [selected])
            self.assertTrue(any("--resume" in cmd for cmd in report["recovery_candidates"]))
            def no_replay(*args):
                self.fail("A verified child must not be re-executed")
            completed = stack.run_staged_transaction(plan, no_replay, no_replay, parent_path,
                                                      authorized=True, repair_authorized=True, resume=True)
            self.assertEqual(completed["merged"], [selected])
            self.assertEqual(completed["state"], "complete")
            self.assertEqual(host.writes, expected_writes)


class RecoveryPlanTests(unittest.TestCase):
    def test_uncertain_published_merge_and_guarded_restore(self):
        receipt = {"schema_version": 1, "merged": [104], "pending": [106],
                   "plan": {"repository": "example/repo", "default_branch": "main",
                            "before": [{"number": 105, "branch": "feature/105"}],
                            "remote_snapshot": [{"number": 105, "headRefName": "feature/105",
                                                 "headRefOid": "c" * 40}]},
                   "events": [{"event": "merge_intent", "number": 106},
                              {"event": "backup_created", "number": 105,
                               "ref": "refs/howdy/backups/test/105"},
                              {"event": "repair_branch_verified", "number": 105, "head": "a" * 40}]}
        result = stack.recovery_plan(receipt)
        self.assertEqual(result["unconfirmed_merge_intents"], [106])
        self.assertEqual(result["already_merged"], [104])
        candidate = result["restore_candidates"][0]
        self.assertEqual(candidate["repository"], "example/repo")
        self.assertEqual(candidate["branch_ref"], "refs/heads/feature/105")
        self.assertEqual(candidate["backup_ref"], "refs/howdy/backups/test/105")
        self.assertEqual(candidate["expected_backup_head"], "c" * 40)
        self.assertEqual(candidate["expected_remote_head"], "a" * 40)
        self.assertIsNone(candidate["command"])
        self.assertIn("publication fence", candidate["requires"])
        self.assertEqual(result["inspection_commands"][0][:4], ["gh", "pr", "view", "105"])

    def test_restore_evidence_does_not_invent_missing_or_conflicting_backup_head(self):
        plan = {"repository": "example/repo", "default_branch": "main",
                "before": [{"number": 105, "branch": "feature/105"}]}
        receipt = {"schema_version": 1, "plan": plan, "events": [
            {"event": "backup_created", "number": 105, "ref": "refs/howdy/backups/run/105"},
            {"event": "repair_push_intent", "number": 105, "head": "a" * 40}]}
        conflicting = [{"number": 105, "headRefName": "feature/105", "headRefOid": "b" * 40},
                       {"number": 105, "headRefName": "feature/105", "headRefOid": "c" * 40}]
        for snapshot in ([], conflicting, [conflicting[0], {**conflicting[1], "headRefName": "other"}],
                         [{"number": 105, "headRefName": "other", "headRefOid": "b" * 40}],
                         [{"number": 105, "headRefName": "feature/105", "headRefOid": "invalid"}]):
            with self.subTest(snapshot=snapshot):
                plan["remote_snapshot"] = snapshot
                proposed = stack.recovery_plan(receipt)["restore_candidates"][0]
                self.assertIsNone(proposed["expected_backup_head"])
                self.assertIsNone(proposed["command"])
                self.assertEqual(proposed["outcome"], "unknown")


class StagedSelectionTests(unittest.TestCase):
    def setUp(self):
        self.trunk = "main"
        self.rows = []
        self.context = {}
        base = self.trunk
        base_sha = "0" * 40
        for number in range(101, 105):
            branch = f"feature/{number}"
            head = str(number - 100) * 40
            self.rows.append({"number": number, "branch": branch, "base": base})
            self.context[number] = (branch, base, head, base_sha)
            base, base_sha = branch, head
        self.method = "squash"
        self.stack_number = 42
        self.fresh = False
        self.calls = []

    def make_plan(self, selected, rows):
        data = {"trunk": self.trunk, "branches": [
            {"name": e["branch"], "base": e["base"], "pr": {"number": e["number"], "state": "OPEN"}}
            for e in rows]}
        result = stack.plan(data, selected)
        result.update(repository="example/repo", default_branch=self.trunk,
                      stack_number=self.stack_number, merge_method=self.method)
        stamp = "2026-12-24T22:00:02Z" if self.fresh else "2026-12-24T21:00:00Z"
        result["remote_snapshot"] = []
        for e in rows:
            n = e["number"]
            branch, base, head, base_sha = self.context[n]
            result["remote_snapshot"].append(fixture_contributors({
                "number": n, "headRefName": branch, "baseRefName": base,
                "headRefOid": head, "baseRefOid": base_sha, "state": "OPEN",
                "reviewDecision": "APPROVED", "mergeStateStatus": "CLEAN", "mergeable": "MERGEABLE",
                "author": fixture_user("author"), "labels": [],
                "reviews": [{"id": n, "user": fixture_user("reviewer"), "commit_id": head,
                             "state": "APPROVED", "author_association": "MEMBER", "submitted_at": stamp}],
                "statusCheckRollup": [{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS", "startedAt": stamp, "completedAt": stamp}],
            }))
        return result

    def test_stage_plan_contiguous_and_noncontiguous(self):
        through = self.make_plan(stack.select([101, 102, 103, 104], through=103), self.rows)
        self.assertEqual([s["configured_base"] for s in through["stages"]], ["main", "main", "main"])
        bounded = self.make_plan(stack.select([101, 102, 103, 104], start=102, end=103), self.rows)
        self.assertEqual([s["configured_base"] for s in bounded["stages"]], ["feature/101", "feature/101"])
        only = self.make_plan([102, 104], self.rows)
        self.assertEqual([s["number"] for s in only["stages"]], [102, 104])
        self.assertEqual([s["configured_base"] for s in only["stages"]], ["feature/101", "feature/103"])
        self.assertEqual([e["number"] for e in only["stages"][-1]["after"]], [101, 103])

    def exercise(self, fresh, interrupt_idle=False, interrupt_child=None, corrupt=None,
                 terminal_at="2026-12-24T22:00:01Z"):
        import json
        from unittest.mock import patch
        root_plan = self.make_plan([101, 102], self.rows)
        current_rows = list(self.rows)

        def capture(number, stack_number):
            nonlocal interrupt_idle
            self.assertEqual(stack_number, self.stack_number)
            if interrupt_idle and number == 102:
                interrupt_idle = False
                raise KeyboardInterrupt()
            return self.make_plan([number], current_rows)

        def execute(stage, adapter, receipt_path, **kwargs):
            nonlocal current_rows, interrupt_child
            number = stage["selected"][0]
            if number == 102:
                self.assertEqual(stage["fresh_context_since"], stack.review_time(terminal_at).isoformat())
            else:
                self.assertNotIn("fresh_context_since", stage)
            self.calls.append(number)
            current_rows = stage["after"]
            merge_sha = ("a" if number == 101 else "e") * 40
            base_sha = merge_sha
            verified = []
            patch_proofs = []
            selected_snapshot = next(p for p in stage["remote_snapshot"] if p["number"] == number)
            verified_refs = {selected_snapshot["headRefName"]: selected_snapshot["headRefOid"],
                             selected_snapshot["baseRefName"]: base_sha}
            for i, entry in enumerate(current_rows, 1):
                head = chr(ord("a") + i) * 40
                self.context[entry["number"]] = (entry["branch"], entry["base"], head, base_sha)
                verified.append({"number": entry["number"], "head": head, "base": base_sha,
                                 "queue": {"mergeQueueEntry": None, "autoMergeRequest": None}})
                verified_refs.update({entry["branch"]: head, entry["base"]: base_sha})
                patch_proofs.append({**entry, "head": head, "base_sha": base_sha, "verified": True,
                                     "proof": "exact-tree-delta-sha256-v1",
                                     "before": "1" * 64, "after": "1" * 64})
                base_sha = head
            self.stack_number += 1
            self.fresh = fresh
            intent_at = "2026-12-24T22:00:00Z" if number == 101 else "2026-12-24T22:00:03Z"
            complete_at = "2026-12-24T22:00:01Z" if number == 101 else "2026-12-24T22:00:04Z"
            verified_at = terminal_at if number == 101 else complete_at
            result = {"schema_version": 1, "state": "complete", "merged": [number], "pending": [],
                      "plan": stage, "completed_at": complete_at,
                      "events": [{"event": "merge_intent", "number": number, "at": intent_at},
                                 {"event": "merge_gate", "number": number, "at": intent_at,
                                  "fresh_context_since": stage.get("fresh_context_since"),
                                  "evidence": json.loads(json.dumps(selected_snapshot))},
                                 {"event": "merged", "number": number, "sha": merge_sha,
                                  "at": intent_at},
                                 {"event": "merge_history_verified", "at": intent_at,
                                  "proof": {"method": "squash", "base": selected_snapshot["baseRefOid"],
                                            "head": selected_snapshot["headRefOid"], "merge": merge_sha,
                                            "tree": "f" * 40,
                                            "first_parent_history": [[merge_sha, selected_snapshot["baseRefOid"]]]}},
                                 {"event": "repairs_complete", "at": intent_at},
                                 {"event": "verified", "at": verified_at}],
                      "repair_result": patch_proofs,
                      "relink_result": {"relinked": True, "stack_number": self.stack_number},
                      "verification": {"selected": [number], "merge_sha": merge_sha,
                                       "survivors": verified, "branch_ref_verification": verified_refs}}
            stack.save_receipt(receipt_path, result, create=True)
            if interrupt_child == number:
                interrupt_child = None
                raise KeyboardInterrupt()
            return result

        with tempfile.TemporaryDirectory() as directory:
            receipt_path = pathlib.Path(directory) / "receipt.json"
            with patch.object(stack, "run_transaction", side_effect=execute):
                if interrupt_child is not None:
                    interrupted_number = interrupt_child
                    with self.assertRaises(KeyboardInterrupt):
                        stack.run_staged_transaction(root_plan, capture, lambda *a: None, receipt_path,
                                                     authorized=True, repair_authorized=True)
                    parent = json.loads(receipt_path.read_text())
                    recorded = [n for n in root_plan["selected"] if n < interrupted_number]
                    confirmed = [*recorded, interrupted_number]
                    self.assertEqual(parent["merged"], recorded)
                    self.assertEqual(parent["stages"][-1]["state"], "executing")
                    self.assertEqual(self.calls, confirmed)
                    path = receipt_path.with_name(f"receipt.stage-{len(confirmed):03d}.json")
                    child = json.loads(path.read_text())
                    if corrupt:
                        corrupt(parent, child, path)
                        stack.save_receipt(receipt_path, parent)
                        if path.exists():
                            stack.save_receipt(path, child)
                    before_parent = receipt_path.read_bytes()
                    before_child = path.read_bytes() if path.exists() else None
                    report = stack.recovery_plan(parent, receipt_path)
                    self.assertEqual(receipt_path.read_bytes(), before_parent)
                    self.assertEqual(path.read_bytes() if path.exists() else None, before_child)
                    if corrupt:
                        self.assertEqual(report["parent_checkpoint_reconciliation"], [])
                        self.assertFalse(any("--resume" in cmd for cmd in report["recovery_candidates"]))
                        with self.assertRaises(stack.Refusal):
                            stack.run_staged_transaction(root_plan, capture, lambda *a: None, receipt_path,
                                                         authorized=True, repair_authorized=True, resume=True)
                        self.assertEqual(self.calls, confirmed)
                        self.assertEqual(receipt_path.read_bytes(), before_parent)
                        return
                    self.assertEqual(report["parent_checkpoint_reconciliation"], [interrupted_number])
                    self.assertEqual(report["already_merged"], confirmed)
                    self.assertEqual(report["unknown_stage_outcomes"], [])
                    self.assertTrue(any("--resume" in cmd for cmd in report["recovery_candidates"]))
                    if not fresh:
                        # Even a proven child completion does not restore stale
                        # approvals or checks. The parent advances, the next
                        # stage is refused before any mutation.
                        with self.assertRaises(stack.Interrupted):
                            stack.run_staged_transaction(root_plan, capture, lambda *a: None, receipt_path,
                                                         authorized=True, repair_authorized=True, resume=True)
                        reconciled = json.loads(receipt_path.read_text())
                        self.assertEqual(reconciled["merged"], confirmed)
                        self.assertEqual(self.calls, confirmed)
                        self.fresh = True
                    result = stack.run_staged_transaction(root_plan, capture, lambda *a: None, receipt_path,
                                                          authorized=True, repair_authorized=True, resume=True)
                    self.assertEqual(result["merged"], [101, 102])
                    self.assertEqual(result["pending"], [])
                    self.assertEqual(result["state"], "complete")
                    self.assertTrue(result["stages"][len(confirmed)-1]["reconciled_from_child"])
                    self.assertEqual(self.calls, [101, 102])
                    self.assertEqual(path.read_bytes(), before_child)
                    result = stack.run_staged_transaction(root_plan, capture, lambda *a: None, receipt_path,
                                                          authorized=True, repair_authorized=True, resume=True)
                    self.assertEqual(result["state"], "complete")
                    self.assertEqual(self.calls, [101, 102])
                elif interrupt_idle:
                    with self.assertRaises(KeyboardInterrupt):
                        stack.run_staged_transaction(root_plan, capture, lambda *a: None, receipt_path,
                                                     authorized=True, repair_authorized=True)
                    checkpoint = json.loads(receipt_path.read_text())
                    self.assertEqual(checkpoint["state"], "checkpoint")
                    self.assertEqual(checkpoint["merged"], [101])
                    self.assertEqual(self.calls, [101])
                    self.assertTrue(any("--resume" in cmd for cmd in
                                        stack.recovery_plan(checkpoint, receipt_path)["recovery_candidates"]))
                    result = stack.run_staged_transaction(root_plan, capture, lambda *a: None, receipt_path,
                                                          authorized=True, repair_authorized=True, resume=True)
                    self.assertEqual(result["merged"], [101, 102])
                    self.assertEqual(self.calls, [101, 102])
                elif fresh:
                    result = stack.run_staged_transaction(root_plan, capture, lambda *a: None,
                                                          receipt_path, authorized=True,
                                                          repair_authorized=True)
                    self.assertEqual(result["merged"], [101, 102])
                    self.assertEqual(result["pending"], [])
                    self.assertEqual(self.calls, [101, 102])
                else:
                    with self.assertRaises(stack.Refusal):
                        stack.run_staged_transaction(root_plan, capture, lambda *a: None,
                                                     receipt_path, authorized=True,
                                                     repair_authorized=True)
                    result = json.loads(receipt_path.read_text())
                    self.assertEqual(result["merged"], [101])
                    self.assertEqual(result["pending"], [102])
                    self.assertEqual(result["state"], "interrupted")
                    self.assertEqual(self.calls, [101])
                    # A partial stage receipt is not an automatically resumable checkpoint.
                    incomplete = receipt_path.with_name("receipt.stage-002.json")
                    stack.save_receipt(incomplete, {"schema_version": 1, "state": "interrupted"}, create=True)
                    with self.assertRaises(stack.Refusal):
                        stack.run_staged_transaction(root_plan, capture, lambda *a: None, receipt_path,
                                                     authorized=True, repair_authorized=True, resume=True)
                    self.assertEqual(self.calls, [101])
                    incomplete.unlink()
                    self.fresh = True
                    resumed = stack.run_staged_transaction(root_plan, capture, lambda *a: None, receipt_path,
                                                          authorized=True, repair_authorized=True, resume=True)
                    self.assertEqual(resumed["merged"], [101, 102])
                    self.assertEqual(self.calls, [101, 102])
                    repeated = stack.run_staged_transaction(root_plan, capture, lambda *a: None, receipt_path,
                                                           authorized=True, repair_authorized=True, resume=True)
                    self.assertEqual(repeated["state"], "complete")
                    self.assertEqual(self.calls, [101, 102])

    def test_second_stage_refuses_stale_review_and_checks(self):
        self.exercise(False)

    def test_second_stage_rechecks_fresh_review_and_checks(self):
        self.exercise(True)

    def test_crash_at_idle_checkpoint_can_resume_without_replay(self):
        self.exercise(True, interrupt_idle=True)

    def test_crash_after_child_commit_reconciles_without_replaying_merge(self):
        self.exercise(True, interrupt_child=101)

    def test_crash_after_final_child_commit_reconciles_without_any_new_merge(self):
        self.exercise(True, interrupt_child=102)

    def test_reconciled_child_does_not_make_next_stage_checks_fresh(self):
        self.exercise(False, interrupt_child=101)

    def test_next_stage_uses_durable_terminal_verification_time_not_earlier_completed_at(self):
        for interrupt_child in (None, 101):
            with self.subTest(interrupt_child=interrupt_child):
                self.setUp()
                self.exercise(True, interrupt_child=interrupt_child,
                              terminal_at="2026-12-24T22:00:01.999999Z")

    def test_completed_child_rejects_impossible_journal_chronology(self):
        mutations = {
            "merge intent after merge": lambda c: c["events"].insert(2, c["events"].pop(0)),
            "late merge intent timestamp": lambda c: c["events"][0].update(at="2026-12-24T22:00:00.1Z"),
            "late repair timestamp": lambda c: c["events"][4].update(at="2026-12-24T22:00:01.5Z"),
            "missing repair timestamp": lambda c: c["events"][4].pop("at"),
            "naive repair timestamp": lambda c: c["events"][4].update(at="2026-12-24T22:00:00"),
            "duplicate terminal verification": lambda c: c["events"].append(dict(c["events"][-1])),
            "completion before recorded relink": lambda c: c["events"].insert(
                4, {"event": "relinked", "at": "2026-12-24T22:00:01.5Z"}),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                self.setUp()
                self.exercise(True, interrupt_child=101, corrupt=lambda parent, child, path: mutate(child))

    def test_completed_child_requires_exact_recorded_final_gate(self):
        def event(child):
            return next(e for e in child["events"] if e["event"] == "merge_gate")
        def future_review(child):
            gate = event(child)["evidence"]
            gate["reviews"][0]["submitted_at"] = "2099-01-01T00:00:00Z"
            fixture_review_evidence(gate)
        def future_check(child):
            gate = event(child)["evidence"]
            gate["statusCheckRollup"][0]["completedAt"] = "2099-01-01T00:00:00Z"
            fixture_check_evidence(gate)
        def future_preflight_review(child):
            selected = child["plan"]["remote_snapshot"][0]
            selected["reviews"][0]["submitted_at"] = "2099-01-01T00:00:00Z"
            fixture_review_evidence(selected)
        mutations = {
            "missing gate": lambda c: c["events"].pop(1),
            "duplicate gate": lambda c: c["events"].insert(1, dict(event(c))),
            "gate after confirmed merge": lambda c: c["events"].insert(2, c["events"].pop(1)),
            "wrong gate number": lambda c: event(c).update(number=999),
            "wrong repository": lambda c: event(c)["evidence"].update(repository="other/repo"),
            "wrong SHA": lambda c: event(c)["evidence"].update(headRefOid="f" * 40),
            "missing check evidence": lambda c: event(c)["evidence"].pop("checkSnapshot"),
            "missing review evidence": lambda c: event(c)["evidence"].pop("reviewSnapshot"),
            "missing freshness boundary": lambda c: event(c).pop("fresh_context_since"),
            "wrong freshness boundary": lambda c: event(c).update(fresh_context_since="2026-12-24T21:00:00Z"),
            "future approval": future_review,
            "future check": future_check,
            "future preflight approval": future_preflight_review,
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                self.setUp()
                self.exercise(True, interrupt_child=101, corrupt=lambda parent, child, path: mutate(child))

    def test_completed_second_stage_receipt_must_preserve_freshness_boundary_and_evidence(self):
        def stale_check(parent, child, path):
            selected = child["plan"]["selected"][0]
            remote = next(p for p in child["plan"]["remote_snapshot"] if p["number"] == selected)
            remote["statusCheckRollup"][0]["startedAt"] = "2026-12-24T21:00:00Z"
        for mutate in (lambda parent, child, path: child["plan"].pop("fresh_context_since"),
                       lambda parent, child, path: child["plan"].update(fresh_context_since="2026-12-24T21:00:00Z"),
                       stale_check):
            with self.subTest(mutate=mutate):
                self.setUp()
                self.exercise(True, interrupt_child=102, corrupt=mutate)

    def test_completed_initial_child_requires_its_captured_merge_gate_evidence(self):
        def selected_remote(child):
            return next(p for p in child["plan"]["remote_snapshot"]
                        if p["number"] == child["plan"]["selected"][0])
        for field in ("reviewSnapshot", "checkSnapshot", "contributorSnapshot",
                      "labels", "title", "body_hold", "isCrossRepository", "isDraft", "queue"):
            with self.subTest(field=field):
                self.setUp()
                self.exercise(True, interrupt_child=101, corrupt=lambda parent, child, path:
                              selected_remote(child).pop(field))
        with self.subTest(field="hold"):
            self.setUp()
            self.exercise(True, interrupt_child=101, corrupt=lambda parent, child, path:
                          selected_remote(child).update(body_hold=True))
        for changes in ({"isCrossRepository": True}, {"isDraft": None},
                        {"queue": {"mergeQueueEntry": {"id": "queued"}, "autoMergeRequest": None}},
                        {"queue": {"mergeQueueEntry": None, "autoMergeRequest": {"enabledAt": "now"}}}):
            with self.subTest(changes=changes):
                self.setUp()
                self.exercise(True, interrupt_child=101, corrupt=lambda parent, child, path:
                              selected_remote(child).update(changes))


    def test_completed_child_rejects_modified_contributor_projection(self):
        def change_actor(parent, child, path):
            remote = next(p for p in child["plan"]["remote_snapshot"]
                          if p["number"] == child["plan"]["selected"][0])
            remote["contributorSnapshot"]["commits"][remote["headRefOid"]] = [fixture_user("other")]
        for number in (101, 102):
            with self.subTest(number=number):
                self.setUp()
                self.exercise(True, interrupt_child=number, corrupt=change_actor)

    def test_completed_patch_evidence_refuses_unrelated_rewrite_and_requires_explicit_empty_result(self):
        entry = {"number": 101, "branch": "feature/101", "base": "main"}
        stage = {"after": [entry], "configured_base": "feature/103"}
        expected = {101: ("feature/101", "main", "1" * 40, "0" * 40)}
        proof = {**entry, "head": "1" * 40, "base_sha": "0" * 40, "verified": True,
                 "proof": "exact-tree-delta-sha256-v1", "before": "a" * 64, "after": "a" * 64}
        result = {"repair_result": [proof]}
        stack.validate_completed_patch_evidence(stage, result, expected, expected, "f" * 40)
        changed = {101: ("feature/101", "main", "2" * 40, "0" * 40)}
        proof["head"] = "2" * 40
        with self.assertRaisesRegex(stack.Refusal, "unchanged base"):
            stack.validate_completed_patch_evidence(stage, result, expected, changed, "f" * 40)
        empty = {"after": [], "configured_base": "main"}
        stack.validate_completed_patch_evidence(empty, {"repair_result": []}, {}, {}, "f" * 40)
        with self.assertRaises(stack.Refusal):
            stack.validate_completed_patch_evidence(empty, {}, {}, {}, "f" * 40)

    def test_completed_child_requires_ordered_exact_survivor_patch_evidence(self):
        mutations = {
            "missing repair result": lambda child: child.pop("repair_result"),
            "missing survivor": lambda child: child["repair_result"].pop(),
            "reordered survivors": lambda child: child["repair_result"].reverse(),
            "duplicate survivor": lambda child: child["repair_result"].append(child["repair_result"][0]),
            "missing verified flag": lambda child: child["repair_result"][0].pop("verified"),
            "false proof": lambda child: child["repair_result"][0].update(verified=False),
            "numeric proof": lambda child: child["repair_result"][0].update(verified=1),
            "wrong head": lambda child: child["repair_result"][0].update(head="f" * 40),
            "wrong base SHA": lambda child: child["repair_result"][0].update(base_sha="f" * 40),
            "wrong branch": lambda child: child["repair_result"][0].update(branch="other"),
            "wrong configured base": lambda child: child["repair_result"][0].update(base="other"),
            "missing digest": lambda child: child["repair_result"][0].pop("after"),
            "mismatched digest": lambda child: child["repair_result"][0].update(after="f" * 64),
            "malformed matching digest": lambda child: child["repair_result"][0].update(before="garbage", after="garbage"),
            "unknown proof algorithm": lambda child: child["repair_result"][0].update(proof="unknown"),
            "false parent exception": lambda child: child["repair_result"][0].update(kind="parent receives selected patch"),
            "missing merge history": lambda child: child["events"].pop(3),
            "duplicate merge history": lambda child: child["events"].insert(4, dict(child["events"][3])),
            "merge history before confirmation": lambda child: child["events"].insert(2, child["events"].pop(3)),
            "merge history wrong method": lambda child: child["events"][3]["proof"].update(method="rebase"),
            "merge history wrong head": lambda child: child["events"][3]["proof"].update(head="f" * 40),
            "merge history wrong base": lambda child: child["events"][3]["proof"].update(base="f" * 40),
            "merge history wrong result": lambda child: child["events"][3]["proof"].update(merge="f" * 40),
            "merge history missing tree": lambda child: child["events"][3]["proof"].pop("tree"),
            "merge history disconnected": lambda child: child["events"][3]["proof"]["first_parent_history"][0].__setitem__(1, "f" * 40),
            "missing repair event": lambda child: child["events"].pop(4),
            "misordered repair event": lambda child: child["events"].insert(0, child["events"].pop(4)),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                self.setUp()
                self.exercise(True, interrupt_child=101, corrupt=lambda parent, child, path: mutate(child))
        self.setUp()
        self.exercise(True, interrupt_child=102, corrupt=lambda parent, child, path: child.pop("repair_result"))

    def test_invalid_child_or_parent_checkpoint_never_authorizes_resume(self):
        mutations = {
            "incomplete": lambda parent, child, path: child.update(state="interrupted"),
            "missing": lambda parent, child, path: path.unlink(),
            "wrong repository": lambda parent, child, path: child["plan"].update(repository="other/repo"),
            "wrong prior stack": lambda parent, child, path: child["plan"].update(stack_number=999),
            "wrong selection": lambda parent, child, path: child["plan"].update(selected=[102]),
            "wrong merge order": lambda parent, child, path: child["plan"].update(merge_order=[102]),
            "wrong context": lambda parent, child, path: child["plan"]["remote_snapshot"][0].update(headRefOid="f" * 40),
            "duplicate identity": lambda parent, child, path: child["plan"]["remote_snapshot"].append(
                child["plan"]["remote_snapshot"][0]),
            "missing terminal event": lambda parent, child, path: child["events"].pop(),
            "unconfirmed merge": lambda parent, child, path: child["events"].pop(2),
            "wrong merge sha": lambda parent, child, path: child["verification"].update(merge_sha="f" * 40),
            "wrong target tip": lambda parent, child, path: child["verification"]["survivors"][0].update(base="f" * 40),
            "invalid survivor chain": lambda parent, child, path: child["verification"]["survivors"][1].update(base="f" * 40),
            "missing final ref evidence": lambda parent, child, path: child["verification"].pop("branch_ref_verification"),
            "altered retained head": lambda parent, child, path: child["verification"]["branch_ref_verification"].update(
                {"feature/101": "f" * 40}),
            "missing final survivor queue": lambda parent, child, path: child["verification"]["survivors"][0].pop("queue"),
            "active final survivor queue": lambda parent, child, path: child["verification"]["survivors"][0]["queue"].update(
                autoMergeRequest={"enabledAt": "2026-12-24T22:00:00Z"}),
            "incomplete grouping": lambda parent, child, path: child["relink_result"].update(relinked=False),
            "no time zone": lambda parent, child, path: child.update(completed_at="2026-12-24T22:00:01"),
            "false early completion": lambda parent, child, path: child.update(completed_at="2026-12-24T21:00:00Z"),
            "missing attempted stage": lambda parent, child, path: (
                parent["stages"][-1].update(state="interrupted"), path.unlink()),
            "parent not executing": lambda parent, child, path: parent["stages"][-1].update(state="checking"),
            "persistence uncertain": lambda parent, child, path: parent["stages"][-1].update(receipt_persistence_failed=True),
            "unexpected later child": lambda parent, child, path: stack.save_receipt(
                path.with_name("receipt.stage-002.json"), child, create=True),
            "child outside selection": lambda parent, child, path: stack.save_receipt(
                path.with_name("receipt.stage-003.json"), child, create=True),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                self.setUp()
                self.exercise(True, interrupt_child=101, corrupt=mutate)


class SnapshotRefFreshnessTests(unittest.TestCase):
    def snapshot(self, tips, feature_name="feature/101"):
        from unittest.mock import patch
        trunk, feature = "0" * 40, "a" * 40
        native = {"number": 42, "trunk": "main", "branches": [
            {"name": feature_name, "base": "main", "pr": {"number": 101, "state": "open"},
             "native_head": feature, "native_base": trunk}]}
        remote = {"number": 101, "headRefName": feature_name, "baseRefName": "main",
                  "headRefOid": feature, "baseRefOid": trunk, "state": "OPEN",
                  "isCrossRepository": False}
        calls = []
        def run(*args):
            calls.append(args)
            if args[:3] == ("gh", "auth", "status"):
                return ""
            if args[:3] == ("gh", "repo", "view"):
                return json.dumps({"nameWithOwner": "example/repo", "defaultBranchRef": {"name": "main"}})
            if args[:2] == ("gh", "api"):
                from urllib.parse import unquote
                prefix = "repos/example/repo/git/ref/heads/"
                self.assertTrue(args[2].startswith(prefix), args)
                self.assertNotRegex(args[2], "[#? ]")
                branch = unquote(args[2][len(prefix):])
                value = tips[branch]
                if value is None:
                    raise stack.Refusal("Ref missing")
                if isinstance(value, dict):
                    return json.dumps(value)
                return json.dumps({"ref": "refs/heads/" + branch,
                                   "object": {"type": "commit", "sha": value}})
            if args[:2] == ("git", "rev-parse"):
                return "/tmp/repo"
            self.fail("Unexpected command: " + repr(args))
        with patch.object(stack, "discover_stack", return_value=native), patch.object(
            stack, "remote_pr", return_value=remote
        ), patch.object(stack, "worktree_inventory", return_value=[
            {"path": "/tmp/repo", "branch": "main", "current": True, "dirty": False}]), patch.object(
            stack, "open_pr_inventory", return_value=[inventory_entry(101, feature_name, "main")]
        ):
            result = stack.snapshot(number=42, run=run)
        self.assertTrue(all("--method" not in call for call in calls))
        return result

    def refs(self, tips, *layers):
        """Run the ref check alone; layers are (number, head, head_oid, base, base_oid)."""
        fields = ("number", "headRefName", "headRefOid", "baseRefName", "baseRefOid")

        def run(*args):
            name = args[2].split("/git/ref/heads/")[1]
            return json.dumps({"ref": "refs/heads/" + name, "object": {"type": "commit", "sha": tips[name]}})
        return stack.verify_snapshot_refs("example/repo", [dict(zip(fields, layer)) for layer in layers], run=run)

    def test_snapshot_refuses_moved_head(self):
        with self.assertRaisesRegex(stack.Refusal, "Branch ref changed since PR snapshot: feature/101"):
            self.snapshot({"main": "0" * 40, "feature/101": "b" * 40})

    def test_moved_trunk_is_a_plan_refusal_that_names_the_remedy(self):
        tips = {"main": "b" * 40, "feature/101": "a" * 40}
        data, repo = self.snapshot(tips)
        self.assertEqual(repo["branch_ref_snapshot"], tips)
        result = stack.build_preflight(data, repo, [])
        self.assertEqual(result["refusals"], ["PR #101: main has moved since the PR's base was recorded; "
                                              "update the PR branch and push"])
        self.assertEqual(result["branch_ref_snapshot"], tips)
        self.assertEqual([e["number"] for e in result["before"]], [101])
        self.assertEqual(stack.preflight_exit_code(result), 4)

    def test_interior_base_behind_its_predecessor_refuses(self):
        tips = {"main": "0" * 40, "one": "a" * 40, "two": "c" * 40}
        bottom = (101, "one", "a" * 40, "main", "0" * 40)
        self.assertEqual(self.refs(tips, bottom, (102, "two", "c" * 40, "one", "a" * 40)), (tips, []))
        with self.assertRaisesRegex(stack.Refusal, "PR #102: recorded base differs from the head of one"):
            self.refs(tips, bottom, (102, "two", "c" * 40, "one", "9" * 40))

    def test_snapshot_refuses_wrong_ref_identity(self):
        commit = {"type": "commit", "sha": "0" * 40}
        for wrong in ({"ref": "refs/heads/not-main", "object": commit},
                      {"ref": "refs/heads/main", "object": dict(commit, type="tag")},
                      {"ref": "refs/heads/main"}):
            with self.subTest(wrong=wrong), self.assertRaisesRegex(stack.Refusal, "exact branch ref identity: main"):
                self.snapshot({"main": wrong, "feature/101": "a" * 40})

    def test_malformed_trunk_object_id_refuses_instead_of_reporting_staleness(self):
        for sha in (None, "", "not-a-sha", "g" * 40, ["0" * 40]):
            with self.subTest(sha=sha), self.assertRaisesRegex(stack.Refusal, "exact branch ref identity: main"):
                self.snapshot({"main": {"ref": "refs/heads/main", "object": {"type": "commit", "sha": sha}},
                               "feature/101": "a" * 40})

    def test_unreadable_branch_is_named_but_missing_gh_stays_a_prerequisite(self):
        with self.assertRaisesRegex(stack.Refusal, "Unable to read branch main"):
            self.snapshot({"main": None, "feature/101": "a" * 40})

        def no_gh(*args):
            raise stack.MissingPrerequisite("gh unavailable")
        with self.assertRaisesRegex(stack.MissingPrerequisite, "gh unavailable"):
            stack.verify_snapshot_refs("example/repo", [
                {"number": 1, "headRefName": "a", "headRefOid": "1", "baseRefName": "main", "baseRefOid": "0"}],
                run=no_gh)

    def test_snapshot_records_verified_read_only_refs(self):
        for name in ("feature/101", "fix/#101 100%?"):
            tips = {"main": "0" * 40, name: "a" * 40}
            with self.subTest(name=name):
                data, repo = self.snapshot(tips, name)
                self.assertEqual((repo["branch_ref_snapshot"], repo["stale_bases"]), (tips, []))
                result = stack.build_preflight(data, repo, [])
                self.assertEqual((result["branch_ref_snapshot"], result["refusals"]), (tips, []))


class PublicationBoundaryRegressionTests(unittest.TestCase):
    def test_each_mutation_entry_refuses_without_fence_before_any_remote_call(self):
        def no_remote(*args):
            self.fail("Unfenced operation reached the remote: " + repr(args))
        operations = [
            lambda: stack.unstack_native("example/repo", {"number": 42}, authorized=True, run=no_remote),
            lambda: stack.relink_native("example/repo", [], authorized=True, run=no_remote),
            lambda: stack.guarded_merge("example/repo", {"number": 104}, "squash",
                                        authorized=True, run=no_remote),
            lambda: stack.retarget_pr("example/repo", 104, "feature/104", "a" * 40,
                                      "feature/103", "b" * 40, "main", "0" * 40,
                                      authorized=True, run=no_remote),
            lambda: stack.execute_plan({"repository": "example/repo"}, "unused", "test",
                                       "/unused", True, run=no_remote),
        ]
        for operation in operations:
            with self.subTest(operation=operation), self.assertRaisesRegex(stack.Refusal, "publication fence"):
                operation()

    def test_ref_recheck_rejects_both_head_and_base_drift(self):
        from unittest.mock import patch
        adapter = stack.SingleExtractionAdapter("/unused", "example/repo", "test")
        plan = {"remote_snapshot": [{"headRefName": "feature/104", "headRefOid": "a" * 40,
                                    "baseRefName": "main", "baseRefOid": "0" * 40}]}
        for head, base in (("a" * 40, "0" * 40), ("b" * 40, "0" * 40), ("a" * 40, "c" * 40)):
            tips = {"feature/104": head, "main": base}
            with self.subTest(tips=tips), patch.object(stack, "remote_branch_head",
                                                       side_effect=lambda path, name: tips[name]):
                if head == "a" * 40 and base == "0" * 40:
                    adapter._same_refs(plan)
                else:
                    with self.assertRaisesRegex(stack.Refusal, "Remote branch changed"):
                        adapter._same_refs(plan)

    def test_merge_tree_mismatch_stops_before_survivor_repair(self):
        from unittest.mock import patch
        adapter = stack.SingleExtractionAdapter("/unused", "example/repo", "test")
        adapter.selected = {"baseRefName": "main", "baseRefOid": "0" * 40, "headRefOid": "a" * 40}
        adapter.merge_sha = "b" * 40
        with patch.object(stack, "fetch_exact") as fetch, patch.object(
            stack, "git_at", side_effect=["tree-one", "tree-two"]
        ), patch.object(stack, "remote_branch_head") as remote:
            with self.assertRaisesRegex(stack.Refusal, "Merged result tree differs"):
                adapter.repair_and_retarget({"repairs": [], "merge_method": "squash"}, authorized=True)
            fetch.assert_called_once_with("/unused", "main", "b" * 40)
            remote.assert_not_called()


class CliExecutionTests(unittest.TestCase):
    def make_snapshot(self):
        branches = []
        inventory = []
        base, base_sha = "main", "0" * 40
        for number in (101, 102):
            name, head = f"feature/{number}", str(number - 100) * 40
            remote = {"number": number, "headRefName": name, "baseRefName": base,
                      "headRefOid": head, "baseRefOid": base_sha,
                      "state": "OPEN", "reviewDecision": "APPROVED", "mergeStateStatus": "CLEAN",
                      "mergeable": "MERGEABLE", "author": fixture_user("author"), "labels": [],
                      "reviews": [{"id": number, "user": fixture_user("reviewer"), "state": "APPROVED",
                                   "commit_id": head, "author_association": "MEMBER"}],
                      "statusCheckRollup": [{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS"}]}
            fixture_contributors(remote)
            branches.append({"name": name, "base": base, "pr": {"number": number, "state": "OPEN"},
                             "remote": remote})
            inventory.append(inventory_entry(number, name, base))
            base, base_sha = name, head
        repo = {"defaultBranchRef": {"name": "main"}, "nameWithOwner": "example/repo",
                "worktrees": "", "worktree_status": "", "open_prs": inventory,
                "branch_ref_snapshot": {"main": "0" * 40, "feature/101": "1" * 40, "feature/102": "2" * 40},
                "stale_bases": []}
        return {"number": 42, "trunk": "main", "branches": branches}, repo

    def invoke(self, args, snapshot_error=None, execution_error=None, failed_check=False, actions=False, fenced=True,
               stale_bases=()):
        import contextlib
        import io
        import json
        from unittest.mock import patch
        supplied = self.make_snapshot()
        supplied[1]["stale_bases"] = list(stale_bases)
        if failed_check:
            supplied[0]["branches"][0]["remote"]["statusCheckRollup"] = [{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "FAILURE"}]
        output, errors = io.StringIO(), io.StringIO()
        with patch.object(stack, "snapshot", return_value=supplied, side_effect=snapshot_error), patch.object(
            stack, "inspect_constraints", side_effect=lambda repo, result, method, **kwargs:
            dict(result, merge_method=method)
        ), patch.object(stack, "command", return_value="/tmp/repo"), patch.object(
            stack, "make_receipt_path", return_value=(pathlib.Path("/tmp/receipt.json"), "test-id")
        ), patch.object(stack, "execute_plan", return_value={"merged": [101], "state": "complete"},
                       side_effect=execution_error) as execute, patch.object(
            stack.sys, "argv", ["stack.py", *args]
        ), patch.dict(stack.os.environ, {"GITHUB_ACTIONS": "true" if actions else "false"}), patch.object(
            stack.sys.stdin, "isatty", return_value=False), contextlib.redirect_stdout(
            output
        ), contextlib.redirect_stderr(errors):
            code = stack.main(fence=FixtureFence() if fenced else None)
        return code, output.getvalue(), errors.getvalue(), execute.call_count

    def test_dry_run_never_executes_and_emits_json(self):
        import json
        code, output, _, count = self.invoke(["merge", "--only", "101", "--plan=json"])
        self.assertEqual(code, 0)
        self.assertEqual(count, 0)
        self.assertEqual(json.loads(output)["selected"], [101])

    def test_noninteractive_authorization_and_repair_gate(self):
        code, _, _, count = self.invoke(["merge", "--only", "101", "--repair-branches"])
        self.assertEqual(code, 4)
        self.assertEqual(count, 0)
        code, _, _, count = self.invoke(["merge", "--only", "101", "--yes"])
        self.assertEqual(code, 4)
        self.assertEqual(count, 0)

    def test_explicit_cli_execution_returns_receipt(self):
        import json
        code, output, _, count = self.invoke(["merge", "--only", "101", "--yes",
                                              "--repair-branches", "--format=json"])
        self.assertEqual(code, 0)
        self.assertEqual(count, 1)
        self.assertEqual(json.loads(output)["merged"], [101])

    def test_exit_codes_and_json_preflight_failure(self):
        import json
        tests = [
            (["merge", "--only", "101", "--plan=json"], {"failed_check": True}, 1),
            (["merge", "--only", "999", "--plan=json"], {}, 2),
            (["merge", "--only", "101", "--plan=json"],
             {"snapshot_error": stack.MissingPrerequisite("gh unavailable")}, 3),
            (["merge", "--only", "101", "--format=json"], {}, 4),
        ]
        for args, options, expected in tests:
            with self.subTest(exit_code=expected):
                code, output, errors, count = self.invoke(args, actions=True, **options)
                self.assertEqual(code, expected)
                payload = json.loads(output)
                self.assertEqual(payload["schema_version"], 1)
                self.assertEqual(payload["exit_code"], expected)
                self.assertEqual(count, 0)
                self.assertIn("::error::", errors)

    def test_stale_base_keeps_the_verify_plan_and_blocks_merge(self):
        import json
        stale = "PR #101: main has moved"
        code, output, _, _ = self.invoke(["verify", "--format=json"], stale_bases=[stale])
        payload = json.loads(output)
        self.assertEqual((code, payload["exit_code"], payload["refusals"]), (4, 4, [stale]))
        self.assertEqual([e["number"] for e in payload["before"]], [101, 102])
        code, output, _, _ = self.invoke(["verify"], stale_bases=[stale])
        self.assertEqual(code, 4)
        self.assertIn("Refusal: " + stale, output)
        code, _, _, count = self.invoke(["merge", "--only", "101", "--yes", "--repair-branches"], stale_bases=[stale])
        self.assertEqual((code, count), (4, 0))

    def test_json_interruption_has_receipt_path(self):
        import json
        code, output, errors, count = self.invoke(
            ["merge", "--only", "101", "--yes", "--repair-branches", "--format=json"],
            execution_error=stack.Refusal("simulated interrupted operation"), actions=True)
        self.assertEqual(code, 1)
        self.assertEqual(count, 1)
        payload = json.loads(output)
        self.assertEqual(payload["receipt"], "/tmp/receipt.json")
        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(payload["exit_code"], 1)
        self.assertIn("::error::", errors)

    def test_quiet_success_and_annotation_escaping(self):
        import contextlib
        import io
        from unittest.mock import patch
        code, output, errors, count = self.invoke(
            ["merge", "--only", "101", "--yes", "--repair-branches", "--quiet"])
        self.assertEqual((code, output, errors, count), (0, "", "", 1))
        out = io.StringIO()
        with patch.dict(stack.os.environ, {"GITHUB_ACTIONS": "true"}), contextlib.redirect_stderr(out):
            stack.actions_error("line%\r\n::error::injected")
        self.assertEqual(out.getvalue(), "::error::line%25%0D%0A::error::injected\n")

    def test_missing_executable_is_prerequisite_failure(self):
        from unittest.mock import patch
        with patch.object(stack.subprocess, "run", side_effect=FileNotFoundError):
            with self.assertRaises(stack.MissingPrerequisite):
                stack.command("gh", "auth", "status")
            with self.assertRaises(stack.MissingPrerequisite):
                stack.git_at("/tmp/repo", "status")

    def test_unfenced_cli_refuses_before_execution(self):
        import json
        code, output, _, count = self.invoke(
            ["merge", "--only", "101", "--yes", "--repair-branches", "--format=json"], fenced=False)
        self.assertEqual((code, count), (4, 0))
        self.assertIn("publication fence", json.loads(output)["error"])
        self.assertIsNone(json.loads(output)["receipt"])

    def test_invalid_cli_argument_json_envelope(self):
        import json
        code, output, errors, count = self.invoke(["merge", "--only", "abc", "--format=json"], actions=True)
        self.assertEqual((code, count), (2, 0))
        self.assertEqual(json.loads(output)["exit_code"], 2)
        self.assertIn("::error::", errors)


class ReviewRegressionTests(unittest.TestCase):
    def test_all_push_destinations_are_checked(self):
        with tempfile.TemporaryDirectory() as directory:
            stack.git_at(directory, "init")
            expected = "https://github.com/example/repo.git"
            stack.git_at(directory, "remote", "add", "origin", expected)
            stack.git_at(directory, "remote", "set-url", "--add", "--push", "origin", "git@github.com:example/repo.git")
            stack.check_origin(directory, "example/repo")
            stack.git_at(directory, "remote", "set-url", "--add", "--push", "origin", "https://github.com/other/repo.git")
            with self.assertRaisesRegex(stack.Refusal, "destination outside"):
                stack.check_origin(directory, "example/repo")

    def test_unknown_stage_merge_and_push_intent_are_visible_in_parent(self):
        import json
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory) / "receipt.json"
            plan = {"repository": "example/repo", "selected": [104],
                    "default_branch": "main", "before": [{"number": 105, "branch": "feature/105"}]}
            child = {"schema_version": 1, "state": "interrupted", "merged": [], "pending": [104],
                     "plan": plan, "events": [
                         {"event": "merge_intent", "number": 104},
                         {"event": "backup_created", "number": 105, "ref": "refs/howdy/backups/run/105"},
                         {"event": "repair_push_intent", "number": 105, "head": "b" * 40}]}
            stack.save_receipt(root.with_name("receipt.stage-001.json"), child)
            parent = {"schema_version": 1, "operation": "stack.staged_merge", "state": "interrupted",
                      "plan": plan, "merged": [], "pending": [104], "stages": [{"number": 104, "state": "interrupted"}]}
            result = stack.recovery_plan(parent, root)
            self.assertEqual(result["unconfirmed_merge_intents"], [104])
            self.assertEqual(result["unknown_stage_outcomes"], [104])
            self.assertEqual(result["restore_candidates"][0]["outcome"], "unknown")
            candidate = result["restore_candidates"][0]
            self.assertEqual(candidate["expected_remote_head"], "b" * 40)
            self.assertEqual(candidate["repository"], "example/repo")
            self.assertIsNone(candidate["expected_backup_head"])
            self.assertIsNone(candidate["command"])
            self.assertEqual(result["stage_evidence"][0]["restore_candidates"], [candidate])
            self.assertFalse(any("--resume" in cmd for cmd in result["recovery_candidates"]))
            self.assertEqual(result["stage_evidence"][0]["unconfirmed_merge_intents"], [104])
            self.assertEqual(json.loads(root.with_name("receipt.stage-001.json").read_text()), child)

    def test_receipt_write_failure_preserves_transaction_interruption(self):
        from unittest.mock import patch
        class Adapter:
            def validate(self, plan):
                pass
            def backup(self, plan):
                raise stack.Refusal("fixture interrupted")
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "receipt.json"
            original = stack.save_receipt
            def save(path, receipt, create=False):
                if receipt["state"] == "interrupted":
                    raise OSError("fixture disk failure")
                return original(path, receipt, create)
            with patch.object(stack, "save_receipt", side_effect=save):
                with self.assertRaisesRegex(stack.Interrupted, "receipt persistence failed") as ctx:
                    stack.run_transaction({"merge_order": [104], "repairs": []}, Adapter(), path, authorized=True)
            self.assertEqual(ctx.exception.exit_code, 1)
            self.assertTrue(ctx.exception.journal_failed)


class InventorySafetyTests(unittest.TestCase):
    def setUp(self):
        self.entries = [{"number": 101, "branch": "feature/101", "base": "main"},
                        {"number": 102, "branch": "feature/102", "base": "feature/101"}]
        self.open = [inventory_entry(101, "feature/101", "main"),
                     inventory_entry(102, "feature/102", "feature/101")]

    def test_shared_head_and_out_of_stack_dependent_refuse(self):
        stack.validate_open_pr_inventory("example/repo", self.entries, self.open)
        for candidate in (inventory_entry(200, "feature/102", "main"),
                          inventory_entry(200, "outside", "feature/101", "fork/repo"),
                          inventory_entry(200, "feature/102", "main", None),
                          inventory_entry(200, "main", "release")):
            with self.subTest(candidate=candidate):
                with self.assertRaises(stack.InvalidConfiguration):
                    stack.validate_open_pr_inventory("example/repo", self.entries, self.open + [candidate])
        # An unrelated fork with the same head name is not the same branch.
        stack.validate_open_pr_inventory("example/repo", self.entries,
                                         self.open + [inventory_entry(200, "feature/102", "main", "fork/repo")])

    def test_missing_and_changed_inventory_identity_fails_closed(self):
        for changed in (dict(self.open[0], headRefName="other"),
                        dict(self.open[0], headRepository="fork/repo"),
                        {"number": 101, "baseRefName": "main"}):
            with self.assertRaises(stack.InvalidConfiguration):
                stack.validate_open_pr_inventory("example/repo", self.entries, [changed, self.open[1]])
