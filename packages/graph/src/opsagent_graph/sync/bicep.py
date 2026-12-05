"""Bicep code and stack sync (FR-7): which Bicep file and AVM modules define which stack,
and which resources each stack manages.

  (:BicepFile {path, commit})-[:USES_MODULE]->(:BicepModule {key: "avm/res/x/y@1.2.3"})
  (:DeploymentStack {id, name, denySettings})-[:DEFINED_IN]->(:BicepFile)
  (:Resource)-[:DEFINED_IN]->(:DeploymentStack)

Stacks map to files by the repo's naming convention (``stack_template``). Verification
stacks in rg-sandbox (stk-sbx-*) are short-lived and get no file link.
"""

import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, cast

from opsagent_graph.model import GraphBatch

SOURCE = "bicep"

_MODULE = re.compile(
    r"""['"]br/public:(?P<name>avm/[a-z0-9\-/]+):(?P<version>[0-9][0-9a-z.\-]*)['"]"""
)

ENTRY_POINTS = ("infra/*/main.bicep", "workloads/*/main.bicep")

# Stack name -> template, by convention (infra/README.md "Deployments").
_FIXED_STACKS = {
    "stk-opsagent": "infra/agent-lz/main.bicep",
    "stk-governance": "infra/governance/main.bicep",
}


def stack_template(stack_name: str) -> str | None:
    name = stack_name.lower()
    if name in _FIXED_STACKS:
        return _FIXED_STACKS[name]
    if name.startswith("stk-sbx-"):
        return None
    m = re.fullmatch(r"stk-(?P<workload>[a-z0-9]+)-(?P<env>[a-z0-9]+)", name)
    return f"workloads/{m['workload']}/main.bicep" if m else None


def scan_repo(repo_root: Path, commit: str | None = None) -> GraphBatch:
    """BicepFile and BicepModule nodes for every entry point in the repo."""
    b = GraphBatch()
    for pattern in ENTRY_POINTS:
        for f in sorted(repo_root.glob(pattern)):
            rel = f.relative_to(repo_root).as_posix()
            b.add_node("BicepFile", rel, commit=commit)
            for m in _MODULE.finditer(f.read_text(encoding="utf-8")):
                key = f"{m['name']}@{m['version']}"
                b.add_node("BicepModule", key, name=m["name"], version=m["version"])
                b.add_edge("USES_MODULE", ("BicepFile", rel), ("BicepModule", key))
    return b


def stacks_batch(stacks: Iterable[Mapping[str, Any]], known_files: set[str]) -> GraphBatch:
    """DeploymentStack nodes from the stacks API (``as_dict()`` output) and their edges."""
    b = GraphBatch()
    for s in stacks:
        sid = str(s["id"]).lower()
        name = str(s.get("name", ""))
        props = cast(Mapping[str, Any], s.get("properties") or {})
        deny = cast(Mapping[str, Any], props.get("denySettings") or {})
        b.add_node(
            "DeploymentStack",
            sid,
            name=name,
            denySettings=deny.get("mode"),
            provisioningState=props.get("provisioningState"),
            deploymentId=props.get("deploymentId"),
        )
        template = stack_template(name)
        if template and template in known_files:
            b.add_edge("DEFINED_IN", ("DeploymentStack", sid), ("BicepFile", template))
        for res in cast(list[Mapping[str, Any]], props.get("resources") or []):
            rid = str(res.get("id", "")).lower()
            if rid and str(res.get("status", "managed")).lower() == "managed":
                b.add_edge("DEFINED_IN", ("Resource", rid), ("DeploymentStack", sid))
    return b
