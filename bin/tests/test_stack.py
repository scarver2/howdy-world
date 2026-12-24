#!/usr/bin/env python3
# bin/tests/test_stack.py
import importlib.util
import pathlib
import unittest

spec = importlib.util.spec_from_file_location("stack", pathlib.Path(__file__).parents[1] / "stack.py")
stack = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stack)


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
                      headRefOid="a" * 40, baseRefOid="b" * 40, state="OPEN")
        stack.validate_remote(remote, "feature/104", "feature/103")
        for change in ({"headRefOid": "abc"}, {"baseRefName": "main"},
                       {"isCrossRepository": True}, {"state": "CLOSED"}):
            with self.assertRaises(stack.Refusal):
                stack.validate_remote(dict(remote, **change), "feature/104", "feature/103")

    def test_merge_gate_rejects_stale_and_unapproved(self):
        remote = dict(headRefOid="a" * 40, baseRefOid="b" * 40, state="OPEN",
                      reviewDecision="APPROVED", mergeStateStatus="CLEAN",
                      mergeable="MERGEABLE", statusCheckRollup=[{"conclusion": "SUCCESS"}])
        stack.validate_merge_gate(remote, "a" * 40, "b" * 40)
        for change in ({"headRefOid": "c" * 40}, {"baseRefOid": "c" * 40},
                       {"isDraft": True}, {"reviewDecision": "REVIEW_REQUIRED"},
                       {"statusCheckRollup": []}, {"statusCheckRollup": [{"state": "PENDING"}]}):
            with self.assertRaises(stack.Refusal):
                stack.validate_merge_gate(dict(remote, **change), "a" * 40, "b" * 40)
