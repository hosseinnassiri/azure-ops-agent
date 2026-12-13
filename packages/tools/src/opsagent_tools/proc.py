"""Run a CLI (az, gh) so that a stuck helper process cannot hold the caller.

2026-12-13, live e2e on Windows: ``gh api ... -X POST`` had posted its comment but
``subprocess.run(capture_output=True)`` did not return for 120 seconds, and a run's restore
took 59 minutes. With pipes, Python waits until every process holding them exits, not just
the one it started: ``az.cmd`` starts python.exe, and the Azure CLI starts a telemetry upload
that inherits the handles. On a timeout Python kills only the direct child and then waits
on the pipes again. So: output goes to temporary files, telemetry and update checks are off,
and a timeout kills the whole process tree.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence

QUIET_ENV = {
    "AZURE_CORE_COLLECT_TELEMETRY": "false",  # az: no background telemetry upload
    "AZURE_CORE_NO_COLOR": "true",
    "GH_NO_UPDATE_NOTIFIER": "1",  # gh: no release check
    "GH_PROMPT_DISABLED": "1",
}


def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    if sys.platform == "win32":
        subprocess.run(  # noqa: S603 - fixed binary, a pid
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],  # noqa: S607
            capture_output=True,
            check=False,
        )
    else:
        try:
            os.killpg(proc.pid, 9)
        except OSError:
            proc.kill()


def run_cli(
    cmd: Sequence[str],
    *,
    stdin: str | None = None,
    timeout: float,
    cwd: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Like ``subprocess.run(cmd, capture_output=True, text=True, timeout=...)`` without
    pipes. Raises ``subprocess.TimeoutExpired`` after killing the process tree."""
    full_env = {**os.environ, **QUIET_ENV, **(env or {})}
    with (
        tempfile.TemporaryFile() as out,
        tempfile.TemporaryFile() as err,
        tempfile.TemporaryFile() as inp,
    ):
        if stdin is not None:
            inp.write(stdin.encode("utf-8"))
            inp.seek(0)
        proc = subprocess.Popen(  # noqa: S603 - callers pass list arguments, no shell
            list(cmd),
            cwd=cwd,
            env=full_env,
            stdin=inp if stdin is not None else subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            start_new_session=sys.platform != "win32",
        )
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            proc.wait()
            raise
        out.seek(0)
        err.seek(0)
        return subprocess.CompletedProcess(
            list(cmd),
            code,
            out.read().decode("utf-8", errors="replace"),
            err.read().decode("utf-8", errors="replace"),
        )
