#!/usr/bin/env python3
# bin/tests/test_atlantis_holds.py
import importlib.util
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("holds", Path(__file__).parents[1] / "assert_atlantis_holds.py")
holds = importlib.util.module_from_spec(spec)
spec.loader.exec_module(holds)


class HoldAdmissionTests(unittest.TestCase):
    prior = {"dashboard", "infrastructure_proxy_nginx", "node", "ruby"}
    registered = prior | {"new"}

    def check(self, held, page, deployed=None, registered=None):
        return list(holds.violations(registered or self.registered, held,
                                     deployed if deployed is not None else self.prior - {"node"},
                                     page, self.prior, {"node"}))

    def test_admit_new_held_endpoint_and_existing_hold(self):
        self.assertEqual(self.check(["node", "new"],
                         '<li><a href="/node/">Node</a> (not on Atlantis yet)</li>'
                         '<li><a href="/new/">New</a> (not on Atlantis yet)</li>'), [])

    def test_new_endpoint_needs_hold_even_without_a_dashboard_link(self):
        errors = self.check(["node"], '<li><a href="/node/">Node</a> (not on Atlantis yet)</li>')
        self.assertTrue(any("New endpoint 'new' must start held" in error for error in errors))

    def test_missing_duplicate_unmarked_and_commented_link_fail(self):
        new = '<li><a href="/new/">New</a> (not on Atlantis yet)</li>'
        node = '<li><a href="/node/">Node</a> (not on Atlantis yet)</li>'
        for page in (new, new + node + node, new + node.replace(holds.HELD_MARK, ""), new + "<!--" + node + "-->"):
            with self.subTest(page=page):
                self.assertTrue(any("Held endpoint 'node' needs exactly one" in error
                                    for error in self.check(["node", "new"], page)))

    def test_held_service_must_not_deploy_or_disappear(self):
        page = '<li><a href="/node/">Node</a> (not on Atlantis yet)</li>'
        errors = self.check(["node"], page, deployed=self.prior)
        self.assertTrue(any("still in the resolved Atlantis project" in error for error in errors))
        self.assertTrue(any("Existing Atlantis hold" in error for error in self.check([], "")))
        self.assertTrue(any("not registered" in error for error in self.check(["node"], page, registered={"ruby"})))

    def test_duplicate_hold_and_false_dashboard_marker(self):
        page = '<a href="/node/">Node</a> (not on Atlantis yet)<a href="/ruby/">Ruby</a> (not on Atlantis yet)'
        errors = self.check(["node", "node"], page)
        self.assertTrue(any("Duplicate Atlantis hold" in error for error in errors))
        self.assertTrue(any("Dashboard marks 'ruby' held" in error for error in errors))

    def test_authorization_requires_separately_merged_receipt_and_consumption(self):
        receipt = {"node": "https://github.com/scarver2/howdy-world/issues/1#issuecomment-1"}
        page = '<li><a href="/node/">Node</a></li>'
        def lift(base_receipts, candidate_receipts, paths=holds.LIFT_PATHS,
                 registered=None, deployed=None, dashboard=page, overlay="services:\n"):
            return list(holds.violations(registered or self.prior, [], deployed or self.prior,
                                         dashboard, self.prior, {"node"}, candidate_receipts,
                                         base_receipts, paths, overlay,
                                         "services:\n  node: {profiles: [atlantis-held]}\n",
                                         page.replace("</a>", "</a> " + holds.HELD_MARK)))
        self.assertEqual(lift(receipt, {}), [])
        for errors in (lift({}, {}), lift({}, receipt), lift(receipt, receipt),
                       lift(receipt, {}, paths=holds.LIFT_PATHS | {"bin/atlantis"}),
                       lift(receipt, {}, registered=self.prior | {"new"}),
                       lift(receipt, {}, deployed=self.prior - {"node"}),
                       lift(receipt, {}, dashboard=""),
                       lift(receipt, {}, dashboard=page + "<p>More</p>"),
                       lift(receipt, {}, overlay="services:\n  extra: {image: x}\n")):
            self.assertTrue(errors)

    def test_receipt_approval_is_separate_and_never_grants_new_endpoint_admission(self):
        receipt = {"node": "https://github.com/scarver2/howdy-world/pull/1#issuecomment-1"}
        page = '<li><a href="/node/">Node</a> (not on Atlantis yet)</li>'
        def add(paths, registered=None, values=receipt):
            return list(holds.violations(registered or self.prior, ["node"], self.prior - {"node"},
                                         page, self.prior, {"node"}, values, {}, paths))
        self.assertEqual(add({holds.MANIFEST}), [])
        self.assertTrue(add({holds.MANIFEST, "compose.yml"}))
        self.assertTrue(add({holds.MANIFEST}, self.registered))
        self.assertTrue(add({holds.MANIFEST}, values={"ruby": receipt["node"]}))
        for invalid in ('{"node":"invalid"}', '{"node":1}', '[]', '{"node":"x","node":"x"}'):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                holds.load_receipts(invalid)

    def test_contract_uses_exact_base_and_config_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in ("bin/functions", "bin/contracts", "_dashboard/www", "fake"):
                (root / path).mkdir(parents=True)
            source = Path(__file__).parents[1]
            for path in ("functions/atlantis_held.sh", "contracts/atlantis_hold.sh", "assert_atlantis_holds.py"):
                shutil.copy(source / path, root / "bin" / path)
            (root / holds.MANIFEST).write_text("{}\n")
            (root / "compose.yml").write_text("services:\n")
            (root / "compose.atlantis.yml").write_text("services:\n  node: {profiles: [atlantis-held]}\n")
            (root / "_dashboard/www/index.html").write_text(
                '<li><a href="/node/">Node</a> (not on Atlantis yet)</li>')
            base = "a" * 40
            git = root / "fake/git"
            git.write_text("#!/bin/sh\n[ \"$3\" != -c ] || { [ \"$4\" = core.fileMode=false ] || exit 29; "
                           "root=$2; shift 4; set -- -C \"$root\" \"$@\"; }\ncase \"$3\" in\n"
                           f" ls-tree) [ \"$5\" = '{base}' ] || exit 30; "
                           'if [ -n "$MOCK_BASE_RECEIPTS" ]; then echo ATLANTIS_HOLD_AUTHORIZATIONS.json; fi ;;\n'
                           f" diff) [ \"$5\" = '{base}' ] || exit 30; printf '%s' \"$MOCK_CHANGED\" ;;\n"
                           " show) case \"$4\" in\n"
                           f" {base}:compose.yml) printf 'services: old' ;;\n"
                           f" {base}:compose.atlantis.yml) printf \"$MOCK_BASE_OVERLAY\" ;;\n"
                           f" {base}:_dashboard/www/index.html) printf '%s' \"$MOCK_BASE_PAGE\" ;;\n"
                           f" {base}:ATLANTIS_HOLD_AUTHORIZATIONS.json) printf '%s' \"$MOCK_BASE_RECEIPTS\" ;;\n"
                           " *) exit 31 ;; esac ;;\n *) exit 31 ;;\nesac\n")
            docker = root / "fake/docker"
            docker.write_text("""#!/bin/sh
case "$*" in
 'compose --project-directory '*'/compose.yml -f '*'/compose.atlantis.yml config --services')
   [ -z "$COMPOSE_PROFILES" ] || exit 32
   grep -Fxq 'services: old' "$5" || exit 33
   grep -Eq 'node-deployment-held|atlantis-held' "$7" || exit 34
   printf 'dashboard\nruby\n' ;;
 'compose --project-directory '*'/compose.yml config --services')
   [ "$COMPOSE_PROFILES" = '*' ] || exit 32
   grep -Fxq 'services: old' "$5" || exit 34
   printf 'dashboard\nnode\nruby\n' ;;
 'compose -f '*'/compose.yml -f '*'/compose.atlantis.yml config --services')
   [ -z "$COMPOSE_PROFILES" ] || exit 35
   printf 'dashboard\nruby\n'
   if ! grep -Fq 'node: {profiles: [atlantis-held]}' "$5"; then printf 'node\n'; fi
   if [ "${MOCK_NO_NEW:-}" != yes ] && ! grep -Fq 'new: {profiles: [atlantis-held]}' "$5"; then printf 'new\n'; fi ;;
 'compose -f '*'/compose.yml config --services')
   [ "$COMPOSE_PROFILES" = '*' ] || exit 36
   printf 'dashboard\nnode\nruby\n'
   if [ "${MOCK_NO_NEW:-}" != yes ]; then printf 'new\n'; fi ;;
 *) exit 39 ;;
esac
""")
            git.chmod(0o755)
            docker.chmod(0o755)
            env = dict(os.environ, PATH=str(root / "fake") + os.pathsep + os.environ["PATH"],
                       ROOT_DIR=str(root), GITHUB_EVENT_NAME="pull_request", HOWDY_PR_BASE_SHA=base,
                       MOCK_BASE_OVERLAY="services:\\n  node:\\n    profiles: [node-deployment-held]\\n",
                       MOCK_BASE_PAGE='<li><a href="/node/">Node</a> (not on Atlantis yet)</li>')
            command = 'source "$ROOT_DIR/bin/contracts/atlantis_hold.sh"; TOTAL_ERRORS=0; ' \
                      'contract_error() { echo "$1"; TOTAL_ERRORS=1; }; contract_run; exit "$TOTAL_ERRORS"'
            result = subprocess.run(["bash", "-c", command], env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 1, result)
            self.assertIn("New endpoint 'new' must start held", result.stdout)
            (root / "compose.atlantis.yml").write_text(
                "services:\n  node: {profiles: [atlantis-held]}\n  new: {profiles: [atlantis-held]}\n")
            with (root / "_dashboard/www/index.html").open("a") as page:
                page.write('<li><a href="/new/">New</a> (not on Atlantis yet)</li>')
            result = subprocess.run(["bash", "-c", command], env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result)
            # Base-only receipt, exact path set and unmarked released link.
            (root / "compose.atlantis.yml").write_text("services:\n")
            (root / "_dashboard/www/index.html").write_text('<li><a href="/node/">Node</a></li>')
            env.update(MOCK_BASE_OVERLAY="services:\\n  node: {profiles: [atlantis-held]}\\n", MOCK_NO_NEW="yes", MOCK_CHANGED="\n".join(sorted(holds.LIFT_PATHS)))
            result = subprocess.run(["bash", "-c", command], env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 1, result)
            self.assertIn("without base authorization", result.stdout)
            env["MOCK_BASE_RECEIPTS"] = '{"node":"https://github.com/scarver2/howdy-world/issues/1#issuecomment-1"}'
            result = subprocess.run(["bash", "-c", command], env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result)
            env.pop("HOWDY_PR_BASE_SHA")
            result = subprocess.run(["bash", "-c", command], env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 1, result)
            self.assertIn("Cannot determine the exact PR base", result.stdout)

    def test_receipt_and_lift_prs_in_a_real_checkout(self):
        node = "  node: {profiles: [atlantis-held]}\n"
        ruby = "  ruby: {profiles: [atlantis-held]}\n"
        overlay = "services:\n  # Held endpoints.\n" + node
        link = '<li><a href="/{0}/">{0}</a>{1}</li>\n'
        mark = " " + holds.HELD_MARK
        page = link.format("node", mark) + link.format("ruby", "")
        receipt = '{"node": "https://github.com/scarver2/howdy-world/issues/1#issuecomment-1"}\n'
        lifted = {"compose.atlantis.yml": overlay.replace(node, ""), holds.MANIFEST: "{}\n",
                  "_dashboard/www/index.html": page.replace(mark, "")}
        content = "must remove only its own hold line and dashboard mark"
        paths = "must be a separate"
        cases = (
            # name, base receipts, candidate files, files committed as executable, expected error
            ("receipt", "{}\n", {holds.MANIFEST: receipt}, (), ""),
            ("receipt and committed mode", "{}\n", {holds.MANIFEST: receipt}, ("bin/tool.py",), paths),
            ("receipt and other file", "{}\n", {holds.MANIFEST: receipt, "bin/tool.py": "changed\n"}, (), paths),
            ("lift", receipt, lifted, (), ""),
            ("lift and committed mode", receipt, lifted, ("bin/tool.py",), paths),
            ("lift and new hold", receipt,
             {**lifted, "compose.atlantis.yml": overlay.replace(node, ruby),
              "_dashboard/www/index.html": link.format("node", "") + link.format("ruby", mark)}, (), content),
            ("lift and overlay-only service", receipt,
             {**lifted, "compose.atlantis.yml": overlay.replace(node, "  extra: {image: extra}\n")}, (), content),
            ("lift and overlay comment", receipt,
             {**lifted, "compose.atlantis.yml": overlay.replace(node, "").replace("Held", "Kept")}, (), content),
            ("lift and page text", receipt,
             {**lifted, "_dashboard/www/index.html": lifted["_dashboard/www/index.html"] + "<p>More</p>\n"},
             (), content),
            ("lift with the mark kept", receipt,
             {**lifted, "_dashboard/www/index.html": page + "\n"}, (), "Dashboard marks 'node' held"),
        )
        source = Path(__file__).parents[1]
        git_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        git_env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        for name, receipts, files, executable, expected in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "repo"
                fake = Path(directory) / "fake"
                fake.mkdir()

                def write(entries):
                    for path, text in entries.items():
                        (root / path).parent.mkdir(parents=True, exist_ok=True)
                        (root / path).write_text(text)

                def git(*args):
                    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t",
                                           "-c", "commit.gpgsign=false", *args], env=git_env, check=True,
                                          text=True, capture_output=True).stdout.strip()

                write({path: (source.parent / path).read_text() for path in (
                    "bin/functions/atlantis_held.sh", "bin/contracts/atlantis_hold.sh",
                    "bin/assert_atlantis_holds.py")})
                write({"bin/tool.py": "tool\n", "compose.yml": "services:\n  node: {}\n  ruby: {}\n",
                       "compose.atlantis.yml": overlay, "_dashboard/www/index.html": page,
                       holds.MANIFEST: receipts})
                git("init", "-q")
                git("add", ".")
                git("commit", "-qm", "base")
                base = git("rev-parse", "HEAD")
                write(files)
                for path in executable:
                    (root / path).chmod(0o755)
                git("commit", "-qam", "candidate")
                # The hosted workflow does this to the checkout before bin/ci.
                for path in (root / "bin").iterdir():
                    path.chmod(0o755)
                self.assertIn("bin/assert_atlantis_holds.py", git("diff", "--name-only", base, "--"))
                docker = fake / "docker"
                docker.write_text("""#!/usr/bin/env python3
import os, re, sys
files = [sys.argv[i + 1] for i, arg in enumerate(sys.argv) if arg == "-f"]
names, held = set(), set()
for path in files:
    for name, rest in re.findall(r"^  ([a-z]+): (.*)$", open(path).read(), re.M):
        names.add(name)
        if "atlantis-held" in rest and os.environ["COMPOSE_PROFILES"] != "*":
            held.add(name)
print("\\n".join(sorted(names - held)))
""")
                docker.chmod(0o755)
                env = dict(git_env, PATH=str(fake) + os.pathsep + git_env["PATH"], ROOT_DIR=str(root),
                           GITHUB_EVENT_NAME="pull_request", HOWDY_PR_BASE_SHA=base)
                result = subprocess.run(
                    ["bash", "-c", 'source "$ROOT_DIR/bin/contracts/atlantis_hold.sh"; TOTAL_ERRORS=0; '
                     'contract_error() { echo "$1"; TOTAL_ERRORS=1; }; contract_run; exit "$TOTAL_ERRORS"'],
                    env=env, text=True, capture_output=True)
                self.assertEqual(result.stderr, "")
                if expected:
                    self.assertEqual(result.returncode, 1, result)
                    self.assertIn(expected, result.stdout)
                else:
                    self.assertEqual((result.returncode, result.stdout), (0, ""))


if __name__ == "__main__":
    unittest.main()
