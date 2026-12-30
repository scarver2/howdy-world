#!/usr/bin/env python3
# bin/tests/test_stack.py
"""Tests for the read-only stack planner. No test contacts GitHub."""
import ast
import contextlib
import io
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import unquote

BIN = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BIN))
sys.dont_write_bytecode = True
import stack  # noqa: E402

REPO = "example/repo"
T0, T1, T2 = (f"2026-12-26T12:0{n}:00Z" for n in range(3))


def sha(n):
    return f"{n:040x}"


def user(login):
    return {"login": login, "id": f"id-{login}"}


def review(login, state="APPROVED", head=None, at=T1, trust="MEMBER"):
    return {"state": state, "authorAssociation": trust, "submittedAt": at,
            "commit": {"oid": head}, "author": user(login) if login else None}


def commit(oid, *authors, committer=None, email="dev@example.com", signed=None):
    return {"commit": {"oid": oid, "authors": {"totalCount": len(authors),
                                               "nodes": [{"user": a} for a in authors]},
                       "committer": {"email": email, "user": committer},
                       "signature": None if signed is None else
                       {"isValid": signed, "wasSignedByGitHub": signed}}}


def check(name, conclusion="SUCCESS", status="COMPLETED"):
    return {"__typename": "CheckRun", "name": name, "status": status, "conclusion": conclusion}


class FakeGitHub:
    """Answers the planner's reads for a stack of PRs 101, 102, ... on main."""

    def __init__(self, layers=3):
        self.calls = []
        self.page_size = 100
        self.when = None  # (path, change): call change once, after that path is first read.
        self.settings = {"nameWithOwner": REPO, "defaultBranchRef": {"name": "main"},
                         "deleteBranchOnMerge": False, "mergeCommitAllowed": True,
                         "squashMergeAllowed": True, "rebaseMergeAllowed": True}
        self.current = {"number": 101, "url": f"https://github.com/{REPO}/pull/101"}
        self.memberships = [42]
        self.protected, self.classic, self.rules = set(), set(), {}
        self.prs, self.reviews, self.commits, self.checks = {}, {}, {}, {}
        base, base_sha = "main", sha(100)
        for number in range(101, 101 + layers):
            head = sha(number)
            self.prs[number] = {
                "number": number, "headRefOid": head, "baseRefOid": base_sha,
                "headRefName": f"feature/{number}", "baseRefName": base, "state": "OPEN",
                "isDraft": False, "isCrossRepository": False, "title": "Add endpoint",
                "body": "PRIVATE BODY", "reviewDecision": None, "mergeStateStatus": "CLEAN",
                "mergeable": "MERGEABLE", "author": user("author"),
                "headRef": {"target": {"oid": head}},
                "baseRef": {"target": {"oid": base_sha}, "refUpdateRule": None},
                "labels": {"nodes": []}, "mergeQueueEntry": None, "autoMergeRequest": None}
            self.reviews[number] = [review("reviewer", head=head)]
            self.commits[number] = [commit(head, user("author"), committer=user("author"))]
            self.checks[number] = [check("ci")]
            base, base_sha = f"feature/{number}", head
        self.native = {"number": 42, "open": True, "base": {"ref": "main"}, "pull_requests": [
            {"number": n, "head": {"ref": p["headRefName"], "sha": p["headRefOid"]},
             "base": {"ref": p["baseRefName"], "sha": p["baseRefOid"]}}
            for n, p in self.prs.items()]}
        self.open_prs = [{"number": n, "head": p["headRefName"], "base": p["baseRefName"],
                          "head_repo": REPO} for n, p in self.prs.items()]

    def page(self, rows, args):
        start = next((int(a[7:]) for a in args if a.startswith("cursor=")), 0)
        end = start + self.page_size
        return {"totalCount": len(rows), "nodes": rows[start:end],
                "pageInfo": {"hasNextPage": end < len(rows), "endCursor": str(end)}}

    def graphql(self, args):
        query = next(a for a in args if a.startswith("query="))
        number = int(next(a for a in args if a.startswith("number="))[7:])
        pr = dict(self.prs[number])
        if "reviews(" in query:
            pr["reviews"] = self.page(self.reviews[number], args)
        elif "statusCheckRollup" in query:
            rows = self.checks[number]
            pr["commits"] = {"nodes": [{"commit": {
                "oid": pr["headRefOid"], "statusCheckRollup":
                {"contexts": self.page(rows, args)} if rows else None}}]}
        elif "commits(" in query:
            pr["commits"] = self.page(self.commits[number], args)
        return {"data": {"repository": {"pullRequest": pr}}}

    def answer(self, args):
        def rows(values):
            return "\n".join(json.dumps(value) for value in values)
        if args[1:3] == ("auth", "status"):
            return ""
        if args[1:3] == ("repo", "view"):
            return json.dumps(self.settings)
        if args[1:3] == ("pr", "view"):
            return json.dumps(self.current)
        if args[1:3] == ("api", "graphql"):
            return json.dumps(self.graphql(args))
        path = args[-1]
        if "/stacks?" in path:
            return rows(self.memberships)
        if "/stacks/" in path:
            return json.dumps(self.native)
        if "/pulls?" in path:
            return rows(self.open_prs)
        if "/rules/branches/" in path:
            branch = unquote(path.split("/rules/branches/")[1].split("?")[0])
            return rows(rule if isinstance(rule, dict) else {"type": rule}
                        for rule in self.rules.get(branch, []))
        if "/branches/" in path:
            branch = unquote(path.split("/branches/")[1])
            return json.dumps({"name": branch, "protected": branch in self.protected,
                               "classic": branch in self.classic})
        raise AssertionError(f"Unexpected call {args}")

    def run(self, args, **_):
        self.calls.append(args)
        assert len(self.calls) < 500, "endless paging"
        result = SimpleNamespace(returncode=0, stdout=self.answer(args))
        if self.when and args[-1].split("?")[0].endswith(self.when[0]):
            change, self.when = self.when[1], None
            change()
        return result


def is_read(args):
    """The complete list of external calls the planner may make."""
    if args in (("gh", "auth", "status", "--hostname", "github.com"),
                ("gh", "pr", "view", "--json", "number,url")):
        return True
    if args[:4] == ("gh", "repo", "view", "--json") and len(args) == 5:
        return True
    if args[:3] == ("gh", "api", "graphql"):
        flags, values = args[3::2], args[4::2]
        return (set(flags) <= {"-f", "-F"} and len(flags) == len(values)
                and all(re.match(r"(query=query\(|owner=|name=|number=|cursor=)", v) for v in values)
                and not any("mutation" in v for v in values))
    if args[:2] == ("gh", "api"):
        options, path = list(args[2:-1]), args[-1]
        while options:
            if options[0] == "--paginate":
                options = options[1:]
            elif options[0] in ("-H", "--jq") and len(options) > 1:
                options = options[2:]
            else:
                return False
        return path.startswith(f"repos/{REPO}/")
    return False


class PlannerCase(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()

    def invoke(self, *args, actions="false"):
        self.gh.calls = []
        out, err = io.StringIO(), io.StringIO()
        with patch.object(stack.subprocess, "run", self.gh.run), \
                patch.dict(os.environ, {"GITHUB_ACTIONS": actions}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = stack.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def plan(self, *args):
        code, out, _ = self.invoke("merge", *(args or ("--only", "101")), "--plan=json")
        result = json.loads(out)
        self.assertEqual(result["exit_code"], code)
        return result

    def assert_blocked(self, text, *args, code=4):
        result = self.plan(*args)
        self.assertEqual(result["exit_code"], code, result)
        self.assertEqual(len(result["before"]), len(self.gh.prs))
        self.assertRegex("\n".join(result["blockers"] + result["check_failures"]), text)

    def assert_refused(self, text, *args, code=4):
        result = self.plan(*args)
        self.assertEqual(result.get("exit_code"), code, result)
        self.assertRegex(result["error"], text)
        self.assertNotIn("before", result)


class ReadOnlyTests(PlannerCase):
    def test_every_command_makes_only_allowed_reads(self):
        """Run the shipped command with recording gh and git executables."""
        commands = [["verify"], ["verify", "--stack-number", "42", "--format=json"],
                    ["merge", "--only", "101", "103", "--dry-run"],
                    ["merge", "--through", "102", "--plan=json", "--merge-method", "rebase"],
                    ["merge", "--from", "102", "--to", "103", "--dry-run", "--quiet"],
                    ["merge"], ["merge", "--only", "101"], ["merge", "--only", "101", "--yes"],
                    ["merge", "--only", "101", "--dry-run", "--repair-branches"],
                    ["recover", "receipt.json", "--relink", "--yes"], ["--help"]]
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            log, tools, work = root / "calls", root / "tools", root / "work"
            tools.mkdir()
            work.mkdir()
            # The fake command must also work in paths containing shell metacharacters.
            python = root / "python's executable"
            python.symlink_to(pathlib.Path(sys.executable).resolve())
            test_file = root / "test's launcher.py"
            test_file.symlink_to(pathlib.Path(__file__).resolve())
            for name in ("gh", "git"):
                tool = tools / name
                tool.write_text(f"#!/bin/sh\nexec {shlex.quote(str(python))} "
                                f"{shlex.quote(str(test_file))} --fake {name} \"$@\"\n")
                tool.chmod(0o755)
            env = dict(os.environ, PATH=f"{tools}{os.pathsep}{os.environ['PATH']}",
                       FAKE_CALLS=str(log), PYTHONDONTWRITEBYTECODE="1")
            for args in commands:
                with self.subTest(args=args):
                    log.write_text("")
                    result = subprocess.run(["bash", str(BIN / "github"), "stack", *args], cwd=work,
                                            env=env, capture_output=True, text=True, check=False)
                    human = args[-1] != "rebase" and "--format=json" not in args and "--quiet" not in args
                    self.assertEqual(result.stdout.startswith("Howdy World CLI\n"), human)
                    self.assertEqual(result.stdout.count("Howdy World CLI"), int(human))
                    if args[-1] == "rebase" or "--format=json" in args:
                        json.loads(result.stdout)
                    if "--quiet" in args:
                        self.assertEqual(result.stdout, "")
                    calls = [tuple(json.loads(line)) for line in log.read_text().splitlines()]
                    self.assertEqual([c for c in calls if not is_read(c)], [])
                    planned = args[0] == "verify" or args[-1] in ("--dry-run", "--quiet", "rebase")
                    self.assertEqual(bool(calls), planned)
                    self.assertEqual(result.returncode, 0 if planned or args == ["--help"]
                                     else 4 if args == ["merge", "--only", "101"] else 2, result.stderr)
            self.assertEqual(list(work.iterdir()), [])

    def test_source_has_one_way_out_and_never_opens_a_file(self):
        tree = ast.parse((BIN / "stack.py").read_text(encoding="utf-8"))
        imports = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                   for alias in node.names}
        imports |= {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        self.assertEqual(imports, {"argparse", "json", "os", "re", "subprocess", "sys", "urllib.parse"})
        used = [f"{node.value.id}.{node.attr}" for node in ast.walk(tree)
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id in ("os", "subprocess")]
        self.assertEqual(sorted(used), ["os.environ", "subprocess.run"])
        names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        self.assertFalse(names & {"open", "exec", "eval", "__import__"})

    def test_allowlist_rejects_writes(self):
        for args in (("git", "push"), ("gh", "pr", "merge", "101"), ("gh", "pr", "view", "--web"),
                     ("gh", "api", "--method", "PUT", f"repos/{REPO}/pulls/101/merge"),
                     ("gh", "api", "-f", "base=main", f"repos/{REPO}/pulls/101"),
                     ("gh", "api", "graphql", "-f", "query=mutation { x }")):
            self.assertFalse(is_read(args), args)

    def test_merge_without_a_plan_option_refuses_before_any_call(self):
        code, out, err = self.invoke("merge", "--only", "101")
        self.assertEqual((code, out, self.gh.calls), (4, "", []))
        self.assertIn("cannot merge", err)
        code, out, _ = self.invoke("merge", "--only", "101", "--format=json")
        self.assertEqual((code, json.loads(out)["exit_code"], self.gh.calls), (4, 4, []))


class SelectionTests(PlannerCase):
    def test_selections_run_bottom_up(self):
        self.gh = FakeGitHub(5)
        for args, expected in ((("--only", "105", "102"), [102, 105]), (("--through", "103"), [101, 102, 103]),
                               (("--from", "102", "--to", "104"), [102, 103, 104])):
            with self.subTest(args=args):
                self.assertEqual(self.plan(*args)["selected"], expected)

    def test_interior_selection(self):
        self.gh = FakeGitHub(5)
        result = self.plan("--only", "103")
        self.assertEqual(result["stages"][0]["configured_base"], "feature/102")
        self.assertEqual(result["retarget"], [{"number": 104, "base": "feature/102"}])
        self.assertEqual(result["repairs"], [104, 105])
        self.assertEqual([(e["number"], e["base"]) for e in result["after"]],
                         [(101, "main"), (102, "feature/101"), (104, "feature/102"), (105, "feature/104")])

    def test_later_stages_use_the_collapsed_chain(self):
        result = self.plan("--only", "101", "102")
        self.assertEqual([(s["number"], s["configured_base"]) for s in result["stages"]],
                         [(101, "main"), (102, "main")])
        self.assertEqual(result["repairs"], [102, 103])
        self.assertEqual(self.plan("--through", "103")["after"], [])

    def test_invalid_selections(self):
        for args in (("--only", "999"), ("--only", "101", "101"), ("--from", "103", "--to", "101"),
                     ("--from", "101"), ("--only", "101", "--to", "102"), ("--only", "x")):
            with self.subTest(args=args):
                self.gh.memberships = [42]
                self.assert_refused(".", *args, code=2)


class RefusalTests(PlannerCase):
    """An ambiguous, stale or inconsistent stack never produces a plan."""

    def test_stack_must_be_unique_open_and_contain_the_anchor(self):
        self.gh.memberships = []
        self.assert_refused("not in a native stack")
        self.gh.memberships = [42, 43]
        self.assert_refused("more than one", code=2)
        self.gh.memberships = [42]
        self.gh.native["open"] = False
        self.assert_refused("closed")
        self.gh.native.update(open=True, number=43)
        self.assert_refused("not the one requested")
        self.gh = FakeGitHub()
        self.assert_refused("not in stack #42", "--only", "999", "--stack-number", "42", code=2)

    def test_chain_must_be_linear_and_unique(self):
        def set_base(rows):
            rows[2]["base"]["ref"] = "main"

        def repeat(rows):
            rows.append(rows[0])

        def restack(rows):
            rows[2]["base"]["sha"] = sha(1)
        for change, text, code in ((set_base, "not based on", 2), (repeat, "repeats", 2),
                                   (list.clear, "empty", 2), (restack, "restack", 4)):
            with self.subTest(text=text):
                self.gh = FakeGitHub()
                change(self.gh.native["pull_requests"])
                self.assert_refused(text, code=code)
        self.gh = FakeGitHub()
        self.gh.settings["defaultBranchRef"]["name"] = "trunk"
        self.assert_refused("not the default branch", code=2)

    def test_each_pr_must_match_the_stack_and_its_branches(self):
        for change, text, code in (
                ({"isCrossRepository": True}, "another repository", 2),
                ({"isCrossRepository": None}, "another repository", 2),
                ({"state": "MERGED"}, "not open", 4), ({"headRefOid": sha(1)}, "differs", 4),
                ({"baseRefOid": sha(1)}, "differs", 4), ({"baseRefName": "main"}, "differs", 4),
                ({"headRef": None}, "feature/102 no longer exists", 4),
                ({"headRef": {"target": {"oid": sha(1)}}}, "feature/102 moved", 4),
                ({"baseRef": {"target": {"oid": sha(1)}}}, "feature/101 moved", 4)):
            with self.subTest(change=change):
                self.gh = FakeGitHub()
                self.gh.prs[102].update(change)
                self.assert_refused(text, code=code)

    def test_open_prs_outside_the_stack(self):
        def other(head, base, head_repo=REPO):
            return {"number": 200, "head": head, "base": base, "head_repo": head_repo}
        for pr in (other("outside", "feature/101", "fork/repo"), other("feature/102", "main"),
                   other("feature/102", "main", None), other("main", "release")):
            with self.subTest(pr=pr):
                self.gh = FakeGitHub()
                self.gh.open_prs.append(pr)
                self.assert_refused("outside the stack", code=2)
        self.gh = FakeGitHub()
        self.gh.open_prs.append(other("feature/102", "main", "fork/repo"))
        self.assertEqual(self.plan()["exit_code"], 0)
        self.gh.open_prs[1]["base"] = "main"
        self.assert_refused("changed while")
        self.gh = FakeGitHub()
        self.gh.open_prs.pop()
        self.assert_refused("missing from the open PRs")

    def test_lists_must_be_complete_and_belong_to_one_head(self):
        self.gh.page_size = 1
        self.gh.checks[101] = [check(name) for name in "abc"]
        self.assertEqual(len(self.plan()["pull_requests"][0]["checks"]), 3)
        original = self.gh.graphql

        def altered(change):
            def graphql(args):
                result = original(args)
                pr = result["data"]["repository"]["pullRequest"]
                if any("statusCheckRollup" in a for a in args):
                    change(pr, pr["commits"]["nodes"][0]["commit"],
                           any(a.startswith("cursor=") for a in args))
                return result
            return graphql

        def head(pr, node, later):
            pr["headRefOid"] = sha(1)

        def wrong_commit(pr, node, later):
            node["oid"] = sha(1)

        def count(pr, node, later):
            node["statusCheckRollup"]["contexts"]["totalCount"] += later

        def short(pr, node, later):
            node["statusCheckRollup"]["contexts"]["pageInfo"]["hasNextPage"] = False

        def cursor(pr, node, later):
            node["statusCheckRollup"]["contexts"]["pageInfo"]["endCursor"] = None
        for change, text in ((head, "changed while"), (wrong_commit, "another commit"),
                             (count, "changed while"), (short, "incomplete list"),
                             (cursor, "incomplete list")):
            with self.subTest(change=change.__name__):
                self.gh.graphql = altered(change)
                self.assert_refused(text)

    def change_during(self, path, change, *args):
        """Plan once with nothing changing, then with a change right after path is first read."""
        self.gh = FakeGitHub()
        self.assertEqual(self.plan(*args)["exit_code"], 0)
        self.gh.when = (path, lambda: change(self.gh))
        result = self.plan(*args)
        self.assertIsNone(self.gh.when, "the change never happened")
        return result

    def test_a_change_during_the_first_read_refuses_the_plan(self):
        def pr(number, **change):
            return lambda gh: gh.prs[number].update(change)

        def outside(gh):
            gh.open_prs.append({"number": 200, "head": "new", "base": "feature/101", "head_repo": REPO})

        def request_changes(gh):
            gh.reviews[101].append(review("reviewer", "CHANGES_REQUESTED", sha(101), T2))

        def restart_check(gh):
            gh.checks[101] = [check("ci", None, "IN_PROGRESS")]

        def regroup(gh):
            gh.native["pull_requests"].pop()

        def restack(gh):
            gh.prs[103].update(headRefOid=sha(1), headRef={"target": {"oid": sha(1)}})
            gh.native["pull_requests"][2]["head"]["sha"] = sha(1)
        first, last = "/branches/main", "/rules/branches/feature%2F103"
        for name, path, change in (
                ("hold on an unselected layer", first, pr(102, body="HOLD: do not merge")),
                ("outside PR on a stack branch", first, outside),
                ("later change request", first, request_changes),
                ("check running again", first, restart_check),
                ("draft", first, pr(101, isDraft=True)), ("title hold", first, pr(101, title="HOLD: wait")),
                ("label hold", first, pr(101, labels={"nodes": [{"name": "hold"}]})),
                ("queue", first, pr(101, mergeQueueEntry={"id": "q"})),
                ("unselected queue", first, pr(103, mergeQueueEntry={"id": "q"})),
                ("unselected auto-merge", first, pr(102, autoMergeRequest={"enabledAt": T0})),
                ("auto-merge", first, pr(101, autoMergeRequest={"enabledAt": T0})),
                ("mergeable", first, pr(101, mergeable="CONFLICTING")),
                ("merge state", first, pr(101, mergeStateStatus="BLOCKED")),
                ("decision", first, pr(101, reviewDecision="CHANGES_REQUESTED")),
                ("trunk moved", first, pr(101, baseRef={"target": {"oid": sha(1)}, "refUpdateRule": None})),
                ("merge method off", last, lambda gh: gh.settings.update(squashMergeAllowed=False)),
                ("branch deletion on", last, lambda gh: gh.settings.update(deleteBranchOnMerge=True)),
                ("default branch", last, lambda gh: gh.settings.update(defaultBranchRef={"name": "next"})),
                ("trunk protected", last, lambda gh: gh.protected.add("main")),
                ("new trunk rule", last, lambda gh: gh.rules.update(main=["merge_queue"])),
                ("new layer rule", last, lambda gh: gh.rules.update({"feature/103": ["update"]})),
                ("stack closed", last, lambda gh: gh.native.update(open=False)),
                ("stack replaced", last, lambda gh: gh.memberships.append(43)),
                ("layer removed", last, regroup), ("layer pushed", last, restack)):
            with self.subTest(change=name):
                result = self.change_during(path, change)
                self.assertEqual(result["exit_code"], 4, result)
                self.assertRegex(result["error"], "^(Changed while|The second read failed)")
                self.assertNotIn("before", result)

    def test_an_irrelevant_change_does_not_refuse_the_plan(self):
        def reorder(gh):
            for rows in (gh.checks[101], gh.open_prs, gh.rules["feature/102"]):
                rows.reverse()

        def unrelated(gh):
            gh.prs[101].update(title="Add another endpoint", body="More", labels={"nodes": [{"name": "ruby"}]},
                               reviewDecision="APPROVED")
            gh.prs[102].update(isDraft=True, mergeable="UNKNOWN", mergeStateStatus="UNSTABLE",
                               reviewDecision="REVIEW_REQUIRED")
            gh.checks[102] = [check("ci", "FAILURE")]
            gh.open_prs.append({"number": 200, "head": "new", "base": "main", "head_repo": REPO})
            gh.settings["rebaseMergeAllowed"] = False
        self.assertEqual(self.change_during("/branches/main", unrelated)["exit_code"], 0)
        # GitHub works out the merge state on demand; it adds nothing to a PR that is already blocked.
        self.gh = FakeGitHub()
        self.gh.prs[101].update(isDraft=True, mergeStateStatus="UNKNOWN")
        self.gh.when = ("/branches/main", lambda: self.gh.prs[101].update(mergeStateStatus="BLOCKED"))
        self.assert_blocked("draft")
        self.gh = FakeGitHub()
        self.gh.checks[101] = [check("ci"), check("lint"), check("ci", "SKIPPED")]
        self.gh.rules = {"feature/102": ["deletion", "required_signatures"]}
        self.gh.when = ("/rules/branches/feature%2F103", lambda: reorder(self.gh))
        self.assertEqual(self.plan()["exit_code"], 0)
        self.assertIsNone(self.gh.when)

    def test_verify_does_not_judge_description_nesting(self):
        self.gh.prs[101]["body"] = "- " * 65 + "Ordinary text"
        code, out, _ = self.invoke("verify")
        self.assertEqual(code, 0, out)
        self.assertNotIn("Ordinary text", out)
        result = self.plan()
        self.assertEqual(result["exit_code"], 4)
        self.assertIn("list nesting", result["error"])

    def test_verify_is_also_read_twice(self):
        def verify(path, change):
            self.gh = FakeGitHub()
            self.gh.when = (path, lambda: change(self.gh))
            return self.invoke("verify")[0]
        self.assertEqual(verify("/pulls", lambda gh: gh.native["pull_requests"].pop()), 4)
        # verify does not judge holds, so a new one changes nothing.
        self.assertEqual(verify("/pulls", lambda gh: gh.prs[102].update(title="HOLD: wait")), 0)

    def test_a_failed_second_read_refuses_the_plan(self):
        for failure in (SimpleNamespace(returncode=1, stdout="secret"),
                        SimpleNamespace(returncode=0, stdout="secret")):
            def run(args, **_):
                return failure if self.gh.when is None else FakeGitHub.run(self.gh, args)
            with self.subTest(failure=failure):
                self.gh = FakeGitHub()
                self.gh.when = ("/rules/branches/feature%2F103", lambda: None)
                with patch.object(self.gh, "run", run):
                    self.assert_refused("second read failed|Unexpected response")

    def test_verify_uses_the_current_branch_of_this_repository(self):
        code, out, _ = self.invoke("verify")
        self.assertEqual(code, 0)
        self.assertIn("not approvals, checks or holds", out)
        self.assertFalse(any("reviews(" in arg for call in self.gh.calls for arg in call))
        self.gh.current["url"] = f"https://github.com/other/{REPO}-fork/pull/101"
        code, _, err = self.invoke("verify")
        self.assertEqual(code, 4)
        self.assertIn("another repository", err)

    def test_answers_must_be_about_what_was_asked(self):
        original = self.gh.answer
        for part, key, value, text in (("graphql", "number", 999, "incomplete response"),
                                       ("/branches/main", "name", "other", "protection of main"),
                                       ("/branches/main", "protected", None, "protection of main")):
            def answer(args):
                result = original(args)
                if part == args[2]:
                    result = json.loads(result)
                    result["data"]["repository"]["pullRequest"][key] = value
                elif args[-1].endswith(part):
                    result = dict(json.loads(result), **{key: value})
                return result if isinstance(result, str) else json.dumps(result)
            with self.subTest(part=part, key=key):
                self.gh.answer = answer
                self.assert_refused(text)

    def test_malformed_response_is_reported_without_its_content(self):
        for field in ("title", "body", "labels", "isDraft"):
            with self.subTest(field=field):
                self.gh = FakeGitHub()
                del self.gh.prs[101][field]
                self.assert_refused("Unexpected response")


class BlockerTests(PlannerCase):
    """What would stop a live merge is listed in a complete plan."""

    def test_clean_plan_without_a_required_review(self):
        for decision in (None, "", "APPROVED"):
            self.gh.prs[101]["reviewDecision"] = decision
            self.assertEqual(self.plan()["exit_code"], 0, decision)

    def test_review_decision(self):
        for decision in ("REVIEW_REQUIRED", "CHANGES_REQUESTED", "NEW_VALUE"):
            self.gh.prs[101]["reviewDecision"] = decision
            self.assert_blocked(f"review decision is {decision}")

    def test_pr_state(self):
        for change, text in (({"isDraft": True}, "draft"), ({"isDraft": None}, "draft"),
                             ({"mergeQueueEntry": {"id": "q"}}, "queued"),
                             ({"autoMergeRequest": {"enabledAt": T0}}, "auto-merge"),
                             ({"mergeable": "CONFLICTING"}, "mergeable=CONFLICTING"),
                             ({"mergeStateStatus": "BLOCKED"}, "merge state BLOCKED"),
                             ({"title": "HOLD: wait"}, "hold marker")):
            with self.subTest(change=change):
                self.gh = FakeGitHub()
                self.gh.prs[101].update(change)
                self.assert_blocked(text)

    def test_held_layers_count_only_when_the_merge_affects_them(self):
        self.gh.prs[103]["labels"]["nodes"] = [{"name": "on-hold"}]
        self.assert_blocked("PR #103: held")
        self.assertEqual(self.invoke("verify")[0], 0)

    def test_visible_body_holds_block_selected_and_unselected_layers(self):
        for number, blocker in ((101, "PR #101: has a hold marker"), (103, "PR #103: held")):
            for body in ("Notes\n2. ```text\n   HOLD: wait", "# - HOLD: wait", "# - [ ] HOLD: wait"):
                with self.subTest(number=number, body=body):
                    self.gh = FakeGitHub()
                    self.gh.prs[number]["body"] = body
                    self.assert_blocked(blocker)

    def test_queued_or_auto_merging_unselected_layers_block_the_whole_stack(self):
        for selected, other in ((101, 103), (103, 101)):
            for change in ({"mergeQueueEntry": {"id": "q"}},
                           {"autoMergeRequest": {"enabledAt": T0}}):
                with self.subTest(selected=selected, other=other, change=change):
                    self.gh = FakeGitHub()
                    self.gh.prs[other].update(change)
                    self.assert_blocked(f"PR #{other}: queued, or auto-merge is enabled",
                                        "--only", str(selected))
                    self.gh.prs[other]["body"] = "HOLD: wait"
                    result = self.plan("--only", str(selected))
                    self.assertIn(f"PR #{other}: held, and the merge would affect it", result["blockers"])
                    self.assertIn(f"PR #{other}: queued, or auto-merge is enabled, and the merge would affect it",
                                  result["blockers"])
                    self.assertEqual(self.invoke("verify")[0], 0)

    def test_every_problem_is_listed_at_once(self):
        self.gh.prs[101]["isDraft"] = True
        self.gh.reviews[101] = []
        self.gh.checks[101] = [check("ci", "FAILURE")]
        result = self.plan()
        self.assertEqual(result["blockers"], ["PR #101: draft", "PR #101: no independent approval of the exact head"])
        self.assertEqual(result["check_failures"], ["PR #101: check ci is FAILURE"])
        self.assertEqual(result["exit_code"], 4)

    def test_moved_trunk_keeps_the_plan(self):
        self.gh.prs[101]["baseRef"]["target"] = {"oid": sha(1)}
        self.assert_blocked("main has moved")
        code, out, _ = self.invoke("verify")
        self.assertEqual(code, 4)
        self.assertIn("#103 feature/103 -> feature/102", out)

    def test_checks(self):
        for state in ("SKIPPED", "NEUTRAL"):
            self.gh.checks[101] = [check("ci"), check("smoke", state)]
            self.assertEqual(self.plan()["exit_code"], 0, state)
            self.assertIn(f"1 of 2 checks succeeded; smoke: {state}",
                          self.invoke("merge", "--only", "101", "--dry-run")[1])
        status = {"__typename": "StatusContext", "context": "external", "state": "SUCCESS"}
        self.gh.checks[101] = [status]
        self.assertEqual(self.plan()["exit_code"], 0)
        for bad, text in ((check("ci", "FAILURE"), "ci is FAILURE"), (check("ci", "CANCELLED"), "CANCELLED"),
                          (check("ci", "TIMED_OUT"), "TIMED_OUT"), (check("ci", None, "QUEUED"), "QUEUED"),
                          (check("ci", "SUCCESS", "IN_PROGRESS"), "IN_PROGRESS"), (check("ci", None), "UNKNOWN"),
                          (dict(status, state="PENDING"), "external is PENDING"),
                          (dict(status, state="EXPECTED"), "external is EXPECTED")):
            with self.subTest(bad=bad):
                self.gh.checks[101] = [check("other"), bad]
                self.assert_blocked(text, code=1)
        self.gh.checks[101] = []
        self.assert_blocked("no checks reported", code=1)

    def test_approval_must_be_independent_trusted_current_and_undisputed(self):
        head = self.gh.prs[101]["headRefOid"]
        good = review("reviewer", head=head)
        for reviews in ([], [review("reviewer", head=sha(1))], [review("author", head=head)],
                        [review("Reviewer2", head=head, trust="CONTRIBUTOR")],
                        [review("reviewer", "COMMENTED", head)],
                        [good, review("reviewer", "DISMISSED", head, T2)],
                        [review("reviewer", "DISMISSED", head, T1), good],
                        [review("reviewer", head=sha(1), at=T1), good]):
            with self.subTest(reviews=reviews):
                self.gh.reviews[101] = reviews
                self.assert_blocked("no independent approval")
        objection = review("other", "CHANGES_REQUESTED", sha(1), T0)
        for reviews in ([good, objection], [review("reviewer", "CHANGES_REQUESTED", head, T1), good],
                        [good, objection, review("other", head=head, at=T2, trust="NONE")],
                        [good, objection, review("other", "DISMISSED", head, T2)]):
            with self.subTest(reviews=reviews):
                self.gh.reviews[101] = reviews
                self.assert_blocked("changes requested by")
        for reviews in ([good, objection, review("other", head=head, at=T2)],
                        [good, review("stranger", "CHANGES_REQUESTED", head, trust="NONE")],
                        [good, review(None, trust="NONE")]):
            with self.subTest(reviews=reviews):
                self.gh.reviews[101] = reviews
                self.assertEqual(self.plan()["exit_code"], 0)
        self.gh.reviews[101] = [good, review(None, head=head)]
        self.assert_blocked("no identifiable author")

    def test_contributors_cannot_approve(self):
        head, author = self.gh.prs[101]["headRefOid"], user("author")
        for row in (commit(head, author, user("reviewer"), committer=author),
                    commit(head, author, committer=user("reviewer")),
                    commit(head, author, committer={"login": "REVIEWER", "id": "new"}),
                    commit(head, author, committer={"login": "renamed", "id": "id-reviewer"})):
            with self.subTest(row=row):
                self.gh.commits[101] = [row]
                self.assert_blocked("no independent approval")
        self.gh.commits[101] = [commit(head, author, committer=author)]
        self.assertEqual(self.plan()["exit_code"], 0)
        self.gh.prs[101]["author"] = user("reviewer")
        self.assert_blocked("no independent approval")

    def test_github_and_dependabot_commits_need_a_valid_signature(self):
        head, bot = self.gh.prs[101]["headRefOid"], user("dependabot[bot]")
        self.gh.prs[101]["author"] = user("dependabot")
        half_signed = [commit(head, bot, email="noreply@github.com", signed=True) for _ in range(2)]
        self.gh.commits[101] = [half_signed[0]]
        self.assertEqual(self.plan()["exit_code"], 0)
        half_signed[0]["commit"]["signature"] = {"isValid": True, "wasSignedByGitHub": False}
        half_signed[1]["commit"]["signature"] = {"isValid": False, "wasSignedByGitHub": True}
        for row in (*half_signed, commit(head, bot, email="noreply@github.com"),
                    commit(head, bot, email="noreply@github.com", signed=False),
                    commit(head, bot, committer=user("dev")),
                    commit(head, bot, email="other@example.com", signed=True),
                    commit(head, user("dev"), email="noreply@github.com"),
                    commit(head, user("dev"), None, committer=user("dev")),
                    commit(head, None, committer=user("dev")), commit(head, committer=user("dev"))):
            with self.subTest(row=row):
                self.gh.commits[101] = [row]
                self.assert_blocked(f"contributor unknown for commit {head[:8]}")
        partial = commit(head, user("dev"), committer=user("dev"))
        partial["commit"]["authors"]["totalCount"] = 2
        self.gh.commits[101] = [partial]
        self.assert_blocked("contributor unknown")
        self.gh = FakeGitHub()
        self.gh.prs[101]["author"] = None
        self.assert_blocked("PR author unknown")

    def test_repository_policy(self):
        self.gh.protected = {"main"}
        self.assert_blocked("main is protected")
        self.gh.protected, self.gh.rules = set(), {"main": ["pull_request"]}
        self.assert_blocked("main is protected")
        self.gh.rules = {"main": ["merge_queue"]}
        self.assert_blocked("merge queue required")
        self.gh.rules = {"feature/103": ["non_fast_forward"]}
        self.assert_blocked("Rewriting is restricted on feature/103")
        self.gh.rules, self.gh.protected = {}, {"feature/102"}
        self.assert_blocked("Rewriting is restricted on feature/102")
        self.assertEqual(self.plan("--only", "103")["exit_code"], 0)
        self.gh = FakeGitHub(1)
        self.gh.protected = {"main"}
        self.assertEqual(self.plan()["exit_code"], 0)
        self.gh.settings["squashMergeAllowed"] = False
        self.assert_blocked("does not allow squash")
        self.assertEqual(self.plan("--only", "101", "--merge-method", "rebase")["exit_code"], 0)
        self.gh.settings.update(squashMergeAllowed=True, deleteBranchOnMerge=True)
        self.assert_blocked("deletes merged branches")

    def test_target_rules_can_forbid_the_merge_method(self):
        def plan(method, *rules):
            self.gh.rules = {"feature/102": list(rules)}
            return self.plan("--only", "103", "--merge-method", method)
        linear = "required_linear_history"
        squash = {"type": "pull_request", "parameters": {"allowed_merge_methods": ["squash"]}}
        either = {"type": "pull_request", "parameters": {"allowed_merge_methods": ["merge", "squash"]}}
        for method, rules in (("merge", [linear]), ("rebase", [squash]), ("merge", [either, squash]), ("merge", [squash, either]),
                              ("rebase", [linear, either])):
            with self.subTest(method=method, rules=rules):
                self.assertEqual(plan(method, *rules)["blockers"],
                                 [f"feature/102: its rules do not allow {method} merges"])
        for method, rules in (("squash", [linear, squash, either]), ("rebase", [linear]), ("merge", [either]),
                              ("merge", [{"type": "pull_request", "parameters": {}}, "pull_request"])):
            with self.subTest(method=method, rules=rules):
                self.assertEqual(plan(method, *rules)["exit_code"], 0)

    def test_classic_protection_can_forbid_the_merge_method(self):
        """Classic protection is separate from rulesets; each reports only its own rules."""
        for linear, method, expected in ((True, "merge", ["main: its rules do not allow merge merges"]),
                                         (True, "squash", []), (False, "merge", [])):
            with self.subTest(linear=linear, method=method):
                self.gh = FakeGitHub(1)
                self.gh.protected = self.gh.classic = {"main"}
                self.gh.prs[101]["baseRef"]["refUpdateRule"] = {"requiresLinearHistory": linear}
                self.assertEqual(self.plan("--only", "101", "--merge-method", method)["blockers"], expected)

    def test_unreadable_classic_protection_is_a_blocker(self):
        for classic, rule in (({"main"}, None), ({"main"}, {}), ({"main"}, {"requiresLinearHistory": None})):
            for method in ("merge", "squash", "rebase"):
                with self.subTest(rule=rule, method=method):
                    self.gh = FakeGitHub(1)
                    self.gh.protected, self.gh.classic = {"main"}, classic
                    self.gh.prs[101]["baseRef"]["refUpdateRule"] = rule
                    self.assert_blocked("main: cannot confirm which merge methods", "--only", "101",
                                        "--merge-method", method)
        # Rulesets alone also mark a branch as protected; those rules are fully readable.
        self.gh.classic = set()
        self.assertEqual(self.plan()["exit_code"], 0)

    def test_protection_details_need_no_extra_calls(self):
        self.gh = FakeGitHub(1)
        self.plan()
        plain = len(self.gh.calls)
        self.gh.protected = self.gh.classic = {"main"}
        self.plan()
        self.assertEqual(len(self.gh.calls), plain)


class HoldTests(unittest.TestCase):
    def test_holds_in_nested_lists(self):
        for body in ("- Notes\n    - HOLD: wait", "- Notes\n  - More\n    - HOLD: wait",
                     "1. Notes\n\n    HOLD: wait", "- a\n\t- [ ] Do not merge",
                     "- a\n  - b\n    - c\n      - **Merge hold:** wait",
                     "- a\n    ```\n    code\n    ```\n    - HOLD: wait",
                     "- a\n    ```\n    code\nHOLD: wait",
                     "> [!WARNING]\n> - a\n>     - HOLD: wait"):
            with self.subTest(body=body):
                self.assertTrue(stack.body_has_hold(body))
        for body in ("    - HOLD: code", "\t- HOLD: code", "Text\n\n    - HOLD: code", "- \n      HOLD: example",
                     "- a\n\n      HOLD: code", "- a\n\nText\n\n    HOLD: code",
                     "- a\n    - b\n\n          HOLD: code", "* * *\n    HOLD: code",
                     "- a\n    ```\n    - HOLD: code\n    ```",
                     "> [!NOTE]\n> - a\n\n    HOLD: code", "- a\n> [!NOTE]\n>     HOLD: code",
                     "- a\n    - Hold the scroll position"):
            with self.subTest(body=body):
                self.assertFalse(stack.body_has_hold(body))

    def test_fences_on_list_item_lines(self):
        for body, held in (
                ("- ```text\n  example\n  ```\n  HOLD: wait", True),
                ("- ```text\n  HOLD: example\n  ```", False),
                ("1. ~~~text\n   HOLD: example\n   ~~~\n   HOLD: wait", True),
                ("1. ~~~text\n   HOLD: example\n   ~~~", False),
                ("- - ```text\n    HOLD: example\n    ```\n    HOLD: wait", True),
                ("- - ```text\n    HOLD: example\n    ```", False),
                ("> [!WARNING]\n> - ```text\n>   HOLD: example\n>   ```\n>   HOLD: wait", True),
                ("> [!WARNING]\n> - ```text\n>   HOLD: example\n>   ```", False),
                ("-     HOLD: code", False),
                ("- ```text\n  - HOLD: example\n  ```\n- HOLD: wait", True),
                ("- ```text\n  - HOLD: example\n  ```", False)):
            with self.subTest(body=body):
                self.assertIs(stack.body_has_hold(body), held)

    def test_ordered_list_fence_paragraph_context(self):
        for body, held in (
                ("Notes\n2. ```text\n   HOLD: wait", True),
                ("Notes\n2) ~~~text\n   HOLD: wait", True),
                ("Notes\n234. ```text\n     HOLD: wait", True),
                ("Notes\n2. HOLD: wait", True),
                ("- Notes\n  2. ```text\n     HOLD: wait", True),
                ("> [!WARNING]\n> Notes\n> 2. ```text\n>    HOLD: wait", True),
                ("Notes\n1. ```text\n   HOLD: example\n   ```", False),
                ("Notes\n01. ```text\n    HOLD: example\n    ```", False),
                ("Notes\n\n2. ```text\n   HOLD: example\n   ```", False),
                ("# Notes\n2. ```text\n   HOLD: example\n   ```", False),
                ("Notes\n===\n2. ```text\n   HOLD: example\n   ```", False),
                ("Notes\n-\n2. ```text\n   HOLD: example\n   ```", False),
                ("Notes\n--\n2. ```text\n   HOLD: example\n   ```", False),
                ("Notes\n-\n2. ```text\n   example\n   ```\n   HOLD: wait", True),
                ("1. Notes\n2. ```text\n   HOLD: example\n   ```", False),
                ("- 1. Notes\n  2. ```text\n     HOLD: example\n     ```", False),
                ("1. Notes\n2) ```text\n   HOLD: example\n   ```", False),
                ("- Notes\n2. ```text\n   HOLD: example\n   ```", False),
                ("2. ```text\n   HOLD: example\n   ```", False)):
            with self.subTest(body=body):
                self.assertIs(stack.body_has_hold(body), held)

    def test_heading_list_task_markers_are_not_fence_openers(self):
        for body in ("# - HOLD: wait", "# - [ ] HOLD: wait", "### 2. **HOLD:** wait", "# -     HOLD: wait",
                     "# - ```text\nHOLD: wait", "> [!WARNING]\n> # - [x] HOLD: wait"):
            with self.subTest(body=body):
                self.assertTrue(stack.body_has_hold(body))
        for body in ("```text\n# - HOLD: example\n```", "# - Hold the scroll position"):
            with self.subTest(body=body):
                self.assertFalse(stack.body_has_hold(body))

    def test_excessive_list_nesting_refuses_instead_of_guessing(self):
        with self.assertRaisesRegex(stack.Refusal, "list nesting"):
            stack.body_has_hold("- " * 100 + "Ordinary text")

    def test_hold_markers(self):
        for label in ("on-hold", "On Hold", "on_hold", "hold", "held", "blocked", "do not merge", "merge-hold"):
            self.assertTrue(stack.has_hold("Add endpoint", [label], ""), label)
        for title in ("HOLD: wait for owner", "[HOLD] Add endpoint", "[held] Add endpoint", "Hold - wait",
                      "HOLD", "Add endpoint (on hold)", "On-hold: add endpoint", "chore: canary (do not merge)"):
            self.assertTrue(stack.has_hold(title, [], ""), title)
        for title in ("Hold the scroll position", "Raise the threshold: 5", "Add household endpoint", ""):
            self.assertFalse(stack.has_hold(title, ["ruby"], ""), title)
        self.assertTrue(stack.has_hold("Add endpoint", [], "**Merge hold:** wait"))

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
                self.assertTrue(stack.body_has_hold(body))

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


class OutputTests(PlannerCase):
    def test_description_is_never_printed(self):
        self.assertNotIn("PRIVATE BODY", self.invoke("merge", "--only", "101", "--plan=json")[1])

    def test_human_quiet_and_annotations(self):
        code, out, err = self.invoke("merge", "--only", "102", "--dry-run")
        self.assertEqual((code, err), (0, ""))
        for text in ("#102 feature/102 -> feature/101 (selected)", "#102 into feature/101",
                     "Would retarget #103 to feature/101", "nothing was changed"):
            self.assertIn(text, out)
        self.assertEqual(self.invoke("merge", "--only", "102", "--dry-run", "--quiet"), (0, "", ""))
        # JSON is asked for explicitly, so --quiet does not remove it.
        self.assertEqual(json.loads(self.invoke("verify", "--format=json", "--quiet")[1])["exit_code"], 0)
        self.gh.prs[102]["isDraft"] = True
        code, out, err = self.invoke("merge", "--only", "102", "--dry-run", "--quiet", actions="true")
        self.assertEqual(code, 4)
        self.assertIn("Blocker: PR #102: draft", out)
        self.assertIn("::error::", err)
        errors = io.StringIO()
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), contextlib.redirect_stderr(errors):
            stack.annotate("line%\r\n::error::injected")
        self.assertEqual(errors.getvalue(), "::error::line%25%0D%0A::error::injected\n")

    def test_usage_errors_follow_the_format(self):
        for args in (["merge", "--only", "x", "--format", "json"], ["recover", "r.json", "--format=json"],
                     ["merge", "--plan", "json"]):
            code, out, _ = self.invoke(*args)
            self.assertEqual((code, json.loads(out)["exit_code"]), (2, 2))
        # The launcher looks for whole option names, so shortened ones are refused.
        self.assertEqual(self.invoke("merge", "--only", "101", "--dry-run", "--qui")[0], 2)
        code, out, err = self.invoke("recover", "r.json")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("invalid choice", err)

    def test_missing_or_signed_out_gh_is_a_prerequisite_failure(self):
        for effect in (FileNotFoundError(), [SimpleNamespace(returncode=1, stdout="secret")]):
            with patch.object(stack.subprocess, "run", side_effect=effect), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(stack.main(["verify"]), 3)
            self.assertNotIn("secret", err.getvalue())

    def test_failed_read_refuses(self):
        def run(args, **_):
            failed = "/stacks/" in args[-1]
            return SimpleNamespace(returncode=int(failed), stdout="" if failed else self.gh.answer(args))
        with patch.object(self.gh, "run", run):
            self.assert_refused("stacks/42' failed")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--fake"]:
        call = tuple(sys.argv[2:])
        with open(os.environ["FAKE_CALLS"], "a", encoding="utf-8") as stream:
            stream.write(json.dumps(call) + "\n")
        if call[0] != "gh":
            sys.exit(9)
        print(FakeGitHub().answer(call))
    else:
        unittest.main()
