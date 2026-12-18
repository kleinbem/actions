"""Block GitHub closing keywords before external repository issue or PR links.

When a commit or squash-merged PR body on the default branch contains a GitHub
closing keyword (`fix`, `fixes`, `closes`, `resolves`, ...) right before an
external `owner/repo#123` reference or issue/PR URL — even inside phrases like
`Upstream fix: NixOS/nixpkgs#603855` or `the posthog fix NixOS/nixpkgs#578265` —
GitHub automatically closes the external issue or PR if the merging user has
triage rights there.

On pull requests (`LINT_PR` set), any external closing keyword in the PR title,
PR body, or `LINT_BASE..LINT_HEAD` commit messages (or unreadable PR/commit
inputs) fails the check. On pushes without `LINT_PR`, commit-range matches emit
`::warning::` so an already-landed merge commit surfaces visibly without wedging
the default branch.
"""
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

KEYWORDS = r"(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)"
_OWNER = r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
_REPO_PATH = rf"{_OWNER}/[A-Za-z0-9_.-]+"
_MD_TITLE = r'(?:\s+(?:"[^"\n]*"|\'[^\'\n]*\'|\([^)\n]*\)))?'

_MD_REF = (
    r"\[[^\]\n]+\]\(\s*(?:"
    rf"<https?://github\.com/(?P<md_ang_repo>{_REPO_PATH})/(?:issues|pull)/(?P<md_ang_num>\d+)\b[^>\s]*>"
    rf"|https?://github\.com/(?P<md_repo>{_REPO_PATH})/(?:issues|pull)/(?P<md_num>\d+)\b[^)\s]*"
    rf"){_MD_TITLE}\s*\)"
)
_URL_REF = (
    r"(?:"
    rf"<https?://github\.com/(?P<auto_repo>{_REPO_PATH})/(?:issues|pull)/(?P<auto_num>\d+)\b[^>\s]*>"
    rf"|https?://github\.com/(?P<url_repo>{_REPO_PATH})/(?:issues|pull)/(?P<url_num>\d+)\b(?:[/?#][^\s,)>]*)?"
    r")"
)
_SHORT_REF = rf"(?<![A-Za-z0-9_./-])(?P<short_repo>{_REPO_PATH})#(?P<short_num>\d+)\b"
_LOCAL_REF = r"(?:(?<![A-Za-z0-9_./-])#\d+\b|\bGH-\d+\b)"

_ANY_REF_NO_GROUPS = (
    r"[*_~]*(?:"
    rf"\[[^\]\n]+\]\(\s*(?:<https?://github\.com/{_REPO_PATH}/(?:issues|pull)/\d+\b[^>\s]*>|https?://github\.com/{_REPO_PATH}/(?:issues|pull)/\d+\b[^)\s]*){_MD_TITLE}\s*\)"
    rf"|<https?://github\.com/{_REPO_PATH}/(?:issues|pull)/\d+\b[^>\s]*>"
    rf"|https?://github\.com/{_REPO_PATH}/(?:issues|pull)/\d+\b(?:[/?#][^\s,)>]*)?"
    rf"|(?<![A-Za-z0-9_./-]){_REPO_PATH}#\d+\b"
    r"|(?<![A-Za-z0-9_./-])#\d+\b"
    r"|\bGH-\d+\b"
    r")[*_~]*"
)

IGNORED_MARKDOWN_RE = re.compile(
    r"<!--[\s\S]*?-->|```[\s\S]*?```|~~~[\s\S]*?~~~|`[^`\n]+`"
)
REF_RE = re.compile(f"{_MD_REF}|{_URL_REF}|{_SHORT_REF}|{_LOCAL_REF}", re.IGNORECASE)
CLAUSE_RE = re.compile(
    rf"(?<![A-Za-z0-9-])(?<![A-Za-z0-9]_)(?P<keyword>{KEYWORDS})(?:[*_~]*\s*:[*_~\s]*|[*_~]*\s+[*_~]*)"
    rf"(?P<refs>{_ANY_REF_NO_GROUPS}(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+){_ANY_REF_NO_GROUPS})*)",
    re.IGNORECASE,
)
REMOTE_RE = re.compile(
    r"(?:ssh\.)?github\.com(?::\d+)?[:/]+(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Finding:
    """One external closing-keyword occurrence in a PR field or commit."""

    source: str
    keyword: str
    target: str
    snippet: str


def escape_workflow_message(message: str) -> str:
    """Escape `%`, CR, and LF so untrusted text cannot inject Actions commands."""
    return message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def normalize_repo(repo: str) -> str:
    """Lowercase `owner/repo` without a trailing `.git` or slash."""
    cleaned = repo.strip().strip("/")
    if cleaned.lower().endswith(".git"):
        cleaned = cleaned[:-4]
    return cleaned.lower()


def find_external_closes(
    text: str,
    *,
    source: str,
    current_repo: str | None = None,
) -> list[Finding]:
    """Return all closing-keyword references in `text` targeting another repo."""
    allowed = {normalize_repo(current_repo)} if current_repo else set()
    scrubbed = IGNORED_MARKDOWN_RE.sub(" ", text)
    findings: list[Finding] = []
    for clause in CLAUSE_RE.finditer(scrubbed):
        keyword = clause.group("keyword")
        snippet = " ".join(clause.group(0).split())
        for ref in REF_RE.finditer(clause.group("refs")):
            raw_repo = (
                ref.group("md_ang_repo")
                or ref.group("md_repo")
                or ref.group("auto_repo")
                or ref.group("url_repo")
                or ref.group("short_repo")
            )
            num = (
                ref.group("md_ang_num")
                or ref.group("md_num")
                or ref.group("auto_num")
                or ref.group("url_num")
                or ref.group("short_num")
            )
            if not raw_repo or not num:
                continue
            repo_clean = raw_repo[:-4] if raw_repo.lower().endswith(".git") else raw_repo
            if normalize_repo(repo_clean) in allowed:
                continue
            findings.append(
                Finding(
                    source=source,
                    keyword=keyword,
                    target=f"{repo_clean}#{num}",
                    snippet=snippet,
                )
            )
    return findings


def detect_origin_repo(cwd: Path | None = None) -> str | None:
    """Infer `owner/repo` from git's `origin` remote when outside Actions."""
    try:
        proc = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    match = REMOTE_RE.search(proc.stdout.strip())
    return match.group("repo") if match else None


def read_pr_from_api(repo: str, pr_number: str, token: str) -> tuple[str, str] | None:
    """Fetch live `(title, body)` via `gh api` so reruns see `gh pr edit` changes."""
    env = {**os.environ, "GH_TOKEN": token}
    try:
        proc = subprocess.run(
            ["gh", "api", f"repos/{repo}/pulls/{pr_number}"],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    title = data.get("title")
    body = data.get("body")
    return (
        title if isinstance(title, str) else "",
        body if isinstance(body, str) else "",
    )


def read_pr_from_event(event_path: Path) -> tuple[str, str, str | None] | None:
    """Read `(title, body, repo_full_name)` from `$GITHUB_EVENT_PATH`."""
    try:
        data = json.loads(event_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    pr = data.get("pull_request")
    if not isinstance(pr, dict):
        return None
    title = pr.get("title")
    body = pr.get("body")
    repo_obj = data.get("repository")
    repo_name = repo_obj.get("full_name") if isinstance(repo_obj, dict) else None
    return (
        title if isinstance(title, str) else "",
        body if isinstance(body, str) else "",
        repo_name if isinstance(repo_name, str) else None,
    )


def read_commits(
    base: str,
    head: str,
    *,
    cwd: Path | None = None,
) -> list[tuple[str, str]] | None:
    """Return `(short_sha, full_message)` for commits in `base..head`, or `None` on failure."""
    if base.startswith("-") or head.startswith("-"):
        return None
    try:
        proc = subprocess.run(
            ["git", "log", "--format=%h%x1f%B%x00", f"{base}..{head}"],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    commits: list[tuple[str, str]] = []
    for entry in proc.stdout.split("\x00"):
        record = entry.strip()
        if not record or "\x1f" not in record:
            continue
        sha, message = record.split("\x1f", 1)
        commits.append((sha.strip(), message))
    return commits


def emit(findings: Iterable[Finding], *, level: str) -> int:
    """Print escaped GitHub workflow annotations for `findings` and return their count."""
    count = 0
    for item in findings:
        count += 1
        msg = (
            f"{item.source} uses closing keyword '{item.keyword}' before "
            f"external reference '{item.target}' ({item.snippet!r}). GitHub auto-closes "
            f"external issues/PRs on default-branch merge; write 'upstream: {item.target}' "
            f"or 'tracking: {item.target}' instead."
        )
        print(f"::{level}::{escape_workflow_message(msg)}")
    return count


def run(env: Mapping[str, str], *, cwd: Path | None = None) -> int:
    """Execute the check using CI environment variables."""
    pr_number = env.get("LINT_PR", "").strip()
    zero_sha = "0" * 40
    raw_base = env.get("LINT_BASE", "").strip() or env.get("LINT_PR_BASE", "").strip()
    raw_head = env.get("LINT_HEAD", "").strip() or env.get("LINT_PR_HEAD", "").strip()
    base = "" if raw_base == zero_sha else raw_base
    head = "" if raw_head == zero_sha else raw_head
    repo = env.get("GITHUB_REPOSITORY", "").strip() or None
    event_file = env.get("GITHUB_EVENT_PATH", "").strip()

    event_pr: tuple[str, str, str | None] | None = None
    if event_file:
        event_pr = read_pr_from_event(Path(event_file))
        if repo is None and event_pr is not None and event_pr[2]:
            repo = event_pr[2]
    if repo is None:
        repo = detect_origin_repo(cwd)

    findings: list[Finding] = []
    checked: list[str] = []
    input_error = False

    if pr_number:
        pr_text: tuple[str, str] | None = None
        token = env.get("GH_TOKEN", "").strip()
        if repo and token and env.get("LINT_PRIVATE") != "true":
            pr_text = read_pr_from_api(repo, pr_number, token)
        if pr_text is None and event_pr is not None:
            pr_text = (event_pr[0], event_pr[1])
        if pr_text is None:
            msg = f"closing-keywords: could not read PR #{pr_number} title/body"
            print(f"::error::{escape_workflow_message(msg)}")
            input_error = True
        else:
            title, body = pr_text
            checked.append(f"PR #{pr_number}")
            findings.extend(
                find_external_closes(title, source=f"PR #{pr_number} title", current_repo=repo)
            )
            findings.extend(
                find_external_closes(body, source=f"PR #{pr_number} body", current_repo=repo)
            )

    if base and head:
        commits = read_commits(base, head, cwd=cwd)
        if commits is None:
            level = "error" if pr_number else "warning"
            msg = f"closing-keywords: could not read git commit range {base}..{head}"
            print(f"::{level}::{escape_workflow_message(msg)}")
            if pr_number:
                input_error = True
        else:
            checked.append(f"{len(commits)} commit(s)")
            for sha, message in commits:
                findings.extend(
                    find_external_closes(message, source=f"commit {sha}", current_repo=repo)
                )

    if input_error:
        if findings:
            emit(findings, level="error")
        return 1

    if not checked:
        print("closing-keywords: no PR metadata or commit range in environment")
        return 0

    print(f"closing-keywords ({repo or 'unknown repo'}): checked {', '.join(checked)}")
    if not findings:
        return 0

    if pr_number:
        emit(findings, level="error")
        return 1
    emit(findings, level="warning")
    return 0


def main(argv: Sequence[str]) -> int:
    del argv
    return run(os.environ)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
