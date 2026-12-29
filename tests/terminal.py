"""Run the program in a real terminal: a private tmux server, separate from the user's own."""

import re
import shlex
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from types import TracebackType


class Terminal:
    """A tmux session of a fixed size that runs one command."""

    def __init__(self, command: str, width: int, height: int) -> None:
        self.socket = f"oddline-test-{uuid.uuid4().hex}"
        self.command = command
        self.size = (width, height)

    def tmux(self, *arguments: str) -> str:
        command = ["tmux", "-L", self.socket, "-f", "/dev/null", *arguments]
        return subprocess.run(command, capture_output=True, check=True, text=True).stdout

    def __enter__(self) -> "Terminal":
        width, height = map(str, self.size)
        self.tmux("new-session", "-d", "-x", width, "-y", height, "sh")
        self.tmux("set-option", "-g", "status", "off")
        self.tmux("resize-window", "-x", width, "-y", height)
        self.tmux("send-keys", "-l", f"clear; {self.command}")
        self.keys("Enter")
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.tmux("kill-server")

    def screen(self) -> list[str]:
        """Return the lines on the screen without trailing spaces."""
        return [line.rstrip() for line in self.tmux("capture-pane", "-p").split("\n")[:-1]]

    def styled_screen(self) -> list[list[tuple[str, frozenset[int], str]]]:
        """Return per line the characters with their attributes, such as 7 for reversed, and color.

        Textual draws dim text on a colored line in a darker color.
        """
        result = []
        for line in self.tmux("capture-pane", "-p", "-e").split("\n")[:-1]:
            active: set[int] = set()
            color = ""
            characters = []
            for sequence, char in re.findall("\x1b\\[([0-9;]*)m|(.)", line):
                if char:
                    characters.append((char, frozenset(active), color))
                elif sequence.startswith("38;"):
                    color = sequence
                elif not sequence.startswith("48;"):
                    for number in map(int, sequence.split(";")):
                        if number == 0:
                            active.clear()
                            color = ""
                        active.add(number)
            result.append(characters)
        return result

    def wait_for(self, condition: Callable[[list[str]], bool], seconds: float = 20) -> list[str]:
        end = time.monotonic() + seconds
        while not condition(screen := self.screen()):
            if time.monotonic() > end:
                raise AssertionError("the screen did not change as expected:\n" + "\n".join(screen))
            time.sleep(0.02)
        return screen

    def wait_for_text(self, text: str, seconds: float = 20) -> list[str]:
        return self.wait_for(lambda screen: any(text in line for line in screen), seconds)

    def wait_for_calm(self, condition: Callable[[list[str]], bool]) -> list[str]:
        """Wait until the condition holds and the screen is not being drawn any more."""
        previous: list[str] = []

        def is_calm(screen: list[str]) -> bool:
            nonlocal previous
            same = screen == previous
            previous = screen
            return same and condition(screen)

        return self.wait_for(is_calm)

    def keys(self, *names: str) -> None:
        """Press keys, named like in tmux: n, Enter, PageDown."""
        self.tmux("send-keys", *names)

    def press(self, key: str) -> list[str]:
        """Press a key that has a visible effect, and return the finished screen."""
        before = self.wait_for_calm(lambda _: True)
        self.keys(key)
        return self.wait_for_calm(lambda now: now != before)


def oddline(*arguments: str) -> str:
    return shlex.join([sys.executable, "-m", "oddline", *arguments])
