#!/usr/bin/env bash
# Fleet lint: runs each check whose file types exist in the repo, reports all
# of them, and fails if any failed. Tools come from the caller's PATH.
#   LINT_CONFIG  directory with the default configs (yamllint.yaml, ...)
#   LINT_BASE / LINT_HEAD  commit range for gitleaks; empty scans the tree
#   LINT_SKIP    space-separated check names to skip (each needs a reason in the caller)
set -uo pipefail

cfg=${LINT_CONFIG:?LINT_CONFIG must point at the default configs}
skip=" ${LINT_SKIP:-} "
failed=()
ran=()

# Tracked files only: build outputs and vendored checkouts stay out. NUL-
# separated, since git quotes unusual names (spaces, umlauts) and a quoted
# path no longer matches its extension.
mapfile -d '' -t files < <(git ls-files -z)
match() { printf '%s\n' "${files[@]}" | grep -E "$1" || true; }

check() {
  local name=$1; shift
  if [[ $skip == *" $name "* ]]; then echo "::notice::$name skipped by LINT_SKIP"; return; fi
  echo "::group::$name"
  if "$@"; then echo "::endgroup::"; ran+=("$name"); else
    echo "::endgroup::"; echo "::error::$name failed"; failed+=("$name"); fi
}

# --- secrets ---
gitleaks_run() {
  local conf=()
  [ -f .gitleaks.toml ] || conf=(--config "$cfg/gitleaks.toml")
  if [ -n "${LINT_BASE:-}" ] && [ -n "${LINT_HEAD:-}" ]; then
    # remerge: a merge's own changes (conflict resolutions), not its parents'.
    gitleaks git --redact --no-banner "${conf[@]}" \
      --log-opts="--diff-merges=remerge ${LINT_BASE}..${LINT_HEAD}" .
  else
    gitleaks dir --redact --no-banner "${conf[@]}" .
  fi
}
check gitleaks gitleaks_run

# --- external closing keywords ---
check closing-keywords python3 "$cfg/closing-keywords.py"

# --- GitHub Actions ---
mapfile -t wfs < <(match '^\.github/workflows/[^/]+\.ya?ml$')
mapfile -t acts < <(match '(^|/)action\.ya?ml$')
if [ ${#wfs[@]} -gt 0 ]; then
  check actionlint actionlint -shellcheck=shellcheck "${wfs[@]}"
fi
if [ ${#acts[@]} -gt 0 ]; then
  check action-shellcheck python3 "$cfg/action-shellcheck.py" "${acts[@]}"
fi
if [ ${#wfs[@]} -gt 0 ] || [ ${#acts[@]} -gt 0 ] || [ -f .github/dependabot.yml ]; then
  check zizmor zizmor --min-severity medium --format plain .
fi

# --- shell ---
mapfile -t shs < <(
  for f in "${files[@]}"; do
    [ -f "$f" ] || continue
    case ${f##*/} in
      *.sh|*.bash) echo "$f" ;;
      *.*) ;;
      *) head -c 64 "$f" 2>/dev/null | head -1 | grep -qE '^#!.*\b(ba)?sh\b' && echo "$f" ;;
    esac
  done)
if [ ${#shs[@]} -gt 0 ]; then
  # SC1091: sourced files are often generated or live outside the repo.
  check shellcheck shellcheck -e SC1091 "${shs[@]}"
fi

# --- Nix ---
# The Clippy of Nix: deadnix finds unused bindings and arguments, statix
# anti-patterns. statix walks the tree itself, so a repo's statix.toml
# `ignore` applies (it doesn't for files named one by one); in CI the
# checkout holds only tracked files. A repo's .deadnixignore lists files
# deadnix skips, one path per line: generated files it can't keep clean.
mapfile -t nixs < <(match '\.nix$')
if [ ${#nixs[@]} -gt 0 ]; then
  dnixs=("${nixs[@]}")
  if [ -f .deadnixignore ]; then
    # Tolerate CRLF, stray whitespace and a leading ./ in the entries. An
    # unreadable file checks everything rather than nothing.
    if ign=$(sed -e 's/\r$//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' \
        -e 's|^\./||' .deadnixignore); then
      ign=$(grep -vE '^(#|$)' <<<"$ign")
      [ -n "$ign" ] && mapfile -t dnixs < <(printf '%s\n' "${nixs[@]}" | grep -vxF -f <(printf '%s\n' "$ign"))
    else
      echo "::warning::can't read .deadnixignore: deadnix checks every file"
    fi
  fi
  if [ ${#dnixs[@]} -gt 0 ]; then
    check deadnix deadnix --fail "${dnixs[@]}"
  else
    echo "::notice::deadnix skipped: every .nix file is in .deadnixignore"
  fi
  check statix statix check .
fi

# --- YAML ---
mapfile -t ymls < <(match '\.ya?ml$')
if [ ${#ymls[@]} -gt 0 ]; then
  ycfg=()
  [ -f .yamllint ] || [ -f .yamllint.yaml ] || [ -f .yamllint.yml ] || ycfg=(-c "$cfg/yamllint.yaml")
  check yamllint yamllint -s "${ycfg[@]}" "${ymls[@]}"
fi

# --- Python ---
mapfile -t pys < <(match '\.py$')
if [ ${#pys[@]} -gt 0 ]; then
  # The fleet's rule set, not the repo's own; only the Python version comes
  # from the repo's pyproject.toml. The script holds both.
  check ruff python3 "$cfg/ruff-check.py" "${pys[@]}"
fi

# --- Markdown ---
mapfile -t mds < <(match '\.md$')
if [ ${#mds[@]} -gt 0 ]; then
  mcfg=()
  found=
  for c in .markdownlint{,-cli2}.{jsonc,json,yaml,yml,cjs,mjs}; do [ -f "$c" ] && found=1; done
  [ -n "$found" ] || mcfg=(--config "$cfg/markdownlint.yaml")
  check markdownlint markdownlint-cli2 "${mcfg[@]}" "${mds[@]}"
fi

# --- Doc path references ---
mapfile -t agent_docs < <(match '^(AGENTS\.md|docs/.*\.md)$')
if [ ${#agent_docs[@]} -gt 0 ]; then
  check doc-paths python3 "$cfg/doc-paths.py" "${agent_docs[@]}"
fi

# --- Dockerfiles ---
mapfile -t dockers < <(match '(^|/)(Dockerfile|Containerfile)[^/]*$|\.dockerfile$')
if [ ${#dockers[@]} -gt 0 ]; then
  hc=()
  [ -f .hadolint.yaml ] || hc=(--config "$cfg/hadolint.yaml")
  check hadolint hadolint "${hc[@]}" "${dockers[@]}"
fi

# --- OpenTofu ---
mapfile -t tfdirs < <(match '\.tf$' | while IFS= read -r f; do dirname "$f"; done | sort -u)
tofu_run() {
  local d rc=0
  tofu fmt -check -recursive -diff . || rc=1
  for d in "${tfdirs[@]}"; do
    (cd "$d" && tofu init -backend=false -input=false -no-color >/dev/null \
      && tofu validate -no-color) || { echo "tofu validate failed in $d"; rc=1; }
  done
  return $rc
}
tflint_run() {
  local d rc=0
  for d in "${tfdirs[@]}"; do
    local c=()
    [ -f "$d/.tflint.hcl" ] || c=(--config "$cfg/tflint.hcl")
    (cd "$d" && tflint --init "${c[@]}" >/dev/null && tflint --no-color "${c[@]}") || rc=1
  done
  return $rc
}
if [ ${#tfdirs[@]} -gt 0 ]; then
  check tofu tofu_run
  check tflint tflint_run
  tic=()
  [ -f .trivyignore ] || [ -f .trivyignore.yaml ] || tic=(--ignorefile "$cfg/trivyignore.yaml")
  check trivy trivy config --quiet --severity HIGH,CRITICAL --exit-code 1 "${tic[@]}" .
fi

# --- dependencies ---
# Every manifest needs a dependabot.yml entry; Dependabot skips unlisted ones silently.
dependabot_coverage_run() { printf '%s\n' "${files[@]}" | python3 "$cfg/dependabot-coverage.py"; }
check dependabot-coverage dependabot_coverage_run
if [ -n "$(match '(^|/)(Cargo\.lock|package-lock\.json|pnpm-lock\.yaml|yarn\.lock|uv\.lock|poetry\.lock|requirements[^/]*\.txt|go\.mod)$')" ]; then
  check osv-scanner osv-scanner scan source -r .
fi

# --- CodeRabbit opt-in ---
# CodeRabbit reviews only PRs labelled cr-review (about one review per hour and
# repo on the free plan). Risky paths must carry the label; for the rest the
# author decides (agent-ops skill). Private repos have no CodeRabbit, and it
# skips bot PRs anyway.
cr_review_paths='^\.github/|\.tf$|(^|/)\.sops\.ya?ml$|(^|/)[^/]*(secret|sops|ssh|firewall|network|wireguard|auth|tls|cert)[^/]*(/|$)'
cr_review_run() {
  local list f labels risky=()
  list=$(mktemp)
  # NUL-separated: git quotes unusual names, and a quoted path no longer matches.
  if ! git diff -z --name-only "$LINT_PR_BASE...$LINT_PR_HEAD" >"$list"; then
    echo "can't diff $LINT_PR_BASE...$LINT_PR_HEAD: check out with fetch-depth: 0"
    rm -f "$list"; return 1
  fi
  while IFS= read -r -d '' f; do
    [[ $f =~ $cr_review_paths ]] && risky+=("$f")
  done <"$list"
  rm -f "$list"
  [ ${#risky[@]} -gt 0 ] || return 0
  labels=$(gh api "repos/$GITHUB_REPOSITORY/issues/$LINT_PR/labels" --jq '.[].name') || return 1
  if grep -qx cr-review <<<"$labels"; then return 0; fi
  echo "Risky paths touched without cr-review label:"
  printf '  %s\n' "${risky[@]}"
  if [ -n "${LINT_STEWARD_TOKEN:-}" ] && command -v curl >/dev/null; then
    local steward_url=${LINT_STEWARD_URL:-https://steward.kleinbem.dev}
    if curl -fsS --max-time 10 -X POST "${steward_url%/}/api/v1/reviews" \
      -H "Authorization: Bearer $LINT_STEWARD_TOKEN" \
      -H 'Content-Type: application/json' \
      -d "{\"repo\":\"$GITHUB_REPOSITORY\",\"pr\":$LINT_PR}" >/dev/null; then
      echo "Queued $GITHUB_REPOSITORY#$LINT_PR in coderabbit-steward (non-blocking)."
    else
      echo "Warning: failed to reach coderabbit-steward; continuing non-blocking."
    fi
  else
    echo "Continuing non-blocking (Revue + coderabbit-steward cover post-cooldown/post-merge review)."
  fi
  return 0
}
if [ -n "${LINT_PR:-}" ] && [ "${LINT_PRIVATE:-}" != true ] && [ "${LINT_PR_BOT:-}" != true ]; then
  check cr-review cr_review_run
fi

echo
echo "passed: ${ran[*]:-none}"
if [ ${#failed[@]} -gt 0 ]; then
  echo "failed: ${failed[*]}"
  exit 1
fi
