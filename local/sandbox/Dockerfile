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
# Also runs the Bicep MCP server (opsagent_tools.bicep_mcp): `bicep-mcp` on stdio, started
# by the agent with `docker exec -i`. Keep BICEP_MCP_VERSION equal to BICEP_VERSION.
# Design runs (M6) also start `azure-mcp`: the Azure MCP Server with only its read-only
# Well-Architected, Cloud Architect and pricing tools.
#
# Build: docker build -t opsagent-sandbox:local local/sandbox  (scripts/setup.sh does this)

# .NET 10 runtime for the Bicep MCP server (a framework-dependent .NET tool).
FROM mcr.microsoft.com/dotnet/runtime:10.0-noble AS dotnet

# Microsoft's mirror of the Docker Hub image: shared CI runners hit Docker Hub's anonymous
# rate limit (429 on auth.docker.io).
FROM mcr.microsoft.com/mirror/docker/library/ubuntu:24.04

ARG BICEP_VERSION=v0.49.2
ARG OPA_VERSION=1.23.0
# NuGet Azure.Bicep.McpServer; the hash is NuGet's packageHash (SHA512) for this version.
ARG BICEP_MCP_VERSION=0.49.2
ARG BICEP_MCP_SHA512=c151314ea8fb51027e594a571aad5ad01c6b81de0689279065f1318afc4a29606e48779768a2f11e812430fc3c7f5ad1a7e62ffd5566a4817f0b2f3663856908
# NuGet Azure.Mcp.linux-x64 (Azure MCP Server, self-contained `azmcp`), for design runs (M6):
# only its read-only WAF, Cloud Architect and pricing tools are started (bin/azure-mcp).
ARG AZURE_MCP_VERSION=3.0.3
ARG AZURE_MCP_SHA512=53b91f6deec10cd8c48ea082277648c9cb4b28fcb346bf9daa61f3e4679994af7be9a5de127b3d0d1aca9c089eaac21e89fbbb74d67c7972725a7b31e8b9888d

ENV DEBIAN_FRONTEND=noninteractive \
    AZURE_CORE_COLLECT_TELEMETRY=no \
    AZURE_CORE_ONLY_SHOW_ERRORS=yes \
    DOTNET_ROOT=/usr/share/dotnet \
    DOTNET_NOLOGO=1 \
    DOTNET_CLI_TELEMETRY_OPTOUT=1 \
    AZURE_MCP_COLLECT_TELEMETRY=false \
    PATH=/opt/opsagent/bin:$PATH

# Retry apt downloads: the Ubuntu mirrors briefly serve a new index before its packages
# (404 / "Mirror sync in progress?") while publishing updates.
RUN echo 'Acquire::Retries "5";' > /etc/apt/apt.conf.d/80-retries

# python3 is needed by the agent's file tools (deepagents reads files with a small script).
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gnupg jq git python3 \
      lsb-release apt-transport-https unzip libstdc++6 libssl3t64 zlib1g \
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

COPY --from=dotnet /usr/share/dotnet /usr/share/dotnet
RUN ln -s /usr/share/dotnet/dotnet /usr/local/bin/dotnet \
 && curl -fsSLo /tmp/bicep-mcp.nupkg \
      "https://api.nuget.org/v3-flatcontainer/azure.bicep.mcpserver/${BICEP_MCP_VERSION}/azure.bicep.mcpserver.${BICEP_MCP_VERSION}.nupkg" \
 && echo "${BICEP_MCP_SHA512}  /tmp/bicep-mcp.nupkg" | sha512sum -c - \
 && unzip -q /tmp/bicep-mcp.nupkg 'tools/net10.0/any/*' -d /tmp/bicep-mcp \
 && mv /tmp/bicep-mcp/tools/net10.0/any /opt/bicep-mcp \
 && rm -rf /tmp/bicep-mcp /tmp/bicep-mcp.nupkg

RUN curl -fsSLo /tmp/azure-mcp.nupkg \
      "https://api.nuget.org/v3-flatcontainer/azure.mcp.linux-x64/${AZURE_MCP_VERSION}/azure.mcp.linux-x64.${AZURE_MCP_VERSION}.nupkg" \
 && echo "${AZURE_MCP_SHA512}  /tmp/azure-mcp.nupkg" | sha512sum -c - \
 && unzip -q /tmp/azure-mcp.nupkg 'tools/any/linux-x64/*' -d /tmp/azure-mcp \
 && mv /tmp/azure-mcp/tools/any/linux-x64 /opt/azure-mcp \
 && chmod +x /opt/azure-mcp/azmcp \
 && rm -rf /tmp/azure-mcp /tmp/azure-mcp.nupkg

COPY bin/ /opt/opsagent/bin/
RUN chmod +x /opt/opsagent/bin/* && mkdir -p /workspace /scratch
WORKDIR /workspace
ENTRYPOINT ["/opt/opsagent/bin/entrypoint.sh"]
