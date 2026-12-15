"""Tests for config/ruff-check.py. They run the real ruff, so it must be on PATH."""
import contextlib
import importlib.util
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent / "config" / "ruff-check.py"
spec = importlib.util.spec_from_file_location("ruff_check", SCRIPT)
ruff_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ruff_check)

# Valid from Python 3.14 (annotations are evaluated lazily), F821 before.
FORWARD_REF = "def make() -> Later:\n    return Later()\n\n\nclass Later: ...\n"
URLOPEN = "import urllib.request\n\n\ndef get(url):\n    return urllib.request.urlopen(url)\n"


class Repo(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        ruff_check.target_of.cache_clear()

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def check(self, *files):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *files],
            cwd=self.root, capture_output=True, text=True, check=False,
        )


class Floor(unittest.TestCase):
    def test_lower_bound_of_a_specifier(self):
        cases = {
            ">=3.15": (3, 15),
            ">=3.11,<4": (3, 11),
            "<3.14,>=3.10": (3, 10),
            "~=3.12.1": (3, 12),
            "==3.13.*": (3, 13),
            "> 3.9": (3, 9),
            ">=3": (3, 0),
            ">=3.9,!=3.10.*": (3, 9),
            "<3.13": None,
            "": None,
        }
        for specifier, want in cases.items():
            with self.subTest(specifier=specifier):
                self.assertEqual(ruff_check.floor(specifier), want)


class Target(Repo):
    def test_target_version_wins_over_requires_python(self):
        path = self.write(
            "pyproject.toml",
            '[project]\nrequires-python = ">=3.11"\n[tool.ruff]\ntarget-version = "py313"\n',
        )
        self.assertEqual(ruff_check.declared(path), (3, 13))

    def test_requires_python_is_the_fallback(self):
        path = self.write("pyproject.toml", '[project]\nrequires-python = ">=3.12"\n')
        self.assertEqual(ruff_check.declared(path), (3, 12))

    def test_broken_toml_warns_and_gives_no_target(self):
        path = self.write("pyproject.toml", "[project\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertIsNone(ruff_check.declared(path))
        self.assertIn("::warning", out.getvalue())

    def test_nearest_pyproject_that_states_a_version(self):
        self.write("pyproject.toml", '[project]\nrequires-python = ">=3.11"\n')
        self.write("a/pyproject.toml", '[project]\nrequires-python = ">=3.14"\n')
        self.write("b/pyproject.toml", '[project]\nname = "b"\n')
        self.assertEqual(ruff_check.target_of(self.root / "a" / "src"), (3, 14))
        self.assertEqual(ruff_check.target_of(self.root / "b"), (3, 11))


class Run(Repo):
    def test_forward_reference_follows_the_project_floor(self):
        self.write("new/pyproject.toml", '[project]\nrequires-python = ">=3.14"\n')
        self.write("new/mod.py", FORWARD_REF)
        self.write("old/pyproject.toml", '[project]\nrequires-python = ">=3.11"\n')
        self.write("old/mod.py", FORWARD_REF)
        self.write("bare/mod.py", FORWARD_REF)

        self.assertEqual(self.check("new/mod.py").returncode, 0)
        for name in ("old/mod.py", "bare/mod.py"):
            run = self.check(name)
            self.assertEqual(run.returncode, 1, run.stdout)
            self.assertIn("F821", run.stdout)

    def test_mixed_targets_fail_only_for_the_old_project(self):
        self.write("new/pyproject.toml", '[tool.ruff]\ntarget-version = "py314"\n')
        self.write("new/mod.py", FORWARD_REF)
        self.write("old/pyproject.toml", '[tool.ruff]\ntarget-version = "py311"\n')
        self.write("old/mod.py", FORWARD_REF)
        run = self.check("new/mod.py", "old/mod.py")
        self.assertEqual(run.returncode, 1)
        self.assertIn("old/mod.py", run.stdout)
        self.assertNotIn("new/mod.py", run.stdout)

    def test_floor_newer_than_ruff_knows_is_clamped(self):
        self.write("pyproject.toml", '[project]\nrequires-python = ">=3.99"\n')
        self.write("mod.py", FORWARD_REF)
        run = self.check("mod.py")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        newest = ruff_check.supported()[-1]
        self.assertIn(f"py{newest[0]}{newest[1]}", run.stdout)

    def test_floor_older_than_ruff_knows_is_clamped(self):
        self.write("pyproject.toml", '[project]\nrequires-python = ">=2.7"\n')
        self.write("mod.py", "x = 1\n")
        run = self.check("mod.py")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_unknown_ruff_versions_fall_back_to_its_default(self):
        self.write("pyproject.toml", '[project]\nrequires-python = ">=3.14"\n')
        self.write("mod.py", "x = 1\n")
        out = io.StringIO()
        with (
            contextlib.chdir(self.root),
            mock.patch.object(ruff_check, "supported", return_value=[]),
            contextlib.redirect_stdout(out),
        ):
            self.assertEqual(ruff_check.main(["mod.py"]), 0)
        self.assertIn("default target", out.getvalue())

    def test_repo_config_cannot_relax_the_rules(self):
        self.write(
            "pyproject.toml",
            '[tool.ruff]\ntarget-version = "py312"\n'
            '[tool.ruff.lint]\nignore = ["F401"]\n'
            '[tool.ruff.lint.per-file-ignores]\n"*.py" = ["F", "S"]\n',
        )
        self.write("mod.py", "import os\n")
        run = self.check("mod.py")
        self.assertEqual(run.returncode, 1)
        self.assertIn("F401", run.stdout)

    def test_s310_is_relaxed_in_tests_only(self):
        tests = ["tests/a.py", "pkg/tests/unit/b.py", "pkg/test_c.py", "pkg/d_test.py", "pkg/conftest.py"]
        for name in [*tests, "pkg/client.py", "pkg/latest.py"]:
            self.write(name, URLOPEN)
        self.assertEqual(self.check(*tests).returncode, 0)
        for name in ("pkg/client.py", "pkg/latest.py"):
            run = self.check(name)
            self.assertEqual(run.returncode, 1, name)
            self.assertIn("S310", run.stdout)


if __name__ == "__main__":
    unittest.main()
