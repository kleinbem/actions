# Architecture

High-level structure, reusable workflows, and security invariants for `kleinbem/actions`.

## System Overview

```mermaid
flowchart LR
  Consumers["Fleet Repositories (.github/workflows/*.yaml)"] --> Lint["lint/action.yaml (lint/run.sh + lint/config/)"]
  Consumers --> NixSetup["nix-setup/action.yaml"]
  Consumers --> ActionLint["actionlint/action.yaml"]
  Consumers --> LockPR["lock-pr/action.yaml & maintain-flake.yaml"]
  Consumers --> ImageBump["image-bump/action.yaml & image-bump.yaml"]
  Consumers --> Reusable[".github/workflows/{zizmor,dependabot-auto-merge,dispatch-lock-bump}.yaml"]
```

## Layout & Key Entry Points

| Path | Role | Key Entry Points |
|---|---|---|
| `lint/` | Fleet-wide static lint action (`lint/action.yaml`), orchestration script (`lint/run.sh`), pinned tool flake (`lint/flake.nix`), and checks (`doc-paths.py`, `closing-keywords.py`, `dependabot-coverage.py`, `ruff-check.py`, `action-shellcheck.py`). | `lint/action.yaml`, `lint/run.sh`, `lint/config/doc-paths.py` |
| `nix-setup/` | Shared Determinate/Nix installation, cache configuration, and optional disk cleanup (`nix-setup/action.yaml`). | `nix-setup/action.yaml` |
| `actionlint/` | Standalone GitHub Actions workflow linter (`actionlint/action.yaml`). | `actionlint/action.yaml` |
| `lock-pr/` | Automated `flake.lock` update PR creator (`lock-pr/action.yaml`, `lock-pr/lock-pr.sh`). | `lock-pr/action.yaml`, `lock-pr/lock-pr.sh` |
| `image-bump/` | OCI container image tag resolver and digest bumper (`image-bump/image_bump.py`). | `image-bump/action.yaml`, `image-bump/image_bump.py` |
| `.github/workflows/` | Reusable workflows (`maintain-flake.yaml`, `dependabot-auto-merge.yaml`, `dispatch-lock-bump.yaml`, `image-bump.yaml`, `zizmor.yaml`) and self-test CI (`ci.yaml`). | `.github/workflows/ci.yaml`, `.github/workflows/maintain-flake.yaml` |

## Invariants

1. **Full SHA pinning:** Every third-party `uses:` reference is pinned to a 40-character commit SHA with a version comment and tracked in `.github/dependabot.yml`.
2. **No inline secret interpolation:** Secrets are passed exclusively via `env:` blocks, never `${{ secrets.* }}` inside `run:` scripts.
3. **Secret-free fork CI:** `.github/workflows/ci.yaml` exercises every composite action and Python unit test suite (`lint/test_*.py`, `lock-pr/test_lock_pr.py`, `image-bump/test_image_bump.py`) without requiring repository secrets.
4. **Backwards-compatible inputs:** Action inputs and defaults form a public contract across all fleet consumers; breaking changes require a major version bump.
