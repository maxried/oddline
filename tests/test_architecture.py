"""Rules about which part may know which other part."""

import importlib.util
import subprocess
import sys

UI_MODULES = ("textual", "gi", "rich")


def test_engine_loads_no_user_interface() -> None:
    program = f"""
import pkgutil, sys, importlib
import oddline.engine
for module in pkgutil.walk_packages(oddline.engine.__path__, "oddline.engine."):
    importlib.import_module(module.name)
loaded = [m for m in sys.modules if m.split(".")[0] in {UI_MODULES!r}
          or m.startswith(("oddline.tui", "oddline.gui", "oddline.viewmodel"))]
assert "oddline.engine.diff" in sys.modules
assert not loaded, loaded
"""
    subprocess.run([sys.executable, "-c", program], check=True)


def test_terminal_needs_no_gtk() -> None:
    """All other tests of the terminal run without GTK as well: it is missing here."""
    assert importlib.util.find_spec("gi") is None
    program = """
import pkgutil, sys, importlib
import oddline.tui
for module in pkgutil.walk_packages(oddline.tui.__path__, "oddline.tui."):
    importlib.import_module(module.name)
assert not [m for m in sys.modules if m.startswith("oddline.gui")]
"""
    subprocess.run([sys.executable, "-c", program], check=True)


def test_window_says_what_is_missing() -> None:
    command = [sys.executable, "-m", "oddline", "gui"]
    result = subprocess.run(command, capture_output=True, check=False, text=True)
    assert result.returncode == 2
    assert "does not run as root; use 'oddline merge'" in result.stderr
    ordinary = ["setpriv", "--reuid", "1000", "--regid", "1000", "--clear-groups"]
    result = subprocess.run([*ordinary, *command], capture_output=True, check=False, text=True)
    assert result.returncode == 2
    assert "needs GTK 4 and libadwaita 1.7, see the README" in result.stderr
    assert "Traceback" not in result.stderr
