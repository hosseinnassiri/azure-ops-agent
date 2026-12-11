#!/usr/bin/env bash
# Read-only preflight: checks what setup.sh and the deploy workflows rely on, and says what
# to fix. Changes nothing. Also runs as `scripts/setup.sh --check`.
#
#   scripts/doctor.sh            everything
#   scripts/doctor.sh --offline  only what needs no sign-in (tools, line endings, scripts)
#
# Exit code 1 if any check fails; warnings don't fail.
set -uo pipefail
cd "$(dirname "$0")/.."

offline=0
[[ ${1:-} == --offline ]] && offline=1

export MSYS_NO_PATHCONV=1
unset VIRTUAL_ENV
if [[ -n "${LOCALAPPDATA:-}" ]] && command -v cygpath >/dev/null; then
  winget=$(cygpath "$LOCALAPPDATA")/Microsoft/WinGet
  for dir in "$winget/Links" "$winget"/Packages/jqlang.jq_* \
             "$(cygpath "${PROGRAMFILES:-C:\\Program Files}")/Docker/Docker/resources/bin"; do
    if [[ -d "$dir" && ":$PATH:" != *":$dir:"* ]]; then PATH="$PATH:$dir"; fi
  done
fi

failed=0 warned=0
ok() { printf '  \033[32mok\033[0m    %s\n' "$*"; }
bad() { printf '  \033[31mFAIL\033[0m  %s\n' "$*"; failed=$((failed + 1)); }
warn() { printf '  \033[33mwarn\033[0m  %s\n' "$*"; warned=$((warned + 1)); }
section() { printf '\n\033[1m%s\033[0m\n' "$*"; }

section "tools"
for tool in az gh jq docker uv openssl; do
  if command -v "$tool" >/dev/null; then ok "$tool"; else bad "$tool missing (winget install, then a new Git Bash window)"; fi
done

section "repository"
crlf=()
for f in scripts/*.sh scripts/ci/*.sh local/postgres-init/*.sh; do
  [[ -f $f ]] || continue
  if [[ $(tr -dc '\r' <"$f" | wc -c) -gt 0 ]]; then crlf+=("$f"); fi
done
if ((${#crlf[@]})); then
  bad "Windows line endings in ${crlf[*]} (delete them, then: git checkout -- scripts local/postgres-init)"
else
  ok "scripts have LF line endings"
fi
syntax=()
for f in scripts/*.sh scripts/ci/*.sh; do bash -n "$f" 2>/dev/null || syntax+=("$f"); done
if ((${#syntax[@]})); then bad "bash syntax errors in ${syntax[*]}"; else ok "scripts parse"; fi

if ((offline)); then
  section "summary"
  echo "  $failed failed, $warned warnings (offline: sign-ins, Azure, GitHub and the local stack skipped)"
  exit $((failed > 0))
fi

section "local stack"
if docker info >/dev/null 2>&1; then
  ok "Docker is running"
  if [[ -f local/.env ]]; then
    unhealthy=$(docker compose -f local/docker-compose.yml --env-file local/.env ps --format '{{.Service}} {{.State}} {{.Health}}' 2>/dev/null \
      | awk '$2 != "running" || ($3 != "" && $3 != "healthy") {print $1}' | tr '\n' ' ')
    running=$(docker compose -f local/docker-compose.yml --env-file local/.env ps -q 2>/dev/null | wc -l)
    if ((running == 0)); then warn "compose stack is down (docker compose -f local/docker-compose.yml --env-file local/.env up -d --wait)"
    elif [[ -n $unhealthy ]]; then bad "compose services not healthy: $unhealthy"
    else ok "compose stack up ($running containers)"; fi
    # OPA serves the policies it loaded; --watch can miss a git pull on a Windows bind mount,
    # and then new tools are denied as "not on the allow list". Compare with the files.
    if ((running > 0)) && policies=$(curl -fsS --max-time 5 http://127.0.0.1:8181/v1/policies 2>/dev/null); then
      stale=()
      while IFS= read -r f; do
        # Ids are the paths OPA was given, with or without the leading slash by version.
        loaded=$(jq -r --arg id "policies/${f#policies/}" '.result[] | select(.id == $id or .id == "/" + $id) | .raw' <<<"$policies" | tr -d '\r')
        [[ "$loaded" == "$(tr -d '\r' <"$f")" ]] || stale+=("${f#policies/rego/}")
      done < <(find policies/rego -name '*.rego' ! -name '*_test.rego' | sort)
      if ((${#stale[@]})); then
        bad "OPA serves old policies (${stale[*]}): docker compose -f local/docker-compose.yml --env-file local/.env restart opa"
      else
        ok "OPA serves the policies on disk"
      fi
    fi
  fi
  if docker image inspect opsagent-sandbox:local >/dev/null 2>&1; then
    ok "sandbox image opsagent-sandbox:local exists"
    if docker run --rm --entrypoint test opsagent-sandbox:local -f /opt/bicep-mcp/Azure.Bicep.McpServer.dll; then
      ok "sandbox image has the Bicep MCP server"
    else
      warn "sandbox image predates the Bicep MCP server: rebuild it (docker build -t opsagent-sandbox:local local/sandbox)"
    fi
    # The scripts baked into the image must match local/sandbox/bin, or runs use old ones.
    image_sums=$(docker run --rm --entrypoint sh opsagent-sandbox:local -c 'cd /opt/opsagent/bin && sha256sum *' 2>/dev/null)
    old=()
    for f in local/sandbox/bin/*; do
      sum=$(tr -d '\r' <"$f" | sha256sum | cut -d' ' -f1)
      grep -q "^$sum  $(basename "$f")\$" <<<"$image_sums" || old+=("$(basename "$f")")
    done
    if ((${#old[@]})); then
      bad "sandbox image is older than local/sandbox/bin (${old[*]}): docker build -t opsagent-sandbox:local local/sandbox"
    else
      ok "sandbox image matches local/sandbox/bin"
    fi
  else
    warn "no sandbox image: opsagent change needs it (docker build -t opsagent-sandbox:local local/sandbox)"
  fi
else
  bad "Docker is not running (start Docker Desktop)"
fi
if [[ -f local/.env ]]; then
  ok "local/.env exists"
  # Names only: values are secrets and never printed.
  val() { sed -n "s/^$1=//p" local/.env | tail -1 | tr -d '"\r'; }
  for k in OPSAGENT_FOUNDRY_ENDPOINT OPSAGENT_LOG_ANALYTICS_WORKSPACE_ID AZURE_CLIENT_ID AZURE_TENANT_ID; do
    if [[ -n $(val "$k") ]]; then ok "$k set"; else warn "$k empty (deploy-agent-lz, then bash scripts/local-env.sh)"; fi
  done
  cert=$(val AZURE_CLIENT_CERTIFICATE_PATH)
  if [[ -z $cert ]]; then warn "AZURE_CLIENT_CERTIFICATE_PATH empty (bash scripts/bootstrap-azure.sh)"
  elif [[ $cert == /[a-z]/* ]]; then bad "AZURE_CLIENT_CERTIFICATE_PATH is a Git Bash path; Windows Python can't read it (FORCE=1 bash scripts/local-env.sh)"
  elif [[ -f $cert ]] || { command -v cygpath >/dev/null && [[ -f $(cygpath -u "$cert") ]]; }; then ok "agent certificate file exists"
  else bad "AZURE_CLIENT_CERTIFICATE_PATH points to a missing file (bash scripts/bootstrap-azure.sh adds a new certificate)"; fi
  for k in OPSAGENT_POSTGRES_URI OPSAGENT_NEO4J_URI OPSAGENT_OPA_URL; do
    if grep -qE "^$k=.*localhost" local/.env; then bad "$k uses localhost, which hangs on Windows (FORCE=1 bash scripts/local-env.sh)"; fi
  done
else
  warn "no local/.env (bash scripts/local-env.sh)"
fi

section "Azure"
if ! az account show >/dev/null 2>&1; then
  bad "az is not signed in (az login)"
else
  sub=$(az account show --query id -o tsv)
  ok "az signed in: $(az account show --query name -o tsv)"
  # Same list the bootstrap registers; deploy identities can't register providers themselves.
  mapfile -t providers < <(sed -n '/^providers=(/,/^)/p' scripts/bootstrap-azure.sh | tr -s ' \n()' '\n' | grep '^Microsoft\.')
  missing=()
  states=$(az provider list --query "[].{n:namespace,s:registrationState}" -o tsv 2>/dev/null)
  for ns in "${providers[@]}"; do
    grep -qiE "^${ns}[[:space:]]+Registered" <<<"$states" || missing+=("$ns")
  done
  if ((${#missing[@]})); then bad "providers not registered: ${missing[*]} (bash scripts/bootstrap-azure.sh)"; else ok "${#providers[@]} resource providers registered"; fi
  if az deployment sub show --name opsagent-bootstrap --query properties.provisioningState -o tsv 2>/dev/null | grep -q Succeeded; then
    ok "opsagent-bootstrap deployment succeeded"
  else
    bad "no successful opsagent-bootstrap deployment (bash scripts/bootstrap-azure.sh)"
  fi
fi

section "GitHub"
if ! gh auth status >/dev/null 2>&1; then
  bad "gh is not signed in (gh auth login; in PowerShell if Git Bash won't prompt)"
else
  REPO=${REPO:-$(gh repo view --json nameWithOwner -q .nameWithOwner 2>/dev/null)}
  ok "gh signed in, repository $REPO"
  vars=$(gh api "repos/$REPO/actions/variables?per_page=100" --jq '.variables[].name' 2>/dev/null)
  for v in AZURE_SUBSCRIPTION_ID AZURE_TENANT_ID OPSAGENT_BUDGET_EMAILS; do
    if grep -qx "$v" <<<"$vars"; then ok "repo variable $v"; else bad "repo variable $v not set (scripts/setup.sh)"; fi
  done
  if [[ -n ${sub:-} ]] && grep -qx AZURE_SUBSCRIPTION_ID <<<"$vars"; then
    gsub=$(gh variable get AZURE_SUBSCRIPTION_ID --repo "$REPO" 2>/dev/null)
    [[ $gsub == "$sub" ]] || bad "AZURE_SUBSCRIPTION_ID in GitHub is not az's current subscription (az account set, or rerun setup.sh)"
  fi

  # GitHub's OIDC subject for this repo, as Entra sees it, vs each identity's federated credential.
  prefix=$(gh api "repos/$REPO/actions/oidc/customization/sub" --jq '.sub_claim_prefix // empty' 2>/dev/null || true)
  [[ -n $prefix ]] || prefix=$(gh api "repos/$REPO" --jq '"repo:\(.owner.login)@\(.owner.id)/\(.name)@\(.id)"')
  declare -A identity=()
  while read -r env id; do identity[$env]=$id; done < <(
    sed -n '/^declare -A identity=(/,/^)/p' scripts/bootstrap-github.sh | sed -nE 's/^\s*\[([a-z-]+)\]=([a-z-]+)/\1 \2/p')
  for env in $(printf '%s\n' "${!identity[@]}" | sort); do
    cid=$(gh api "repos/$REPO/environments/$env/variables/AZURE_CLIENT_ID" --jq .value 2>/dev/null || true)
    if [[ -z $cid ]]; then bad "environment $env: AZURE_CLIENT_ID not set (scripts/setup.sh)"; continue; fi
    if az account show >/dev/null 2>&1; then
      rg=$(az identity list --query "[?clientId=='$cid'].resourceGroup | [0]" -o tsv 2>/dev/null)
      name=$(az identity list --query "[?clientId=='$cid'].name | [0]" -o tsv 2>/dev/null)
      if [[ -z $name ]]; then bad "environment $env: no managed identity with its AZURE_CLIENT_ID in this subscription"; continue; fi
      subjects=$(az identity federated-credential list -g "$rg" --identity-name "$name" --query "[].subject" -o tsv 2>/dev/null)
      if grep -qxF "$prefix:environment:$env" <<<"$subjects"; then
        ok "environment $env -> $name, OIDC subject matches"
      else
        bad "environment $env -> $name has no federated credential for $prefix:environment:$env (bash scripts/bootstrap-azure.sh)"
      fi
    else
      ok "environment $env: AZURE_CLIENT_ID set"
    fi
  done
fi

section "summary"
echo "  $failed failed, $warned warnings"
exit $((failed > 0))
