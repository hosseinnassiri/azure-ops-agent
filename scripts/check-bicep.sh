#!/usr/bin/env bash
# Build and lint every Bicep entry point, then run the OPA change rules (AVM only) on the
# compiled ARM JSON, the vending rules on every landing zone request and the design rules
# on every workload design. Same steps locally
# and in CI. Needs: bicep, opa, jq.
set -euo pipefail
cd "$(dirname "$0")/.."

out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
fail=0

mapfile -t entries < <(find infra workloads -name '*.bicep' -not -path '*/modules/*' | sort)
mapfile -t params < <(find infra workloads -name '*.bicepparam' | sort)

for f in "${entries[@]}"; do
  echo "::group::build $f"
  json="$out/$(echo "$f" | tr '/' '_').json"
  if ! bicep build "$f" --outfile "$json"; then fail=1; echo "::endgroup::"; continue; fi
  bicep lint "$f" || fail=1
  denies=$(opa eval --format raw -d policies/rego -d policies/data -i "$json" \
    'concat("\n", sort([m | some m in data.opsagent.change.deny]))')
  if [[ -n "$denies" ]]; then
    echo "::error file=$f::policy denies:"
    echo "$denies"
    fail=1
  fi
  echo "::endgroup::"
done

for p in "${params[@]}"; do
  echo "::group::build-params $p"
  bicep build-params "$p" --outfile "$out/params.json" || fail=1
  echo "::endgroup::"
done

# Landing zone requests (M4): the vending rules, with every landing zone as data.
mapfile -t zones < <(find workloads -name landing-zone.bicepparam | sort)
for z in "${zones[@]}"; do
  echo "::group::landing zone $z"
  if ! OPSAGENT_POLICIES=policies local/sandbox/bin/opsagent-lz-check "$z"; then
    echo "::error file=$z::landing zone request denied by policies/rego/opsagent/vending"
    fail=1
  fi
  echo "::endgroup::"
done

# Workload designs (M6): the design rules, with every landing zone as data, and conformance
# of the build with the design. A design revised after the last build commit (a design pull
# request for a built workload, merged before its build pull request) is "build pending":
# conformance reports warnings instead of failing until the build catches up.
build_pending() { # workloads/<name>
  local wl=$1 d
  # Uncommitted build files: a build in progress, so check it.
  [[ -z $(git status --porcelain -- "$wl/main.bicep" "$wl"/*.bicepparam 2>/dev/null) ]] || return 1
  if [[ -n $(git status --porcelain -- "$wl/design" 2>/dev/null) ]]; then return 0; fi
  # Shallow clones can't tell; check as built. (CI fetches the full history.)
  [[ $(git rev-parse --is-shallow-repository 2>/dev/null) == false ]] || return 1
  d=$(git rev-list -1 HEAD -- "$wl/design" 2>/dev/null) || return 1
  [[ -n "$d" ]] || return 1
  # The design commit itself, or any later one, touched the build: not pending.
  [[ -z $(git diff-tree --no-commit-id --name-only -r --root "$d" -- "$wl/main.bicep" "$wl"/*.bicepparam) ]] || return 1
  [[ $(git rev-list --count "$d..HEAD" -- "$wl/main.bicep" "$wl"/*.bicepparam) == 0 ]]
}
mapfile -t designs < <(find workloads -path '*/design/design.yaml' | sort)
for d in "${designs[@]}"; do
  echo "::group::design $d"
  flags=()
  if build_pending "$(dirname "$(dirname "$d")")"; then
    flags=(--build-pending)
    echo "design changed after the last build commit: conformance differences are warnings (build pending)"
  fi
  if ! OPSAGENT_POLICIES=policies local/sandbox/bin/opsagent-design-check "${flags[@]}" "$d"; then
    echo "::error file=$d::design denied by policies/rego/opsagent/design"
    fail=1
  fi
  echo "::endgroup::"
done

if (( fail )); then echo "bicep checks failed"; exit 1; fi
echo "bicep checks passed (${#entries[@]} templates, ${#params[@]} params files, ${#zones[@]} landing zones, ${#designs[@]} designs)"
