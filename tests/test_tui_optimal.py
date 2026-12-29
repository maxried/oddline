"""The search for the best alignment as the terminal shows it."""

import re
import subprocess
import time
from pathlib import Path

import pytest

from tests.terminal import Terminal, oddline
from tests.test_optimal import hard_files

SEARCHING = "SEARCHING for the best alignment, B: stop"


def written(directory: Path, files: list[list[str]]) -> list[str]:
    paths = [directory / f"{number}.txt" for number in range(len(files))]
    for path, lines in zip(paths, files, strict=True):
        path.write_text("".join(f"{line}\n" for line in lines), "ascii")
    return list(map(str, paths))


def searches(paths: list[str]) -> list[str]:
    """Return the numbers of the processes that search for a program with these files."""
    output = subprocess.run(["ps", "-eo", "pid,ppid,args"], capture_output=True, check=True).stdout
    lines = [line.split(None, 2) for line in output.decode().splitlines()]
    parents = {line[0] for line in lines if paths[0] in line[2] and "tmux" not in line[2]}
    return [line[0] for line in lines if "oddline.engine.worker" in line[2] and line[1] in parents]


REPEATED = [["first", "the same", "last"], ["first", "the same", "the same", "last"]]


def test_ranks_and_ambiguous_lines(tmp_path: Path) -> None:
    paths = written(tmp_path, REPEATED)
    with Terminal(oddline("--rank", "3", *paths), 180, 24) as terminal:
        screen = terminal.wait_for_text("rank 1 of 3: proven optimal, 2 ambiguous")
        assert [line[89:91] for line in screen[1:5]] == ["│ ", "? ", "?+", "│ "]
        assert "rank 2 of 3" in terminal.press("+")[-1]
        terminal.keys("Down", "Down", "Enter")
        terminal.wait_for_text("Not in all alignments of best value are these together:")
        terminal.wait_for_text(f"line 2 of {paths[0]} and line 3 of")
        # An Escape directly followed by another key would be Alt and that key.
        terminal.press("Escape")
        terminal.keys("+")
        terminal.wait_for_text("rank 3 of 3: at least 66 % of optimum")
        terminal.keys("+")
        terminal.wait_for_text("no more were searched for")
        terminal.keys("i", "End")
        terminal.wait_for_text("> rank 3: value 2000, 1000 below the best, blocks: 1")
        terminal.press("Escape")
        terminal.keys("-", "-", "-")
        assert terminal.wait_for_text("this is the best one")[-1].endswith("best one")
        terminal.keys("B")
        terminal.wait_for_text("these are the best alignments already, see i")


def test_fewer_alignments_than_asked_for(tmp_path: Path) -> None:
    paths = written(tmp_path, [["one line", "another"], ["another", "one line"]])
    with Terminal(oddline("--rank", "5", *paths), 120, 24) as terminal:
        terminal.wait_for_text("rank 1 of 3")
        terminal.keys("+", "+", "+")
        terminal.wait_for_text("there are no more alignments")


def percent(text: str) -> int:
    match = re.search(r"at least (\d+) %", text)
    assert match
    return int(match[1])


def test_stopped_search_claims_nothing_and_can_start_again(tmp_path: Path) -> None:
    paths = written(tmp_path, hard_files())
    command = oddline("--rank", "5", "--time-limit", "2", *paths)
    with Terminal(f"EDITOR=true {command}", 150, 24) as terminal:
        first = terminal.wait_for_text("ambiguity NOT CHECKED")[-1]
        terminal.keys("+")
        terminal.wait_for_text("the search was stopped before it found more")
        terminal.keys("-")
        terminal.wait_for_text("this is the best one that was found")
        terminal.keys("B")
        terminal.wait_for_text(SEARCHING)
        terminal.keys("+")
        terminal.wait_for_text("rank 1 of 1")
        terminal.keys("B")
        terminal.wait_for_text("stopping")
        last = terminal.wait_for(lambda screen: SEARCHING not in screen[-1])[-1]
        assert "stopping" not in last
        # What the first search has proven is still true if the second one was too short for it.
        terminal.keys("B")
        terminal.wait_for_text(SEARCHING)
        terminal.keys("B")
        last = terminal.wait_for(lambda screen: SEARCHING not in screen[-1])[-1]
        assert percent(last) >= percent(first)
        # The new search is for as many alignments as the first one.
        for path in paths:
            Path(path).write_text("one line\n" * (2 if path == paths[0] else 7), "ascii")
        terminal.keys("e")
        terminal.wait_for_text("rank 1 of 5")


def test_search_can_be_stopped_and_keys_keep_working(tmp_path: Path) -> None:
    paths = written(tmp_path, hard_files())
    with Terminal(oddline("--time-limit", "1000", *paths), 120, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("B")
        terminal.wait_for_text(SEARCHING)
        assert len(searches(paths)) == 1
        for number in range(2, 12):
            terminal.keys("Down")
            screen = terminal.wait_for_text(f" row {number} of ")
            assert SEARCHING in screen[-1]
        terminal.keys("B")
        screen = terminal.wait_for_text("ambiguity NOT CHECKED")
        assert "rank 1 of 1: at least " in screen[-1]
        assert SEARCHING not in screen[-1]
        assert not searches(paths)


def test_search_ends_with_the_program_and_starts_again_for_new_content(tmp_path: Path) -> None:
    paths = written(tmp_path, hard_files())
    with Terminal(f"EDITOR=true {oddline('--optimal', *paths)}", 120, 24) as terminal:
        terminal.wait_for_text(SEARCHING)
        Path(paths[1]).write_text("something else\n", "ascii")
        terminal.keys("e")
        terminal.wait_for_text("compared again")
        terminal.wait_for_text(SEARCHING)
        assert len(searches(paths)) == 1
        terminal.keys("q")
        end = time.monotonic() + 20
        while searches(paths) and time.monotonic() < end:
            time.sleep(0.05)
        assert not searches(paths)


def test_memory_limit_and_number_of_alignments_reach_the_search(tmp_path: Path) -> None:
    paths = written(tmp_path, [["one line"] * 3, ["one line"] * 5])
    with Terminal(oddline("--rank", "3", "--memory-limit", "1", *paths), 120, 24) as terminal:
        terminal.wait_for_text("ambiguity NOT CHECKED")
        terminal.keys("B")
        terminal.wait_for_text("ambiguity NOT CHECKED")
    with Terminal(oddline("--rank", "3", *paths), 120, 24) as terminal:
        terminal.wait_for_text("rank 1 of 3")


def test_cursor_stays_at_its_line_in_every_alignment(tmp_path: Path) -> None:
    paths = written(tmp_path, [["one", "two", "three", "four"], ["two", "three", "three", "four"]])
    with Terminal(oddline("--rank", "3", *paths), 120, 24) as terminal:
        terminal.wait_for_text("rank 1 of 3")
        rows = [terminal.press("End")]
        for number in (2, 3):
            terminal.keys("+")
            rows.append(terminal.wait_for_text(f"rank {number} of 3"))
        for screen in rows:
            (current,) = [line for line in screen[1:] if line.startswith("▶")]
            assert "4 four" in current


def test_keys_during_a_search(tmp_path: Path) -> None:
    paths = written(tmp_path, hard_files())
    with Terminal(f"EDITOR=true {oddline('--optimal', *paths)}", 60, 15) as terminal:
        terminal.wait_for_text(SEARCHING)
        terminal.keys("+")
        terminal.wait_for_text("SEARCHING, B: stop   the search is still running")
        terminal.keys("O", "n")
        terminal.wait_for_text("FILTER only in 2   SEARCHING   no difference below")
        Path(paths[0]).unlink()
        terminal.keys("e")
        terminal.wait_for_text("FILTER only in 2   NOT UP TO DATE   SEARCHING   /")


def test_lines_that_are_too_long_for_the_search(tmp_path: Path) -> None:
    paths = written(tmp_path, [["a" * 400_000], ["b" * 400_000]])
    with Terminal(oddline("--optimal", *paths), 120, 24) as terminal:
        terminal.wait_for_text("the files are too large to search for the best alignment")
        assert SEARCHING not in terminal.screen()[-1]


def test_search_ends_if_the_program_is_killed(tmp_path: Path) -> None:
    paths = written(tmp_path, [["one line"] * size for size in (150, 155, 160)])
    with Terminal(oddline("--rank", "1000", *paths), 120, 24) as terminal:
        terminal.wait_for_text(SEARCHING)
        (search,) = searches(paths)
        time.sleep(2)
        parent = subprocess.run(["ps", "-o", "ppid=", search], capture_output=True, check=True)
        subprocess.run(["kill", "-9", parent.stdout.decode().strip()], check=True)
        end = time.monotonic() + 5
        while Path("/proc", search).exists() and time.monotonic() < end:
            time.sleep(0.05)
        assert not Path("/proc", search).exists()


@pytest.mark.parametrize("size", [(80, 24), (60, 15)])
def test_warnings_are_more_important_than_the_rank(size: tuple[int, int], tmp_path: Path) -> None:
    paths = written(tmp_path, hard_files())
    command = f"EDITOR=true {oddline('--optimal', '--time-limit', '2', *paths)}"
    with Terminal(command, *size) as terminal:
        terminal.wait_for_text("ambiguity NOT CHECKED")
        terminal.keys("+")
        terminal.wait_for_text("the search was stopped before it found more")
        terminal.keys("O")
        terminal.wait_for_text("FILTER only in 2")
        Path(paths[3]).unlink()
        terminal.keys("e")
        terminal.wait_for_text(f"NOT UP TO DATE   {str(tmp_path)[:10]}")
        terminal.keys("Down")
        doubt = "%, ambiguity NOT CHECKED" if size[0] == 80 else "%, ambiguity ?"
        last = terminal.wait_for_text(doubt)[-1]
        assert "FILTER only in 2   NOT UP TO DATE" in last


def test_search_that_dies_is_reported(tmp_path: Path) -> None:
    paths = written(tmp_path, hard_files())
    with Terminal(oddline("--optimal", *paths), 160, 24) as terminal:
        terminal.wait_for_text(SEARCHING)
        subprocess.run(["kill", "-9", *searches(paths)], check=True)
        screen = terminal.wait_for_text("the search ended without a result")
        assert SEARCHING not in screen[-1]
        assert "row 2 of" in terminal.press("Down")[-1]
