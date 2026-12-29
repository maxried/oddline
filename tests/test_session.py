"""What the terminal and the window share: the cursor, and what of a group is on the screen."""

from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from oddline.engine.load import comparing, merging
from oddline.engine.profiles import AUTO
from oddline.viewmodel.session import MergeSession, Session
from oddline.viewmodel.table import Table
from oddline.viewmodel.text import first_line
from oddline.viewmodel.view import View
from tests.quality import compared


def session_of(left: bytes, right: bytes) -> Session:
    view = View(Table.of(compared(left, right)))
    return Session(view, lambda _: view.comparison)


@given(
    st.lists(st.booleans(), min_size=1, max_size=12),
    st.integers(0, 11),
    st.integers(0, 12),
    st.integers(0, 12),
)
def test_rest_of_a_group(is_different: list[bool], position: int, start: int, size: int) -> None:
    """The parts above and below the screen are exactly the rows of the group that are not on it."""
    lines = [b"common line %d\n" % number for number in range(len(is_different))]
    right = [line for line, is_odd in zip(lines, is_different, strict=True) if not is_odd]
    session = session_of(b"".join(lines), b"".join(right))
    position %= len(lines)
    session.position = position
    session.on_screen = range(min(start, len(lines)), min(start + size, len(lines)))
    group = {position} if is_different[position] else set()
    for step in (-1, 1):
        place = position + step
        while group and 0 <= place < len(lines) and is_different[place]:
            group.add(place)
            place += step
    above, below = session.rest_of_group()
    assert set(above) == {place for place in group if place < session.on_screen.start}
    assert set(below) == {
        place
        for place in group
        if place >= session.on_screen.stop and place >= session.on_screen.start
    }


def test_next_difference_from_a_line_that_is_equal() -> None:
    session = session_of(b"1\n2\n3\n4\n5\nodd\n", b"1\n2\n3\n4\n5\n")
    # The cursor is off the screen, as after scrolling with the mouse.
    session.on_screen = range(2, 4)
    assert session.rest_of_group_text() == ""
    session.difference(forward=True)
    assert session.position == 5


def test_only_the_first_pasted_line_is_searched() -> None:
    assert first_line("\r\n\tone\x1b\r\ntwo") == first_line("\tone\x1b")
    line = "key\tvalue \x1b[31m"
    session = session_of(f"{line}\n".encode(), b"other\n")
    session.search(first_line(f"{line}\nnext"))
    assert len(session.matches) == 1
    assert first_line("") == ""


def test_exchange_stays_at_the_line(tmp_path: Path) -> None:
    paths = [tmp_path / name for name in ("one", "two")]
    paths[0].write_text("1\n2\n3\n4\n5\n")
    paths[1].write_text("new\n1\n2\n3\n4\n5\n")
    load = comparing([str(path) for path in paths], AUTO, {}, is_search=False)
    session = Session(View(Table.of(load(0))), load)
    session.go_to(4)
    session.exchange()
    row = session.view.table.rows[session.position]
    assert session.view.columns == (1, 0)
    assert row.numbers == (4, 5)


def test_preview_keeps_the_decisions_unsaved(tmp_path: Path) -> None:
    paths = [tmp_path / name for name in ("base", "target", "source")]
    for path, content in zip(paths, ("1\n2\n", "1\n2\n3\n", "0\n2\n"), strict=True):
        path.write_text(content)
    base, target, source = map(str, paths)
    load = merging(target, source, base, {})
    session = MergeSession(lambda: load(None))
    unsaved = []
    for action in (session.take_all, session.start_preview, session.save):
        action()
        unsaved.append(session.is_unsaved)
    assert unsaved == [True, True, False]
    assert not session.is_preview
    assert session.view.columns == (1, 2)
    assert paths[1].read_text() == "0\n2\n"
