"""What the window shows: every part has to say what the comparison and the merge say."""

import itertools
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import replace
from math import ceil
from pathlib import Path
from typing import ClassVar

import pytest
from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gtk, Pango

from oddline.engine.model import Status
from oddline.engine.optimal import Limits
from oddline.gui.dialogs import FileName
from oddline.gui.rows import RowWidget, StyledText
from oddline.gui.window import ALWAYS, SWITCHES, Options, Window
from oddline.viewmodel import describe
from oddline.viewmodel.session import CompareSession, MergeSession
from tests.gui.driver import (
    answer,
    body,
    close,
    compare,
    dialog,
    do,
    merge,
    new_window,
    screenshot,
    settle,
    shows,
    texts,
    wait_for,
    widgets,
)

HIGH = 900
"""Higher than the windows of other tests, as nothing is drawn in a window that is all covered."""
STATUSES = {
    Status.EQUAL: "",
    Status.CHANGED: "≠",
    Status.MOVED: "↕",
    Status.MOVED_CHANGED: "↕≠",
    Status.ADDED: "+",
    Status.REMOVED: "-",
}


@pytest.fixture
def window() -> Iterator[Window]:
    result = new_window()
    yield result
    close(result)


def written(directory: Path, *contents: str) -> list[Path]:
    paths = [directory / f"file{number}" for number in range(1, len(contents) + 1)]
    for path, content in zip(paths, contents, strict=True):
        path.write_text(content, "utf-8", newline="")
    return paths


def every_status(directory: Path) -> list[Path]:
    """Two files with a row of every status that needs no profile."""
    left = [
        "this line has moved to the end of the file",
        "the same in both files",
        "value of the option is 10",
        "only the left file has these words here",
        "another line that has moved, with number 11",
        "the last common line of both",
    ]
    right = [
        "the same in both files",
        "value of the option is 20",
        "zebras quickly jump over my fence",
        "the last common line of both",
        "this line has moved to the end of the file",
    ]
    right.insert(0, "another line that has moved, with number 22")
    return written(directory, "\n".join(left) + "\n", "\n".join(right) + "\n")


def rows(window: Window) -> list[RowWidget]:
    return [window.bound[item] for item in sorted(window.bound, key=lambda i: i.get_position())]


def labels(root: Gtk.Widget) -> str:
    return "\n".join(texts(root))


# --- Rows -----------------------------------------------------------------------------------------


def test_every_status_has_its_sign_and_color(window: Window, tmp_path: Path) -> None:
    compare(window, *every_status(tmp_path))
    session = window.session
    assert session
    view, seen = session.view, set()
    for index, widget in enumerate(rows(window)):
        status = view.table.status(index, 1)
        assert status
        seen.add(status)
        assert widget.signs.get_text() == STATUSES[status]
        for file, text in enumerate(widget.texts):
            color = describe.color_status(view, index, file)
            statuses = {s.value for s in Status} & set(text.get_css_classes())
            assert statuses == ({color.value} if color else set())
    assert seen == set(STATUSES)
    # The changed words are marked, and nothing but them.
    changed = next(w for w in rows(window) if "value of" in (w.texts[0].get_text() or ""))
    for text in changed.texts:
        found = text.get_attributes()
        assert found
        marked = [
            attribute for attribute in found.to_string().splitlines() if "weight" in attribute
        ]
        assert [line.split(" ")[:2] for line in marked] == [["23", "25"]]


DECISIONS = (
    "1\nvalue of a = 1\n3\nvalue of b = 1\n5\nvalue of c = 1\n",
    "1\nvalue of a = 2\n3\nvalue of b = 2\n5\nvalue of c = 2\n",
)


def test_decisions_are_shown_in_their_rows(window: Window, tmp_path: Path) -> None:
    merge(window, *written(tmp_path, *DECISIONS))
    do(window, "next-difference", "take", "next-difference", "keep")
    settle(window)
    shown = [widget.signs.get_text()[:1] for widget in rows(window)]
    assert shown == ["", "t", "", "k", "", "?"]
    assert "groups: 1 taken   1 kept   1 undecided" in window.decisions.get_text()
    do(window, "keep-rest")
    assert "1 taken   2 kept   0 undecided" in window.decisions.get_text()
    do(window, "undo", "take-all")
    assert "3 taken   0 kept   0 undecided" in window.decisions.get_text()


def test_names_stand_above_their_files(window: Window, tmp_path: Path) -> None:
    target, source = written(tmp_path, "1\nvalue = 2\n", "1\nvalue = 3\n")
    merge(window, target, source)
    assert [t for t in texts(window.file_bar) if t != "←"] == [
        *("Target:", str(target)),
        *("Source:", str(source)),
    ]
    do(window, "next-difference")
    settle(window)
    # Every line in the pane is the one of its own file.
    assert labels(window.lines).split("\n") == ["L 2", "value = 2", "R 2", "value = 3"]
    compare(window, source, target, reference=1)
    assert window.session
    assert window.session.view.comparison.reference == 1
    assert window.session.view.comparison.files[1].name == str(target)


def test_hyphens_are_never_added(window: Window, tmp_path: Path) -> None:
    compare(window, *written(tmp_path, "word " * 200 + "\n", "word " * 200 + "x\n"))
    (row,) = rows(window)
    pane = [w for w in widgets(window.lines) if isinstance(w, Gtk.Label) and w.get_selectable()]
    assert len(pane) == 2
    for found in [w.get_attributes() for w in row.texts] + [w.get_attributes() for w in pane]:
        assert found
        assert "insert-hyphens false" in found.to_string()
    do(window, "complete")
    settle(window)
    view = next(w for w in widgets(dialog(window)) if isinstance(w, Gtk.TextView))
    places = view.get_buffer().get_start_iter(), view.get_buffer().get_end_iter()
    tag = view.get_buffer().get_tag_table().lookup("exact")
    assert tag
    assert not tag.get_property("insert-hyphens")
    assert places[0].has_tag(tag)
    places[1].backward_char()
    assert places[1].has_tag(tag)


def test_a_change_behind_the_cut_is_marked(window: Window, tmp_path: Path) -> None:
    """The sign is ours: text with an ellipsis of its own looks different."""
    long = "word " * 400
    compare(window, *written(tmp_path, f"{long}1\n{long}…\n", f"{long}2\n{long}…\n"))
    settle(window)
    changed, same = rows(window)
    for row, weight in ((changed, True), (same, False)):
        for text in row.texts:
            shown, found = text.get_text(), text.get_attributes()
            assert shown
            assert found
            assert shown.endswith("»")
            # It has room, so GTK cuts nothing itself.
            layout = text.create_pango_layout(shown)
            assert layout.get_pixel_size()[0] <= text.get_width()
            assert ("weight" in found.to_string()) == weight


def test_screen_readers_get_the_row(window: Window, tmp_path: Path) -> None:
    compare(window, *written(tmp_path, "one 1\n", "one 2\n"))
    (item,) = window.bound
    assert item.get_accessible_label() == "changed; 1 one 1; 1 one 2"


def test_lines_are_cut_by_us_in_every_width(window: Window, tmp_path: Path) -> None:
    """GTK would cut with a sign that can also be in the file."""
    paths = written(tmp_path, *(f"{number} {'x' * 2000}\n" * 60 for number in range(4)))
    for files, width in ((2, 1000), (4, 1000), (4, 700), (2, 1300)):
        window.set_default_size(width, HIGH)
        compare(window, *paths[:files])
        settle(window)
        shown_rows = [row for row in rows(window) if row.get_mapped()]
        assert shown_rows
        for row in shown_rows:
            for text in filter(Gtk.Inscription.get_text, row.texts):
                shown = text.get_text() or ""
                assert shown.endswith("»")
                needed = text.create_pango_layout(shown).get_pixel_size()[0]
                assert text.get_width() - 30 < needed <= text.get_width()


# --- Colors ---------------------------------------------------------------------------------------


def brightness(color: tuple[float, float, float]) -> float:
    """Return the relative luminance as WCAG defines it."""
    parts = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in color]
    return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]


def contrast(one: tuple[float, float, float], two: tuple[float, float, float]) -> float:
    dark, light = sorted((brightness(one), brightness(two)))
    return (light + 0.05) / (dark + 0.05)


def colors(
    widget: Gtk.Widget, window: Window, texture: Gdk.Texture, most: int
) -> list[tuple[float, float, float]]:
    """Return the colors of a widget in a picture of the window, up to a width."""
    is_found, bounds = widget.compute_bounds(window)
    assert is_found
    width = min(most, int(bounds.get_width()) - 1)
    area = Graphene.Rect().init(bounds.get_x(), bounds.get_y(), width, bounds.get_height())
    return pixels(texture, area)


def pixels(texture: Gdk.Texture, area: Graphene.Rect) -> list[tuple[float, float, float]]:
    downloader = Gdk.TextureDownloader.new(texture)
    downloader.set_format(Gdk.MemoryFormat.R8G8B8A8)
    content, stride = downloader.download_bytes()
    data = content.get_data()
    assert data
    left, top = ceil(area.get_x()), ceil(area.get_y())
    result = []
    for y in range(top, top + int(area.get_height())):
        for x in range(left, left + int(area.get_width())):
            red, green, blue = data[y * stride + x * 4 : y * stride + x * 4 + 3]
            result.append((red / 255, green / 255, blue / 255))
    return result


TEXT = "MMMM"
KINDS = {
    "normal": StyledText(TEXT),
    "changed": StyledText(TEXT, changed=(range(4),)),
    "ignored": StyledText(TEXT, ignored=(range(4),)),
    "stand-in": StyledText(TEXT, stand_ins=(range(4),)),
    "changed stand-in": StyledText(TEXT, changed=(range(4),), stand_ins=(range(4),)),
    "ignored stand-in": StyledText(TEXT, ignored=(range(4),), stand_ins=(range(4),)),
    "note": StyledText(TEXT),
}


@pytest.mark.parametrize("scheme", [Adw.ColorScheme.FORCE_LIGHT, Adw.ColorScheme.FORCE_DARK])
def test_everything_can_be_read(scheme: Adw.ColorScheme, window: Window, tmp_path: Path) -> None:
    """Contrast of at least 4.5 to 1, as WCAG demands, for each kind of text on each row."""
    manager = Adw.StyleManager.get_default()
    # Letters so large that some of their pixels have the full color
    large = Gtk.CssProvider()
    large.load_from_string(".rows { font-size: 40px; }")
    display = window.get_display()
    Gtk.StyleContext.add_provider_for_display(display, large, 1000)
    manager.set_color_scheme(scheme)
    try:
        window.set_default_size(1200, HIGH)
        compare(window, *every_status(tmp_path))
        session = window.session
        assert session
        backgrounds: set[tuple[float, float, float]] = set()
        worst: dict[str, float] = {}
        for kind, cursor in itertools.product(KINDS, range(window.rows.count)):
            session.go_to(cursor)
            window.draw()
            shown = rows(window)
            assert len(shown) == window.rows.count
            for row in shown:
                assert row.content
                left, right = (
                    replace(cell, number=88, text=KINDS[kind], is_note=kind == "note")
                    for cell in (row.content.left, row.content.right)
                )
                row.show_content(replace(row.content, left=left, right=right), 2, 2)
            screenshot(window, tmp_path / "picture.png")
            picture = Gdk.Texture.new_from_filename(str(tmp_path / "picture.png"))
            for row in shown:
                for widget in (*row.numbers, *row.texts):
                    width = widget.create_pango_layout(TEXT).get_pixel_size()[0]
                    drawn = colors(widget, window, picture, width - 4)
                    # The text has a background of its own where it is changed.
                    below = Counter(drawn).most_common(1)[0][0]
                    backgrounds.add(below)
                    best = max(contrast(color, below) for color in set(drawn))
                    worst[kind] = min(best, worst.get(kind, best))
        assert min(worst.values()) >= 4.5, worst
        # Without and with the cursor, and those of changed words
        assert len(backgrounds) >= 3 * 5
    finally:
        manager.set_color_scheme(Adw.ColorScheme.DEFAULT)
        Gtk.StyleContext.remove_provider_for_display(display, large)


@pytest.mark.parametrize("scheme", [Adw.ColorScheme.FORCE_LIGHT, Adw.ColorScheme.FORCE_DARK])
def test_stand_ins_look_different_from_text(
    scheme: Adw.ColorScheme, window: Window, tmp_path: Path
) -> None:
    """In the rows and in the complete lines, for a log that spells one out on purpose."""
    manager = Adw.StyleManager.get_default()
    manager.set_color_scheme(scheme)
    same = "some words that are the same"
    try:
        for number, (hidden, spelled) in enumerate((("\t", "→" + " " * 7), ("\x1b", "␛"))):
            directory = tmp_path / str(number)
            directory.mkdir()
            compare(window, *written(directory, f"{hidden}{same}\n", f"{spelled}{same}\n"))
            (row,) = rows(window)
            assert row.texts[0].get_text() == row.texts[1].get_text()
            screenshot(window, tmp_path / "picture.png")
            picture = Gdk.Texture.new_from_filename(str(tmp_path / "picture.png"))
            one, two = (colors(text, window, picture, 8) for text in row.texts)
            assert is_clearly_different(one, two)
            do(window, "complete")
            screenshot(window, tmp_path / "picture.png")
            picture = Gdk.Texture.new_from_filename(str(tmp_path / "picture.png"))
            view = next(w for w in widgets(dialog(window)) if isinstance(w, Gtk.TextView))
            one, two = (letter(view, window, picture, line) for line in (1, 4))
            assert is_clearly_different(one, two)
            dialog(window).force_close()
            settle(window)
    finally:
        manager.set_color_scheme(Adw.ColorScheme.DEFAULT)


Color = tuple[float, float, float]


def letter(view: Gtk.TextView, window: Window, picture: Gdk.Texture, line: int) -> list[Color]:
    """Return the colors of the first letter of a line in a dialog."""
    _, start = view.get_buffer().get_iter_at_line(line)
    place = view.get_iter_location(start)
    x, y = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, place.x, place.y)
    is_found, point = view.compute_point(window, Graphene.Point().init(x, y))
    assert is_found
    area = Graphene.Rect().init(point.x, point.y, place.width, place.height)
    return pixels(picture, area)


def is_clearly_different(one: list[Color], two: list[Color]) -> bool:
    """Tell whether as many pixels differ as two lines below a letter have."""
    different = sum(contrast(a, b) > 1.8 for a, b in zip(one, two, strict=True))
    return different >= 12


# --- Around the rows ------------------------------------------------------------------------------


def test_profile_and_counters(tmp_path: Path) -> None:
    window = new_window(Options(profile="dmesg"))
    compare(window, *every_status(tmp_path))
    session = window.session
    assert session
    window.set_default_size(360, HIGH)
    settle(window)
    counters = window.counters.get_text()
    assert counters.startswith("profile dmesg")
    for text in [
        *describe.status_counts(session.view, with_names=True),
        *describe.missing_counts(session.view),
    ]:
        assert text in counters
    assert "1 changed" in counters
    # It wraps, so that nothing of it is cut off.
    assert not window.counters.get_layout().is_ellipsized()
    assert window.counters.get_wrap()
    session.go_to(0)
    window.draw()
    assert f"{describe.row_texts(session.view, 0)[0]}" in window.counters.get_text()
    close(window)


def test_missing_lines_are_counted(window: Window, tmp_path: Path) -> None:
    compare(window, *written(tmp_path, *["a\nb\n", "a\nc\n", "a\nb\n"]))
    session = window.session
    assert session
    missing = describe.missing_counts(session.view)
    assert missing
    assert all(text in window.counters.get_text() for text in missing)


def test_old_result_is_named(window: Window, tmp_path: Path) -> None:
    paths = written(tmp_path, "1\n", "2\n")
    compare(window, *paths)
    paths[1].unlink()
    do(window, "again")
    assert "NOT UP TO DATE" in window.message.get_text()


def test_menu_shows_what_is_on(window: Window, tmp_path: Path) -> None:
    def states() -> set[str]:
        result = set()
        for name in SWITCHES:
            state = window.actions[name].get_state()
            assert state is not None
            if state.get_boolean():
                result.add(name)
        return result

    compare(window, *every_status(tmp_path))
    session = window.session
    assert session
    assert states() == set()
    for name in SWITCHES:
        do(window, name)
        assert states() == {name}
        do(window, name)
    do(window, "only-here")
    first = session.view
    do(window, "only-odd")
    assert states() == {"only-odd"}
    assert session.view != first


def test_start_page_offers_only_what_is_possible(window: Window, tmp_path: Path) -> None:
    def enabled() -> set[str]:
        return {name for name, action in window.actions.items() if action.get_enabled()}

    assert enabled() == ALWAYS
    one, two = written(tmp_path, "1\n", "2\n")
    window.add_files([Gio.File.new_for_path(str(one))])
    assert enabled() == {*ALWAYS, "merge"}
    window.add_files([Gio.File.new_for_path(str(two))])
    wait_for(shows(window, "comparison"))
    assert "next-difference" in enabled()
    assert "take" not in enabled()


def test_many_long_names_fit_on_the_screen(window: Window, tmp_path: Path) -> None:
    directory = tmp_path / ("long-name-" * 20) / ("of-a-directory-" * 14)
    directory.mkdir(parents=True)
    paths = written(directory, "1\n", "2\n", "3\n")
    compare(window, *paths)
    minimum = window.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
    assert minimum <= 500
    choice = next(w for w in widgets(window.file_bar) if isinstance(w, Gtk.DropDown))
    window.set_default_size(500, HIGH)
    for number in (2, 3):
        do(window, f"file-{number}")
        settle(window)
        choice = next(w for w in widgets(window.file_bar) if isinstance(w, Gtk.DropDown))
        names = [w for w in widgets(window.file_bar) if isinstance(w, FileName) and w.get_mapped()]
        for name, file in zip(names, (1, number), strict=True):
            assert name.get_tooltip_text() == f"{file}: {paths[file - 1]}"
            assert name.role.get_text() == f"{file}:"
            assert name.label.get_text() == str(paths[file - 1])
            assert name.label.get_layout().is_ellipsized()
            assert name.label.get_ellipsize() is Pango.EllipsizeMode.START
            assert is_complete(name.role)
    # The open list has a number for each file as well.
    popover = next(w for w in children(choice) if isinstance(w, Gtk.Popover))
    popover.popup()
    settle(window)
    listed = [w for w in widgets(popover) if isinstance(w, FileName)]
    assert [name.role.get_text() for name in listed] == ["2:", "3:"]


def children(widget: Gtk.Widget) -> Iterator[Gtk.Widget]:
    child = widget.get_first_child()
    while child:
        yield child
        child = child.get_next_sibling()


def is_complete(label: Gtk.Label) -> bool:
    needed = label.create_pango_layout(label.get_text()).get_pixel_size()[0]
    return not label.get_layout().is_ellipsized() and label.get_width() >= needed


def test_roles_in_a_narrow_window(window: Window, tmp_path: Path) -> None:
    directory = tmp_path / ("long-name-" * 20)
    directory.mkdir()
    window.set_default_size(360, HIGH)
    merge(window, *written(directory, "1\n", "2\n"))
    names = [w for w in widgets(window.file_bar) if isinstance(w, FileName)]
    assert [name.role.get_text() for name in names] == ["Target:", "Source:"]
    assert all(is_complete(name.role) for name in names)
    # Each has its half, even if only one of the names is long.
    merge(window, *written(tmp_path, "1\n", "2\n")[:1], *written(directory, "1\n", "2\n")[1:])
    left, right = (part.get_width() for part in children(window.file_bar))
    assert left == right


def test_notes_are_never_cut(window: Window, tmp_path: Path) -> None:
    """A part of a number would be a wrong number."""
    left = [f"some line with the number {n * 7919}" for n in range(12_000)]
    right = left[:]
    right.insert(5, right.pop(10_001))
    right.insert(11_000, right.pop(100))
    paths = written(tmp_path, "\n".join(left) + "\n", "\n".join(right) + "\n")
    compare(window, *paths)
    seen = set()
    for width in (1200, 700, 520, 480, 440, 400, 360):
        window.set_default_size(width, HIGH)
        settle(window)
        for _ in range(2):
            do(window, "equal")
            assert window.session
            window.session.go_to(0)
            window.draw()
            settle(window)
            for row in filter(RowWidget.get_mapped, rows(window)):
                assert row.content
                for cell, text in zip(
                    (row.content.left, row.content.right), row.texts, strict=True
                ):
                    if cell.is_note and cell.text.text:
                        seen.add(cell.text.text)
                        layout = text.create_pango_layout(cell.text.text)
                        layout.set_attributes(None)
                        assert layout.get_pixel_size()[0] <= text.get_width()
    assert {"↓ moved from line 10002", "↓ 10002"} <= seen


def test_cursor_and_filter_are_named(window: Window, tmp_path: Path) -> None:
    compare(window, *every_status(tmp_path))
    session = window.session
    assert session
    # As with the mouse or the arrow keys
    for position in (3, 4):
        window.selection.set_selected(position)
        assert session.position == position
        assert describe.row_texts(session.view, position)[0] in window.counters.get_text()
        entry = session.view.table.rows[position].entry
        shown = [
            line.text.strip("\n")
            for line in (session.view.line(entry, file) for file in (0, 1))
            if line
        ]
        assert shown
        assert [t for t in texts(window.lines)[1::2] if t != "no such line"] == shown
    assert describe.row_texts(session.view, 3) != describe.row_texts(session.view, 4)
    do(window, "only-here")
    assert "FILTER only in R" in window.counters.get_text()
    do(window, "only-here")
    assert "FILTER" not in window.counters.get_text()


def test_ignored_text_can_be_hidden(tmp_path: Path) -> None:
    window = new_window(Options(profile="dmesg"))
    compare(window, *written(tmp_path, "[    1.000000] one\n", "[    2.000000] one\n"))
    (row,) = rows(window)
    assert row.texts[0].get_text() == "[    1.000000] one"
    do(window, "short")
    assert [text.get_text() for text in row.texts] == ["« one", "« one"]
    close(window)


def test_a_change_left_of_the_text_is_marked(window: Window, tmp_path: Path) -> None:
    rest = "word " * 20
    compare(window, *written(tmp_path, f"1 {rest}\n{rest}\n", f"2 {rest}\n{rest}\n"))
    do(window, "right")
    for row, is_changed in zip(rows(window), (True, False), strict=True):
        for text in row.texts:
            attributes = text.get_attributes()
            assert (text.get_text() or "").startswith("«")
            assert attributes
            assert ("weight" in attributes.to_string()) == is_changed
    # Other files are shown from the start.
    compare(window, *written(tmp_path, "1\n", "2\n"))
    assert rows(window)[0].texts[0].get_text() == "1"


def test_a_running_search_is_named(tmp_path: Path) -> None:
    window = new_window()
    compare(window, *written(tmp_path, "1\n2\n", "2\n1\n"))
    do(window, "best")
    assert "Searching for the best alignment" in window.message.get_text()
    wait_for(lambda: "Searching" not in window.message.get_text())
    assert "proven optimal" in window.counters.get_text()
    close(window)


def test_leaving_from_the_preview(window: Window, tmp_path: Path) -> None:
    """The preview shows the result, but it is not saved by that."""
    base, target, source, other = written(tmp_path, "1\n2\n", "1\n2\n3\n", "0\n2\n", "x\n")
    merge(window, base, target, source)
    do(window, "take-all", "preview")
    session = window.merge_session
    assert session
    files = [Gio.File.new_for_path(str(path)) for path in (base, other)]
    for leave in (window.close, lambda: window.add_files(files), window.ask_for_merge):
        leave()
        assert "has not been saved" in body(window)
        answer(window, "cancel")
        assert window.get_mapped()
        assert window.session is session
        assert session.is_preview
    do(window, "save")
    answer(window, "save")
    # Now the files of the merge are above their columns again.
    names = [t for t in texts(window.file_bar) if t != "←"]
    assert names == ["Target:", str(target), "Source:", str(source)]
    assert session.view.columns == (1, 2)
    window.close()
    wait_for(lambda: not window.get_mapped())


def test_dropped_files_are_opened(window: Window, tmp_path: Path) -> None:
    paths = written(tmp_path, "1\n", "2\n")
    files = [Gio.File.new_for_path(str(path)) for path in paths]
    controllers = window.observe_controllers()
    drops = [
        controller
        for number in range(controllers.get_n_items())
        if isinstance(controller := controllers.get_item(number), Gtk.DropTarget)
    ]
    (drop,) = drops
    value = Gdk.FileList.new_from_list(files)
    # Not while something is asked about the files that are open.
    do(window, "about")
    assert not drop.emit("drop", value, 0.0, 0.0)
    dialog(window).force_close()
    settle(window)
    assert window.names == []
    assert drop.emit("drop", value, 0.0, 0.0)
    wait_for(shows(window, "comparison"))
    assert window.names == list(map(str, paths))


# --- Files again ----------------------------------------------------------------------------------


class Launcher:
    """Stands for the program that the desktop would start."""

    opened: ClassVar[list[str]] = []
    problem = ""

    def __init__(self, file: Gio.File) -> None:
        self.file = file

    @classmethod
    def new(cls, file: Gio.File) -> "Launcher":
        return cls(file)

    def launch(
        self,
        _parent: None,
        _stop: None,
        finish: Callable[[object, None, object], None],
        session: object,
    ) -> None:
        self.opened.append(self.file.get_path() or "")
        GLib.idle_add(finish, self, None, session)

    def launch_finish(self, _: object) -> bool:
        if self.problem:
            raise GLib.Error(self.problem)
        return True


@pytest.fixture
def launcher(monkeypatch: pytest.MonkeyPatch) -> type[Launcher]:
    monkeypatch.setattr(Launcher, "opened", [])
    monkeypatch.setattr(Gtk, "FileLauncher", Launcher)
    return Launcher


def test_editor_gets_the_right_file(
    window: Window, tmp_path: Path, launcher: type[Launcher], monkeypatch: pytest.MonkeyPatch
) -> None:
    left, right = map(str, written(tmp_path, "1\n2\n", "1\n3\n"))
    compare(window, Path(left), Path(right))
    do(window, "edit-left", "edit-right")
    assert launcher.opened == [left, right]
    # Only an editor that has started is reported.
    assert "press F5" not in window.message.get_text()
    wait_for(lambda: "press F5" in window.message.get_text())
    monkeypatch.setattr(launcher, "problem", "no program")
    do(window, "edit-left")
    wait_for(lambda: "no editor was opened: " in window.message.get_text())


def test_source_of_a_merge_is_not_edited(
    window: Window, tmp_path: Path, launcher: type[Launcher]
) -> None:
    target, source = written(tmp_path, "1\n2\n", "1\n3\n")
    merge(window, target, source)
    do(window, "edit-right")
    assert not launcher.opened
    assert "only the target can be edited" in window.message.get_text()
    # That does not get in the way of reading the files again.
    target.write_text("1\n4\n5\n")
    do(window, "again")
    session = window.session
    assert isinstance(session, MergeSession)
    assert session.target.content == b"1\n4\n5\n"
    do(window, "edit-left")
    assert launcher.opened == [str(target)]


def test_best_alignment_after_every_comparison(tmp_path: Path) -> None:
    """The result of the search appears no matter what started it, and closing ends the search."""
    window = new_window(Options(count=2, limits=Limits(60, 1000)))
    paths = written(tmp_path, "1\n2\n3\n", "1\n3\n2\n", "2\n1\n3\n")
    compare(window, *paths)
    for action in ("again", "exchange", "again"):
        wait_for(lambda: "rank 1 of 2" in window.counters.get_text())
        do(window, action)
        assert "rank 1 of 2" not in window.counters.get_text()
    wait_for(lambda: "rank 1 of 2" in window.counters.get_text())
    do(window, "again")
    session = window.session
    assert isinstance(session, CompareSession)
    assert session.worker
    window.close()
    wait_for(lambda: not window.get_mapped())
    assert session.worker is None


def test_no_answer_to_a_failed_request_replaces_the_comparison(
    window: Window, tmp_path: Path
) -> None:
    compare(window, *written(tmp_path, "1\n", "2\n"))
    session = window.session
    window.open_files([str(tmp_path / "file1"), str(tmp_path / "missing")], 0)
    wait_for(lambda: window.get_visible_dialog() is not None)
    assert window.stack.get_visible_child_name() == "comparison"
    assert window.session is session
    assert window.actions["next-difference"].get_enabled()
    answer(window, "close")
