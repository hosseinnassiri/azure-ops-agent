"""run_cli: output through files, a timeout kills the whole tree."""

import subprocess
import sys
import time

import pytest

from opsagent_tools.proc import run_cli


def test_output_input_and_exit_code() -> None:
    code = "import sys; d = sys.stdin.read(); print(d.upper()); print('e', file=sys.stderr); sys.exit(3)"
    proc = run_cli([sys.executable, "-c", code], stdin="hi", timeout=30)
    assert (proc.returncode, proc.stdout.strip(), proc.stderr.strip()) == (3, "HI", "e")


def test_a_grandchild_holding_output_does_not_hold_the_caller() -> None:
    # The child exits at once; the grandchild it starts keeps its stdout for 30 s.
    code = (
        "import subprocess, sys; "
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        "print('done')"
    )
    start = time.monotonic()
    proc = run_cli([sys.executable, "-c", code], timeout=60)
    assert proc.stdout.strip() == "done"
    assert time.monotonic() - start < 15


def test_a_timeout_raises_and_kills() -> None:
    start = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        run_cli([sys.executable, "-c", "import time; time.sleep(30)"], timeout=1)
    assert time.monotonic() - start < 15


def test_quiet_env() -> None:
    code = "import os; print(os.environ['AZURE_CORE_COLLECT_TELEMETRY'], os.environ['GH_NO_UPDATE_NOTIFIER'])"
    assert run_cli([sys.executable, "-c", code], timeout=30).stdout.split() == ["false", "1"]
