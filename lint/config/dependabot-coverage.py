"""Fail when a tracked manifest has no .github/dependabot.yml entry for its directory.

Dependabot has no catch-all: every ecosystem and directory must be listed, so a
new package.json or Dockerfile is silently never updated. File list on stdin.
"""
import os
import re
import sys

import yaml

# Ecosystems a directory may be covered by, per kind of manifest.
PIP = {"pip", "uv"}
TOFU = {"opentofu", "terraform"}


def needs(path):
    """(accepted ecosystems, directory) this file needs covered, or None."""
    d, name = os.path.split(path)
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return None
    if re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", path):
        return {"github-actions"}, ""
    if name in ("action.yml", "action.yaml"):
        # Composite actions are scanned only when their directory is listed.
        return ({"github-actions"}, d) if re.search(r"^\s*-?\s*uses:", text, re.MULTILINE) else None
    if name == "package.json":
        deps = re.search(r'"(dev|peer|optional)?[dD]ependencies"\s*:\s*\{\s*"', text)
        return ({"npm", "bun"}, d) if deps else None
    if name == "Cargo.lock":
        return {"cargo"}, d
    if name == "go.mod":
        return ({"gomod"}, d) if re.search(r"^require\b", text, re.MULTILINE) else None
    if name in ("pyproject.toml", "uv.lock", "Pipfile") or re.fullmatch(r"requirements[^/]*\.txt", name):
        return PIP, d
    if re.fullmatch(r"(Dockerfile|Containerfile)[^/]*", name):
        return {"docker"}, d
    if re.fullmatch(r"(docker-)?compose[^/]*\.ya?ml", name):
        return {"docker-compose"}, d
    if name == ".terraform.lock.hcl" or (name.endswith(".tf") and re.search(r'^\s*backend\s+"', text, re.MULTILINE)):
        return TOFU, d  # root modules only; child modules follow their root
    if name == "Gemfile":
        return {"bundler"}, d
    if name == "composer.json":
        return {"composer"}, d
    if name == "pom.xml":
        return {"maven"}, d
    if re.fullmatch(r"(build|settings)\.gradle(\.kts)?", name):
        return {"gradle"}, d
    if name == "devcontainer.json" or path == ".devcontainer.json":
        return {"devcontainers"}, ""
    if path == ".gitmodules":
        return {"gitsubmodule"}, ""
    return None


def norm(d):
    return "/" + d.strip("/") if d.strip("/") else "/"


def glob_re(pattern):
    # Dependabot globs: * stays within one directory, /** spans zero or more.
    out = re.escape(pattern).replace(r"/\*\*", "(/.*)?").replace(r"\*", "[^/]*")
    return re.compile(out)


def covered(eco, d, entries):
    # Only `directories` takes globs; `directory` is matched literally.
    return any(e in eco and (glob_re(p).fullmatch(d) if is_glob else p == d)
               for e, p, is_glob in entries)


def check_files(files, cfg_paths=(".github/dependabot.yml", ".github/dependabot.yaml")):
    want = {}
    for f in files:
        n = needs(f)
        if n:
            eco, d = n
            want.setdefault((frozenset(eco), norm(d)), []).append(f)

    entries, errors = [], []
    cfg = next((p for p in cfg_paths if os.path.exists(p)), None)
    if cfg:
        with open(cfg, encoding="utf-8") as fh:
            doc = yaml.safe_load(fh) or {}
        updates = doc.get("updates") if isinstance(doc, dict) else None
        if not isinstance(doc, dict) or doc.get("version") != 2:
            errors.append(f"{cfg}: needs version: 2")
        if not isinstance(updates, list):
            errors.append(f"{cfg}: updates must be a list")
            updates = []
        for i, u in enumerate(updates):
            is_glob = isinstance(u, dict) and "directories" in u
            dirs = (u["directories"] if is_glob else [u.get("directory")]) if isinstance(u, dict) else None
            if not isinstance(dirs, list) or not all(isinstance(x, str) for x in dirs):
                errors.append(f"{cfg}: updates[{i}] needs a directory string or a directories list")
                continue
            entries += [(u.get("package-ecosystem"), norm(x), is_glob) for x in dirs]

    missing = [
        (eco, d, fs)
        for (eco, d), fs in sorted(want.items(), key=lambda x: x[0][1])
        if not covered(eco, d, entries)
    ]
    out = [
        f"{cfg or '.github/dependabot.yml'}: no {'/'.join(sorted(eco))} entry for {d} ({fs[0]})"
        for eco, d, fs in missing
    ]
    out.extend(errors)
    return out


def main():
    files = [f for f in sys.stdin.read().splitlines() if f]
    problems = check_files(files)
    for line in problems:
        print(line)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
