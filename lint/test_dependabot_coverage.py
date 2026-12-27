"""Unit tests for lint/config/dependabot-coverage.py."""

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parent / "config" / "dependabot-coverage.py"
SPEC = importlib.util.spec_from_file_location("dependabot_coverage", MODULE_PATH)
assert SPEC and SPEC.loader
dc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dc)


class DependabotCoverageTests(unittest.TestCase):
    def test_norm_and_glob_matching(self) -> None:
        self.assertEqual(dc.norm(""), "/")
        self.assertEqual(dc.norm("web/"), "/web")
        self.assertEqual(dc.norm("/a/b/"), "/a/b")

        entries = [
            ("npm", "/apps/*", True),
            ("cargo", "/crates/**", True),
            ("gomod", "/host", False),
        ]
        self.assertTrue(dc.covered({"npm", "bun"}, "/apps/web", entries))
        self.assertFalse(dc.covered({"npm", "bun"}, "/apps/web/nested", entries))
        self.assertTrue(dc.covered({"cargo"}, "/crates", entries))
        self.assertTrue(dc.covered({"cargo"}, "/crates/a/b", entries))
        self.assertTrue(dc.covered({"gomod"}, "/host", entries))
        self.assertFalse(dc.covered({"gomod"}, "/host/sub", entries))

    def test_check_files_detects_missing_and_accepts_covered_ecosystems(self) -> None:
        orig_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github" / "workflows").mkdir(parents=True)
            (root / ".github" / "workflows" / "ci.yaml").write_text("name: CI\n", encoding="utf-8")
            (root / "web").mkdir()
            (root / "web" / "package.json").write_text(
                '{"name":"web","dependencies":{"svelte":"^5.0.0"}}\n', encoding="utf-8"
            )
            (root / "empty-pkg").mkdir()
            (root / "empty-pkg" / "package.json").write_text('{"name":"empty"}\n', encoding="utf-8")
            (root / "host").mkdir()
            (root / "host" / "go.mod").write_text("module m\nrequire x v1.0.0\n", encoding="utf-8")
            (root / ".github" / "dependabot.yml").write_text(
                "version: 2\nupdates:\n"
                "  - package-ecosystem: github-actions\n    directory: /\n"
                "  - package-ecosystem: npm\n    directory: /web\n",
                encoding="utf-8",
            )
            os.chdir(root)
            try:
                problems = dc.check_files(
                    [
                        ".github/workflows/ci.yaml",
                        "web/package.json",
                        "empty-pkg/package.json",
                        "host/go.mod",
                    ]
                )
            finally:
                os.chdir(orig_cwd)

            self.assertEqual(len(problems), 1)
            self.assertIn("no gomod entry for /host", problems[0])

    def test_invalid_dependabot_config_reports_schema_errors(self) -> None:
        orig_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github").mkdir()
            (root / ".github" / "dependabot.yml").write_text("version: 1\nupdates: bad\n", encoding="utf-8")
            os.chdir(root)
            try:
                problems = dc.check_files([])
            finally:
                os.chdir(orig_cwd)

            self.assertTrue(any("needs version: 2" in p for p in problems))
            self.assertTrue(any("updates must be a list" in p for p in problems))


if __name__ == "__main__":
    unittest.main()
