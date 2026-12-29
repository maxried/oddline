"""What really appears on the screen of a terminal."""

import os
import random
import re
import shlex
import signal
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

import pytest
from rich.cells import cell_len

from corpus.tools.generate import special_files
from oddline.engine.model import Status
from oddline.engine.read import decode
from oddline.tui.app import HELP
from oddline.tui.layout import complete_row, current_row, row_segments, status_texts
from oddline.tui.merge import MergeApp
from oddline.viewmodel.describe import USELESS_BASE
from oddline.viewmodel.table import KEPT_LINES, Table
from oddline.viewmodel.text import Mark, pieces
from oddline.viewmodel.view import View
from tests.corpus_files import all_pairs
from tests.large_inputs import log_lines
from tests.quality import compared
from tests.raw_terminal import RawTerminal
from tests.terminal import Terminal, oddline

SIZES = [(80, 24), (200, 50)]
PAIRS = ("log-ram", "log-machine-type", "nginx-target-source", "special-long-lines")
SPECIAL = (
    "tabs",
    "wide-and-invisible",
    "unicode-separators",
    "control-characters",
    "invalid-utf-8",
)


SYMBOLS = {
    Status.EQUAL: "",
    Status.MASKED: "~",
    Status.MOVED: "↕",
    Status.CHANGED: "≠",
    Status.MOVED_CHANGED: "↕≠",
    Status.ADDED: "+",
    Status.REMOVED: "-",
}
"""As the help and the brief describe them"""


def written(directory: Path, contents: tuple[bytes, bytes]) -> list[str]:
    paths = [directory / name for name in ("left.txt", "right.txt")]
    for path, content in zip(paths, contents, strict=True):
        path.write_bytes(content)
    return [str(path) for path in paths]


def columns(line: str, start: int, stop: int) -> str:
    """Cut a line of the screen by its columns, in which a wide character counts twice."""
    result, column = "", 0
    for char in line:
        if start <= column < stop:
            result += char
        column += cell_len(char)
    return result


@dataclass(frozen=True)
class Cell:
    symbol: str
    number: int | None
    text: str


def cells(line: str, width: int, digits: int) -> tuple[Cell, Cell]:
    """Read one row of the screen without help from the program: only its layout is known."""
    line = line.ljust(width)
    # Cursor, then per file number, space and text; bar and symbol between them; scroll bar.
    text = width - 1 - 1 - 3 - 2 * (digits + 1)
    left = text - text // 2
    bar = 1 + digits + 1 + left
    assert columns(line, bar, bar + 1) == "│", line

    def cell(symbol: str, start: int, size: int) -> Cell:
        number = columns(line, start, start + digits).strip()
        content = columns(line, start + digits + 1, start + digits + 1 + size)
        return Cell(symbol, int(number) if number else None, content.rstrip())

    return (
        cell("", 1, left),
        cell(columns(line, bar + 1, bar + 3).strip(), bar + 3, text // 2),
    )


def starts_with(text: str, screen: list[str]) -> bool:
    """Look at the last line, which says where the cursor is."""
    return screen[-1].startswith(text)


def every_row(terminal: Terminal, width: int) -> list[str]:
    """Go through the whole comparison page by page and return each row as it was drawn."""
    rows: dict[int, str] = {}
    screen = terminal.wait_for_text(" row 1 of ")
    while True:
        position, total = map(int, re.findall(r"^ row (\d+) of (\d+)", screen[-1])[0])
        (cursor,) = (y for y, line in enumerate(screen) if line.startswith("▶"))
        body = screen[1:-5]
        for y, line in enumerate(body, start=1):
            if (number := position - cursor + y) <= total:
                # Leave out the cursor and the scroll bar; the rest is the same on each page.
                row = columns(line, 1, width - 1).rstrip()
                assert rows.setdefault(number, row) == row
        if position == total:
            return [rows[number] for number in range(1, total + 1)]
        terminal.keys("PageDown")
        expected = f" row {min(total, position + len(body) - 1)} of "
        screen = terminal.wait_for_calm(partial(starts_with, expected))


def assert_screen_agrees_with_view_model(rows: list[str], table: Table, width: int) -> None:
    files = table.comparison.files
    digits = len(str(max(len(file.lines) for file in files)))
    assert len(rows) == len(table.rows)
    seen: tuple[list[int], list[int]] = ([], [])
    for index, (row, drawn) in enumerate(zip(table.rows, rows, strict=True)):
        both = cells(" " + drawn, width, digits)
        status = table.status(index, 1)
        assert status is not None
        assert both[1].symbol == SYMBOLS[status]
        for file, cell in enumerate(both):
            assert cell.number == row.numbers[file]
            if cell.number is None:
                there = table.elsewhere(index, file)
                way = ("from", "to")[file]
                note = f"{'↓' if there[1] else '↑'} moved {way} line {there[0]}" if there else ""
                assert cell.text == note
                continue
            seen[file].append(cell.number)
            text = decode(files[file].lines[cell.number - 1].raw)
            complete = "".join(
                p.text for p in pieces(text, bytes([Mark.NORMAL]) * len(text))
            ).rstrip()
            if cell.text.endswith("»"):
                assert complete.startswith(cell.text[:-1].rstrip())
                assert cell_len(complete) > cell_len(cell.text) - 1
            else:
                assert cell.text.removesuffix("␊") == complete
    for file, numbers in enumerate(seen):
        assert numbers == list(range(1, len(files[file].lines) + 1))


@pytest.mark.parametrize(("width", "height"), SIZES)
@pytest.mark.parametrize("name", [*PAIRS, *(f"special-{name}" for name in SPECIAL)])
def test_every_line_is_on_the_screen_once(
    name: str, width: int, height: int, tmp_path: Path
) -> None:
    contents = all_pairs()[name]
    with Terminal(oddline(*written(tmp_path, contents)), width, height) as terminal:
        rows = every_row(terminal, width)
    assert_screen_agrees_with_view_model(rows, Table.of(compared(*contents)), width)


@pytest.mark.parametrize("name", PAIRS[:3])
def test_lines_above_the_status_bar_agree_with_the_engine(name: str) -> None:
    """They show both lines of a pair, also if one of them is at another place."""
    comparison = compared(*all_pairs()[name])
    view = View(Table.of(comparison))
    for position, row in enumerate(view.table.rows):
        for file, segments in enumerate(current_row(view, position, 5000, 0)):
            shown = "".join(segment.text for segment in segments).rstrip().removesuffix("␊")
            there = view.table.elsewhere(position, file)
            number = row.numbers[file] or (there[0] if there else None)
            if number is None:
                assert shown.split(maxsplit=1) == ["LR"[file], "no such line"]
                continue
            text = decode(comparison.files[file].lines[number - 1].raw)
            complete = "".join(p.text for p in pieces(text, bytes([Mark.NORMAL]) * len(text)))
            assert re.sub(" +", " ", shown, count=2) == f"{'LR'[file]} {number} {complete}".rstrip()


@pytest.mark.parametrize("longer", [0, 1])
def test_line_numbers_of_different_length(longer: int, tmp_path: Path) -> None:
    """The longer file needs more room for its numbers, and long lines need the sign »."""
    text = b"line %d with " + b"many words " * 30 + b"at the end\n"
    contents = [text % 1 + text % 2, b"".join(text % n for n in range(1, 1202))]
    left, right = contents if longer else contents[::-1]
    with Terminal(oddline(*written(tmp_path, (left, right))), 200, 50) as terminal:
        rows = every_row(terminal, 200)
    assert all(row.rstrip().endswith("»") for row in rows[:2])
    assert_screen_agrees_with_view_model(rows, Table.of(compared(left, right)), 200)


@pytest.mark.parametrize("keys", ["U", "M", "V", "UM", "UV", "MV", "UMV"])
def test_hidden_lines_are_counted_on_the_screen(keys: str, tmp_path: Path) -> None:
    """Add up what the screen says, for every combination of filters."""
    contents = all_pairs()["log-machine-type"]
    with Terminal(oddline(*written(tmp_path, contents)), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        for key in keys:
            terminal.press(key)
        rows = every_row(terminal, 80)
        status_bar = terminal.screen()[-2]
    hidden, shown = [0, 0], [0, 0]
    for row in rows:
        counts = re.findall(r"··· (\d+) lines? hidden", row)
        if counts:
            hidden = [total + int(count) for total, count in zip(hidden, counts, strict=True)]
        else:
            for file, cell in enumerate(cells(" " + row, 80, 3)):
                if cell.number is not None:
                    shown[file] += 1
                    # Each number says how many lines of this file are above, shown or hidden.
                    assert cell.number == shown[file] + hidden[file]
    assert [h + s for h, s in zip(hidden, shown, strict=True)] == [
        content.count(b"\n") for content in contents
    ]
    assert f"hidden lines: {hidden[0]} | {hidden[1]}" in status_bar
    statuses = {"U": Status.EQUAL, "M": Status.MASKED, "V": Status.MOVED}
    view = View(Table.of(compared(*contents)), frozenset(statuses[key] for key in keys))
    assert tuple(hidden) == view.hidden_lines
    assert sum(hidden) > 0


def test_counters_in_the_status_bar(tmp_path: Path) -> None:
    contents = all_pairs()["log-machine-type"]
    counts = Table.of(compared(*contents)).counts[1]
    with Terminal(oddline(*written(tmp_path, contents)), 80, 24) as terminal:
        text = " ".join(terminal.wait_for_text(" row 1 of ")[-3:])
    assert "profile dmesg" in text
    for status in Status:
        assert f" {counts[status]} {status.value.replace('_', '+')}" in text


def test_keys(tmp_path: Path) -> None:
    fixed = b"".join(b"unchanged line number %d\n" % n for n in range(40))
    left = b"this line moves away\n" + fixed + b"value = 1 " + b"x" * 200 + b" end\n"
    right = fixed + b"value = 2 " + b"x" * 200 + b" END\nthis line moves away\n"
    with Terminal(oddline(*written(tmp_path, (left, right))), 80, 24) as terminal:

        def press(key: str, status: str) -> list[str]:
            terminal.keys(key)
            return terminal.wait_for_calm(lambda now: now[-1].startswith(f" row {status}"))

        screen = terminal.wait_for_text(" row 1 of 43 ")
        assert "↓ moved to line 42" in screen[1]
        press("m", "43 of 43   other place of the moved line")
        press("m", "1 of 43   other place")
        press("n", "42 of 43")
        press("n", "42 of 43   this is the last group")
        press("Down", "43 of 43")
        press("p", "42 of 43")
        press("p", "1 of 43")
        press("p", "1 of 43   no difference above")
        press("PageDown", "18 of 43")
        press("PageUp", "1 of 43")
        press("v", "43 of 43")
        press("v", "1 of 43")
        press("Down", "2 of 43")
        press("m", "2 of 43   this line has not moved")
        press("End", "43 of 43")
        screen = press("Up", "42 of 43")
        cursor = next(line for line in screen if line.startswith("▶"))
        assert cursor.count("»") == 2
        # Scrolling sideways reaches the end of the line.
        for _ in range(13):
            terminal.keys("Right")
        screen = terminal.wait_for_calm(lambda now: any("END" in line for line in now[:-5]))
        assert "«" in next(line for line in screen if line.startswith("▶"))
        for _ in range(13):
            terminal.keys("Left")
        terminal.wait_for_calm(lambda now: not any("«" in line for line in now[1:-5]))
        # The complete line is wrapped, nothing is cut.
        terminal.keys("Enter")
        screen = terminal.wait_for_calm(
            lambda now: "Complete lines" in now[0] and any(" END" in line for line in now)
        )
        joined = "".join(line.strip("│").rstrip() for line in screen)
        assert "value = 2 " + "x" * 200 + " END" in joined
        terminal.keys("Escape")
        terminal.wait_for_text(" row 42 of 43")
        terminal.keys("/")
        terminal.wait_for_text("Search text")
        terminal.keys("NUMBER 7", "Enter")
        press("f", "9 of 43   match 1 of 1")
        assert "match" not in press("U", "2 of 4")[-1]
        press("f", "2 of 4   match 1 of 1 (hidden by a filter)")
        # A search begins in the current row.
        press("U", "2 of 43")
        terminal.keys("/")
        terminal.wait_for_text("Search text")
        terminal.keys("unchanged", "Enter")
        press("f", "3 of 43   match 2 of 40")
        press("F", "2 of 43   match 1 of 40")
        terminal.keys("?")
        assert "Help" in terminal.wait_for_text("next / previous group")[0]


@pytest.mark.parametrize("first", [0, 3])
def test_every_match_can_be_reached_although_some_are_hidden(first: int, tmp_path: Path) -> None:
    """Several matches are at the same place of the screen if their rows are hidden."""
    left = [f"foo line {n}\n" for n in range(5)] + ["value 1\n", "foo last\n", "foo 1\n"]
    right = [*left[:5], "value 2\n", "foo last\n", "foo 2\n"]
    files = written(tmp_path, ("".join(left).encode(), "".join(right).encode()))
    with Terminal(oddline(*files), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of 8")
        terminal.keys(*["Down"] * first, "U", "/")
        terminal.wait_for_text("Search text")
        terminal.keys("foo", "Enter")
        # The cursor is on the place where the first five are hidden, before the first of them.
        terminal.wait_for_text("match 1 of 7 (hidden")
        for key, numbers in (("f", (2, 3, 4, 5, 6, 7, 1)), ("F", (7, 6, 5, 4, 3, 2, 1, 7))):
            for number in numbers:
                terminal.keys(key)
                screen = terminal.wait_for_text(f"match {number} of 7")
                assert ("(hidden by" in screen[-1]) == (number < 7)
        terminal.keys("Home", "f")
        terminal.wait_for_text("match 1 of 7 (hidden")
        terminal.keys("Down", "f")
        terminal.wait_for_text("match 6 of 7 (hidden")
        terminal.keys("Up", "F")
        terminal.wait_for_text("match 5 of 7 (hidden")


def test_matches_are_not_left_out_after_a_filter_has_changed(tmp_path: Path) -> None:
    lines = "".join(f"foo {n}\n" for n in range(5))
    files = written(tmp_path, (f"{lines}value 1\n".encode(), f"{lines}value 2\n".encode()))
    with Terminal(oddline(*files), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of 6")
        terminal.keys("U", "/")
        terminal.wait_for_text("Search text")
        terminal.keys("foo", "Enter", "f", "f")
        terminal.wait_for_text("match 3 of 5 (hidden")
        # The cursor is on the first row now and not on the third match.
        terminal.keys("U", "f")
        assert terminal.wait_for_text("match 2 of 5")[-1].startswith(" row 2 of 6")
        terminal.keys("U", "F")
        terminal.wait_for_text("match 5 of 5 (hidden")
        terminal.keys("F", "F", "U")
        terminal.wait_for_text(" row 1 of 6")
        terminal.keys("F")
        assert terminal.wait_for_text("match 5 of 5")[-1].startswith(" row 5 of 6")


def test_search_ignores_case_also_for_letters_with_two_capitals(tmp_path: Path) -> None:
    files = written(tmp_path, ("Hauptstraße 1\n".encode(), b"other\n"))
    with Terminal(oddline(*files), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of 2")
        for text in ("STRASSE", "straße"):
            terminal.keys("/")
            terminal.wait_for_text("Search text")
            terminal.tmux("send-keys", "-l", text)
            terminal.keys("Enter")
            terminal.wait_for_text("match 1 of 1")
            terminal.keys("Up")
            terminal.wait_for(lambda now: "match" not in now[-1])


def test_moved_lines_come_into_view_as_a_group(tmp_path: Path) -> None:
    moved = "".join(f"line {n} that moves\n" for n in range(5))
    rest = "".join(f"unchanged line number {n}\n" for n in range(40))
    files = written(tmp_path, ((rest + moved).encode(), (moved + rest).encode()))
    with Terminal(oddline(*files), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("Down", "Down", "Down", "Down", "v")
        screen = terminal.wait_for_text(" row 46 of ")
        assert sum("that moves" in line for line in screen[1:-5]) == 5
        # The same after a search
        terminal.keys("Home", "/")
        terminal.wait_for_text("Search text")
        terminal.keys("line 0 that", "Enter", "f")
        screen = terminal.wait_for_text("match 2 of 2")
        assert sum("that moves" in line for line in screen[1:-5]) == 5


def test_hidden_lines_have_no_complete_text(tmp_path: Path) -> None:
    files = written(tmp_path, (b"same\nsame 2\n", b"same\nsame 2\n"))
    with Terminal(oddline(*files), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of 2")
        terminal.keys("U", "Enter")
        terminal.wait_for_text("hidden lines have to be shown first")


def test_width_of_every_character(tmp_path: Path) -> None:
    """Otherwise a line could push the other file off the screen."""
    result = tmp_path / "result"
    command = shlex.join([sys.executable, "-m", "tests.widths", str(result)])
    with Terminal(command, 80, 24):
        end = time.monotonic() + 60
        while not result.exists():
            assert time.monotonic() < end
            time.sleep(0.05)
    count, wrong = result.read_text("utf-8").split(" ", 1)
    assert wrong == "[]"
    assert int(count) > 139_000


@pytest.mark.parametrize("text", ["हिन्दी में लॉगिन", "क" + "\u0903" * 40, "✌🕴" * 20])
def test_both_files_stay_visible_beside_characters_of_disputed_width(
    text: str, tmp_path: Path
) -> None:
    contents = [f"login of user {text} was {end}\n".encode() for end in ("accepted", "REJECTED")]
    with Terminal(oddline(*written(tmp_path, (contents[0], contents[1]))), 80, 24) as terminal:
        screen = terminal.wait_for_text(" row 1 of ")
        left, right = cells(screen[1], 80, 1)
        assert (left.number, right.number, right.symbol) == (1, 1, "≠")
        assert left.text.endswith("»")
        assert right.text.endswith("»")
        assert "accepted" in screen[-5]
        assert "REJECTED" in screen[-4]


def test_key_that_is_not_utf_8_does_nothing(tmp_path: Path) -> None:
    files = written(tmp_path, (b"one\n" * 9, b"one\n" * 9))
    with RawTerminal([sys.executable, "-m", "oddline", *files], 80, 24) as terminal:
        terminal.read_until(b"row 1 of")
        for keys in (b"\xe4", b"\xff", b"\x1b[200~\xe4\xfc\x1b[201~"):
            os.write(terminal.descriptor, keys)
            time.sleep(0.3)
        os.write(terminal.descriptor, b"\x1b[B")
        terminal.read_until(b"row 2 of")
        os.write(terminal.descriptor, b"q")
        terminal.read_until(b"\x1b[?1049l")
        ended = os.waitid(os.P_PID, terminal.process, os.WEXITED | os.WNOWAIT)
        assert ended
        assert (ended.si_code, ended.si_status) == (os.CLD_EXITED, 0)


def test_next_moved_line_leaves_none_out(tmp_path: Path) -> None:
    moved = b"the first line that moves\nthe second line that moves\n"
    rest = b"".join(b"unchanged line number %d\n" % n for n in range(6))
    with Terminal(oddline(*written(tmp_path, (moved + rest, rest + moved))), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of 10")
        for row in (2, 9, 10, 1):
            terminal.keys("v")
            terminal.wait_for_text(f" row {row} of 10")
        # The dialog names the place of both lines.
        terminal.keys("Enter")
        screen = terminal.wait_for_calm(
            lambda now: "Complete lines" in now[0] and "that moves" in "".join(now[1:-1])
        )
        text = "".join(line.strip("│") for line in screen).replace(" ", "")
        titles = re.findall(r"\.txt,line(\d+)", text)
        assert titles == ["1", "7"]


def test_second_filter_keeps_the_line_at_the_cursor(tmp_path: Path) -> None:
    left = b"".join(b"[    1.%06d] equal %d\n" % (n * (n > 9), n) for n in range(20))
    right = b"".join(b"[    1.%06d] equal %d\n" % (n * 2 * (n > 9), n) for n in range(20))
    files = written(tmp_path, (left + b"[    2.0] old\n", right + b"[    2.0] new one here\n"))
    with Terminal(oddline("--profile", "dmesg", *files), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of 22")
        terminal.keys(*["End"], "U")
        terminal.wait_for_text(" row 13 of 13")
        for key in "MM":
            terminal.press(key)
            screen = terminal.screen()
            assert "new one here" in next(line for line in screen if line.startswith("▶"))


def test_lines_above_the_status_bar_scroll_sideways_as_well(tmp_path: Path) -> None:
    text = b" ".join(b"w%03d" % n for n in range(60)) + b"\n"
    with Terminal(oddline(*written(tmp_path, (text, text))), 80, 24) as terminal:
        screen = terminal.wait_for_text(" row 1 of 1")
        assert screen[-5].startswith("L 1 w000 ")
        screen = terminal.press("Right")
        assert screen[-5].startswith("L 1 «")
        assert screen[-4].startswith("R 1 «")
        assert "w000" not in "".join(screen)


def test_search_begins_in_the_current_row(tmp_path: Path) -> None:
    text = b"".join(b"line %d\n" % n for n in range(1, 31))
    with Terminal(oddline(*written(tmp_path, (text, text))), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of 30")
        terminal.keys(*["Down"] * 9, "/")
        terminal.wait_for_text("Search text")
        terminal.keys("line", "Enter")
        terminal.wait_for_text(" row 10 of 30   match 10 of 30")


def test_previous_difference_shows_as_much_of_the_group_as_possible(tmp_path: Path) -> None:
    same = b"".join(b"same %d\n" % n for n in range(10))
    new = b"".join(b"new %d\n" % n for n in range(40))
    with Terminal(oddline(*written(tmp_path, (same, same + new))), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of 50")
        terminal.keys(*["Down"] * 13)
        assert "same 0" in terminal.wait_for_text(" row 14 of 50")[1]
        terminal.keys("p")
        assert "new 0" in terminal.wait_for_text(" row 11 of 50")[1]


@pytest.mark.parametrize("width", [80, 81])
def test_names_are_above_their_columns(width: int, tmp_path: Path) -> None:
    files = written(tmp_path, (b"1\n", b"2\n"))
    with Terminal(oddline(*files), width, 24) as terminal:
        screen = terminal.wait_for_text(" row 1 of ")
        assert screen[0].index("│") == screen[1].index("│")


def test_number_of_hidden_lines_is_never_cut() -> None:
    text = b"same\n" * 12345
    view = View(Table.of(compared(text, text)), frozenset({Status.EQUAL}))
    for width in range(18, 60):
        row = "".join(
            segment.text for segment in row_segments(view, 0, width, 0, False, False, None)
        )
        assert cell_len(row) == width
        assert set(re.findall(r"\d+", row)) <= {"12345"}
        assert row.count("12345") == 2 or width < 22


def test_ignored_text_can_be_left_out(tmp_path: Path) -> None:
    left = b"[    1.000001] first 1\n[    1.000002] second\n"
    right = b"[    2.000001] first 2\n[    2.000002] second\n"
    with Terminal(oddline(*written(tmp_path, (left, right))), 60, 24) as terminal:
        screen = terminal.wait_for_text(" row 1 of 2 ")
        assert "≠ 1 [    2.000001] first 2" in screen[1]
        screen = terminal.press("I")
        # The second line above the status bar still shows everything.
        assert screen[1].startswith("▶1 «first 1")
        assert screen[2].startswith(" 2 «second")
        assert screen[-4].startswith("R 1 [    2.000001] first 2")
        assert terminal.press("I")[2].startswith(" 2 [    1.000002] second")


def test_ignored_text_is_also_left_out_after_moving_right(tmp_path: Path) -> None:
    text = "[    1.000001] " + "".join(f"{n:02}-" for n in range(40))
    with Terminal(oddline(*written(tmp_path, (text.encode(), text.encode()))), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of 1 ")
        terminal.press("I")
        # The sign stands for the character in column 16 of what "I" left, so for "05-" and a digit.
        assert terminal.press("Right")[1].startswith("▶1 «5-06-07-")


def test_ignored_text_with_a_tab_can_be_left_out(tmp_path: Path) -> None:
    profiles = tmp_path / "oddline/profiles"
    profiles.mkdir(parents=True)
    (profiles / "own.toml").write_text(
        "name = 'own'\n[[prefix]]\nid = 'time'\npattern = '[0-9]+\\t'\n", "ascii"
    )
    files = written(tmp_path, (b"1\tfirst\n", b"2\tfirst\n"))
    command = f"XDG_CONFIG_HOME={tmp_path} {oddline('--profile', 'own', *files)}"
    with Terminal(command, 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of 1 ")
        assert "→" in terminal.screen()[1]
        assert terminal.press("I")[1].startswith("▶1 «first")


def test_prefix_that_matches_nothing(tmp_path: Path) -> None:
    """The rule ignores the indentation, which only one of the lines has."""
    profiles = tmp_path / "oddline/profiles"
    profiles.mkdir(parents=True)
    (profiles / "own.toml").write_text(
        "name = 'own'\n[[prefix]]\nid = 'indent'\npattern = '\\s*(?=\\S)'\n", "ascii"
    )
    files = written(tmp_path, (b"listen 80\nend\n", b"  listen 81\nend\n"))
    command = f"XDG_CONFIG_HOME={tmp_path} {oddline('--profile', 'own', *files)}"
    with Terminal(command, 80, 24) as terminal:
        screen = terminal.wait_for_text(" row 1 of 2 ")
        assert cells(screen[1], 80, 1) == (Cell("", 1, "listen 80"), Cell("≠", 1, "  listen 81"))


def test_left_at_the_first_column_changes_nothing(tmp_path: Path) -> None:
    text = b"0123456789" * 10
    with Terminal(oddline(*written(tmp_path, (text, text))), 80, 24) as terminal:
        first = terminal.wait_for_text(" row 1 of 1 ")[1]
        assert first.startswith("▶1 0123456789")
        terminal.keys("Left", "Left")
        # One step to the right is visible, so the two before must have been without effect.
        assert terminal.press("Right")[1].startswith("▶1 «789")
        assert terminal.press("Left")[1] == first


@pytest.mark.parametrize("width", [*range(24, 64, 4), 80])
def test_number_of_a_moved_line_is_never_cut(width: int, tmp_path: Path) -> None:
    others = b"".join(b"unchanged line number %d\n" % n for n in range(12_344))
    moved = b"this line moves away\n"
    files = written(tmp_path, (moved + others, others + moved))
    with Terminal(oddline(*files), width, 24) as terminal:
        row = terminal.wait_for(lambda screen: "↕" in screen[1])[1]
        note = columns(row, row.index("↕") + 1, width - 1).strip()
        assert note in {"↓ moved to line 12345", "↓ 12345", "↓"}
        assert note != "↓" or width < 36


def test_nothing_wrong_is_shown_while_starting(tmp_path: Path) -> None:
    """The height of the window is not known at first."""
    with RawTerminal(
        [sys.executable, "-m", "oddline", *written(tmp_path, (b"1\n", b"2\n"))], 80, 24
    ) as terminal:
        terminal.read_until(b"?: help")
        terminal.read_until_quiet()
        assert b"below" not in terminal.output


def test_help_fits_on_a_narrow_screen() -> None:
    """Between the borders and next to the scroll bar 76 columns are left."""
    texts = HELP, MergeApp.HELP_TEXT, USELESS_BASE
    assert max(cell_len(line) for text in texts for line in text.splitlines()) <= 76


def test_editor_opens_at_the_line_and_the_result_is_compared_again(tmp_path: Path) -> None:
    left, right = written(tmp_path, (b"one\ntwo\nnumber 3\n", b"one\ntwo\nnumber 4\n"))
    editor = tmp_path / "vi"
    editor.write_text(
        f'#!/bin/sh\necho "$@" > {tmp_path}/arguments\nprintf "one\\ntwo\\nnumber 3\\n" > "$2"\n'
    )
    editor.chmod(0o755)
    with Terminal(f"EDITOR={editor} {oddline(left, right)}", 80, 24) as terminal:
        terminal.wait_for_text("1 changed")
        terminal.keys("End", "Tab", "e")
        screen = terminal.wait_for_text("compared again")
        assert " 0 changed" in screen[-3]
        assert screen[3].startswith("▶")
        assert (tmp_path / "arguments").read_text() == f"+3 {right}\n"
        # A file that cannot be read any more is reported, and the old result is marked as such.
        Path(left).unlink()
        editor.write_text("#!/bin/sh\n")
        terminal.keys("/", "one", "Enter")
        terminal.wait_for_text("match 1 of 1")
        terminal.keys("e")
        terminal.wait_for_text("NOT UP TO DATE   /")
        terminal.keys("Home")
        terminal.wait_for_text("NOT UP TO DATE   ?: help")
        # The search goes on in the new text.
        Path(left).write_bytes(b"new one\none more\n")
        terminal.keys("e")
        terminal.wait_for_text("compared again")
        terminal.keys("f")
        assert "NOT UP" not in terminal.wait_for_text("of 3")[-1]


def test_cursor_and_active_file_stay_after_the_editor(tmp_path: Path) -> None:
    text = b"".join(b"line %d\n" % n for n in range(1, 31))
    files = written(tmp_path, (text, text))
    editor = tmp_path / "vi"
    editor.write_text(f'#!/bin/sh\necho "$@" >> {tmp_path}/arguments\n')
    editor.chmod(0o755)
    with Terminal(f"EDITOR={editor} {oddline(*files)}", 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("Tab", *["Down"] * 9, "e")
        assert "▸" in terminal.wait_for_text("compared again")[0].split("│")[1]
        terminal.keys("Down")
        terminal.wait_for_text(" row 11 of 30")
        terminal.keys("e")
        terminal.wait_for_text(" row 11 of 30   compared again")
    assert (tmp_path / "arguments").read_text() == f"+10 {files[1]}\n+11 {files[1]}\n"


def test_editor_opens_the_right_file_at_its_own_line(tmp_path: Path) -> None:
    others = "".join(f"unchanged line number {n}\n" for n in range(9)).encode()
    moved = b"this line moves away\n"
    files = written(tmp_path, (moved + others, others + moved))
    editor = tmp_path / "vi"
    editor.write_text(f'#!/bin/sh\necho "$1" >> {tmp_path}/arguments\n')
    editor.chmod(0o755)
    with Terminal(f"EDITOR={editor} {oddline(*files)}", 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("Tab", "End", "e")
        # The cursor stays at line 10 of the right file, not of the left one.
        screen = terminal.wait_for_text("compared again")
        (row,) = (line for line in screen if line.startswith("▶"))
        assert "↕ 10 this line" in row
    assert (tmp_path / "arguments").read_text() == "+10\n"


def test_next_difference_below_the_last_group(tmp_path: Path) -> None:
    files = written(tmp_path, (b"one\nsame\nlast\n", b"two\nsame\nlast\n"))
    with Terminal(oddline(*files), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("n")
        terminal.wait_for_text("this is the last group")
        terminal.keys("End", "n")
        terminal.wait_for_text("no difference below")


def test_next_difference_does_not_deny_hidden_ones(tmp_path: Path) -> None:
    lines = [b"one line here\n", b"two line here\n", b"three line here\n", b"four line here\n"]
    files = written(tmp_path, (b"".join(lines), b"".join([*lines[1:], lines[0]])))
    with Terminal(oddline(*files), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("V", "n")
        terminal.wait_for_text("no difference below, others are hidden")
        terminal.keys("p")
        terminal.wait_for(lambda screen: screen[-1].rstrip().endswith("no difference above"))
        terminal.keys("End", "p")
        terminal.wait_for_text("no difference above, others are hidden")
        terminal.keys("v")
        terminal.wait_for_text("no moved line to show, but some are hidden")
        # The cursor is on the hidden line.
        terminal.keys("m")
        terminal.wait_for_text("hidden lines have to be shown first")
        terminal.keys("V", "Home", "v", "m")
        terminal.wait_for_text("other place of the moved line")


def test_hidden_lines_without_a_difference_are_not_mentioned(tmp_path: Path) -> None:
    files = written(tmp_path, (b"[    1.0] a\nb\n", b"[    2.0] a\nb\n"))
    with Terminal(oddline("--profile", "dmesg", *files), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        for key, message in (("n", "no difference below"), ("v", "no moved line to show")):
            terminal.keys("M", key)
            screen = terminal.wait_for_text(message)
            assert screen[-1].rstrip().endswith(message)
        terminal.keys("m")
        terminal.wait_for_text("this line has not moved")


@pytest.mark.parametrize("editor", ["vi", "vim", "nvim", "nano", "emacs", "micro", "other"])
@pytest.mark.parametrize("name", ["-x", "+cmd"])
def test_arguments_of_the_editor(editor: str, name: str, tmp_path: Path) -> None:
    """The cursor is on a line that only the other file has, so the line above it counts."""
    (tmp_path / name).write_bytes(b"one\ntwo\n")
    (tmp_path / "longer").write_bytes(b"one\ntwo\nadded\n")
    program = tmp_path / editor
    program.write_text('#!/bin/sh\necho "$@" > arguments\n')
    program.chmod(0o755)
    command = f"cd {tmp_path} && EDITOR={program} {oddline('--', name, 'longer')}"
    with Terminal(command, 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("End", "e")
        terminal.wait_for_text("compared again")
    line = "" if editor == "other" else "+2 "
    assert (tmp_path / "arguments").read_text() == f"{line}./{name}\n"


def test_search_keeps_a_space_at_the_end(tmp_path: Path) -> None:
    files = written(tmp_path, (b"end\nend of it\n", b"end\nend of it\n"))
    with Terminal(oddline(*files), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("/", "end", "Space", "Enter")
        assert terminal.wait_for_text("match 1 of 1")[2].startswith("▶2 end of it")


def test_next_match_without_a_search(tmp_path: Path) -> None:
    with Terminal(oddline(*written(tmp_path, (b"a\n", b"b\n"))), 80, 24) as terminal:
        terminal.wait_for_text("row 1 of")
        terminal.keys("f")
        terminal.wait_for_text("no text to search for")
        terminal.keys("/", "zzz", "Enter")
        terminal.wait_for_text("not found")


@pytest.mark.parametrize("name", ["nginx-target-source", "redis-target-source"])
def test_next_difference_leaves_no_different_line_out(name: str, tmp_path: Path) -> None:
    contents = all_pairs()[name]
    with Terminal(oddline(*written(tmp_path, contents)), 80, 24) as terminal:
        screen = terminal.wait_for_text(" row 1 of ")
        digits = len(str(max(content.count(b"\n") for content in contents)))
        seen: set[tuple[int | None, int | None]] = set()
        steps = 0
        while "this is the last group" not in screen[-1]:
            for line in screen[1:-5]:
                if line and "hidden" not in line:
                    left, right = cells(line, 80, digits)
                    seen.add((left.number, right.number))
            screen = terminal.press("n")
            steps += 1
        assert steps > 2
    table = Table.of(compared(*contents))
    different = {
        (row.numbers[0], row.numbers[1])
        for row, statuses in zip(table.rows, table.statuses, strict=True)
        if statuses != {Status.EQUAL}
    }
    assert different <= seen


def test_long_group_says_that_it_goes_on(tmp_path: Path) -> None:
    """Also above the screen, where a search or End can lead past the beginning."""
    right = b"same\n" + b"".join(b"new line number %d\n" % n for n in range(40)) + b"end\n"
    rest = "more rows of this group: "
    with Terminal(oddline(*written(tmp_path, (b"same\nend\n", right))), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of 42")
        terminal.keys("n")
        assert "new line number 17" in terminal.wait_for_text(f"{rest}22 below (n)   ?")[-6]
        terminal.keys("n")
        screen = terminal.wait_for_text(f"{rest}18 above (p), 4 below (n)   ?")
        assert "new line number 35" in screen[-6]
        terminal.keys("n")
        screen = terminal.wait_for_text(f"row 38 of 42   {rest}22 above (p)   ?")
        assert "new line number 39" in "\n".join(screen)
        terminal.keys("n")
        terminal.wait_for_text("this is the last group")
        terminal.keys("p")
        terminal.wait_for_text(f"row 2 of 42   {rest}22 below (n)")
        terminal.keys("/", "number 39", "Enter")
        terminal.keys("Up")
        terminal.wait_for_text(f"row 40 of 42   {rest}22 above (p)")


def test_note_about_a_group_counts_every_row_once(tmp_path: Path) -> None:
    """Wherever the cursor is, what is named and what is on the screen make up the group."""
    right = b"".join(b"%d\n" % n for n in range(30))
    with Terminal(oddline(*written(tmp_path, (b"", right))), 80, 15) as terminal:
        screen = terminal.wait_for_text(" below (n)")
        for row in range(1, 31):
            numbers = {way: int(n) for n, way in re.findall(r"(\d+) (above|below) \(", screen[-1])}
            shown = [int(n) for n in re.findall(r"\+ +(\d+) ", "\n".join(screen[1:-5]))]
            assert numbers.get("above", 0) == shown[0] - 1
            assert numbers.get("below", 0) == 30 - shown[-1]
            screen = terminal.press("Down") if row < 30 else screen


def test_complete_lines_lose_nothing_next_to_the_scroll_bar(tmp_path: Path) -> None:
    text = " ".join(f"w{number:04}" for number in range(400))
    files = written(tmp_path, (text.encode() + b"\n", b"other\n"))
    with Terminal(oddline(*files), 80, 10) as terminal:
        terminal.wait_for_text("row 1 of")
        terminal.keys("Enter")
        screen = terminal.wait_for(lambda now: "Comp" in now[0] and "w0010" in "".join(now))
        shown = [line[1:78] for line in screen[1:-1]]
        for _ in range(40):
            terminal.keys("Down")
        terminal.wait_for_calm(lambda now: "w0399" in "".join(now))
        # Every step moves one line, so the screens overlap.
        for _ in range(40):
            terminal.keys("Up")
        terminal.wait_for_calm(lambda now: "w0000" in "".join(now))
        for _ in range(40):
            now = [line[1:78] for line in terminal.screen()[1:-1]]
            shown += [now[-1]] if now[-1] != shown[-1] else []
            if "w0399" in "".join(now):
                break
            terminal.press("Down")
    assert text in "".join(line.ljust(77) for line in shown)


def test_cursor_stays_on_the_screen_when_the_window_shrinks(tmp_path: Path) -> None:
    files = written(tmp_path, all_pairs()["log-ram"])
    with Terminal(oddline(*files), 200, 50) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys(*["Down"] * 40)
        terminal.wait_for_text(" row 41 of ")
        terminal.tmux("resize-window", "-x", "80", "-y", "24")
        terminal.wait_for_calm(lambda now: len(now) == 24 and any(li[:1] == "▶" for li in now))


def test_nothing_to_show(tmp_path: Path) -> None:
    with Terminal(oddline(*written(tmp_path, (b"", b""))), 80, 24) as terminal:
        terminal.wait_for_text(" no lines ")
        for key in ("n", "p", "v", "U", "Down", "End"):
            terminal.keys(key)
        terminal.wait_for_calm(lambda now: now[-1].startswith(" no lines "))
        for key in ("m", "Enter"):
            terminal.keys("Down", key)
            terminal.wait_for_text(" no lines   there is no line to show")


def test_moved_lines_that_are_hidden_are_mentioned_at_the_end(tmp_path: Path) -> None:
    moved, changed = b"alpha beta gamma delta epsilon\n", b"service nginx started with pid %d\n"
    common = b"".join(b"this is common line %d\n" % number for number in range(5))
    contents = moved + changed % 1234 + common, common + changed % 9876 + moved
    with Terminal(oddline(*written(tmp_path, contents)), 100, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("End", "v")
        last = terminal.wait_for_text("first moved line again")[-1]
        assert last.rstrip().endswith("again")
        terminal.keys("V", "End", "v")
        terminal.wait_for_text("first moved line again, but some are hidden")


def test_help_explains_every_symbol_and_filter() -> None:
    names = {Status.MOVED_CHANGED: "moved and changed", Status.EQUAL: "(none) equal"}
    # The keys and the symbols stand in the first column, and the texts begin in the same one.
    lines = [(line[:13].strip(), line[13:]) for line in HELP.splitlines()]
    for status, symbol in SYMBOLS.items():
        name = names.get(status, status.value)
        assert [text for start, text in lines if start == symbol and name in text]
    for key, name in (("U", "unchanged"), ("M", "masked"), ("V", "only moved")):
        assert [text for start, text in lines if start == key and name in text]


def test_current_row_starts_before_the_first_change_of_all_files() -> None:
    """The left line has its first change much later, because the first one of the right is new."""
    left = " ".join(f"word{n}" for n in range(200)) + "\n"
    right = left.replace("word20 ", "word20 new ").replace("word100 ", "WORD100 ")
    view = View(Table.of(compared(left.encode(), right.encode())))
    for row in current_row(view, 0, 80, 0):
        text = "".join(segment.text for segment in row)
        assert "word20 " in text


def test_texts_stay_right_when_more_lines_are_drawn_than_remembered() -> None:
    lines = [b"line %d\n" % n for n in range(1, KEPT_LINES + 1500)]
    table = Table.of(compared(b"".join(lines), b"".join(lines)))
    for start in (0, KEPT_LINES + 1000, 0):
        for index in range(start, start + 400):
            for file in range(2):
                line = table.line(table.rows[index].entry, file, 1 - file)
                assert line
                assert "".join(p.text for p in line.pieces()).rstrip("␊ ") == f"line {index + 1}"


def many_lines(count: int) -> View:
    """Return a view with counters of a certain length, without comparing so many lines."""
    table = Table.of(compared(b"same\n", b"same\n"))
    everything = Counter(dict.fromkeys(Status, count))
    comparison = replace(table.comparison, limited=count)
    changed = replace(table, comparison=comparison, counts=(Counter(), everything))
    view = View(changed, frozenset({Status.EQUAL}))
    vars(view)["hidden_lines"] = (count, count)
    return view


@pytest.mark.parametrize("count", [1, 12345, 1234567])
def test_numbers_in_the_status_bar_are_never_cut(count: int) -> None:
    view = many_lines(count)
    for width in range(1, 201):
        lines = status_texts(view, 0, width, "", "")
        assert all(cell_len(line) <= width for line in lines)
        assert {int(n) for line in lines[:2] for n in re.findall(r"\d+", line)} <= {count}
        text, hidden = " ".join(lines), f" hidden lines: {count} | {count}"
        assert (hidden in text) == (width >= len(hidden))
        if width >= 80:
            assert f"!! {count} lines with limited search" in text
        if width >= 80 and count < 100_000:
            assert all(f" {symbol or '='} {count}" in text for symbol in SYMBOLS.values())
    assert "moved+changed" in " ".join(status_texts(many_lines(12345), 0, 200, "", ""))
    assert status_texts(view, 0, 30, "", "a long message that is cut off")[2].endswith("»")
    message = f"match {count} of {count}"
    for width in range(1, 100):
        last = status_texts(view, 0, width, "NOT UP TO DATE   ", message)[2]
        assert cell_len(last) <= width
        assert {int(n) for n in re.findall(r"\d+", last)} <= {1, count}
        assert (message in last) == (width >= len(f" NOT UP TO DATE   {message}"))
        assert ("1/1" in last or "row 1 of 1" in last) == (
            width >= len(f" 1/1   NOT UP TO DATE   {message}")
        )
    assert status_texts(view, 0, 60, "", "")[2].startswith(" row 1 of 1   ?: help ")


@pytest.mark.parametrize("width", [40, 60, 80])
@pytest.mark.parametrize("name", ["dmesg", "a-rather-long-name-for-the-gateway-in-frankfurt"])
def test_profile_is_always_shown(name: str, width: int) -> None:
    """Also if there is little room, because the search was limited."""
    view = many_lines(12345)
    comparison = view.table.comparison
    comparison = replace(comparison, profile=replace(comparison.profile, name=name))
    view = replace(view, table=replace(view.table, comparison=comparison))
    vars(view)["hidden_lines"] = (12345, 12345)
    text = " ".join(status_texts(view, 0, width, "", "")[:2])
    assert f"profile {name[:3]}" in text
    assert f"profile {name} " in f"{text} " or "»" in text
    assert re.search("!! 12345 (lines with )?limited", text)
    assert "»" in text or all(f" {symbol or '='} 12345" in text for symbol in SYMBOLS.values())


def test_header_shows_where_names_differ(tmp_path: Path) -> None:
    long = "a/very/long/directory/name/for/the/guest"
    paths = [tmp_path / start / long / "dmesg.log" for start in ("first", "second")]
    for path in paths:
        path.parent.mkdir(parents=True)
        path.write_bytes(b"a\n")
    with Terminal(oddline(*map(str, paths)), 80, 24) as terminal:
        left, right = terminal.wait_for_text("row 1 of")[0].split("│")
        assert left.startswith(" ▸«")
        assert left.rstrip().endswith("/first/»")
        assert right.rstrip().endswith("/second/»")
        left, right = terminal.press("Tab")[0].split("│")
        assert right.strip().startswith("▸«")
        assert "▸" not in left


def test_header_shows_where_names_with_wide_characters_differ(tmp_path: Path) -> None:
    paths = [tmp_path / start / ("日本語" * 8 + ".log") for start in ("first", "second")]
    for path in paths:
        path.parent.mkdir()
        path.write_bytes(b"a\n")
    with Terminal(oddline(*map(str, paths)), 80, 24) as terminal:
        left, right = terminal.wait_for_text("row 1 of")[0].split("│")
        assert left.rstrip().endswith("/first/»")
        assert right.rstrip().endswith("/second/»")


@pytest.mark.parametrize(
    ("editor", "reason"),
    [
        ("'vi \"'", "$EDITOR cannot be used"),
        ("/missing", "/missing: No such file"),
        ("false", "compared again, the editor ended with status 1"),
    ],
)
def test_unusable_editor(editor: str, reason: str, tmp_path: Path) -> None:
    files = written(tmp_path, (b"one\n", b"two\n"))
    with Terminal(f"EDITOR={editor} {oddline(*files)}", 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("e")
        terminal.wait_for_text(reason)


def test_standard_input_is_compared_and_keys_still_work(tmp_path: Path) -> None:
    left, right = written(tmp_path, (b"one\ntwo\n", b"one\nTWO\n"))
    with Terminal(f"cat {left} | {oddline('-', right)}", 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("n")
        terminal.wait_for_text(" row 2 of ")
        terminal.keys("e")
        terminal.wait_for_text("only regular files can be edited")
        terminal.keys("q")
        terminal.wait_for(lambda now: not any("profile" in line for line in now))


def test_without_a_terminal_there_is_a_clear_message(tmp_path: Path) -> None:
    command = [sys.executable, "-m", "oddline", *written(tmp_path, (b"a\n", b"b\n"))]
    result = subprocess.run(command, capture_output=True, check=False)
    assert result.returncode == 2
    assert b"needs a terminal" in result.stderr


def test_search_text_that_is_typed_quickly(tmp_path: Path) -> None:
    """No letter may be taken for a command: e would start the editor and q quit."""
    left, right = written(tmp_path, (b"one\n/dev/eq1\n", b"one\n/dev/eq2\n"))
    with RawTerminal([sys.executable, "-m", "oddline", left, right], 80, 24) as terminal:
        terminal.read_until(b"row 1 of")
        os.write(terminal.descriptor, b"//dev/eq\r")
        terminal.read_until(b"row 2 of 2   match 1 of 1")
        for _ in range(20):
            # The f after Enter is a command again and not a part of the search text.
            os.write(terminal.descriptor, b"/one\rf")
            terminal.read_until(b"row 1 of 2   match 1 of 1")
            os.write(terminal.descriptor, b"/dev\rf")
            terminal.read_until(b"row 2 of 2   match 1 of 1")


@pytest.mark.parametrize(
    "typed",
    [
        b"line 7x\x7f",
        b"ine 7\x1b[Hl",
        b"line 77\x1b[D\x1b[3~",
        b"xx\x15line 7",
        b"li 7\x1b[D\x1b[Dne",
        b"\x1b[200~line 7x\x1b[201~\x7f",
        b"\x1b[200~xx\x1b[201~\x15line 7",
        b"\x1b[200~ine 7\x1b[201~\x1b[Hl",
        b"line\x1b[200~ 7x\x1b[201~\x7f",
    ],
    ids=[
        *("backspace", "home", "left-delete", "ctrl-u", "left-left"),
        *("paste-backspace", "paste-ctrl-u", "paste-home", "typed-paste-backspace"),
    ],
)
def test_corrections_that_are_typed_quickly(typed: bytes, tmp_path: Path) -> None:
    lines = b"".join(b"line %d\n" % number for number in range(80))
    left, right = written(tmp_path, (lines, lines))
    with RawTerminal([sys.executable, "-m", "oddline", left, right], 80, 24) as terminal:
        terminal.read_until(b"row 1 of")
        for _ in range(5):
            os.write(terminal.descriptor, b"/" + typed + b"\r")
            terminal.read_until(b"row 8 of 80   match 1 of 11")
            os.write(terminal.descriptor, b"\x1b[H")
            terminal.read_until(b"row 1 of")


def test_escape_in_the_search_field_changes_nothing(tmp_path: Path) -> None:
    text = b"".join(b"line %d\n" % n for n in range(1, 31))
    with Terminal(oddline(*written(tmp_path, (text, text))), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("/")
        terminal.wait_for_text("Search text")
        terminal.keys("line 2", "Enter")
        terminal.wait_for_text(" row 2 of 30   match 1 of 11")
        terminal.keys("/")
        terminal.wait_for_text("Search text")
        terminal.keys("5", "Escape")
        terminal.wait_for(lambda now: "▊" not in "".join(now))
        assert terminal.screen()[-1].startswith(" row 2 of 30")
        terminal.keys("f")
        terminal.wait_for_text(" row 20 of 30   match 2 of 11")


def test_ignored_text_keeps_the_place_after_moving_right(tmp_path: Path) -> None:
    text = b"[    1.5] " + b" ".join(b"w%03d" % n for n in range(60)) + b"\n"
    files = written(tmp_path, (text, text.replace(b"1.5", b"2.5")))
    with Terminal(oddline("--profile", "dmesg", *files), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        moved = terminal.press("Right")[1]
        terminal.press("I")
        assert terminal.press("I")[1] == moved


def test_program_can_be_left_from_a_dialog(tmp_path: Path) -> None:
    with Terminal(oddline(*written(tmp_path, (b"1\n", b"2\n"))), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("?")
        terminal.wait_for_text("next / previous group")
        terminal.keys("C-q")
        terminal.wait_for(lambda now: "│" not in "".join(now))


def test_complete_lines_fit_after_the_window_has_changed(tmp_path: Path) -> None:
    text = " ".join(f"w{number:04}" for number in range(300))
    files = written(tmp_path, (text.encode() + b"\n", b"other\n"))
    with Terminal(oddline(*files), 100, 30) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("Enter")
        terminal.wait_for_calm(lambda now: "Comp" in now[0] and "w0010" in "".join(now))
        terminal.tmux("resize-window", "-x", "60", "-y", "12")
        screen = terminal.wait_for_calm(lambda now: len(now) == 12 and "w0010" in "".join(now))
        shown = [line[1:58] for line in screen[1:-1]]
        # The last line of a page is the first one of the next.
        while "w0299" not in "".join(shown):
            terminal.press("PageDown")
            page = [line[1:58] for line in terminal.screen()[1:-1]]
            overlap = max(n for n in range(1, len(page) + 1) if page[:n] == shown[-n:])
            shown += page[overlap:]
    assert text in "".join(line.ljust(57) for line in shown)


def test_click_does_not_take_the_keys_from_the_search_field(tmp_path: Path) -> None:
    left, right = written(tmp_path, (b"one\ntwo\n", b"one\ntwo\n"))
    with RawTerminal([sys.executable, "-m", "oddline", left, right], 80, 24) as terminal:
        terminal.read_until(b"row 1 of")
        os.write(terminal.descriptor, b"/t\x1b[<0;10;5M\x1b[<0;10;5mwo\r")
        terminal.read_until(b"row 2 of 2   match 1 of 1")


def test_pasted_text_is_found_as_it_is_shown(tmp_path: Path) -> None:
    line = "A\u009b31;5mB\u202e\u200b\x1b]0;PWN\x07"
    left, right = written(tmp_path, (f"one\n{line}\n".encode(), b"one\n"))
    with RawTerminal([sys.executable, "-m", "oddline", left, right], 80, 24) as terminal:
        terminal.read_until(b"row 1 of")
        os.write(
            terminal.descriptor, b"/\x1b[200~" + line.replace("\x1b", "").encode() + b"\x1b[201~"
        )
        terminal.read_until(b"<U+202E>")
        # The escape character itself cannot be pasted: terminals remove it.
        os.write(terminal.descriptor, b"\x15\x1b[200~A\xc2\x9b31;5mB\xe2\x80\xae\x1b[201~\r")
        terminal.read_until(b"row 2 of 2   match 1 of 1")
        assert not re.search("[\x80-\x9f\u202e\u200b]", terminal.output.decode())


@pytest.mark.parametrize("pasted", [b"line 7\r", b"\r\nline 7\r\n", b"line 7\rline 8\r"])
def test_pasted_line_with_its_end_is_found(pasted: bytes, tmp_path: Path) -> None:
    lines = b"".join(b"line %d\n" % number for number in range(1, 10))
    left, right = written(tmp_path, (lines, lines))
    with RawTerminal([sys.executable, "-m", "oddline", left, right], 80, 24) as terminal:
        terminal.read_until(b"row 1 of")
        os.write(terminal.descriptor, b"/\x1b[200~" + pasted + b"\x1b[201~\r")
        terminal.read_until(b"row 7 of 9   match 1 of 1")


@pytest.mark.parametrize(
    "keys",
    [
        ("PageDown", "PageDown", "PageDown"),
        ("End", "PageUp"),
        ("End", "Home", "Down"),
        ("Down", "Down", "PageDown", "Up"),
    ],
)
def test_keys_in_a_long_text_keep_their_effect(keys: tuple[str, ...], tmp_path: Path) -> None:
    line = " ".join(f"w{number:04}" for number in range(3000))
    left, right = written(tmp_path, (f"{line}\n".encode(), f"{line} x\n".encode()))

    def is_open(screen: list[str]) -> bool:
        return "Complete lines" in screen[0] and "w0000" in "".join(screen)

    with Terminal(oddline(left, right), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("Enter")
        terminal.wait_for_calm(is_open)
        start = terminal.screen()
        for key in keys:
            slowly = terminal.press(key)
        terminal.keys("Home", "q")
        terminal.wait_for_calm(lambda screen: " row 1 of " in "\n".join(screen))
        terminal.keys("Enter")
        terminal.wait_for_calm(is_open)
        assert slowly != start
        terminal.keys(*keys)
        terminal.wait_for(lambda screen: screen == slowly)


def test_file_that_becomes_a_pipe(tmp_path: Path) -> None:
    """Opening it would wait for ever for somebody who writes."""
    left, right = written(tmp_path, (b"one\n", b"two\n"))
    editor = f"sh -c 'rm {right}; mkfifo {right}'"
    with Terminal(f'EDITOR="{editor}" {oddline(left, right)}', 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("e")
        terminal.wait_for_text("NOT UP TO DATE")
        terminal.keys("Down")
        terminal.wait_for_text(" row 2 of 2 ")


def test_keys_that_are_typed_quickly_keep_their_order(tmp_path: Path) -> None:
    left, right = written(tmp_path, (b"one\ntwo\nthree 1\nend\n", b"one\ntwo\nthree 2\nend\n"))
    with RawTerminal([sys.executable, "-m", "oddline", left, right], 80, 24) as terminal:
        terminal.read_until(b"row 1 of")
        for _ in range(10):
            # Search, one row down, open and close two screens, two rows down.
            os.write(terminal.descriptor, b"n/one\r\x1b[B?q\rq\x1b[B\x1b[Bi\r")
            terminal.read_until(b"row 4 of 4 ")
            # The match comes last, so the difference before it is not where this ends.
            os.write(terminal.descriptor, b"n/one\r")
            terminal.read_until(b"row 1 of 4   match 1 of 1")


def test_search_does_not_change_the_page_of_the_next_key(tmp_path: Path) -> None:
    lines = b"".join(b"line %d\n" % number for number in range(200))
    left, right = written(tmp_path, (lines, lines))
    rows = []
    for pause in (True, False):
        with RawTerminal([sys.executable, "-m", "oddline", left, right], 80, 24) as terminal:
            terminal.read_until(b"row 1 of")
            os.write(terminal.descriptor, b"/line 7\r" + (b"" if pause else b"\x1b[6~"))
            if pause:
                terminal.read_until(b"match 1 of")
                terminal.read_until_quiet()
                os.write(terminal.descriptor, b"\x1b[6~")
            terminal.read_until_quiet()
            rows.append(re.findall(rb"row (\d+) of", terminal.output)[-1])
    assert rows[0] == rows[1]


WHEEL_UP, WHEEL_DOWN = "\x1b[<64;10;10M", "\x1b[<65;10;10M"


def test_cursor_stays_on_the_screen_when_the_mouse_scrolls(tmp_path: Path) -> None:
    same = b"".join(b"same line %d\n" % number for number in range(100))
    new = b"".join(b"new %d\n" % number for number in range(30))
    files = written(tmp_path, (same + b"end\n", same + new + b"end\n"))
    with Terminal(oddline(*files), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("n")
        terminal.wait_for_text("row 101 of 131   more rows of this group: 12 below (n)")
        for _ in range(12):
            terminal.tmux("send-keys", "-l", WHEEL_UP)
        screen = terminal.wait_for_calm(lambda now: not any("more rows" in line for line in now))
        cursor = [line for line in screen if line.startswith("▶")]
        assert len(cursor) == 1
        assert "same line" in cursor[0]
        # The next group is the same one again and not a row that is equal.
        terminal.keys("n")
        terminal.wait_for_text("row 101 of 131 ")
        for _ in range(12):
            terminal.tmux("send-keys", "-l", WHEEL_DOWN)
        screen = terminal.wait_for_calm(lambda now: any(" end" in line for line in now))
        assert len([line for line in screen if line.startswith("▶")]) == 1


def test_count_of_lines_below_follows_the_size_of_the_window(tmp_path: Path) -> None:
    new = b"".join(b"new %d\n" % number for number in range(30))
    files = written(tmp_path, (b"start\nend\n", b"start\n" + new + b"end\n"))
    with Terminal(oddline(*files), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("n")
        terminal.wait_for_text(" below (n)")
        terminal.tmux("resize-window", "-x", "80", "-y", "50")
        terminal.wait_for_calm(lambda now: not any("more rows" in line for line in now))


HOSTILE = (
    b"\x1b]0;PWNED\x07 title\n\x1b[31;5mPWNED\x1b[0m\n\x1bPPWNED\x1b\\\n"
    + "\x9b31mPWNED \x9d0;PWNED\x9c \u202ePWNED\n".encode()
    + b"\x9b5nPWNED [red]PWNED[/red] [/PWNED]\n"
)


def test_no_escape_sequence_from_a_file_reaches_the_terminal(tmp_path: Path) -> None:
    """tmux filters sequences itself, so look at the raw output, also with a hostile file name."""
    left = tmp_path / "\x1b]0;PWNED\x07[red]x"
    left.write_bytes(HOSTILE)
    right = tmp_path / "right"
    right.write_bytes(HOSTILE.replace(b"title", b"other").replace(b"PWNED", b"PWNEd", 3))
    for command in ([str(left), str(right)], [str(left), str(tmp_path / "\x1b[31mPWNED")]):
        with RawTerminal([sys.executable, "-m", "oddline", *command], 200, 50) as terminal:
            if command[1] == str(right):
                terminal.read_until(b"row 1 of")
                for key in (b"n", b"\r", b"\x1b", b"i", b"\x1b", b"/PWNED\r", b"V", b"M", b"U"):
                    os.write(terminal.descriptor, key)
                    terminal.read_until_quiet()
            else:
                terminal.read_until(b"No such file")
        output = terminal.output
        # Strictly, because an invalid byte could be a control character for some terminals.
        # The only long sequence that Textual itself sends chooses the shape of the mouse pointer.
        text = re.sub("\x1b]22;[a-z]+\x07", "", output.decode("utf-8"))
        assert "PWN" in text
        assert not re.search("[\x07\x80-\x9f\u202e]|\x1b[]P_^X]", text)
        assert "\x1b[31;5m" not in text


def test_no_escape_sequence_from_a_profile_reaches_the_terminal(tmp_path: Path) -> None:
    profiles = tmp_path / "oddline" / "profiles"
    profiles.mkdir(parents=True)
    (profiles / "own.toml").write_text(
        'name = "own\\u001b]0;PWNED\\u0007"\n[[prefix]]\n'
        'id = "id\\u001b]0;PWNED\\u0007"\npattern = "x"\n'
    )
    files = written(tmp_path, (b"one\n", b"two\n"))
    command = ["env", f"XDG_CONFIG_HOME={tmp_path}", sys.executable, "-m", "oddline"]
    name = "own\x1b]0;PWNED\x07"
    with RawTerminal([*command, "--profile", name, *files], 200, 50) as terminal:
        terminal.read_until(b"row 1 of")
        os.write(terminal.descriptor, b"i")
        terminal.read_until(b"The search for")
        terminal.read_until_quiet()
    assert terminal.output.count(b"]0;PWNED") >= 3
    assert b"\x1b]0;PWNED" not in terminal.output


def test_no_escape_sequence_reaches_the_terminal_from_an_error(tmp_path: Path) -> None:
    name = "\x1b]0;PWNED\x07x"
    left, right = tmp_path / name, tmp_path / "right"
    left.write_bytes(b"1\n")
    right.write_bytes(b"2\n")
    for editor in (f"{tmp_path}/no {name}", "true"):
        program = [sys.executable, "-m", "oddline", str(left), str(right)]
        with RawTerminal(["env", f"EDITOR='{editor}'", *program], 200, 50) as terminal:
            terminal.read_until(b"row 1 of")
            left.unlink(missing_ok=editor == "true")
            os.write(terminal.descriptor, b"e")
            terminal.read_until(b"No such file")
            terminal.read_until_quiet()
        left.write_bytes(b"1\n")
        assert b"PWNED" in terminal.output
        assert b"\x1b]0;PWNED" not in terminal.output


@pytest.mark.parametrize("name", special_files())
def test_special_files_do_not_crash(name: str, tmp_path: Path) -> None:
    files = written(tmp_path, (special_files()[name][0], special_files()[name][1]))
    with Terminal(oddline(*files), 80, 24) as terminal:
        terminal.wait_for_text("?: help")
        terminal.keys("n", "Enter")
        # The next key must not follow Escape at once, which would mean Alt and this key.
        terminal.wait_for_calm(lambda now: "Comp" in now[0] or "no lines" in now[-1])
        terminal.keys("Escape")
        terminal.wait_for(lambda now: now[-1].startswith((" row ", " no lines ")))
        terminal.keys("U", "End", "i")
        terminal.wait_for_text("Profile: none")


def test_styles_on_the_screen(tmp_path: Path) -> None:
    """Changes are reversed, ignored text is dim, and what stands for something else is italic."""
    left = b"[    1.5] same\n[    1.5] value one \xff\n<FF> gone\n"
    right = b"[    2.5] same\n[    2.5] value two \xff\naccess\n"
    files = written(tmp_path, (left, right))
    with Terminal(oddline("--profile", "dmesg", *files), 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of 4 ")
        terminal.keys("End")
        terminal.wait_for_text(" row 4 of 4 ")
        rows = terminal.styled_screen()
        terminal.keys("Up", "Up", "Enter")
        terminal.wait_for_calm(lambda now: any(re.match(r"│\[.*value two", line) for line in now))
        second = terminal.styled_screen()

    def with_attribute(row: int, number: int) -> str:
        found = (char for char, active, _ in rows[row] if number in active)
        return "".join(found).replace(" ", "")

    changed, ignored, stand_in = 7, 2, 3
    assert with_attribute(1, changed) == ""
    assert with_attribute(1, ignored) == "1[1.5]│1[2.5]"
    assert with_attribute(2, changed) == "onetwo"
    colors = {char: color for char, _, color in rows[2]}
    assert colors["5"] == colors["["] != colors["v"]
    assert with_attribute(2, stand_in) == "<FF><FF>"
    # These four characters are really in the file.
    assert with_attribute(3, stand_in) == ""
    assert with_attribute(4, changed) == "▶"

    # Both columns have the color of the status, and each status has its own.
    def color(row: int, char: str) -> list[str]:
        return [found for shown, _, found in rows[row] if shown == char]

    assert color(2, "v")[0] == color(2, "v")[1]
    (added,), (removed,) = color(4, "a"), color(3, "g")
    red, green = zip(*(map(int, found.split(";")[2:4]) for found in (added, removed)), strict=True)
    assert red[0] < green[0]
    assert red[1] > green[1]
    assert len({added, removed, color(1, "s")[0], color(2, "v")[0]}) == 4
    complete = "".join(char for row in second for char, active, _ in row if changed in active)
    assert complete == "onetwo"
    italic = "".join(char for row in second for char, active, _ in row if stand_in in active)
    assert italic == "<FF><FF>"
    # The two lines above the status bar are drawn in the same way.
    assert "".join(char for char, *_ in rows[-5]).startswith("L   no such line")
    assert "".join(char for char, *_ in rows[-4]).startswith("R 3 access")


def test_every_status_has_its_own_color_also_for_its_symbol(tmp_path: Path) -> None:
    same = b"".join(b"unchanged line number %d\n" % n for n in range(4))
    left = (
        b"a line that moves away\nanother one with the value 1 moves\n"
        + same
        + b"only here\nport 22 open\n"
    )
    right = (
        same + b"port 23 open\na line that moves away\nanother one with the value 2 moves\nplus\n"
    )
    with Terminal(oddline(*written(tmp_path, (left, right))), 100, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        rows = terminal.styled_screen()[1:-5]
    colors: dict[str, set[str]] = {}
    for row in rows:
        line = "".join(char for char, *_ in row)
        bar = line.find("│")
        if bar >= 0 and (symbol := line[bar + 1 : bar + 3].strip()):
            found = colors.setdefault(symbol, set())
            found.add(row[bar + 1][2])
            # A row without a line there only has a note, without a color.
            if line[bar + 3].isdigit():
                found.add(row[bar + 5][2])
    assert set(colors) == {"↕", "↕≠", "≠", "+", "-"}
    assert all(len(found) == 1 for found in colors.values())
    assert len(set.union(*colors.values())) == len(colors)


def test_change_behind_a_sign_is_not_denied(tmp_path: Path) -> None:
    text = "0123456789 abcd {} the rest of this line is equal\n"
    with Terminal(
        oddline(*written(tmp_path, (text.format(5).encode(), text.format(6).encode()))), 80, 24
    ) as terminal:
        terminal.wait_for_text(" row 1 of 1 ")
        assert terminal.press("Right")[1].startswith("▶1 « the rest")
        rows = terminal.styled_screen()
        assert [7 in active for char, active, _ in rows[1] if char == "«"] == [True, True]
        # Below, the text starts early enough to show the change.
        for row, value in ((-5, "5"), (-4, "6")):
            assert [char for char, active, _ in rows[row] if 7 in active] == [value]


def test_lines_above_the_status_bar_start_shortly_before_the_change(tmp_path: Path) -> None:
    text = "x" * 300 + " {} end\n"
    with Terminal(
        oddline(*written(tmp_path, (text.format(5).encode(), text.format(6).encode()))), 80, 24
    ) as terminal:
        screen = terminal.wait_for_text(" row 1 of 1 ")
        assert re.fullmatch("L 1 «x+ 5 end", screen[-5])
        assert re.fullmatch("R 1 «x+ 6 end", screen[-4])
        rows = terminal.styled_screen()
        assert [7 in active for char, active, _ in rows[-5] if char == "«"] == [False]
        assert [7 in active for char, active, _ in rows[1] if char == "»"] == [True, True]


def test_lines_above_the_status_bar_start_at_the_first_of_two_changes(tmp_path: Path) -> None:
    text = "x" * 300 + " {} " + "y" * 300 + " {} end\n"
    files = written(tmp_path, (text.format(5, 7).encode(), text.format(6, 8).encode()))
    with Terminal(oddline(*files), 80, 24) as terminal:
        screen = terminal.wait_for_text(" row 1 of 1 ")
        assert re.match("L 1 «x+ 5 y", screen[-5])
        assert re.match("R 1 «x+ 6 y", screen[-4])


def test_change_at_the_right_border_is_moved_into_the_lines_above(tmp_path: Path) -> None:
    """The first change is in the last column, so only a sign for it would be left."""
    text = "x" * 73 + " {}\n"
    files = written(tmp_path, (text.format("old end").encode(), text.format("new end").encode()))
    with Terminal(oddline(*files), 80, 24) as terminal:
        screen = terminal.wait_for_text(" row 1 of 1 ")
        assert screen[-5].endswith("x old end")
        assert screen[-4].endswith("x new end")


def test_editor_when_the_working_directory_is_gone(tmp_path: Path) -> None:
    written(tmp_path, (b"one\n", b"two\n"))
    directory = tmp_path / "gone"
    directory.mkdir()
    command = f"cd {directory} && EDITOR=true {oddline('../left.txt', '../right.txt')}"
    with Terminal(command, 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        directory.rmdir()
        terminal.keys("e")
        # The system still knows where the parent of the directory is.
        terminal.wait_for_text("compared again")


def test_editor_makes_the_file_shorter(tmp_path: Path) -> None:
    lines = b"one\ntwo\nthree\nfour\n"
    left, right = written(tmp_path, (lines, lines))
    editor = tmp_path / "vi"
    editor.write_text(f'#!/bin/sh\necho "$1" >> {tmp_path}/arguments\nprintf "$NEW" > "$2"\n')
    editor.chmod(0o755)
    with Terminal(f"NEW='one\\ntwo\\n' EDITOR={editor} {oddline(left, right)}", 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("End", "e")
        assert terminal.wait_for_text("compared again")[2].startswith("▶2 two")
    empty = written(tmp_path, (b"", b""))
    with Terminal(f"NEW= EDITOR={editor} {oddline(*empty)}", 80, 24) as terminal:
        terminal.wait_for_text("no lines")
        terminal.keys("e")
        terminal.wait_for_text("compared again")
    assert (tmp_path / "arguments").read_text().split() == ["+4", "+1"]


def test_header_and_complete_lines_name_the_right_file(tmp_path: Path) -> None:
    left, right = b"1\n2\n3\nsame\na longer text, old\n", b"same\na longer text, new\n"
    with Terminal(oddline(*written(tmp_path, (left, right))), 80, 24) as terminal:
        screen = terminal.wait_for_text(" row 1 of ")
        names = screen[0].split("│")
        assert [name.strip()[0] for name in names] == ["▸", "«"]
        assert names[0].endswith("/left.txt")
        assert names[1].endswith("/right.txt")
        names = terminal.press("Tab")[0].split("│")
        assert [name.strip()[0] for name in names] == ["«", "▸"]
        terminal.press("End")
        terminal.keys("Enter")
        # Long names are broken at the border.
        order = r"left\.txt,line5alongertext,old.*right\.txt,line2alongertext,new"
        terminal.wait_for(lambda now: bool(re.search(order, re.sub(r"[│\s]", "", "".join(now)))))


def test_number_of_ignored_differences_is_shown(tmp_path: Path) -> None:
    contents = all_pairs()["log-machine-type"]
    table = Table.of(compared(*contents))
    with Terminal(oddline(*written(tmp_path, contents)), 100, 60) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("i")
        text = "\n".join(terminal.wait_for_text("Profile: dmesg"))
    counts = dict(re.findall(r"(\d+) lines with an ignored difference: (\S+)", text))
    rules = table.comparison.profile.rules
    assert {int(count) for count in counts} == set(table.rule_counts[1])
    for rule, count in zip(rules, table.rule_counts[1], strict=True):
        assert f"{count} lines with an ignored difference: {rule.id}" in text
    assert "similar lines was complete" in text


def test_the_last_line_of_a_dialog_can_be_reached(tmp_path: Path) -> None:
    files = written(tmp_path, (b"a\n", b"b\n"))
    with Terminal(oddline("--profile", "dmesg", *files), 80, 11) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("i")
        assert not any("search for" in line for line in terminal.wait_for_text("Profile: dmesg"))
        terminal.keys("End")
        terminal.wait_for_text("The search for similar lines was complete")


def test_details_name_the_number_of_lines(tmp_path: Path) -> None:
    with Terminal(oddline(*written(tmp_path, (b"a\nb\n", b"a\nb\nc\n"))), 200, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("i")
        terminal.wait_for_text("left.txt: 2 lines")
        terminal.wait_for_text("right.txt: 3 lines")


def test_limited_search_is_shown(tmp_path: Path) -> None:
    contents = [b"".join(log_lines(random.Random(seed), 6000)) for seed in range(2)]
    limited = compared(contents[0], contents[1]).limited
    assert limited > 1000
    with Terminal(oddline(*written(tmp_path, (contents[0], contents[1]))), 80, 24) as terminal:
        screen = terminal.wait_for_text(" row 1 of ", seconds=90)
        assert f"!! {limited} lines with limited search" in " ".join(screen[-3:-1])
        terminal.keys("i")
        for _ in range(3):
            terminal.keys("Down")
        terminal.wait_for_text(f"cut short for {limited} lines")


def test_filter_stays_when_the_files_are_compared_again(tmp_path: Path) -> None:
    files = written(tmp_path, (b"one\ntwo\n", b"one\nTWO\n"))
    with Terminal(f"EDITOR=true {oddline(*files)}", 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        assert "1 line hidden" in terminal.press("U")[1]
        terminal.keys("e")
        assert "1 line hidden" in terminal.wait_for_text("compared again")[1]


@pytest.mark.parametrize("kind", ["process substitution", "named pipe"])
def test_content_from_a_pipe_is_kept(kind: str, tmp_path: Path) -> None:
    """A pipe cannot be read twice: it would be empty or wait forever."""
    left, right = written(tmp_path, (b"one\ntwo\nthree\n", b"one\nTWO\nthree\n"))
    if kind == "named pipe":
        os.mkfifo(tmp_path / "pipe")
        command = f"cat {left} > {tmp_path}/pipe & EDITOR=true {oddline(f'{tmp_path}/pipe', right)}"
    else:
        command = f"bash -c 'EDITOR=true {oddline()} <(cat {left}) {right}'"
    with Terminal(command, 80, 24) as terminal:
        terminal.wait_for_text("2 equal")
        terminal.keys("e")
        terminal.wait_for_text("only regular files can be edited")
        terminal.keys("Tab", "e")
        screen = terminal.wait_for_text("compared again")
        assert "2 equal" in screen[-3]


def test_ctrl_c_in_the_editor_belongs_to_the_editor(tmp_path: Path) -> None:
    files = written(tmp_path, (b"one\n", b"two\n"))
    editor = tmp_path / "editor"
    editor.write_text(
        "#!/bin/bash\ntrap 'echo stopped; caught=1' INT\necho ready\n"
        'until [ "$caught" ]; do sleep 0.1; done\necho more > "$1"\n'
    )
    editor.chmod(0o755)
    with Terminal(f"EDITOR={editor} {oddline(*files)}", 80, 24) as terminal:
        terminal.wait_for_text(" row 1 of ")
        terminal.keys("e")
        terminal.wait_for_text("ready")
        terminal.keys("C-c")
        screen = terminal.wait_for_text("compared again")
        assert "1 more" in screen[1]


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGQUIT])
def test_signals_leave_a_usable_terminal(number: signal.Signals, tmp_path: Path) -> None:
    files = written(tmp_path, (b"one\n", b"two\n"))
    with RawTerminal([sys.executable, "-m", "oddline", *files], 80, 24) as terminal:
        terminal.read_until(b"row 1 of")
        os.kill(terminal.process, number)
        assert_ends_in_the_normal_way(terminal, 128 + number)


def assert_ends_in_the_normal_way(terminal: RawTerminal, status: int) -> None:
    """The program leaves the second screen and is not killed by the signal."""
    terminal.read_until(b"\x1b[?1049l")
    assert terminal.wait_for_end() == (os.CLD_EXITED, status)


def test_a_very_long_line_is_shown_completely() -> None:
    text = "".join(f"{number} " for number in range(40_000))
    comparison = compared(f"{text}a\n".encode(), f"{text}b\n".encode())
    view = View(Table.of(comparison))
    rows = ["".join(segment.text for segment in row) for row in complete_row(view, 0, 80)]
    shown = "".join(rows)
    for end in "ab":
        assert text + end in shown


def test_the_program_ends_with_the_terminal_if_its_parent_ignores_that(tmp_path: Path) -> None:
    """A shell that was started with nohup does so."""
    files = written(tmp_path, (b"one\n", b"two\n"))
    command = ["sh", "-c", 'trap "" HUP; exec "$@"', "sh", sys.executable, "-m", "oddline", *files]
    with RawTerminal(command, 80, 24) as terminal:
        terminal.read_until(b"row 1 of")
        os.kill(terminal.process, signal.SIGHUP)
        assert terminal.wait_for_end() == (os.CLD_KILLED, signal.SIGHUP)
    # Also while it reads and compares the files
    pipe = tmp_path / "pipe"
    os.mkfifo(pipe)
    # Opening the pipe waits until the program opens the other end.
    with RawTerminal([*command[:-1], str(pipe)], 80, 24) as terminal, pipe.open("wb"):
        os.kill(terminal.process, signal.SIGHUP)
        assert terminal.wait_for_end() == (os.CLD_KILLED, signal.SIGHUP)
    # The JSON needs no terminal, so nohup keeps its meaning.
    command[-2:] = ["diff", "--json", files[0], str(pipe)]
    with RawTerminal(command, 80, 24) as terminal:
        with pipe.open("wb"):
            os.kill(terminal.process, signal.SIGHUP)
        assert terminal.wait_for_end() == (os.CLD_EXITED, 1)


@pytest.mark.parametrize("moment", ["view", "editor", "reading"])
@pytest.mark.parametrize(
    ("handler", "start", "keys"),
    [
        ("", "", ""),
        ("echo cleaning up", "", ""),
        ("", "setsid -w", ""),
        ("", "", "< /dev/null"),
    ],
    ids=["ignores", "catches", "no terminal of its own", "keys from the terminal itself"],
)
def test_the_program_ends_with_the_terminal_if_a_script_stays(
    handler: str, start: str, keys: str, moment: str, tmp_path: Path
) -> None:
    """Only the script gets the signal, because it is the first process of the terminal.

    "su USER -c" starts a new session like setsid, so nobody gets the signal.
    """
    left, right = written(tmp_path, (b"one\n", b"two\n"))
    if moment == "reading":
        Path(right).unlink()
        os.mkfifo(right)
    editor = tmp_path / "editor"
    started = tmp_path / "started"
    editor.write_text(f"#!/bin/sh\ntouch {started}\nexec sleep 100\n")
    editor.chmod(0o755)
    command = f"EDITOR={editor} {start} {oddline(left, right)} {keys}"
    script = f"trap '{handler}' HUP; {command}; sleep 100"
    with RawTerminal(["sh", "-c", script], 80, 24) as terminal:
        if moment == "reading":
            wait_until(lambda: is_running(left))
            time.sleep(1)
        else:
            terminal.read_until(b"row 1 of")
        if moment == "editor":
            os.write(terminal.descriptor, b"e")
            wait_until(started.exists)
        terminal.close()
        wait_until(lambda: not is_running(f"^{sys.executable}.*{left}"))


def test_error_messages_must_not_disappear_in_a_file(tmp_path: Path) -> None:
    """Textual draws on the standard error output."""
    errors = tmp_path / "errors"
    command = f"{oddline(*written(tmp_path, (b'one', b'two')))} 2> {errors}"
    with RawTerminal(["sh", "-c", command], 80, 24) as terminal:
        assert terminal.wait_for_end() == (os.CLD_EXITED, 2)
    assert "the view needs a terminal" in errors.read_text("ascii")


def test_a_crash_does_not_look_like_a_difference(tmp_path: Path) -> None:
    program = (
        "import sys; from oddline import cli; from oddline.tui import layout;"
        "layout.status_texts = None; sys.exit(cli.main())"
    )
    files = written(tmp_path, (b"one", b"two"))
    with RawTerminal([sys.executable, "-c", program, *files], 80, 24) as terminal:
        terminal.read_until(b"TypeError")
        assert terminal.wait_for_end() == (os.CLD_EXITED, 2)


def is_running(command: str) -> bool:
    return (
        subprocess.run(["pgrep", "-f", command], capture_output=True, check=False).returncode == 0
    )


def wait_until(condition: Callable[[], bool], seconds: float = 10) -> None:
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end
        time.sleep(0.05)


def test_closing_the_terminal_ends_the_program_without_asking_it(tmp_path: Path) -> None:
    """A handler for this signal could wait for a terminal that does not exist any more."""
    files = written(tmp_path, (b"one\n", b"two\n"))
    with RawTerminal([sys.executable, "-m", "oddline", *files], 80, 24) as terminal:
        terminal.read_until(b"row 1 of")
        status = Path(f"/proc/{terminal.process}/status").read_text("ascii")
    for name in ("SigCgt", "SigIgn"):
        signals = int(re.findall(rf"^{name}:\s*(\w+)$", status, re.MULTILINE)[0], 16)
        assert not signals & 1 << (signal.SIGHUP - 1)


def test_no_process_stays_when_the_terminal_is_closed(tmp_path: Path) -> None:
    files = written(tmp_path, (b"one\n", b"two\n"))
    for _ in range(25):
        with Terminal(oddline(*files), 80, 24) as terminal:
            terminal.wait_for_text(" row 1 of ")
    wait_until(lambda: not is_running(files[0]))


@pytest.mark.parametrize("delay", [0, 0.002, 0.005, 0.01, 0.02])
def test_signal_during_the_start_leaves_a_usable_terminal(delay: float, tmp_path: Path) -> None:
    files = written(tmp_path, (b"one\n", b"two\n"))
    with RawTerminal([sys.executable, "-m", "oddline", *files], 80, 24) as terminal:
        terminal.read_until(b"\x1b[?1049h")
        time.sleep(delay)
        os.kill(terminal.process, signal.SIGTERM)
        assert_ends_in_the_normal_way(terminal, 143)


def test_closed_standard_input(tmp_path: Path) -> None:
    files = written(tmp_path, (b"one\n", b"two\n"))
    with Terminal(f"{oddline(*files)} <&-; echo status $?", 80, 24) as terminal:
        screen = terminal.wait_for_text("status 2")
        assert any("standard input is closed" in line for line in screen)
