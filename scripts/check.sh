#!/usr/bin/env bash
# Run the CI checks locally, the same commands as .github/workflows/ci.yml, and print one
# summary line per check. Keeps going after a failure so you see everything at once.
#
#   scripts/check.sh                    all checks: python agent policies bicep shell
#   scripts/check.sh python policies    only those
#   scripts/check.sh --changed          only the checks for files changed against origin/main
#                                       (committed, staged, unstaged and untracked)
#   scripts/check.sh --fix ...          run ruff --fix, ruff format and opa fmt -w first
#
# Needs uv; agent and policies need opa; bicep needs bicep, opa and jq; the shell check needs
# the ShellCheck CLI. On Linux, scripts/dev/install-tools.sh installs the CI versions. A
# missing tool fails its check (CI would fail too) instead of being skipped silently.
set -euo pipefail
cd "$(dirname "$0")/.."

all=(python agent policies bicep shell)
want=()
changed=0
fix=0
for arg in "$@"; do
  case "$arg" in
    --changed) changed=1 ;;
    --fix) fix=1 ;;
    -h|--help) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    python|agent|policies|bicep|shell) want+=("$arg") ;;
    *) echo "unknown argument: $arg (try --help)" >&2; exit 2 ;;
  esac
done

if (( changed )); then
  base=$(git merge-base HEAD origin/main 2>/dev/null || echo HEAD)
  mapfile -t files < <({ git diff --name-only "$base"; git ls-files --others --exclude-standard; } | sort -u)
  declare -A pick=()
  for f in "${files[@]}"; do
    case "$f" in
      *.py|pyproject.toml|uv.lock|packages/*/pyproject.toml) pick[python]=1 ;;
    esac
    case "$f" in
      agent-config/*|packages/agent/*|packages/tools/*|policies/rego/opsagent/authz*|policies/data/*|uv.lock)
        pick[agent]=1 ;;
    esac
    case "$f" in
      policies/*) pick[policies]=1; pick[bicep]=1 ;;
      infra/*|workloads/*|bicepconfig.json|scripts/check-bicep.sh|scripts/ci/*) pick[bicep]=1 ;;
    esac
    case "$f" in
      *.sh) pick[shell]=1 ;;
    esac
  done
  for c in "${all[@]}"; do [[ -n "${pick[$c]:-}" ]] && want+=("$c"); done
  if (( ${#want[@]} == 0 )); then
    echo "no checks needed for the changed files (${#files[@]} changed against $base)"
    exit 0
  fi
fi
(( ${#want[@]} )) || want=("${all[@]}")

need() {  # need <tool>...: fail the current check with a hint if a tool is missing
  local t
  for t in "$@"; do
    if ! command -v "$t" >/dev/null 2>&1; then
      echo "missing tool: $t (Linux: scripts/dev/install-tools.sh; otherwise see README.md)" >&2
      return 1
    fi
  done
}

check_python() {
  need uv || return 1
  uv sync --locked --quiet || return 1
  local rc=0
  uv run ruff check . || rc=1
  uv run ruff format --check . || rc=1
  uv run pyright || rc=1
  OPSAGENT_REQUIRE_OPA=1 uv run pytest --cov --cov-report=term || rc=1
  return "$rc"
}

check_agent() {
  need uv opa || return 1
  ./scripts/test-agent.sh --cov=packages/agent/src --cov-fail-under=80 --cov-report=term
}

check_policies() {
  need opa || return 1
  local rc=0
  opa fmt --list --fail policies/rego || rc=1
  opa check --strict policies/rego policies/data || rc=1
  opa test policies/rego policies/data || rc=1
  return "$rc"
}

check_bicep() {
  need bicep opa jq || return 1
  local rc=0
  ./scripts/check-bicep.sh || rc=1
  ./scripts/ci/check-deploy-paths.sh || rc=1
  return "$rc"
}

check_shell() {
  need shellcheck || return 1
  shellcheck --severity=error scripts/*.sh scripts/ci/*.sh scripts/dev/*.sh scripts/mcp/*.sh .claude/hooks/*.sh local/postgres-init/*.sh
}

if (( fix )); then
  echo "== fix: ruff and opa fmt"
  command -v uv >/dev/null 2>&1 && { uv run ruff check --fix --quiet . || true; uv run ruff format --quiet .; }
  command -v opa >/dev/null 2>&1 && opa fmt -w policies/rego
fi

declare -A result=()
failed=0
for c in "${want[@]}"; do
  echo
  echo "== $c"
  start=$SECONDS
  if "check_$c"; then
    result[$c]="ok    ($((SECONDS - start)) s)"
  else
    result[$c]="FAIL  ($((SECONDS - start)) s)"
    failed=1
  fi
done

echo
echo "== summary"
for c in "${want[@]}"; do printf '  %-9s %s\n' "$c" "${result[$c]}"; done
exit "$failed"
