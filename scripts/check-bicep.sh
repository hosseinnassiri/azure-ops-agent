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

# Workload designs (M6): the design rules, with every landing zone as data.
mapfile -t designs < <(find workloads -path '*/design/design.yaml' | sort)
for d in "${designs[@]}"; do
  echo "::group::design $d"
  if ! OPSAGENT_POLICIES=policies local/sandbox/bin/opsagent-design-check "$d"; then
    echo "::error file=$d::design denied by policies/rego/opsagent/design"
    fail=1
  fi
  echo "::endgroup::"
done

if (( fail )); then echo "bicep checks failed"; exit 1; fi
echo "bicep checks passed (${#entries[@]} templates, ${#params[@]} params files, ${#zones[@]} landing zones, ${#designs[@]} designs)"
