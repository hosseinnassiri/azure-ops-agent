#!/usr/bin/env bash
# Install the CLI tools the checks need (opa, bicep, shellcheck) on a Linux x64 box that lacks
# them, such as a cloud coding-agent session. Versions come from .github/workflows/ci.yml, so
# local checks run what CI runs. Downloads only from GitHub releases. Installs into
# ~/.local/bin (or $INSTALL_DIR); tools already there at the right version are skipped.
#
#   scripts/dev/install-tools.sh && export PATH="$HOME/.local/bin:$PATH"
#
# Windows and macOS: see README.md ("Tools") instead; this script is for Linux only.
set -euo pipefail
cd "$(dirname "$0")/../.."

SHELLCHECK_VERSION=v0.11.0
dest=${INSTALL_DIR:-$HOME/.local/bin}

if [[ "$(uname -s)" != Linux || "$(uname -m)" != x86_64 ]]; then
  echo "install-tools.sh supports Linux x86_64 only (found $(uname -s) $(uname -m))." >&2
  exit 1
fi

ci_env() {  # value of a top-level env key in ci.yml, e.g. ci_env OPA_VERSION
  sed -n "s/^  $1: *//p" .github/workflows/ci.yml | head -1 | tr -d '"'
}
OPA_VERSION=$(ci_env OPA_VERSION)
BICEP_VERSION=$(ci_env BICEP_VERSION)
if [[ -z "$OPA_VERSION" || -z "$BICEP_VERSION" ]]; then
  echo "could not read OPA_VERSION / BICEP_VERSION from .github/workflows/ci.yml" >&2
  exit 1
fi

mkdir -p "$dest"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

has() {  # has <tool> <text> <version args...>: tool in $dest prints <text> (no grep -q: SIGPIPE)
  local tool=$1 text=$2 out
  shift 2
  [[ -x "$dest/$tool" ]] || return 1
  out=$("$dest/$tool" "$@" 2>/dev/null) || return 1
  [[ "$out" == *"$text"* ]]
}

fetch() {  # fetch <url> <file>, with retries
  curl -fsSL --retry 4 --retry-delay 2 -o "$2" "$1"
}

if has opa "Version: $OPA_VERSION" version; then
  echo "opa $OPA_VERSION already installed"
else
  fetch "https://github.com/open-policy-agent/opa/releases/download/v${OPA_VERSION}/opa_linux_amd64_static" "$tmp/opa"
  install -m 0755 "$tmp/opa" "$dest/opa"
  echo "installed opa $OPA_VERSION"
fi

if has bicep "version ${BICEP_VERSION#v} " --version; then
  echo "bicep $BICEP_VERSION already installed"
else
  fetch "https://github.com/Azure/bicep/releases/download/${BICEP_VERSION}/bicep-linux-x64" "$tmp/bicep"
  install -m 0755 "$tmp/bicep" "$dest/bicep"
  echo "installed bicep $BICEP_VERSION"
fi

if has shellcheck "version: ${SHELLCHECK_VERSION#v}" --version; then
  echo "shellcheck $SHELLCHECK_VERSION already installed"
else
  fetch "https://github.com/koalaman/shellcheck/releases/download/${SHELLCHECK_VERSION}/shellcheck-${SHELLCHECK_VERSION}.linux.x86_64.tar.xz" "$tmp/sc.tar.xz"
  tar -xJf "$tmp/sc.tar.xz" -C "$tmp"
  install -m 0755 "$tmp/shellcheck-${SHELLCHECK_VERSION}/shellcheck" "$dest/shellcheck"
  echo "installed shellcheck $SHELLCHECK_VERSION"
fi

command -v jq >/dev/null 2>&1 || echo "note: jq is not installed (scripts/check-bicep.sh needs it)" >&2
command -v uv >/dev/null 2>&1 || echo "note: uv is not installed: https://docs.astral.sh/uv/" >&2
case ":$PATH:" in
  *":$dest:"*) ;;
  *) echo "add to PATH: export PATH=\"$dest:\$PATH\"" ;;
esac
