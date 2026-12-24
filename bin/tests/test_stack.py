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
