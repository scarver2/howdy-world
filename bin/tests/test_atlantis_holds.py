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

    def test_contract_uses_exact_base_and_config_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in ("bin/functions", "bin/contracts", "_dashboard/www", "fake"):
                (root / path).mkdir(parents=True)
            source = Path(__file__).parents[1]
            for path in ("functions/atlantis_held.sh", "contracts/atlantis_hold.sh", "assert_atlantis_holds.py"):
                shutil.copy(source / path, root / "bin" / path)
            (root / "compose.yml").write_text("services:\n")
            (root / "compose.atlantis.yml").write_text("services:\n  node: {profiles: [atlantis-held]}\n")
            (root / "_dashboard/www/index.html").write_text(
                '<li><a href="/node/">Node</a> (not on Atlantis yet)</li>')
            base = "a" * 40
            git = root / "fake/git"
            git.write_text("#!/bin/sh\ncase \"$4\" in\n"
                           f" {base}:compose.yml) printf 'services: old' ;;\n"
                           f" {base}:compose.atlantis.yml) printf 'services:\\n  node:\\n    profiles: [node-deployment-held]\\n' ;;\n"
                           " *) exit 31 ;;\nesac\n")
            docker = root / "fake/docker"
            docker.write_text("""#!/bin/sh
case "$*" in
 'compose --project-directory '*'/compose.yml -f '*'/compose.atlantis.yml config --services')
   [ -z "$COMPOSE_PROFILES" ] || exit 32
   grep -Fxq 'services: old' "$5" || exit 33
   grep -Fq 'node-deployment-held' "$7" || exit 34
   printf 'dashboard\nruby\n' ;;
 'compose --project-directory '*'/compose.yml config --services')
   [ "$COMPOSE_PROFILES" = '*' ] || exit 32
   grep -Fxq 'services: old' "$5" || exit 34
   printf 'dashboard\nnode\nruby\n' ;;
 'compose -f '*'/compose.yml -f '*'/compose.atlantis.yml config --services')
   [ -z "$COMPOSE_PROFILES" ] || exit 35
   printf 'dashboard\nruby\n'
   if ! grep -Fq 'new: {profiles: [atlantis-held]}' "$5"; then printf 'new\n'; fi ;;
 'compose -f '*'/compose.yml config --services')
   [ "$COMPOSE_PROFILES" = '*' ] || exit 36
   printf 'dashboard\nnode\nruby\nnew\n' ;;
 *) exit 39 ;;
esac
""")
            git.chmod(0o755)
            docker.chmod(0o755)
            env = dict(os.environ, PATH=str(root / "fake") + os.pathsep + os.environ["PATH"],
                       ROOT_DIR=str(root), GITHUB_EVENT_NAME="pull_request", HOWDY_PR_BASE_SHA=base)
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
            env.pop("HOWDY_PR_BASE_SHA")
            result = subprocess.run(["bash", "-c", command], env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 1, result)
            self.assertIn("Cannot determine the exact PR base", result.stdout)


if __name__ == "__main__":
    unittest.main()
