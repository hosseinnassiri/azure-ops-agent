#!/usr/bin/env bash
# Docker sandbox (one container per run): signs in to Azure as sp-opsagent-local (certificate
# mounted read-only, see opsagent-login), then keeps the container alive for the run. The
# agent never gets the certificate's path or contents through its tools; the sandbox's own
# scripts use the az session.
set -euo pipefail
/opt/opsagent/bin/opsagent-login >/dev/null
exec sleep infinity
