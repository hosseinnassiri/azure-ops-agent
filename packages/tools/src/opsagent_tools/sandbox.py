"""Code sandbox for change runs (FR-2): a local Docker container per run.

The run's Git worktree is bind-mounted at ``/workspace``, so the agent's file tools
(deepagents ``read_file``, ``write_file``, ``edit_file``, ``ls``, ``glob``, ``grep``) and its
``execute`` tool all act inside the container, and the host sees the edits for the commit.
Azure sign-in happens inside the container (``local/sandbox/bin/entrypoint.sh``) with the
sp-opsagent-local certificate mounted read-only; no tool returns it.

``DockerSandbox`` implements deepagents' ``BaseSandbox`` on ``docker exec``. The command runner
is injectable so tests need no Docker.
"""

import logging
import shlex
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from deepagents.backends.protocol import (
    ExecuteResponse,
    FileDownloadResponse,
    FileUploadResponse,
)
from deepagents.backends.sandbox import BaseSandbox

log = logging.getLogger(__name__)

IMAGE = "opsagent-sandbox:local"
WORKSPACE = "/workspace"
POLICIES = "/opt/opsagent/policies"
CERT = "/run/secrets/azure.pem"
DEFAULT_TIMEOUT = 300
MAX_OUTPUT = 30_000

Runner = Callable[[list[str], bytes | None, int], subprocess.CompletedProcess[bytes]]


def _run(cmd: list[str], stdin: bytes | None, timeout: int) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(  # noqa: S603 - fixed docker binary, arguments as a list
        cmd, input=stdin, capture_output=True, timeout=timeout, check=False
    )


class SandboxError(RuntimeError):
    """The sandbox container could not be started or reached."""


@dataclass
class SandboxSpec:
    """What a run's container mounts and knows. Paths are host paths."""

    run_id: str
    workspace: Path
    policies: Path
    certificate: Path | None = None
    env: Mapping[str, str] = field(default_factory=dict[str, str])
    image: str = IMAGE
    docker: str = "docker"

    @property
    def container(self) -> str:
        return f"opsagent-sbx-{self.run_id}"


class DockerSandbox(BaseSandbox):
    """deepagents sandbox backend on one long-lived container per run."""

    def __init__(self, spec: SandboxSpec, runner: Runner = _run) -> None:
        self.spec = spec
        self._runner = runner
        self._started = False

    @property
    def id(self) -> str:
        return self.spec.container

    # --- lifecycle --------------------------------------------------------------------

    def start(self) -> None:
        s = self.spec
        cmd = [
            s.docker,
            "run",
            "--detach",
            "--rm",
            "--name",
            s.container,
            # --mount, not --volume: Windows paths contain a colon.
            "--mount",
            f"type=bind,source={s.workspace},target={WORKSPACE}",
            "--mount",
            f"type=bind,source={s.policies},target={POLICIES},readonly",
            "--env",
            f"OPSAGENT_RUN_ID={s.run_id}",
        ]
        if s.certificate is not None:
            cmd += ["--mount", f"type=bind,source={s.certificate},target={CERT},readonly"]
        for key, value in s.env.items():
            cmd += ["--env", f"{key}={value}"]
        cmd.append(s.image)
        proc = self._runner(cmd, None, 120)
        if proc.returncode != 0:
            raise SandboxError(
                f"docker run failed ({proc.returncode}): {_text(proc.stderr)[:500]}. "
                "Is Docker running, and was the image built (scripts/setup.sh)?"
            )
        self._started = True
        # The entrypoint signs in to Azure before it sleeps; wait for its note.
        wait = self.execute(
            "for i in $(seq 1 60); do [ -f /scratch/login.txt ] && break; sleep 1; done; "
            "cat /scratch/login.txt",
            timeout=90,
        )
        log.info("sandbox %s: %s", s.container, wait.output.strip())

    def stop(self) -> None:
        if not self._started:
            return
        self._runner([self.spec.docker, "rm", "--force", self.spec.container], None, 60)
        self._started = False

    def __enter__(self) -> "DockerSandbox":
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # --- BaseSandbox --------------------------------------------------------------------

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        limit = timeout or DEFAULT_TIMEOUT
        cmd = [
            self.spec.docker,
            "exec",
            "--workdir",
            WORKSPACE,
            self.spec.container,
            "bash",
            "-lc",
            command,
        ]
        try:
            proc = self._runner(cmd, None, limit)
        except subprocess.TimeoutExpired:
            return ExecuteResponse(output=f"timed out after {limit} s", exit_code=124)
        out = _text(proc.stdout) + _text(proc.stderr)
        truncated = len(out) > MAX_OUTPUT
        if truncated:
            out = out[: MAX_OUTPUT // 2] + "\n...[truncated]...\n" + out[-MAX_OUTPUT // 2 :]
        return ExecuteResponse(output=out, exit_code=proc.returncode, truncated=truncated)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        out: list[FileUploadResponse] = []
        for path, content in files:
            target = PurePosixPath(path)
            script = f"mkdir -p {shlex.quote(str(target.parent))} && cat > {shlex.quote(path)}"
            cmd = [self.spec.docker, "exec", "-i", self.spec.container, "sh", "-c", script]
            proc = self._runner(cmd, content, 60)
            err = None if proc.returncode == 0 else _file_error(_text(proc.stderr))
            out.append(FileUploadResponse(path=path, error=err))
        return out

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        out: list[FileDownloadResponse] = []
        for path in paths:
            cmd = [self.spec.docker, "exec", self.spec.container, "cat", path]
            proc = self._runner(cmd, None, 60)
            if proc.returncode == 0:
                out.append(FileDownloadResponse(path=path, content=proc.stdout))
            else:
                out.append(FileDownloadResponse(path=path, error=_file_error(_text(proc.stderr))))
        return out


def _text(data: bytes | str | None) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return data


def _file_error(stderr: str) -> str:
    low = stderr.lower()
    if "no such file" in low:
        return "file_not_found"
    if "is a directory" in low:
        return "is_directory"
    if "permission denied" in low or "read-only" in low:
        return "permission_denied"
    return stderr.strip()[:300] or "unknown error"
