#!/usr/bin/env bash
# Report AVM modules (br/public:avm/...) that have a newer version on MCR.
#
# Replaces the Bicep linter rule use-recent-module-versions, which is off in bicepconfig.json:
# the linter fetches the module index in the background and often prints "Available module
# versions have not yet been downloaded" instead of an answer, also during `az deployment`.
# This check asks MCR directly and prints a GitHub warning per outdated module. It never fails
# the build (a new AVM release must not break CI); pass --strict to fail on outdated modules.
# Needs: curl, jq.
set -euo pipefail
cd "$(dirname "$0")/../.."

strict=0
[[ "${1:-}" == "--strict" ]] && strict=1

outdated=0
checked=0
while IFS=: read -r file line ref; do
  ref=${ref#br/public:}
  module=${ref%:*}
  version=${ref##*:}
  checked=$((checked + 1))
  if ! tags=$(curl -fsS --retry 3 "https://mcr.microsoft.com/v2/bicep/${module}/tags/list"); then
    echo "::warning file=${file},line=${line}::could not read versions of ${module} from MCR"
    continue
  fi
  latest=$(jq -r '.tags[]' <<<"$tags" | grep -E '^[0-9]+\.[0-9]+\.[0-9]+$' | sort -V | tail -1)
  if [[ -n "$latest" && "$latest" != "$version" ]] \
    && [[ "$(printf '%s\n%s\n' "$version" "$latest" | sort -V | tail -1)" == "$latest" ]]; then
    echo "::warning file=${file},line=${line}::${module} ${version} is outdated, latest is ${latest}"
    outdated=$((outdated + 1))
  fi
done < <(grep -rnoE --include='*.bicep' 'br/public:avm/[a-z0-9/-]+:[0-9]+\.[0-9]+\.[0-9]+' infra workloads | sort)

echo "AVM module versions: ${checked} references checked, ${outdated} outdated"
if (( strict && outdated )); then exit 1; fi
