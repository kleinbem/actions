"""Run the fleet's ruff rules, each file against the Python version its project targets.

ruff runs --isolated so a repo can't change the rule set. That also drops the
repo's target-version, so it is read here from the nearest pyproject.toml and
passed back in. Files on argv, relative to the repo root.
"""
import re
import subprocess
import sys
import tomllib
from collections import defaultdict
from collections.abc import Sequence
from functools import cache
from pathlib import Path

Version = tuple[int, int]

# Fixed rule set, not the repo's own (that stays the repo's pre-commit).
# S101 assert, S603/S607 subprocess with an argument list: not injection.
RULES = ("--select", "E4,E7,E9,F,S", "--ignore", "S101,S603,S607")
# S310 audits the URL scheme passed to urlopen(); tests open their own local servers.
TEST_FILES = ("**/tests/**", "test_*.py", "*_test.py", "conftest.py")

LOWER_BOUND = re.compile(r"(?:>=|~=|==|>)\s*(\d+)(?:\.(\d+))?")
TARGET = re.compile(r"py(\d)(\d+)")


def supported() -> list[Version]:
    """Target versions the ruff on PATH accepts, oldest first; empty if unknown."""
    try:
        text = subprocess.run(
            ["ruff", "check", "--help"], capture_output=True, text=True, check=False
        ).stdout
    except OSError:
        return []
    return sorted({(int(major), int(minor)) for major, minor in TARGET.findall(text)})


def floor(requires_python: str) -> Version | None:
    """Lowest Python a requires-python specifier allows: ">=3.11,<4" gives (3, 11)."""
    bounds = [(int(major), int(minor or 0)) for major, minor in LOWER_BOUND.findall(requires_python)]
    return max(bounds, default=None)


def declared(pyproject: Path) -> Version | None:
    """What a pyproject.toml targets: ruff's target-version, else requires-python."""
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        print(f"::warning file={pyproject}::no Python target read from it: {exc}")
        return None
    tool = data.get("tool")
    ruff = tool.get("ruff") if isinstance(tool, dict) else None
    target = ruff.get("target-version") if isinstance(ruff, dict) else None
    if isinstance(target, str) and (m := TARGET.fullmatch(target)):
        return int(m[1]), int(m[2])
    project = data.get("project")
    requires = project.get("requires-python") if isinstance(project, dict) else None
    return floor(requires) if isinstance(requires, str) else None


@cache
def target_of(directory: Path) -> Version | None:
    """Version from the nearest pyproject.toml at or above directory that states one."""
    pyproject = directory / "pyproject.toml"
    found = declared(pyproject) if pyproject.is_file() else None
    if found is not None or directory.parent == directory:
        return found
    return target_of(directory.parent)


def main(files: Sequence[str]) -> int:
    known = supported()
    if not known:
        print("::warning::can't read ruff's target versions: checking with its default")
    groups: defaultdict[Version | None, list[str]] = defaultdict(list)
    for name in files:
        want = target_of(Path(name).parent) if known else None
        # A floor newer (or older) than this ruff knows must not fail the run.
        groups[min(max(want, known[0]), known[-1]) if want else None].append(name)

    ignores = ",".join(f"{pattern}:S310" for pattern in TEST_FILES)
    failed = False
    for version, names in sorted(groups.items(), key=lambda group: group[0] or (0, 0)):
        flag = ["--target-version", f"py{version[0]}{version[1]}"] if version else []
        print(f"ruff, {flag[1] if flag else 'default target'}: {len(names)} file(s)", flush=True)
        ruff = subprocess.run(
            ["ruff", "check", "--no-cache", "--isolated", *RULES,
             "--per-file-ignores", ignores, *flag, "--", *names],
            check=False,
        )
        failed = failed or ruff.returncode != 0
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
