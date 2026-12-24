#!/usr/bin/env python3
# bin/tests/test_stack.py
import importlib.util
import pathlib
import subprocess
import tempfile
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

class PatchTests(unittest.TestCase):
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
