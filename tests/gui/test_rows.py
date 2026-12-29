"""The window shows the same rows as the terminal, and every line exactly once."""

import itertools
import os
from collections.abc import Sequence
from pathlib import Path

import pytest
from gi.repository import Gtk
from rich.cells import cell_len

from oddline.engine.diff import compare as compared_with
from oddline.engine.model import Status
from oddline.engine.profiles import NONE
from oddline.engine.read import source
from oddline.gui.rows import DRAWN, RowContent, RowWidget, row_content, styled
from oddline.gui.window import Window
from oddline.tui import layout
from oddline.viewmodel.session import Session
from oddline.viewmodel.table import Table
from oddline.viewmodel.view import HiddenRows, Only, View
from tests.corpus_files import all_pairs, log
from tests.gui.driver import close, compare, do, new_window, settle, texts
from tests.quality import compared

WIDTH = 1201
"""So wide that a column of the terminal shows nearly as much as the window gets to draw."""
FILTERS = (Status.EQUAL, Status.MASKED, Status.MOVED)


def session_of(view: View) -> Session:
    return Session(view, lambda _: view.comparison)


def assert_like_the_terminal(view: View) -> None:
    """Compare number, text and signs of each row with what the terminal draws."""
    session = session_of(view)
    room = min(layout.text_widths(view, WIDTH, None)) - 1
    digits = layout.number_width(view)
    middle = WIDTH - 1 - sum(layout.text_widths(view, WIDTH, None)) - 2 * (digits + 1)
    for position in range(len(view.visible)):
        segments = layout.row_segments(view, position, WIDTH, 0, False, False, None)
        cells = [char for segment in segments for char in segment.text]
        content = row_content(session, position, 0, None, DRAWN)
        line = "".join(cells)
        if cell_len(line) != len(line):
            continue  # Wide characters make places in the text differ; see the next test.
        left = line[1 : 1 + digits + 1 + room + 1]
        start = 1 + digits + 1 + layout.text_widths(view, WIDTH, None)[0]
        between = line[start : start + middle]
        right = line[start + middle :]
        is_hidden = isinstance(view.visible[position], HiddenRows)
        for text, cell in ((left, content.left), (right, content.right)):
            number = "" if cell.number is None else str(cell.number)
            if not is_hidden:
                assert text[:digits].strip() == number
            shown = text.strip() if is_hidden else text[digits + 1 :]
            assert shown[: room - 1].rstrip() == cell.text.text[: room - 1].rstrip()
        assert between.strip("│ ") == content.signs.strip()


@pytest.mark.parametrize("name", all_pairs())
def test_same_rows_as_in_the_terminal(name: str) -> None:
    files = all_pairs()[name]
    if any(b"\0" in content for content in files):
        return
    view = View(Table.of(compared(*files)))
    assert_like_the_terminal(view)
    for status in FILTERS:
        view = view.with_toggled(status)
        assert_like_the_terminal(view)
    for only in Only:
        assert_like_the_terminal(View(view.table).with_only(only))


def test_same_rows_for_many_files() -> None:
    names = ("baseline-1", "baseline-2", "machine-type", "ram")
    table = Table.of(compared(*map(log, names)))
    for right in (1, 2, 3):
        assert_like_the_terminal(View(table, columns=(0, right)))


def shown_rows(window: Window) -> dict[int, RowContent]:
    """Scroll through the whole list and return what the widgets really show, by position."""
    assert window.session
    result: dict[int, RowContent] = {}
    adjustment = window.scrolled.get_vadjustment()
    # The list goes to the cursor when it is laid out the next time, so that has to be over.
    settle(window)
    adjustment.set_value(0)
    while True:
        settle(window)
        for item, widget in window.bound.items():
            assert isinstance(widget, RowWidget)
            assert widget.content
            cells = widget.content.left, widget.content.right
            for cell, number, text in zip(cells, widget.numbers, widget.texts, strict=True):
                assert number.get_text() == ("" if cell.number is None else str(cell.number))
                assert text.get_text() == cell.text.text
            assert widget.signs.get_text() == widget.content.signs
            result[item.get_position()] = widget.content
        if adjustment.get_value() + adjustment.get_page_size() >= adjustment.get_upper() - 1:
            return result
        adjustment.set_value(adjustment.get_value() + adjustment.get_page_size() / 2)


def assert_nothing_is_lost(window: Window, sizes: Sequence[int]) -> None:
    session = window.session
    assert session
    rows = shown_rows(window)
    assert sorted(rows) == list(range(len(session.view.visible)))
    for column, (file, size) in enumerate(zip(session.view.columns, sizes, strict=True)):
        cells = [(rows[position].left, rows[position].right)[column] for position in sorted(rows)]
        numbers = [cell.number for cell in cells if cell.number is not None]
        assert numbers == sorted(set(numbers))
        for cell in cells:
            if cell.number is not None:
                line = session.view.comparison.files[file].lines[cell.number - 1]
                shown = Table.of(compared_with([source("a", line.raw)] * 2, NONE))
                again = shown.line(shown.rows[0].entry, 0, 1)
                assert again
                assert cell.text.text == styled(again, 0, window.columns).text
        assert len(numbers) + session.view.hidden_lines[file] == size


def test_every_line_once_with_every_filter(tmp_path: Path) -> None:
    contents = (
        "".join(f"{n} same\nline {n} is in another place\n" for n in range(60)),
        "".join(f"{n} same\nline {59 - n} is in another place\nnew\t{n}\n" for n in range(60)),
    )
    paths = [tmp_path / name for name in ("a", "b")]
    for path, content in zip(paths, contents, strict=True):
        path.write_text(content + "wide 日本 and \x1b[31mred\u202e\n", "utf-8")
    window = new_window()
    compare(window, *paths)
    sizes = [len(path.read_bytes().split(b"\n")) - 1 for path in paths]
    names = {Status.EQUAL: "equal", Status.MASKED: "masked", Status.MOVED: "moved"}
    for size in range(len(FILTERS) + 1):
        for hidden in itertools.combinations(FILTERS, size):
            for status in hidden:
                do(window, names[status])
            assert_nothing_is_lost(window, sizes)
            for status in hidden:
                do(window, names[status])
    for name in ("only-here", "only-odd"):
        do(window, name)
        assert_nothing_is_lost(window, sizes)
        do(window, name)
    close(window)


@pytest.mark.parametrize("name", ["virtio-blk", "ram"])
def test_every_line_of_a_real_log_is_shown(name: str, tmp_path: Path) -> None:
    paths = [tmp_path / "one.log", tmp_path / "two.log"]
    contents = log("baseline-1"), log(name)
    for path, content in zip(paths, contents, strict=True):
        path.write_bytes(content)
    window = new_window()
    compare(window, *paths)
    assert_nothing_is_lost(window, [content.count(b"\n") for content in contents])
    # Both numbers are part of one widget, so the columns cannot drift apart.
    for widget in window.bound.values():
        assert {w.get_height() for w in [*widget.numbers, *widget.texts]} == {widget.get_height()}
    close(window)


def test_long_and_hostile_lines(tmp_path: Path) -> None:
    """What does not fit is cut with a sign, and no control character reaches GTK."""
    line = "\x1b[31m" + "\r\u202e\x07" + "x" * 3000 + "end"
    paths = [tmp_path / "a", tmp_path / "b\x1b[31m\u202e"]
    paths[0].write_text(line + "\n", "utf-8", newline="")
    paths[1].write_text(line + "?\n", "utf-8", newline="")
    window = new_window()
    compare(window, *paths)
    (widget,) = window.bound.values()
    for inscription in widget.texts:
        text = inscription.get_text() or ""
        assert text.startswith("\u241b[31m\u240d<U+202E>\u2407xxx")
        assert text.endswith("»")
        assert inscription.get_text_overflow() is Gtk.InscriptionOverflow.ELLIPSIZE_END
    shown = "\n".join(texts(window))
    assert all(char.isprintable() or char == "\n" for char in shown)
    assert "b\u241b[31m<U+202E>" in shown
    # The pane below shows the complete lines.
    assert sum(text.endswith("xend") or text.endswith("xend?") for text in texts(window.lines)) == 2
    for _ in range(3):
        do(window, "right")
    settle(window)
    assert (widget.texts[0].get_text() or "").startswith("«xxx")
    close(window)


def test_runs_as_an_ordinary_user() -> None:
    """Otherwise the tests about missing rights would prove nothing."""
    assert os.geteuid() != 0
