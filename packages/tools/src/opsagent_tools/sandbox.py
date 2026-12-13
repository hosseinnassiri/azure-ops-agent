"""Code sandbox for change runs (FR-2): a Docker container per run (``DockerSandbox``), or the
agent's own container when the agent itself runs in one (``LocalSandbox``, M8: Container Apps
jobs have no Docker daemon, and each job execution holds exactly one run).

The run's Git worktree is bind-mounted at ``/workspace``, so the agent's file tools
(deepagents ``read_file``, ``write_file``, ``edit_file``, ``ls``, ``glob``, ``grep``) and its
``execute`` tool all act inside the container, and the host sees the edits for the commit.
Azure sign-in happens inside the container (``local/sandbox/bin/entrypoint.sh``) with the
sp-opsagent-local certificate mounted read-only; no tool returns it.

``DockerSandbox`` implements deepagents' ``BaseSandbox`` on ``docker exec``. The command runner
is injectable so tests need no Docker.

``LocalSandbox`` runs the same commands as child processes of the agent, with a reduced
environment, at the same paths: ``/workspace`` and ``/opt/opsagent/policies`` become symlinks
to the run's worktree and policy copy, and the Azure CLI keeps its session under ``/scratch``,
apart from the agent's own credentials. It is only as isolated as the container it runs in.
Runs in one container take the sandbox in turn (a file lock under ``/scratch``), because they
share those paths: ``jobs serve --drain`` may start several runs at once.
"""

import logging
import os
import shlex
import signal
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

    def stdio_command(self, server: str) -> list[str]:
        """argv that starts a stdio server (an MCP server) inside the sandbox."""
        return [self.spec.docker, "exec", "-i", "--workdir", WORKSPACE, self.spec.container, server]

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
        return _response(_text(proc.stdout) + _text(proc.stderr), proc.returncode)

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


# Variables a sandbox command may see from the agent's environment. Everything else (model
# keys, the GitHub token, Langfuse keys) stays with the agent. IDENTITY_* is the Container
# Apps managed identity endpoint, which `az login --identity` needs.
PASS_ENV = ("PATH", "LANG", "LC_ALL", "TZ", "IDENTITY_ENDPOINT", "IDENTITY_HEADER")
LOGIN = "/opt/opsagent/bin/opsagent-login"


@dataclass
class LocalPaths:
    """Where a LocalSandbox puts the run. The defaults are the paths the tools, skills and
    sandbox scripts use; tests point them at a temporary directory."""

    workspace: Path = Path(WORKSPACE)
    policies: Path = Path(POLICIES)
    scratch: Path = Path("/scratch")
    login: str = LOGIN


class LocalSandbox(BaseSandbox):
    """deepagents sandbox backend on the agent's own container (no Docker)."""

    def __init__(self, spec: SandboxSpec, paths: LocalPaths | None = None) -> None:
        self.spec = spec
        self.paths = paths or LocalPaths()
        self._started = False
        self._lock: int | None = None

    @property
    def id(self) -> str:
        return f"local-{self.spec.run_id}"

    @property
    def env(self) -> dict[str, str]:
        env = {k: v for k in PASS_ENV if (v := os.environ.get(k))}
        env.update(self.spec.env)
        env.update(
            HOME=str(self.paths.scratch / "home"),
            AZURE_CONFIG_DIR=str(self.paths.scratch / "azure"),
            OPSAGENT_RUN_ID=self.spec.run_id,
        )
        if self.spec.certificate is not None:
            env["OPSAGENT_SANDBOX_CERT"] = str(self.spec.certificate)
        return env

    def start(self) -> None:
        p = self.paths
        import fcntl  # noqa: PLC0415 - POSIX only; a LocalSandbox runs in a Linux container

        p.scratch.mkdir(parents=True, exist_ok=True)
        self._lock = os.open(p.scratch / ".sandbox.lock", os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(self._lock, fcntl.LOCK_EX)  # waits while another run holds the sandbox
        try:
            self._start()
        except BaseException:
            self._unlock()
            raise

    def _start(self) -> None:
        p = self.paths
        _link(p.workspace, self.spec.workspace)
        _link(p.policies, self.spec.policies)
        for d in (p.scratch / "home", p.scratch / "azure"):
            d.mkdir(parents=True, exist_ok=True)
        self._started = True
        login = self.execute(p.login, timeout=120)
        log.info("sandbox %s: %s", self.id, login.output.strip())
        if login.exit_code != 0:
            self.stop()
            raise SandboxError(f"sandbox sign-in failed: {login.output.strip()[:500]}")

    def stop(self) -> None:
        if self._started:
            for link in (self.paths.workspace, self.paths.policies):
                if link.is_symlink():
                    link.unlink()
            self._started = False
        self._unlock()

    def _unlock(self) -> None:
        if self._lock is not None:
            import fcntl  # noqa: PLC0415

            fcntl.flock(self._lock, fcntl.LOCK_UN)
            os.close(self._lock)
            self._lock = None

    def __enter__(self) -> "LocalSandbox":
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()

    def stdio_command(self, server: str) -> list[str]:
        return ["env", "-C", str(self.paths.workspace), server]

    # --- BaseSandbox --------------------------------------------------------------------

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        limit = timeout or DEFAULT_TIMEOUT
        # A session of its own, so a timeout kills the command's children too.
        proc = subprocess.Popen(  # noqa: S603 - fixed bash binary, the command is the input
            ["bash", "-lc", command],  # noqa: S607
            cwd=self.paths.workspace,
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            out, _ = proc.communicate(timeout=limit)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            return ExecuteResponse(output=f"timed out after {limit} s", exit_code=124)
        return _response(_text(out), proc.returncode)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        out: list[FileUploadResponse] = []
        for path, content in files:
            try:
                target = Path(path)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
                out.append(FileUploadResponse(path=path, error=None))
            except OSError as exc:
                out.append(FileUploadResponse(path=path, error=_os_error(exc)))
        return out

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        out: list[FileDownloadResponse] = []
        for path in paths:
            try:
                out.append(FileDownloadResponse(path=path, content=Path(path).read_bytes()))
            except OSError as exc:
                out.append(FileDownloadResponse(path=path, error=_os_error(exc)))
        return out


Sandbox = DockerSandbox | LocalSandbox


def _link(link: Path, target: Path) -> None:
    """Point ``link`` at ``target``, replacing an old link or an empty directory."""
    if link.is_symlink():
        link.unlink()
    elif link.is_dir():
        link.rmdir()  # fails, as it should, when something is in it
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target, target_is_directory=True)


def _response(out: str, exit_code: int) -> ExecuteResponse:
    truncated = len(out) > MAX_OUTPUT
    if truncated:
        out = out[: MAX_OUTPUT // 2] + "\n...[truncated]...\n" + out[-MAX_OUTPUT // 2 :]
    return ExecuteResponse(output=out, exit_code=exit_code, truncated=truncated)


def _os_error(exc: OSError) -> str:
    if isinstance(exc, FileNotFoundError):
        return "file_not_found"
    if isinstance(exc, IsADirectoryError):
        return "is_directory"
    if isinstance(exc, PermissionError):
        return "permission_denied"
    return str(exc)[:300]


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
