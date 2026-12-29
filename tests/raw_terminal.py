"""Run the program on a bare pseudo-terminal, to see every byte that it sends to the terminal."""

import fcntl
import os
import pty
import select
import signal
import struct
import termios
import time
from pathlib import Path
from types import TracebackType

WITHOUT_WAITING = os.WEXITED | os.WNOWAIT | os.WNOHANG


class RawTerminal:
    def __init__(self, command: list[str], width: int, height: int) -> None:
        self.process, self.descriptor = pty.fork()
        if self.process == 0:
            os.environ["TERM"] = "xterm-256color"
            os.execvp(command[0], command)
        size = struct.pack("HHHH", height, width, 0, 0)
        fcntl.ioctl(self.descriptor, termios.TIOCSWINSZ, size)
        self.output = b""

    def __enter__(self) -> "RawTerminal":
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        os.kill(self.process, signal.SIGKILL)
        os.waitpid(self.process, 0)
        os.close(self.descriptor)

    def close(self) -> None:
        """Close the terminal while its processes run."""
        with Path(os.devnull).open("rb") as nothing:
            os.dup2(nothing.fileno(), self.descriptor)

    def read_until(self, text: bytes, seconds: float = 30) -> bytes:
        """Return what the program sends up to the moment when the text has arrived."""
        end = time.monotonic() + seconds
        received = b""
        while text not in received:
            if time.monotonic() > end:
                raise AssertionError(f"{text!r} did not arrive, only {received[-2000:]!r}")
            if select.select([self.descriptor], [], [], 0.1)[0]:
                received += os.read(self.descriptor, 1 << 16)
        self.output += received
        return received

    def read_until_quiet(self, seconds: float = 0.3) -> bytes:
        """Return what the program sends until it is silent for a while."""
        received = b""
        while select.select([self.descriptor], [], [], seconds)[0]:
            received += os.read(self.descriptor, 1 << 16)
        self.output += received
        return received

    def wait_for_end(self, seconds: float = 30) -> tuple[int, int]:
        """Return how the program has ended, for example os.CLD_EXITED, and the status or signal."""
        end = time.monotonic() + seconds
        while not (ended := os.waitid(os.P_PID, self.process, WITHOUT_WAITING)):
            if time.monotonic() > end:
                raise AssertionError("the program did not end")
            time.sleep(0.01)
        return ended.si_code, ended.si_status

    def press(self, keys: bytes, answer: bytes) -> float:
        """Press keys and return the seconds until the answer is on the screen."""
        self.read_until_quiet()
        start = time.perf_counter()
        os.write(self.descriptor, keys)
        self.read_until(answer)
        return time.perf_counter() - start
