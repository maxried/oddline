"""Real key presses. Each test has its own display, because keys go to the window in front."""

import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

SCENARIOS = (
    "every_key",
    "effects",
    "after_a_click",
    "another_file",
    "after_a_popover",
    "find_pasted",
)


@pytest.mark.parametrize("name", SCENARIOS)
def test_keys(name: str, tmp_path: Path) -> None:
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    command = "dbus-run-session -- mutter --headless --wayland --no-x11 --virtual-monitor 1600x1000"
    result = subprocess.run(
        [*shlex.split(command), "--", sys.executable, "-m", "tests.gui.keys", name, str(tmp_path)],
        env={**os.environ, "XDG_RUNTIME_DIR": str(runtime)},
        capture_output=True,
        text=True,
        timeout=100,
        check=False,
    )
    assert result.returncode == 0, result.stderr.partition("Traceback")[2]
