#!/usr/bin/env bash
# Exercise the deploy workflows' inputs the way GitHub runs them, without Azure:
#
#   1. Every `vars.X` a workflow reads either has a `|| 'default'`, is only an `if:` guard,
#      or is set by our scripts (`gh variable set X`). Otherwise a fresh repo gets "".
#   2. Each deploy target's .bicepparam builds with the workflow's env as GitHub would pass it
#      when no repo variables are set (`vars.X || 'd'` -> d, `vars.X` -> empty string).
#   3. Every resource provider our templates deploy to is in bootstrap-azure.sh's providers
#      list (deploy identities can't register providers: MissingSubscriptionRegistration).
#   4. The change policy (data.opsagent.change.deny) passes on a what-if synthesized from each
#      resource-group stack target (scripts/ci/synth_whatif.py), the same gate
#      deploy-rg-stack.yml applies to the real what-if.
#
# Needs: bicep, opa, jq, python3. Same steps locally and in CI.
set -euo pipefail
cd "$(dirname "$0")/../.."

out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
fail=0
err() { echo "::error::$*"; fail=1; }

# --- 1. repo variables -------------------------------------------------------------------
# Names set directly, plus `for v in A B; do gh variable set "$v"` loops.
mapfile -t set_by_scripts < <({
  grep -rhoE 'gh variable set [A-Z_]+' scripts | awk '{print $4}'
  grep -rhE '^\s*for v in [A-Z_ ]+; do' scripts | sed -E 's/.*for v in ([A-Z_ ]+); do.*/\1/' | tr ' ' '\n'
} | grep -v '^$' | sort -u)
while IFS= read -r line; do
  file=${line%%:*}
  rest=${line#*:}
  for name in $(grep -oE 'vars\.[A-Z_]+' <<<"$rest" | cut -d. -f2 | sort -u); do
    if grep -qE "vars\.$name *\|\| *'" <<<"$rest"; then continue; fi           # has a default
    if grep -qE "^\s*if:" <<<"$rest"; then continue; fi                         # only a guard
    if [[ " ${set_by_scripts[*]} " == *" $name "* ]]; then continue; fi        # setup sets it
    err "$file: vars.$name has no default and no script sets it (gh variable set $name)"
  done
done < <(grep -nE 'vars\.[A-Z_]+' .github/workflows/*.yml | sed -E 's/^([^:]+):[0-9]+:/\1:/')

# --- helpers -------------------------------------------------------------------------------
# Top-level env of a workflow as GitHub resolves it with no repo variables set.
empty_vars_env() {
  sed -nE "s/^  ([A-Z_]+): \\$\\{\\{ vars\\.[A-Z_]+ *(\\|\\| *'([^']*)')? *\\}\\}.*/\\1=\\3/p" "$1"
}

build_params() { # workflow-file params-file outfile
  local -a envs
  mapfile -t envs < <(empty_vars_env "$1")
  if ! env -i PATH="$PATH" HOME="$HOME" "${envs[@]}" bicep build-params "$2" --outfile "$3" >"$out/log" 2>&1; then
    cat "$out/log"
    err "$2 does not build with $1's env when no repo variables are set"
    return 1
  fi
}

# Namespaces every subscription has registered.
always_registered=" microsoft.resources microsoft.authorization "
registered=" $(sed -n '/^providers=(/,/^)/p' scripts/bootstrap-azure.sh | tr -s ' \n()' '\n' \
  | grep -i '^microsoft\.' | tr '[:upper:]' '[:lower:]' | tr '\n' ' ') "
check_providers() { # template what-if.json
  local ns
  for ns in $(jq -r '.changes[] | select(.conditional == false) | .after.type | split("/")[0] | ascii_downcase' "$2" | sort -u); do
    if [[ "$always_registered$registered" != *" $ns "* ]]; then
      err "$1 deploys $ns, which scripts/bootstrap-azure.sh does not register (add it to providers=(...))"
    fi
  done
}

required_tags=$(opa eval --format raw -d policies/data 'concat(",", data.opsagent_config.required_tags)')

# --- 2 + 3. resource-group stack targets ---------------------------------------------------
# Callers of deploy-rg-stack.yml list resource-group, template and parameters per job.
targets=()
for wf in .github/workflows/deploy-*.yml; do
  grep -q 'deploy-rg-stack.yml' "$wf" || continue
  # Matrix targets (deploy-workloads: rg-${{ matrix.workload }}-dev) are checked per workload below.
  while read -r rg tpl par; do [[ "$rg$tpl$par" == *'${{'* ]] || targets+=("$rg $tpl $par"); done < <(
    awk '/resource-group:/{rg=$2} /template:/{t=$2} /parameters:/{print rg, t, $2}' "$wf")
done

# deploy-workloads.yml: every workload without a workflow of its own.
for d in workloads/*/; do
  w=$(basename "$d")
  [[ -f ".github/workflows/deploy-$w.yml" || ! -f "$d/main.bicep" ]] && continue
  for e in dev test prod; do
    [[ -f "$d/$e.bicepparam" ]] && targets+=("rg-$w-$e workloads/$w/main.bicep workloads/$w/$e.bicepparam")
  done
done

n=0
for t in "${targets[@]}"; do
  read -r rg tpl par <<<"$t"
  n=$((n + 1))
  echo "::group::$rg: $tpl + $par"
  bicep build "$tpl" --outfile "$out/t.json" >/dev/null 2>&1 || { err "$tpl does not build"; echo "::endgroup::"; continue; }
  if build_params .github/workflows/deploy-rg-stack.yml "$par" "$out/p.json"; then
    python3 scripts/ci/synth_whatif.py "$out/t.json" "$out/p.json" "$rg" "$required_tags" >"$out/w.json"
    check_providers "$tpl" "$out/w.json"
    for sel in false true; do
      jq "{changes: [.changes[] | select(.conditional == $sel)]}" "$out/w.json" >"$out/x.json"
      denies=$(opa eval --format raw -d policies/rego -d policies/data -i "$out/x.json" \
        'concat("\n", sort([m | some m in data.opsagent.change.deny]))')
      [[ -z "$denies" ]] && continue
      if [[ $sel == false ]]; then
        err "$tpl ($rg): the change policy denies our own template"
        echo "$denies"
      else
        echo "::warning::$tpl ($rg): denies on resources behind a condition or loop it could not evaluate (check they are off):"
        echo "$denies" | sed 's#^/subscriptions/[^/]*/resourceGroups/[^/]*/providers/##' | sort -u
      fi
    done
    echo "$(jq '[.changes[] | select(.conditional == false)] | length' "$out/w.json") resources checked"
  fi
  echo "::endgroup::"
done

# --- 2. other deploy workflows (subscription scope) ----------------------------------------
for wf in .github/workflows/deploy-*.yml; do
  grep -q 'deploy-rg-stack.yml' "$wf" && continue
  for par in $(grep -oE -- '--parameters [^ ]+\.bicepparam' "$wf" | awk '{print $2}' | sort -u); do
    n=$((n + 1))
    if build_params "$wf" "$par" "$out/p.json"; then
      echo "$par builds with $wf's env"
      tpl=${par%.bicepparam}.bicep
      bicep build "$tpl" --outfile "$out/t.json" >/dev/null 2>&1 || { err "$tpl does not build"; continue; }
      python3 scripts/ci/synth_whatif.py "$out/t.json" "$out/p.json" subscription "$required_tags" >"$out/w.json"
      check_providers "$tpl" "$out/w.json"
    fi
  done
done

# --- 3. landing zones (deploy-vending, subscription scope) ----------------------------------
for par in $(find workloads -name landing-zone.bicepparam | sort); do
  n=$((n + 1))
  echo "::group::vending: $par"
  if build_params .github/workflows/deploy-vending.yml "$par" "$out/p.json"; then
    bicep build infra/vending/main.bicep --outfile "$out/t.json" >/dev/null 2>&1 || { err "infra/vending/main.bicep does not build"; echo "::endgroup::"; continue; }
    python3 scripts/ci/synth_whatif.py "$out/t.json" "$out/p.json" subscription "$required_tags" >"$out/w.json"
    # Every resource sits in a loop over the environments, which the synthesizer leaves
    # unevaluated: check the providers of all of them; the real what-if checks the policy.
    jq '.changes |= map(.conditional = false)' "$out/w.json" >"$out/all.json"
    check_providers infra/vending/main.bicep "$out/all.json"
    jq '{changes: [.changes[] | select(.conditional == false)]}' "$out/w.json" >"$out/x.json"
    denies=$(opa eval --format raw -d policies/rego -d policies/data -i "$out/x.json" \
      'concat("\n", sort([m | some m in data.opsagent.change.deny]))')
    if [[ -n "$denies" ]]; then err "$par: the change policy denies the vended landing zone"; echo "$denies"; fi
    echo "$(jq '[.changes[] | select(.conditional == false)] | length' "$out/w.json") resources checked"
  fi
  echo "::endgroup::"
done

if ((fail)); then echo "deploy path checks failed"; exit 1; fi
echo "deploy path checks passed ($n targets)"
