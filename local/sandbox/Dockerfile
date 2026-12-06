# Code sandbox for change runs (M3, FR-2/FR-12/FR-13): the agent edits Bicep and runs the
# verifier steps here, never on the host. One container per run, started by
# opsagent_tools.sandbox.DockerSandbox:
#   /workspace        the run's Git worktree (read-write bind mount)
#   /opt/opsagent/policies  policies/ from origin/main (read-only), so a run can't relax the
#                     rules it is checked against
#   /run/secrets/azure.pem  sp-opsagent-local certificate (read-only): Reader on the
#                     subscription, Contributor on rg-sandbox
#   /scratch          per-run output (what-if JSON, compiled templates)
#
# Build: docker build -t opsagent-sandbox:local local/sandbox  (scripts/setup.sh does this)
FROM ubuntu:24.04

ARG BICEP_VERSION=v0.49.2
ARG OPA_VERSION=1.23.0

ENV DEBIAN_FRONTEND=noninteractive \
    AZURE_CORE_COLLECT_TELEMETRY=no \
    AZURE_CORE_ONLY_SHOW_ERRORS=yes \
    PATH=/opt/opsagent/bin:$PATH

# python3 is needed by the agent's file tools (deepagents reads files with a small script).
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gnupg jq git python3 \
      lsb-release apt-transport-https \
 && curl -fsSL https://packages.microsoft.com/config/ubuntu/24.04/packages-microsoft-prod.deb -o /tmp/ms.deb \
 && dpkg -i /tmp/ms.deb && rm /tmp/ms.deb \
 && apt-get update && apt-get install -y --no-install-recommends powershell \
 && curl -fsSL https://aka.ms/InstallAzureCLIDeb | bash \
 && rm -rf /var/lib/apt/lists/*

RUN curl -fsSLo /usr/local/bin/bicep \
      "https://github.com/Azure/bicep/releases/download/${BICEP_VERSION}/bicep-linux-x64" \
 && chmod +x /usr/local/bin/bicep \
 && curl -fsSLo /usr/local/bin/opa \
      "https://github.com/open-policy-agent/opa/releases/download/v${OPA_VERSION}/opa_linux_amd64_static" \
 && chmod +x /usr/local/bin/opa \
 && az config set bicep.use_binary_from_path=true --only-show-errors \
 && pwsh -NoProfile -Command "Set-PSRepository PSGallery -InstallationPolicy Trusted; \
      Install-Module PSRule.Rules.Azure -Scope AllUsers -Force"

COPY bin/ /opt/opsagent/bin/
RUN chmod +x /opt/opsagent/bin/* && mkdir -p /workspace /scratch
WORKDIR /workspace
ENTRYPOINT ["/opt/opsagent/bin/entrypoint.sh"]
