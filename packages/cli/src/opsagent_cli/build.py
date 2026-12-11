"""``opsagent build <name>`` (M6 slice 2): build a workload from its approved design.

The design PR (``opsagent design``) put ``workloads/<name>/design/design.yaml`` on main; merging
it was the architecture sign-off. The build then runs in two change runs, because the
workload's Bicep deploys with identities that only exist after the landing zone is vended:

1. landing zone: lz_vendor writes ``landing-zone.bicepparam`` from the design (environments,
   budgets, app roles); its PR deploys through deploy-vending after one approval.
2. workload: bicep_author writes ``main.bicep`` and ``<env>.bicepparam`` from the design's
   components; its PR auto-merges and deploys dev, then test, then prd (one approval).

The command looks at the base branch to pick the step. In both, ``bicep_validate`` runs the
conformance check (``opsagent.conformance``), so the PR is refused until the build matches the
design.
"""

import os
import re
import subprocess
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from opsagent_cli.agent import (
    AutoReject,
    BaseOpt,
    KeepOpt,
    NoPrOpt,
    SetupError,
    change_failed,
    fail,
    run_change,
)

NAME = re.compile(r"^[a-z][a-z0-9]{1,7}$")


class BuildStep(StrEnum):
    LANDING_ZONE = "landing-zone"
    WORKLOAD = "workload"
    BUILT = "built"


def design_path(name: str) -> str:
    return f"workloads/{name}/design/design.yaml"


def build_step(name: str, exists: Callable[[str], bool]) -> BuildStep:
    """Which build step is next for ``name``, given what exists on the base branch."""
    if not NAME.match(name):
        raise SetupError(f"workload '{name}' must be 2 to 8 lower-case letters or digits")
    if not exists(design_path(name)):
        raise SetupError(
            f"{design_path(name)} is not on the base branch: design the workload first "
            "(opsagent design) and merge its design pull request"
        )
    if not exists(f"workloads/{name}/landing-zone.bicepparam"):
        return BuildStep.LANDING_ZONE
    if not exists(f"workloads/{name}/main.bicep"):
        return BuildStep.WORKLOAD
    return BuildStep.BUILT


class PathCheck:
    """True when a path exists at origin/<base> (fetched first)."""

    def __init__(self, root: Path, base: str) -> None:
        self.root = root
        self.ref = f"origin/{base}"
        self._git("fetch", "--quiet", "origin", base)

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - fixed git arguments
            ["git", *args],  # noqa: S607
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )

    def __call__(self, path: str) -> bool:
        return self._git("cat-file", "-e", f"{self.ref}:{path}").returncode == 0


def build_request(name: str, step: BuildStep) -> str:
    design = design_path(name)
    common = (
        f"Build run for workload '{name}' from its approved design, {design} (merged on "
        "main: the architecture is signed off, do not change it). Load the "
        "`build-from-design` skill and follow it. bicep_validate runs the design step "
        "(the design rules plus conformance of the build with the design): it must pass "
        "before the verifier and the pull request."
    )
    if step is BuildStep.LANDING_ZONE:
        return (
            f"{common}\n\nStep 1 of 2, the landing zone. Delegate to lz_vendor: write "
            f"workloads/{name}/landing-zone.bicepparam with exactly the design's environments, "
            "budgets and app_roles. Then verify it like any landing zone request and open one "
            "pull request. Do not write main.bicep or environment parameter files: that is "
            "step 2, after deploy-vending has created the landing zone."
        )
    return (
        f"{common}\n\nStep 2 of 2, the workload. First ask estate_analyst (Resource Graph) "
        f"whether the resource group rg-{name}-<env> exists for every environment in the "
        "design (resource groups are in the resourcecontainers table, not resources: "
        "resourcecontainers | where type =~ 'microsoft.resources/subscriptions/resourcegroups'"
        f" and name startswith 'rg-{name}-'); if one is missing, stop and say that the "
        "landing zone pull request must merge and "
        "deploy-vending must run first. Then delegate to bicep_author: write "
        f"workloads/{name}/main.bicep and one <env>.bicepparam per design environment, one "
        "AVM module per component with the design's SKU in each environment, the tag "
        "autoStop: 'true' on components with auto_stop in dev, diagnostics and the alerts "
        "the design lists. Then the verifier (bicep_validate, whatif, sandbox_deploy) and "
        "one pull request."
    )


WorkloadArg = Annotated[str, typer.Argument(help="The workload whose design is merged.")]


def build(
    workload: WorkloadArg,
    no_input: AutoReject = False,
    keep: KeepOpt = False,
    no_pr: NoPrOpt = False,
    base: BaseOpt = None,
) -> None:
    """Build a workload from its approved design (M6): first the landing zone pull request
    (vended after one approval), then, once the landing zone exists, the workload pull
    request (main.bicep and the environment parameters), which deploys dev, test and prd.
    Run it once for each step; it picks the next one from what is on main."""
    root = Path(os.getcwd())
    name = workload.strip().lower()
    try:
        step = build_step(name, PathCheck(root, base or "main"))
        if step is BuildStep.BUILT:
            typer.echo(
                f"{name} is built (landing zone and main.bicep are on the base branch). "
                "CI and bicep_validate check it against the design; use opsagent change "
                "for changes, and update the design in the same pull request."
            )
            return
        typer.secho(f"build {name}: {step.value} step", fg=typer.colors.CYAN, err=True)
        out = run_change(
            root,
            build_request(name, step),
            no_input=no_input,
            keep=keep,
            no_pr=no_pr,
            base=base,
        )
    except Exception as exc:
        if change_failed(exc):
            fail(exc)
        raise
    typer.echo(out.answer)
    if out.dry_run_body:
        typer.secho("\n--- pull request (dry run, not opened) ---", fg=typer.colors.GREEN)
        typer.echo(out.dry_run_body)
    for url in out.opened:
        typer.secho(f"pull request: {url}", fg=typer.colors.GREEN, err=True)
    if step is BuildStep.LANDING_ZONE and out.opened:
        typer.secho(
            f"next: merge it, approve deploy-vending, then run opsagent build {name} again",
            fg=typer.colors.BRIGHT_BLACK,
            err=True,
        )
    for note in out.teardown:
        typer.secho(f"note: {note}", fg=typer.colors.BRIGHT_BLACK, err=True)
    typer.secho(f"run: {out.run_id}", fg=typer.colors.BRIGHT_BLACK, err=True)
