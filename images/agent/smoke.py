"""Smoke test for the agent image (CI, agent-image.yml): a LocalSandbox starts on a scratch
worktree at the real paths and the sandbox tools answer inside it, with no Docker."""

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from opsagent_tools import LocalSandbox, SandboxSpec, bicep_mcp_client

TOOLS = "bicep --version && opa version | head -1 && az version -o none && gh --version | head -1"


def main() -> int:
    tmp = Path(tempfile.mkdtemp())
    (tmp / "wt").mkdir()
    (tmp / "pol").mkdir()
    (tmp / "wt" / "main.bicep").write_text("param name string = 'x'\noutput n string = name\n")
    spec = SandboxSpec(run_id="smoke", workspace=tmp / "wt", policies=tmp / "pol")
    with LocalSandbox(spec) as sbx:
        tools = sbx.execute(TOOLS, timeout=120)
        print(tools.output)
        build = sbx.execute("bicep build main.bicep --stdout", timeout=120)
        if build.exit_code != 0:
            print(build.output)
            return 1
        if json.loads(build.output)["outputs"]["n"]["value"] != "[parameters('name')]":
            print("unexpected bicep build output:", build.output)
            return 1
        with bicep_mcp_client(sbx.stdio_command("/opt/opsagent/bin/bicep-mcp")) as mcp:
            print("bicep mcp tools:", len(mcp.tools))
        if tools.exit_code != 0:
            return tools.exit_code
    cli = shutil.which("opsagent") or "opsagent"
    subprocess.run([cli, "--help"], check=True, capture_output=True)  # noqa: S603
    print("agent image smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
