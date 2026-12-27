"""The Git side of a change run, on the host: a worktree per run, then commit, push and a
pull request with auto-merge (FR-15, FR-16).

Git and ``gh`` run with the host's own sign-in, so the agent never handles a GitHub token
(FR-22). The command runner is injectable so tests need no Git remote.
"""

import io
import subprocess
import tarfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

GitRunner = Callable[[Sequence[str], Path, str | None], subprocess.CompletedProcess[str]]

BASE = "main"
BRANCH_PREFIX = "agent/"
WORKTREES = ".opsagent/worktrees"
RUNS = ".opsagent/runs"


def _run(cmd: Sequence[str], cwd: Path, stdin: str | None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - git/gh with list arguments
        list(cmd),
        cwd=cwd,
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=300,
    )


class WorkspaceError(RuntimeError):
    """A Git or GitHub step failed; the message is safe to show to the model."""


@dataclass
class PullRequest:
    url: str
    number: int
    auto_merge: str


class ChangeWorkspace:
    """A worktree of origin/<base> (main) on branch ``agent/<run_id>`` under
    ``.opsagent/worktrees``, plus a read-only copy of that commit's ``policies/`` for the
    sandbox. Pull requests always target main."""

    def __init__(
        self, repo_root: Path, run_id: str, runner: GitRunner = _run, *, base: str = BASE
    ) -> None:
        self.repo_root = repo_root
        self.run_id = run_id
        self.base = base
        self.branch = f"{BRANCH_PREFIX}{run_id}"
        self.path = repo_root / WORKTREES / run_id
        self.policies = repo_root / RUNS / run_id / "policies"
        self._run = runner

    def git(self, *args: str, cwd: Path | None = None, stdin: str | None = None) -> str:
        proc = self._run(["git", *args], cwd or self.path, stdin)
        if proc.returncode != 0:
            raise WorkspaceError(
                f"git {args[0]} failed: {(proc.stderr or proc.stdout).strip()[:800]}"
            )
        return proc.stdout

    def gh(self, *args: str, stdin: str | None = None) -> str:
        try:
            proc = self._run(["gh", *args], self.path, stdin)
        except FileNotFoundError as exc:
            raise WorkspaceError("gh (GitHub CLI) is not installed on this machine") from exc
        if proc.returncode != 0:
            raise WorkspaceError(
                f"gh {args[0]} failed: {(proc.stderr or proc.stdout).strip()[:800]}"
            )
        return proc.stdout

    def create(self) -> None:
        root = self.repo_root
        self.git("fetch", "--quiet", "origin", self.base, cwd=root)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.git(
            "worktree", "add", "-b", self.branch, str(self.path), f"origin/{self.base}", cwd=root
        )
        self._extract_policies()

    def _extract_policies(self) -> None:
        proc = subprocess.run(  # noqa: S603 - fixed git command
            ["git", "archive", "--format=tar", f"origin/{self.base}", "policies"],  # noqa: S607
            cwd=self.repo_root,
            capture_output=True,
            check=False,
            timeout=120,
        )
        if proc.returncode != 0:
            raise WorkspaceError(
                f"git archive failed: {proc.stderr.decode(errors='replace')[:400]}"
            )
        dest = self.policies.parent
        dest.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(proc.stdout)) as tar:
            tar.extractall(dest, filter="data")

    def changed_paths(self) -> list[str]:
        """Paths changed in the worktree (repo-relative, forward slashes), new files included."""
        out = self.git("status", "--porcelain", "--untracked-files=all", "--no-renames")
        # Porcelain v1: two status letters, a space, then the path.
        paths = {line[3:].strip().strip('"') for line in out.splitlines() if line[3:].strip()}
        return sorted(paths)

    def commit_and_push(self, message: str) -> str:
        self.git("add", "--all")
        self.git(
            "commit", "--quiet", "--file", "-", stdin=f"{message}\n\nOpsagent-Run: {self.run_id}\n"
        )
        self.git("push", "--quiet", "--set-upstream", "origin", self.branch)
        return self.git("rev-parse", "HEAD").strip()

    def open_pull_request(
        self,
        title: str,
        body: str,
        *,
        auto_merge: bool,
        label: str = "agent-change",
        extra_labels: Sequence[str] = (),
    ) -> PullRequest:
        url = (
            self.gh(
                "pr",
                "create",
                "--base",
                BASE,
                "--head",
                self.branch,
                "--title",
                title,
                *[arg for name in (label, *extra_labels) for arg in ("--label", name)],
                "--body-file",
                "-",
                stdin=body,
            )
            .strip()
            .splitlines()[-1]
        )
        number = int(url.rstrip("/").rsplit("/", 1)[-1])
        status = "off"
        if auto_merge:
            try:
                self.gh("pr", "merge", url, "--auto", "--squash", "--delete-branch")
                status = "on: merges when required checks pass"
            except WorkspaceError as exc:
                status = f"could not enable ({exc}); a human merges"
        return PullRequest(url=url, number=number, auto_merge=status)

    def remove(self, *, delete_branch: bool = False) -> None:
        """Drop the worktree (the branch stays on the remote for the PR). ``delete_branch``
        also deletes the local branch, for runs that never push (the nightly scan)."""
        self._run(["git", "worktree", "remove", "--force", str(self.path)], self.repo_root, None)
        if delete_branch:
            self._run(["git", "branch", "-D", self.branch], self.repo_root, None)
