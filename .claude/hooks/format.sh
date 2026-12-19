#!/usr/bin/env bash
# Claude Code PostToolUse hook: format the file Claude just edited, with the same tools CI
# checks with. Python: ruff format + import sort (not a full `ruff check --fix`, which would
# drop an import Claude is about to use). Rego: opa fmt. Bicep is left alone: CI does not
# enforce `bicep format` and some templates are not formatted, so it would add noise to diffs.
# A missing tool or a failed format never blocks the edit: CI and scripts/check.sh catch it.
set -uo pipefail

input=$(cat)
command -v jq >/dev/null 2>&1 || exit 0
file=$(jq -r '.tool_input.file_path // empty' <<<"$input")
[[ -n "$file" && -f "$file" ]] || exit 0
cd "${CLAUDE_PROJECT_DIR:-.}" || exit 0

case "$file" in
  *.py)
    command -v uv >/dev/null 2>&1 || exit 0
    uv run --quiet ruff check --select I --fix --quiet "$file" >/dev/null 2>&1
    uv run --quiet ruff format --quiet "$file" >/dev/null 2>&1
    ;;
  *.rego)
    command -v opa >/dev/null 2>&1 && opa fmt -w "$file" >/dev/null 2>&1
    ;;
esac
exit 0
