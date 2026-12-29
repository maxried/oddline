"""Search for the best alignments in a process of its own, so that the surface stays usable.

The process reads its task from an open file without a name. Its standard input is a pipe on which
nothing is ever sent: when it is closed, also because the surface has died, the search ends with the
best result so far.
"""

import os
import pickle
import select
import subprocess
import sys
from tempfile import TemporaryFile

from oddline.engine.diff import to_rank
from oddline.engine.model import Comparison
from oddline.engine.optimal import Column, Limits, Ranking, best_alignments


class Worker:
    """One running search."""

    def __init__(self, comparison: Comparison, count: int, limits: Limits) -> None:
        with TemporaryFile() as task:
            pickle.dump((*to_rank(comparison), count, limits), task)
            task.seek(0)
            # -P: a module in the current directory must not replace one of Python.
            self._process = subprocess.Popen(
                [sys.executable, "-P", "-m", "oddline.engine.worker", str(task.fileno())],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                pass_fds=[task.fileno()],
            )
        assert self._process.stdin
        assert self._process.stdout
        self._input, self._output = self._process.stdin, self._process.stdout

    def result(self) -> Ranking | None:
        """Return the result, or None as long as there is none.

        Raises:
            EOFError: The process ended without a result, for example for lack of memory.
        """
        if not select.select([self._output], [], [], 0)[0]:
            return None
        try:
            ranking: Ranking = pickle.load(self._output)  # from our own process
        except pickle.UnpicklingError as error:
            raise EOFError from error  # It ended while it was writing.
        return ranking

    def cancel(self) -> None:
        """Ask for the best result so far, which then arrives soon."""
        self._input.close()

    def stop(self) -> None:
        self._process.kill()
        self._process.wait()
        self._input.close()
        self._output.close()


def _is_cancelled() -> bool:
    return bool(select.select([sys.stdin], [], [], 0)[0])


def main() -> None:
    task: tuple[list[list[str]], float, tuple[Column, ...], int, Limits]
    with os.fdopen(int(sys.argv[1]), "rb") as file:
        task = pickle.load(file)  # as above
    keys, minimum, known, count, limits = task
    ranking = best_alignments(keys, minimum, known, count, limits, _is_cancelled)
    pickle.dump(ranking, sys.stdout.buffer)


if __name__ == "__main__":
    main()
