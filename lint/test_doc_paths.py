"""Unit tests for lint/config/doc-paths.py."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).parent / "config" / "doc-paths.py"
SPEC = importlib.util.spec_from_file_location("doc_paths", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
doc_paths = importlib.util.module_from_spec(SPEC)

sys.modules["doc_paths"] = doc_paths
SPEC.loader.exec_module(doc_paths)


def _init_repo(root: Path, files: dict[str, str]) -> None:
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=root, check=True)


class DocPathsTest(unittest.TestCase):
    def test_valid_links_and_backtick_paths_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(
                root,
                {
                    "AGENTS.md": (
                        "See [Architecture](docs/architecture.md) and `src/server/mod.rs`.\n"
                        "Line refs work too: `src/server/mod.rs:42` and `src/server/mod.rs#L10-L20`.\n"
                        "Directory refs work: `src/server/`.\n"
                        "Sibling repo refs are ignored: `nix-config/inventory.nix`.\n"
                        "MIME types are ignored: `application/json`, `text/event-stream`.\n"
                    ),
                    "docs/architecture.md": (
                        "Back to [AGENTS](../AGENTS.md) or [Details](DETAILS.md#overview).\n"
                    ),
                    "docs/DETAILS.md": "# Details\n",
                    "src/server/mod.rs": "pub fn run() {}\n",
                },
            )
            self.assertEqual(doc_paths.run(root), 0)

    def test_stale_backtick_and_markdown_link_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(
                root,
                {
                    "AGENTS.md": (
                        "Old file `src/server.rs` and broken [link](docs/missing.md).\n"
                        "Runtime `./config.json` and sibling `other-repo/file.txt` are ignored.\n"
                    ),
                    "docs/notes.md": (
                        "Broken [doc link](gone.md) fails; backtick `src/historical.rs` in notes is skipped.\n"
                    ),
                    "src/server/mod.rs": "pub fn run() {}\n",
                },
            )
            tracked = doc_paths.list_tracked_files(root)
            assert tracked is not None
            files, dirs, top = doc_paths.build_repo_index(tracked)
            findings = doc_paths.check_doc(
                "AGENTS.md",
                (root / "AGENTS.md").read_text(encoding="utf-8"),
                files=files,
                dirs=dirs,
                top_level_dirs=top,
                ignore_exact=set(),
                ignore_prefixes=(),
            )
            notes_findings = doc_paths.check_doc(
                "docs/notes.md",
                (root / "docs/notes.md").read_text(encoding="utf-8"),
                files=files,
                dirs=dirs,
                top_level_dirs=top,
                ignore_exact=set(),
                ignore_prefixes=(),
            )
            self.assertEqual(
                [(f.kind, f.resolved) for f in findings],
                [
                    ("link", "docs/missing.md"),
                    ("backtick", "src/server.rs"),
                ],
            )
            self.assertEqual(
                [(f.kind, f.resolved) for f in notes_findings],
                [("link", "docs/gone.md")],
            )
            self.assertEqual(doc_paths.run(root), 1)

    def test_gitignored_output_path_is_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(
                root,
                {
                    ".gitignore": "src/generated/\n",
                    "AGENTS.md": "Build output goes to `src/generated/out.json`.\n",
                    "src/main.rs": "fn main() {}\n",
                },
            )
            self.assertEqual(doc_paths.run(root), 0)

    def test_fenced_code_blocks_and_html_comments_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(
                root,
                {
                    "AGENTS.md": (
                        "<!-- old `src/deleted.rs` and [bad](docs/nope.md) -->\n"
                        "```bash\n"
                        "cat `src/not-a-file.rs`\n"
                        "```\n"
                        "Valid: `src/real.rs`.\n"
                    ),
                    "src/real.rs": "fn main() {}\n",
                },
            )
            self.assertEqual(doc_paths.run(root), 0)

    def test_doc_pathsignore_skips_exact_and_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(
                root,
                {
                    "AGENTS.md": (
                        "Generated at runtime: `src/generated/out.rs` and `src/ephemeral.rs`.\n"
                    ),
                    ".doc-pathsignore": (
                        "# runtime artifacts\n"
                        "src/generated/\n"
                        "./src/ephemeral.rs\n"
                    ),
                    "src/real.rs": "fn main() {}\n",
                },
            )
            self.assertEqual(doc_paths.run(root), 0)

    def test_no_docs_exits_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root, {"src/lib.rs": "pub fn ok() {}\n"})
            self.assertEqual(doc_paths.run(root), 0)

    def test_inline_code_link_syntax_and_percent_encoded_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(
                root,
                {
                    "AGENTS.md": (
                        "Document link syntax like `[label](docs/nonexistent.md)` in code.\n"
                        "And double-backtick `` `[a](docs/nope.md)` `` is ignored too.\n"
                        "Linked code label works: [`src/real.rs`](src/real.rs).\n"
                        "Percent-encoded space works: [Guide](docs/my%20guide.md).\n"
                    ),
                    "docs/my guide.md": "# Guide\n",
                    "src/real.rs": "fn main() {}\n",
                },
            )
            self.assertEqual(doc_paths.run(root), 0)

    def test_unclosed_html_comment_in_fence_and_inline_triple_backtick(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(
                root,
                {
                    "AGENTS.md": (
                        "```html\n"
                        "<!-- unclosed comment inside fenced code\n"
                        "```\n"
                        "```inline``` then stale `src/gone.rs` on line 4.\n"
                        "<!-- real comment -->\n"
                    ),
                    "src/real.rs": "fn main() {}\n",
                },
            )
            tracked = doc_paths.list_tracked_files(root)
            assert tracked is not None
            files, dirs, top = doc_paths.build_repo_index(tracked)
            findings = doc_paths.check_doc(
                "AGENTS.md",
                (root / "AGENTS.md").read_text(encoding="utf-8"),
                files=files,
                dirs=dirs,
                top_level_dirs=top,
                ignore_exact=set(),
                ignore_prefixes=(),
            )
            self.assertEqual(
                [(f.line, f.kind, f.resolved) for f in findings],
                [(4, "backtick", "src/gone.rs")],
            )

    def test_non_utf8_ignore_file_and_property_escaping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(
                root,
                {
                    "AGENTS.md": "Valid `src/real.rs`.\n",
                    "src/real.rs": "fn main() {}\n",
                },
            )
            (root / ".doc-pathsignore").write_bytes(b"\xff\xfeinvalid\n")
            self.assertEqual(doc_paths.run(root), 0)
            self.assertEqual(
                doc_paths.escape_workflow_property("docs/a:b,c%d.md"),
                "docs/a%3Ab%2Cc%25d.md",
            )

    def test_gitignore_dir_rule_leading_slash_ignore_parens_and_dot_slash_cli(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(
                root,
                {
                    ".gitignore": "src/generated/\n",
                    ".doc-pathsignore": "/src/ephemeral/\n/\n",
                    "AGENTS.md": (
                        "Dir ref `src/generated/` and ignored `src/ephemeral/out.rs`.\n"
                        "Link with parens: [Design](docs/design_(v2).md).\n"
                    ),
                    "docs/design_(v2).md": "# Design v2\n",
                    "src/main.rs": "fn main() {}\n",
                },
            )
            self.assertEqual(doc_paths.run(root, doc_files=["./AGENTS.md"]), 0)
            # Verify `./AGENTS.md` still runs backtick checks (not silently skipped).
            (root / "AGENTS.md").write_text("Stale `src/missing.rs`.\n", encoding="utf-8")
            self.assertEqual(doc_paths.run(root, doc_files=["./AGENTS.md"]), 1)


if __name__ == "__main__":
    unittest.main()
