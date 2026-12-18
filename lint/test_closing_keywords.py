"""Tests for config/closing-keywords.py."""
import contextlib
import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent / "config" / "closing-keywords.py"
spec = importlib.util.spec_from_file_location("closing_keywords", SCRIPT)
assert spec is not None and spec.loader is not None
closing_keywords = importlib.util.module_from_spec(spec)
spec.loader.exec_module(closing_keywords)


class Parsing(unittest.TestCase):
    def find(self, text: str, repo: str = "kleinbem/nix-detour-fleet") -> list[str]:
        return [
            f.target
            for f in closing_keywords.find_external_closes(
                text, source="body", current_repo=repo
            )
        ]

    def test_catches_real_fleet_incidents(self):
        cases = {
            # nix-detour-fleet#40: PR body "Upstream fix: NixOS/nixpkgs#603855"
            "It's released when mat2 builds. Upstream fix: NixOS/nixpkgs#603855 (mat2 commit 4d2ec15).": [
                "NixOS/nixpkgs#603855"
            ],
            # 72-column squash-merge line wrap across newline
            "It's released when mat2 builds. Upstream fix:\nNixOS/nixpkgs#603855 (mat2 commit 4d2ec15).": [
                "NixOS/nixpkgs#603855"
            ],
            # nix-packages c08a82a: plain English noun without colon
            "The comment said the posthog fix NixOS/nixpkgs#578265 was closed on": [
                "NixOS/nixpkgs#578265"
            ],
            # Cross-repo within sibling org
            "upstream module fix: kleinbem-dev/revue#2": ["kleinbem-dev/revue#2"],
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.find(text), want)

    def test_catches_all_keyword_variants_and_link_forms(self):
        cases = [
            ("close NixOS/nixpkgs#10", ["NixOS/nixpkgs#10"]),
            ("Closes: NixOS/nixpkgs#11", ["NixOS/nixpkgs#11"]),
            ("CLOSED NixOS/nixpkgs#12", ["NixOS/nixpkgs#12"]),
            ("fix:NixOS/nixpkgs#13", ["NixOS/nixpkgs#13"]),
            ("**Fixes:** NixOS/nixpkgs#14", ["NixOS/nixpkgs#14"]),
            ("**Fixes**: **NixOS/nixpkgs#15**", ["NixOS/nixpkgs#15"]),
            ("_Fixes_ *NixOS/nixpkgs#16*", ["NixOS/nixpkgs#16"]),
            ("Fixes <https://github.com/NixOS/nixpkgs/pull/603855>", ["NixOS/nixpkgs#603855"]),
            ("fixes https://github.com/NixOS/nixpkgs/pull/603855", ["NixOS/nixpkgs#603855"]),
            ("Fixed https://github.com/NixOS/nixpkgs/issues/99#issuecomment-1", ["NixOS/nixpkgs#99"]),
            (
                "Resolves [NixOS/nixpkgs#603855](https://github.com/NixOS/nixpkgs/pull/603855)",
                ["NixOS/nixpkgs#603855"],
            ),
            (
                'Fixes [upstream](https://github.com/other/repo/issues/1 "issue title")',
                ["other/repo#1"],
            ),
            (
                "Fixes [upstream](<https://github.com/other/repo/issues/2>)",
                ["other/repo#2"],
            ),
            (
                'Fixes [upstream](<https://github.com/other/repo/pull/3> "PR title")',
                ["other/repo#3"],
            ),
            ("resolved: owner/other.repo#7", ["owner/other.repo#7"]),
            ("(fixes NixOS/nixpkgs#603855)", ["NixOS/nixpkgs#603855"]),
            ("- Fixes NixOS/nixpkgs#603855", ["NixOS/nixpkgs#603855"]),
            (
                "Fixes #42, NixOS/nixpkgs#603855, and block/buzz#100",
                ["NixOS/nixpkgs#603855", "block/buzz#100"],
            ),
            (
                "Fixes **#42** AND **NixOS/nixpkgs#603855**",
                ["NixOS/nixpkgs#603855"],
            ),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(self.find(text), want)

    def test_allows_safe_prefixes_same_repo_code_spans_and_non_closing_prose(self):
        safe = [
            "upstream: NixOS/nixpkgs#603855",
            "tracking: NixOS/nixpkgs#603855",
            "Upstream PR: https://github.com/NixOS/nixpkgs/pull/603855",
            "Fixes #42",
            "Closes GH-19",
            "Fixes kleinbem/nix-detour-fleet#40",
            "Resolves https://github.com/kleinbem/Nix-Detour-Fleet/issues/12",
            "fixes pending: micromatch/picomatch#262",
            "No fixed release (fixes pending in micromatch/picomatch#262)",
            "Fixed upstream in NixOS/nixpkgs#603855",
            "which upstream won't fix (tlsfuzzer/python-ecdsa#330).",
            "prefix: NixOS/nixpkgs#603855",
            "bugfix: NixOS/nixpkgs#603855",
            "auto-close: NixOS/nixpkgs#603855",
            "auto_close: NixOS/nixpkgs#603855",
            "Closing NixOS/nixpkgs#603855 is handled upstream",
            "fixes https://example.org/docs/guide#13",
            "fix ./script.sh#1 and ../dir#2 and example.com/page#3",
            "Avoid `Upstream fix: NixOS/nixpkgs#603855` in PR bodies.",
            "```markdown\nFixes NixOS/nixpkgs#603855\n```",
            "<!-- Fixes NixOS/nixpkgs#603855 -->",
        ]
        for text in safe:
            with self.subTest(text=text):
                self.assertEqual(self.find(text), [])

    def test_escapes_workflow_command_injection_characters(self):
        finding = closing_keywords.Finding(
            source="PR #1 body",
            keyword="fixes",
            target="org/repo#1",
            snippet="fixes https://github.com/org/repo/issues/1#%0A::notice::injected\r\nnext",
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            closing_keywords.emit([finding], level="error")
        line = out.getvalue()
        self.assertIn("%250A::notice::injected", line)
        self.assertNotIn("\r", line)
        self.assertEqual(line.count("\n"), 1)


class Runner(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.com")
        self.git("remote", "add", "origin", "ssh://git@github.com:22/kleinbem/nix-detour-fleet.git")
        (self.root / "a.txt").write_text("base\n", encoding="utf-8")
        self.git("add", "a.txt")
        self.git("commit", "-q", "-m", "initial")
        self.base = self.git("rev-parse", "HEAD")

    def git(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    def commit(self, message: str) -> str:
        path = self.root / "a.txt"
        path.write_text(path.read_text(encoding="utf-8") + "x\n", encoding="utf-8")
        self.git("add", "a.txt")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def write_event(self, title: str, body: str) -> Path:
        event_path = self.root / "event.json"
        event_path.write_text(
            json.dumps(
                {
                    "repository": {"full_name": "kleinbem/nix-detour-fleet"},
                    "pull_request": {"number": 40, "title": title, "body": body},
                }
            ),
            encoding="utf-8",
        )
        return event_path

    def run_check(self, env: dict[str, str]) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = closing_keywords.run(env, cwd=self.root)
        return rc, out.getvalue()

    def test_pr_fails_when_body_has_external_closing_keyword_even_if_commit_is_clean(self):
        head = self.commit("hold metadata-cleaner\n\nupstream: NixOS/nixpkgs#603855")
        event = self.write_event(
            "hold metadata-cleaner until mat2 builds again",
            "Upstream fix: NixOS/nixpkgs#603855 (mat2 commit 4d2ec15).",
        )
        rc, output = self.run_check(
            {
                "LINT_PR": "40",
                "LINT_BASE": self.base,
                "LINT_HEAD": head,
                "GITHUB_REPOSITORY": "kleinbem/nix-detour-fleet",
                "GITHUB_EVENT_PATH": str(event),
            }
        )
        self.assertEqual(rc, 1)
        self.assertIn("::error::PR #40 body", output)
        self.assertIn("NixOS/nixpkgs#603855", output)

    def test_pr_fails_when_commit_has_external_closing_keyword_with_gitleaks_skipped(self):
        head = self.commit("hold metadata-cleaner\n\nFixes:\nNixOS/nixpkgs#603855")
        event = self.write_event("hold metadata-cleaner", "upstream: NixOS/nixpkgs#603855")
        rc, output = self.run_check(
            {
                "LINT_PR": "40",
                "LINT_BASE": "",
                "LINT_HEAD": "",
                "LINT_PR_BASE": self.base,
                "LINT_PR_HEAD": head,
                "GITHUB_EVENT_PATH": str(event),
            }
        )
        self.assertEqual(rc, 1)
        self.assertIn("::error::commit ", output)

    def test_pr_fails_closed_when_metadata_or_commit_range_is_unavailable(self):
        head = self.commit("clean")
        rc_missing_pr, out_pr = self.run_check(
            {
                "LINT_PR": "40",
                "LINT_BASE": self.base,
                "LINT_HEAD": head,
            }
        )
        self.assertEqual(rc_missing_pr, 1)
        self.assertIn("::error::closing-keywords: could not read PR #40", out_pr)

        event = self.write_event("clean", "upstream: NixOS/nixpkgs#603855")
        rc_bad_range, out_range = self.run_check(
            {
                "LINT_PR": "40",
                "LINT_BASE": "deadbeef" * 5,
                "LINT_HEAD": head,
                "GITHUB_EVENT_PATH": str(event),
            }
        )
        self.assertEqual(rc_bad_range, 1)
        self.assertIn("::error::closing-keywords: could not read git commit range", out_range)

        rc_flag_base, _ = self.run_check(
            {
                "LINT_PR": "40",
                "LINT_BASE": "--all",
                "LINT_HEAD": head,
                "GITHUB_EVENT_PATH": str(event),
            }
        )
        self.assertEqual(rc_flag_base, 1)

    def test_live_api_override_sees_edited_pr_body_on_rerun(self):
        head = self.commit("hold metadata-cleaner\n\nupstream: NixOS/nixpkgs#603855")
        event = self.write_event("hold metadata-cleaner", "Upstream fix: NixOS/nixpkgs#603855")
        with mock.patch.object(
            closing_keywords,
            "read_pr_from_api",
            return_value=("hold metadata-cleaner", "upstream: NixOS/nixpkgs#603855"),
        ):
            rc, output = self.run_check(
                {
                    "LINT_PR": "40",
                    "LINT_BASE": self.base,
                    "LINT_HEAD": head,
                    "GH_TOKEN": "tok",
                    "GITHUB_REPOSITORY": "kleinbem/nix-detour-fleet",
                    "GITHUB_EVENT_PATH": str(event),
                }
            )
        self.assertEqual(rc, 0, output)

    def test_push_without_pr_warns_instead_of_wedging_main(self):
        head = self.commit("merged (#40)\n\nUpstream fix: NixOS/nixpkgs#603855")
        rc, output = self.run_check(
            {
                "LINT_BASE": self.base,
                "LINT_HEAD": head,
                "GITHUB_REPOSITORY": "kleinbem/nix-detour-fleet",
            }
        )
        self.assertEqual(rc, 0)
        self.assertIn("::warning::commit ", output)

    def test_clean_pr_passes_using_ssh_port_origin_fallback(self):
        head = self.commit(
            "hold metadata-cleaner\n\nupstream: NixOS/nixpkgs#603855\nFixes kleinbem/nix-detour-fleet#39"
        )
        event_path = self.root / "event-no-repo.json"
        event_path.write_text(
            json.dumps(
                {
                    "pull_request": {
                        "number": 40,
                        "title": "hold metadata-cleaner",
                        "body": "Tracked upstream: NixOS/nixpkgs#603855. Closes kleinbem/nix-detour-fleet#39.",
                    }
                }
            ),
            encoding="utf-8",
        )
        rc, output = self.run_check(
            {
                "LINT_PR": "40",
                "LINT_BASE": self.base,
                "LINT_HEAD": head,
                "GITHUB_EVENT_PATH": str(event_path),
            }
        )
        self.assertEqual(rc, 0, output)


if __name__ == "__main__":
    unittest.main()
