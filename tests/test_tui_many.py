"""Three to nine files on a real screen."""

import re
from collections.abc import Sequence
from functools import partial
from pathlib import Path

import pytest

from oddline.engine.model import Status
from oddline.viewmodel.table import Table
from tests.corpus_files import compare_cases, log
from tests.quality import compared
from tests.terminal import Terminal, oddline

CONTENTS = (
    b"start\nvalue is 1\nmiddle\nend\n",
    b"start\nvalue is 2\nmiddle\nend\n",
    b"start\nvalue is 1\nmiddle\nextra line\nend\n",
    b"start\nvalue is 1\nend\n",
)


def written(directory: Path, contents: Sequence[bytes]) -> list[str]:
    names = [f"file{number}" for number in range(1, len(contents) + 1)]
    for name, content in zip(names, contents, strict=True):
        (directory / name).write_bytes(content)
    return [str(directory / name) for name in names]


def is_shown(number: int, screen: Sequence[str]) -> bool:
    return screen[0].endswith(f"file{number}")


def bars(screen: Sequence[str]) -> list[str]:
    """Return what stands between the two columns, from the header down to the end of the rows."""
    start = screen[0].index("│")
    stop = screen[0].index("│", start + 1)
    return [line[start + 1 : stop] for line in screen if line[start : start + 1] == "│"]


def test_bar_digits_exchange_and_filters(tmp_path: Path) -> None:
    with Terminal(oddline(*written(tmp_path, CONTENTS)), 160, 24) as terminal:
        screen = terminal.wait_for_text("row 1 of")
        assert bars(screen) == ["1234", "R===", "R≠==", "R==-", "  + ", "R==="]
        # A line that neither column has is not left out.
        assert "only in 3" in screen[4]
        assert screen[2].count("value is") == 2
        screen = terminal.press("4")
        assert screen[0].endswith("file4")
        assert screen[3].count("middle") == 1
        assert "- 1 removed" in "\n".join(screen)
        terminal.press("1")
        terminal.wait_for_text("already on the left")
        terminal.press("7")
        terminal.wait_for_text("there are only 4 files")
        # The filters look at the file on the right.
        terminal.press("3")
        screen = terminal.press("O")
        assert bars(screen) == ["1234", "    ", "  + ", "    "]
        assert "FILTER only in 3" in screen[-1]
        terminal.press("2")
        screen = terminal.press("D")
        assert bars(screen) == ["1234", "    ", "R≠==", "    "]
        screen = terminal.press("4")
        assert bars(screen) == ["1234", "    ", "R==-", "    "]
        terminal.press("D")
        terminal.press("2")
        # Now everything is compared with file 2.
        screen = terminal.press("r")
        assert bars(screen) == ["1234", "=R==", "≠R≠≠", "=R=-", "  + ", "=R=="]
        assert screen[0].index("file2") < screen[0].index("file1")


def test_note_names_all_files_that_have_the_line(tmp_path: Path) -> None:
    """Also those that have it at another place. "Only" stands for one file."""
    lines = [f"line number {n}\n".encode() for n in range(1, 10)]
    extra = b"extra shared line zebra\n"
    moved = [*lines[:2], *lines[3:], lines[2]]
    cases = (
        # Two rows: the third file has the line in front, the second one behind.
        ((lines, [*lines, extra], [extra, *lines], lines), "4", ["in 2, 3", "in 2, 3"]),
        # The reference has the line, too, but not in the rows of the other two.
        ((lines, moved, moved, moved[:-1]), "4", ["in 1, 2, 3", "in 1, 2, 3"]),
        ((lines, [*lines, extra], lines), "3", ["only in 2"]),
    )
    for number, (files, shown, notes) in enumerate(cases):
        directory = tmp_path / str(number)
        directory.mkdir()
        with Terminal(oddline(*written(directory, [b"".join(f) for f in files])), 80, 24) as term:
            term.wait_for_text("row 1 of")
            screen = term.press(shown)
            rows = "\n".join(screen[1:-4])
            assert re.findall(r"(?:only )?in \d(?:, \d)*", rows) == notes


def test_editor_opens_either_of_the_two_shown_files(tmp_path: Path) -> None:
    names = written(tmp_path, CONTENTS)
    with Terminal(oddline(*names), 160, 24) as terminal:
        terminal.wait_for_text("row 1 of")
        terminal.press("4")
        shown = [terminal.press("Tab")[0] for _ in range(3)]
        marked = ["▸4: " in header for header in shown], ["▸1: " in header for header in shown]
        assert marked == ([True, False, True], [False, True, False])
        # The chosen file is not on the screen any more.
        assert "▸1: " in terminal.press("2")[0]


def test_reference_on_the_command_line(tmp_path: Path) -> None:
    names = written(tmp_path, CONTENTS)
    with Terminal(oddline("--reference", names[2], *names), 160, 24) as terminal:
        screen = terminal.wait_for_text("row 1 of")
        assert screen[0].index("file3") < screen[0].index("file1")
        assert bars(screen)[4] == "--R-"


def test_two_files_can_be_exchanged(tmp_path: Path) -> None:
    with Terminal(oddline(*written(tmp_path, CONTENTS[2:])), 160, 24) as terminal:
        assert "- 2 removed" in "\n".join(terminal.wait_for_text("row 1 of"))
        screen = terminal.press("r")
        assert "+ 2 added" in "\n".join(screen)
        assert screen[0].index("file2") < screen[0].index("file1")


@pytest.mark.parametrize("index", [100, 125, 150, 175])
def test_every_line_of_every_file_can_be_seen(index: int, tmp_path: Path) -> None:
    files = compare_cases()[index].files
    table = Table.of(compared(*files))
    digits = len(str(max(len(file.lines) for file in table.comparison.files)))
    with Terminal(oddline(*written(tmp_path, files)), 120, len(table.rows) + 9) as terminal:
        for file in range(1, len(files)):
            terminal.keys(str(file + 1), "Down")
            screen = terminal.wait_for_calm(partial(is_shown, file + 1))
            middle = screen[0].index("│"), screen[0].index("│") + len(files) + 2
            rows = screen[1 : len(table.rows) + 1]
            for column, number in ((1, 0), (middle[1], file)):
                shown = [row.ljust(120)[column : column + digits].strip() for row in rows]
                expected = range(1, len(table.comparison.files[number].lines) + 1)
                assert [int(cell) for cell in shown if cell] == list(expected)
            if len(files) > 2 and file == 1:
                for row, statuses in zip(rows, table.statuses, strict=True):
                    symbols = row.ljust(120)[middle[0] + 1 : middle[1] - 1]
                    assert ("≠" in symbols) == (Status.CHANGED in statuses)
                    assert ("+" in symbols) == (Status.ADDED in statuses)
                    assert ("-" in symbols) == (Status.REMOVED in statuses)


def test_nine_logs_fit_on_a_small_screen(tmp_path: Path) -> None:
    names = ("baseline-1", "baseline-2", "baseline-3", "baseline-4", "cpu-count", "cpu-model")
    contents = [log(name) for name in (*names, "machine-type", "ram", "virtio-blk")]
    with Terminal(oddline(*written(tmp_path, contents)), 80, 24) as terminal:
        screen = terminal.wait_for_text("row 1 of")
        assert "│123456789│" in screen[0]
        assert bars(screen)[1] == "R========"
        screen = terminal.press("9")
        assert screen[0].endswith("file9")
        terminal.press("O")
        assert "FILTER only in 9" in terminal.screen()[-1]
        terminal.press("/")
        terminal.keys("vda", "Enter")
        line = terminal.wait_for_text("match 1 of 1")[-4]
        assert line.startswith("9 ")
        assert "[vda]" in line
