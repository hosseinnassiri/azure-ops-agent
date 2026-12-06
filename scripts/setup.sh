#!/usr/bin/env bash
# Recreate the whole POC from scratch, or finish a partial setup. Safe to re-run: every
# step skips or updates what already exists. Run from the repo root in Git Bash (Windows),
# or bash on macOS/Linux, as the subscription Owner. If `gh auth login` won't prompt in Git
# Bash, run it once in PowerShell first. Each `uv run opsagent` call can take ~20 s to start
# on Windows (Defender scans .venv); step 6 is slow, not stuck.
#
#   scripts/setup.sh --subscription "Visual Studio Professional Subscription" \
#                    --budget-emails you@example.com
#
# Steps
#   1. checks tools (az, gh, jq, docker, uv, openssl) and sign-ins (az, gh)
#   2. Azure bootstrap: agent app registration + certificate, resource groups, identities, RBAC
#   3. GitHub bootstrap: environments, variables (incl. OPSAGENT_BUDGET_EMAILS), labels,
#      branch protection
#   4. local stack: local/.env, Docker Compose (Postgres, Neo4j, OPA, Langfuse), sandbox image
#   5. deploys through GitHub Actions: deploy-governance, deploy-agent-lz, deploy-vending
#      (workload landing zones, then the GitHub environments for them), and deploy-refapi with
#      --with-refapi. Runs on the vend, opsagent and refapi-prod environments wait for your
#      approval in the browser; the script prints the link and waits.
#   6. local/.env again (Foundry endpoint, Log Analytics), graph migrate + sync, a first ask
#
# Options
#   --subscription <name|id>   default: AZURE_SUBSCRIPTION_ID, else az's current subscription
#   --budget-emails <a,b>      default: OPSAGENT_BUDGET_EMAILS, else the existing repo variable
#   --with-refapi              also deploy the reference workload (dev, test; prod on approval)
#   --skip-deploy              stop after step 4
#   --no-ask                   skip the first agent question
#   --check                    only run scripts/doctor.sh (read-only preflight) and stop
set -euo pipefail
cd "$(dirname "$0")/.."

subscription=${AZURE_SUBSCRIPTION_ID:-}
budget_emails=${OPSAGENT_BUDGET_EMAILS:-}
with_refapi=0 skip_deploy=0 ask=1
while [[ $# -gt 0 ]]; do
  case $1 in
    --subscription) subscription=$2; shift 2 ;;
    --budget-emails) budget_emails=$2; shift 2 ;;
    --with-refapi) with_refapi=1; shift ;;
    --skip-deploy) skip_deploy=1; shift ;;
    --no-ask) ask=0; shift ;;
    --check) exec bash scripts/doctor.sh ;;
    -h|--help) sed -n '2,30p' "$0"; exit 0 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
done

step() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
die() { echo "error: $*" >&2; exit 1; }

# Git Bash rewrites arguments that start with / (Azure resource IDs) into Windows paths.
export MSYS_NO_PATHCONV=1
# An activated venv's path is passed unconverted under MSYS_NO_PATHCONV and uv warns about
# it; uv run uses the project's .venv anyway.
unset VIRTUAL_ENV
# winget puts tools in WinGet\Links, which a Git Bash window opened earlier may not have
# on PATH yet; Docker Desktop's CLI folder likewise.
if [[ -n "${LOCALAPPDATA:-}" ]] && command -v cygpath >/dev/null; then
  winget=$(cygpath "$LOCALAPPDATA")/Microsoft/WinGet
  for dir in "$winget/Links" "$winget"/Packages/jqlang.jq_* \
             "$(cygpath "${PROGRAMFILES:-C:\\Program Files}")/Docker/Docker/resources/bin"; do
    if [[ -d "$dir" && ":$PATH:" != *":$dir:"* ]]; then PATH="$PATH:$dir"; fi
  done
  export PATH
fi

step "1/6 tools and sign-ins"
missing=()
for tool in az gh jq docker uv openssl; do command -v "$tool" >/dev/null || missing+=("$tool"); done
if ((${#missing[@]})); then
  echo "missing: ${missing[*]}" >&2
  echo "Windows: winget install Microsoft.AzureCLI GitHub.cli jqlang.jq astral-sh.uv Docker.DockerDesktop" >&2
  echo "then open a new Git Bash window" >&2
  exit 1
fi
docker info >/dev/null 2>&1 || die "Docker is not running (start Docker Desktop)"
# A clone made before .gitattributes keeps CRLF scripts; bash and the Postgres init fail on them.
# (Counted with tr: Git Bash's grep does not match a bare \r pattern reliably.)
crlf=()
for f in scripts/*.sh local/postgres-init/*.sh; do
  if [[ $(tr -dc '\r' <"$f" | wc -c) -gt 0 ]]; then crlf+=("$f"); fi
done
if ((${#crlf[@]})); then
  echo "Windows line endings in: ${crlf[*]}" >&2
  die "delete those files, then: git checkout -- scripts local/postgres-init"
fi
az account show >/dev/null 2>&1 || az login >/dev/null
gh auth status >/dev/null 2>&1 || gh auth login
if [[ -n "$subscription" ]]; then az account set --subscription "$subscription"; fi
AZURE_SUBSCRIPTION_ID=$(az account show --query id -o tsv)
export AZURE_SUBSCRIPTION_ID
echo "subscription: $(az account show --query name -o tsv) ($AZURE_SUBSCRIPTION_ID)"
REPO=$(gh repo view --json nameWithOwner -q .nameWithOwner)
export REPO
echo "repository:   $REPO"

step "2/6 Azure bootstrap"
bash scripts/bootstrap-azure.sh

step "3/6 GitHub bootstrap"
bash scripts/bootstrap-github.sh
if [[ -n "$budget_emails" ]]; then
  gh variable set OPSAGENT_BUDGET_EMAILS --repo "$REPO" --body "$budget_emails"
elif ! gh variable get OPSAGENT_BUDGET_EMAILS --repo "$REPO" >/dev/null 2>&1; then
  die "pass --budget-emails (budget alerts go there)"
fi

step "4/6 local stack"
bash scripts/local-env.sh
docker compose -f local/docker-compose.yml --env-file local/.env up -d --wait
# Code sandbox for change runs (opsagent change); the first build takes a few minutes.
docker build --quiet -t opsagent-sandbox:local local/sandbox >/dev/null
uv sync --all-packages

if ((skip_deploy)); then
  echo "stopped before deploys (--skip-deploy)"
  exit 0
fi

# Starts a workflow on main and waits for it. Approval gates pause the run until you approve.
run_workflow() {
  local wf=$1 last id url
  # The newest run id before we start; the new run is the first one above it (no clock skew).
  last=$(gh run list --repo "$REPO" --workflow "$wf" --limit 1 --json databaseId -q '.[0].databaseId // 0')
  gh workflow run "$wf" --repo "$REPO" --ref main
  id=
  for _ in $(seq 30); do
    id=$(gh run list --repo "$REPO" --workflow "$wf" --event workflow_dispatch --limit 5 \
      --json databaseId -q "[.[] | select(.databaseId > $last)][0].databaseId // empty")
    [[ -n "$id" ]] && break
    sleep 2
  done
  [[ -n "$id" ]] || die "could not find the $wf run"
  url=$(gh run view "$id" --repo "$REPO" --json url -q .url)
  echo "$wf: $url"
  echo "  (if it waits for review: open the link, Review deployments, Approve)"
  gh run watch "$id" --repo "$REPO" --exit-status --interval 15 >/dev/null \
    || die "$wf failed: $url"
  echo "$wf: succeeded"
}

step "5/6 deploys (GitHub Actions)"
run_workflow deploy-governance.yml
run_workflow deploy-agent-lz.yml
# Workload landing zones (refapi's included), then their GitHub environments' client IDs.
run_workflow deploy-vending.yml
bash scripts/bootstrap-github.sh >/dev/null
if ((with_refapi)); then run_workflow deploy-refapi.yml; fi

step "6/6 agent"
bash scripts/local-env.sh
uv run opsagent graph migrate
uv run opsagent graph sync --full
if ((ask)); then
  uv run opsagent ask --no-input "Summarise the estate: resource groups, what runs in each, and the main dependencies."
fi

cat <<OUT

Setup done.
  Langfuse:  http://127.0.0.1:3000 (login in local/.env: LANGFUSE_ADMIN_EMAIL / LANGFUSE_ADMIN_PASSWORD)
  Neo4j:     http://127.0.0.1:7474
  Chat:      uv run opsagent chat
OUT
