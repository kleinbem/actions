"""Verify repo-local file/directory references in AGENTS.md and docs/**/*.md exist.

Catches documentation rot when files are renamed, split, or deleted:
- Relative Markdown links (`[label](path)`) in `AGENTS.md` and `docs/**/*.md`
  must resolve to a tracked file or directory in this repository.
- Inline backticked paths (`` `dir/file.ext` ``) in live agent maps
  (`AGENTS.md` and `docs/architecture.md`) whose first segment is a tracked
  top-level directory of this repository must match a tracked file/directory
  (or a gitignored output path). Paths rooted in sibling repositories (e.g.
  `nix-config/inventory.nix` in another repo) are skipped so cross-repo
  documentation does not cause false positives.
- Paths listed in `.doc-pathsignore` (one repo-relative path or `prefix/` per
  line, `#` comments) are skipped.
"""

from __future__ import annotations

import os
import posixpath
import re
import subprocess
import sys
import urllib.parse
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
MD_LINK_RE = re.compile(r"(?<!!)\[[^\]\n]+\]\(((?:[^()\n]|\([^()\n]*\))+)\)")
INLINE_CODE_RE = re.compile(r"(?<!`)(`+)(?!`)([^\n]+?)(?<!`)\1(?!`)")

# Backticked token that looks like a clean multi-segment relative path
# (no whitespace, scheme, or placeholder characters).
PATH_TOKEN_RE = re.compile(
    r"^(?:\./)?[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+/?(?:(?::\d+(?::\d+)?)|(?:#L\d+(?:-L\d+)?))?$"
)
LINE_SUFFIX_RE = re.compile(r"(?::\d+(?::\d+)?|#L\d+(?:-L\d+)?)$")
EXTERNAL_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
PLACEHOLDER_RE = re.compile(r"[<>{}$*?]")

BACKTICK_CHECK_DOCS = frozenset({"AGENTS.md", "docs/architecture.md"})


@dataclass(frozen=True, slots=True)
class StalePath:
    """One unresolved path reference inside a documentation file."""

    doc: str
    line: int
    raw: str
    resolved: str
    kind: Literal["link", "backtick"]


def escape_workflow_message(message: str) -> str:
    """Escape `%`, CR, and LF so untrusted text cannot inject Actions commands."""
    return message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def escape_workflow_property(value: str) -> str:
    """Escape `%`, CR, LF, `:`, and `,` for GitHub Actions command properties."""
    return escape_workflow_message(value).replace(":", "%3A").replace(",", "%2C")


def list_tracked_files(cwd: Path) -> list[str] | None:
    """Return NUL-split tracked POSIX paths from `git ls-files -z`, or `None` on failure."""
    try:
        proc = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=cwd,
            capture_output=True,
            check=False,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    raw = proc.stdout.decode("utf-8", errors="surrogateescape")
    return [entry for entry in raw.split("\0") if entry]


def find_gitignored(cwd: Path, candidates: Iterable[str]) -> set[str]:
    """Return the subset of `candidates` matched by `.gitignore` via `git check-ignore`."""
    unique = sorted({c.lstrip("/") for c in candidates if c.strip("/")})
    if not unique:
        return set()
    try:
        proc = subprocess.run(
            ["git", "check-ignore", "--stdin", "-z"],
            cwd=cwd,
            input=("\0".join(unique) + "\0").encode("utf-8"),
            capture_output=True,
            check=False,
        )
    except OSError:
        return set()
    # Exit code 0 = some ignored, 1 = none ignored, 128 = error.
    if proc.returncode not in (0, 1):
        return set()
    raw = proc.stdout.decode("utf-8", errors="surrogateescape")
    return {entry.strip("/") for entry in raw.split("\0") if entry.strip("/")}


def build_repo_index(tracked_files: Iterable[str]) -> tuple[set[str], set[str], set[str]]:
    """Return `(files, dirs, top_level_dirs)` for a list of tracked POSIX paths."""
    files: set[str] = set()
    dirs: set[str] = set()
    top_level_dirs: set[str] = set()
    for path in tracked_files:
        norm = path.strip("/")
        if not norm:
            continue
        files.add(norm)
        parts = norm.split("/")
        if len(parts) > 1:
            top_level_dirs.add(parts[0])
            for idx in range(1, len(parts)):
                dirs.add("/".join(parts[:idx]))
    return files, dirs, top_level_dirs


def load_ignore_rules(cwd: Path) -> tuple[set[str], tuple[str, ...]]:
    """Read `.doc-pathsignore` into `(exact_paths, dir_prefixes)`."""
    ignore_file = cwd / ".doc-pathsignore"
    if not ignore_file.is_file():
        return set(), ()
    exact: set[str] = set()
    prefixes: list[str] = []
    try:
        text = ignore_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return set(), ()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        line = line.removeprefix("./").lstrip("/")
        if not line:
            continue
        if line.endswith("/"):
            prefixes.append(line)
            exact.add(line.rstrip("/"))
        else:
            exact.add(line)
    return exact, tuple(prefixes)


def is_ignored(candidate: str, exact: set[str], prefixes: tuple[str, ...]) -> bool:
    """Return True if `candidate` matches a `.doc-pathsignore` exact path or prefix."""
    cleaned = candidate.strip("/")
    if cleaned in exact:
        return True
    return any(cleaned.startswith(prefix) for prefix in prefixes)


def strip_fenced_and_comment_lines(text: str) -> list[tuple[int, str]]:
    """Return `(1-based line_no, line_text)` excluding fenced code blocks and HTML comments."""

    def _preserve_newlines(match: re.Match[str]) -> str:
        return "\n" * match.group(0).count("\n")

    non_fenced_lines: list[str] = []
    in_fence_char: str | None = None
    in_fence_len = 0

    for line in text.splitlines():
        fence = FENCE_RE.match(line)
        if fence:
            marker = fence.group(1)
            rest = line[fence.end() :]
            if in_fence_char is None:
                if marker[0] == "`" and "`" in rest:
                    non_fenced_lines.append(line)
                    continue
                in_fence_char = marker[0]
                in_fence_len = len(marker)
                non_fenced_lines.append("")
                continue
            if (
                marker[0] == in_fence_char
                and len(marker) >= in_fence_len
                and not rest.strip()
            ):
                in_fence_char = None
                in_fence_len = 0
                non_fenced_lines.append("")
                continue
        non_fenced_lines.append("" if in_fence_char is not None else line)

    without_comments = HTML_COMMENT_RE.sub(
        _preserve_newlines, "\n".join(non_fenced_lines)
    )
    return [
        (lineno, line)
        for lineno, line in enumerate(without_comments.splitlines(), start=1)
        if line
    ]


def _clean_link_target(raw: str) -> str | None:
    target = raw.strip()
    if not target:
        return None
    if target.startswith("<") and ">" in target:
        target = target[1 : target.index(">")].strip()
    else:
        target = target.split()[0]
    target = urllib.parse.unquote(target.split("#", 1)[0].split("?", 1)[0].strip())
    if not target:
        return None
    if EXTERNAL_SCHEME_RE.match(target):
        return None
    if target.startswith(("/", "~")) or PLACEHOLDER_RE.search(target):
        return None
    return target


def _exists_in_repo(resolved: str, files: set[str], dirs: set[str]) -> bool:
    if resolved in ("", "."):
        return True
    cleaned = resolved.strip("/")
    return cleaned in files or cleaned in dirs


def check_doc(
    doc_path: str,
    text: str,
    *,
    files: set[str],
    dirs: set[str],
    top_level_dirs: set[str],
    ignore_exact: set[str],
    ignore_prefixes: tuple[str, ...],
) -> list[StalePath]:
    """Scan a single Markdown document for stale repo-local links and backticked paths."""
    findings: list[StalePath] = []
    doc_dir = posixpath.dirname(doc_path)
    check_backticks = posixpath.normpath(doc_path) in BACKTICK_CHECK_DOCS

    for lineno, line in strip_fenced_and_comment_lines(text):
        # 1. Relative Markdown links (checked in AGENTS.md and all docs/**/*.md)
        line_without_code_spans = INLINE_CODE_RE.sub("X", line)
        for match in MD_LINK_RE.finditer(line_without_code_spans):
            raw_target = match.group(1)
            cleaned = _clean_link_target(raw_target)
            if cleaned is None:
                continue
            joined = posixpath.join(doc_dir, cleaned) if doc_dir else cleaned
            resolved = posixpath.normpath(joined)
            if resolved == "..":
                resolved = "../"
            if is_ignored(cleaned, ignore_exact, ignore_prefixes) or is_ignored(
                resolved, ignore_exact, ignore_prefixes
            ):
                continue
            if resolved.startswith("../") or not _exists_in_repo(resolved, files, dirs):
                findings.append(
                    StalePath(
                        doc=doc_path,
                        line=lineno,
                        raw=cleaned,
                        resolved=resolved,
                        kind="link",
                    )
                )

        if not check_backticks:
            continue

        # 2. Inline backticked paths rooted in a tracked top-level dir of this repo
        line_without_link_targets = MD_LINK_RE.sub(" ", line)
        for match in INLINE_CODE_RE.finditer(line_without_link_targets):
            token = match.group(2).strip()
            if not token or not PATH_TOKEN_RE.match(token):
                continue
            if PLACEHOLDER_RE.search(token):
                continue
            stripped = LINE_SUFFIX_RE.sub("", token)
            candidate = stripped.removeprefix("./")
            candidate_norm = posixpath.normpath(candidate).strip("/")
            if not candidate_norm or candidate_norm.startswith("..") or "/" not in candidate_norm:
                continue
            first_seg = candidate_norm.split("/", 1)[0]
            if first_seg not in top_level_dirs:
                continue
            if is_ignored(candidate_norm, ignore_exact, ignore_prefixes):
                continue
            if not _exists_in_repo(candidate_norm, files, dirs):
                findings.append(
                    StalePath(
                        doc=doc_path,
                        line=lineno,
                        raw=token,
                        resolved=candidate_norm,
                        kind="backtick",
                    )
                )

    return findings


def select_doc_files(tracked_files: Iterable[str]) -> list[str]:
    """Return tracked `AGENTS.md` and `docs/**/*.md` files in deterministic order."""
    docs: list[str] = []
    for path in tracked_files:
        if path == "AGENTS.md" or (path.startswith("docs/") and path.endswith(".md")):
            docs.append(path)
    return sorted(docs)


def run(cwd: Path | None = None, *, doc_files: Sequence[str] | None = None) -> int:
    """Validate documentation paths in `cwd` and emit GitHub Actions error annotations."""
    root = cwd or Path.cwd()
    tracked = list_tracked_files(root)
    if tracked is None:
        print("::error::doc-paths: git ls-files failed")
        return 1

    targets = list(doc_files) if doc_files is not None else select_doc_files(tracked)
    if not targets:
        print("doc-paths: no AGENTS.md or docs/*.md files to check")
        return 0

    files, dirs, top_level_dirs = build_repo_index(tracked)
    ignore_exact, ignore_prefixes = load_ignore_rules(root)

    raw_findings: list[StalePath] = []
    for doc in targets:
        full_path = root / doc
        try:
            text = full_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            msg = f"doc-paths: cannot read {doc}: {exc}"
            print(f"::error::{escape_workflow_message(msg)}")
            return 1
        raw_findings.extend(
            check_doc(
                doc,
                text,
                files=files,
                dirs=dirs,
                top_level_dirs=top_level_dirs,
                ignore_exact=ignore_exact,
                ignore_prefixes=ignore_prefixes,
            )
        )

    # Gitignored build/output paths referenced in backticks are not stale tracked paths.
    backtick_candidates = [
        f"{f.resolved}/" if f.raw.endswith("/") else f.resolved
        for f in raw_findings
        if f.kind == "backtick"
    ]
    gitignored = find_gitignored(root, backtick_candidates)
    all_findings = [
        f
        for f in raw_findings
        if not (f.kind == "backtick" and f.resolved.strip("/") in gitignored)
    ]

    print(f"doc-paths: checked {len(targets)} doc file(s) ({', '.join(targets)})")
    for item in all_findings:
        msg = f"{item.doc}:{item.line}: stale {item.kind} path `{item.raw}` (resolved to `{item.resolved}`)"
        escaped_doc = escape_workflow_property(item.doc)
        print(f"::error file={escaped_doc},line={item.line}::{escape_workflow_message(msg)}")
    return 1 if all_findings else 0


def main(argv: Sequence[str]) -> int:
    if len(argv) > 1:
        return run(Path(os.getcwd()), doc_files=argv[1:])
    return run(Path(os.getcwd()))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
