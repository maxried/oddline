"""The list of rows: both columns are parts of one widget, so they cannot drift apart."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from gi.repository import Adw, Gio, GObject, Gtk, Pango
from rich.cells import cell_len

from oddline.engine.model import Status
from oddline.viewmodel import describe
from oddline.viewmodel.merge import Merge
from oddline.viewmodel.session import Session
from oddline.viewmodel.text import Line, Mark
from oddline.viewmodel.view import HiddenRows

DRAWN = 600
"""Columns of a line that are given to GTK as long as the width of the window is not known."""
CUT_LEFT, CUT_RIGHT = "«", "»"
CHANGED = 0xE000, 0x8A00, 0x0000
MAX = 0xFFFF
"""The largest part of a color of Pango."""
PALE_ALPHA = MAX * 3 // 4
"""How strong ignored text is drawn."""
STAND_IN = {False: "#0a2a66", True: "#eaf3ff"}
"""A color that can be read on every color of a row, in the light style and in the dark one."""


def exact() -> Pango.AttrList:
    """Return attributes without hyphens that are not in the text, at the end of long lines."""
    result = Pango.AttrList()
    result.insert(Pango.attr_insert_hyphens_new(False))
    return result


@dataclass(frozen=True, slots=True)
class StyledText:
    """Text with the places that look different, given in bytes of UTF-8 as Pango counts."""

    text: str = ""
    changed: tuple[range, ...] = ()
    ignored: tuple[range, ...] = ()
    stand_ins: tuple[range, ...] = ()

    def attributes(self) -> Pango.AttrList:
        result = exact()

        def add(places: tuple[range, ...], *attributes: Callable[[], Pango.Attribute]) -> None:
            for place in places:
                for new in attributes:
                    attribute = new()
                    attribute.start_index, attribute.end_index = place.start, place.stop
                    result.insert(attribute)

        stand_in = Pango.Color()
        stand_in.parse(STAND_IN[is_dark()])

        # The marks never use only a color: a change is also bold, a stand-in has a double line.
        add(
            self.changed,
            lambda: Pango.attr_background_new(*CHANGED),
            lambda: Pango.attr_background_alpha_new(MAX * 2 // 5),
            lambda: Pango.attr_weight_new(Pango.Weight.BOLD),
        )
        add(
            self.stand_ins,
            lambda: Pango.attr_foreground_new(stand_in.red, stand_in.green, stand_in.blue),
            # The color of normal text is not quite opaque, and that would stay.
            lambda: Pango.attr_foreground_alpha_new(MAX),
            lambda: Pango.attr_style_new(Pango.Style.ITALIC),
            # Some signs, such as an arrow, look the same in italics.
            lambda: Pango.attr_underline_new(Pango.Underline.DOUBLE),
        )
        add(self.ignored, lambda: Pango.attr_foreground_alpha_new(PALE_ALPHA))
        return result


def is_dark() -> bool:
    return Adw.StyleManager.get_default().get_dark()


def styled(line: Line, start: int, columns: int) -> StyledText:
    """Return a line from a column on, with signs where text is cut off."""
    text: list[str] = []
    places: dict[Mark | None, list[range]] = {Mark.CHANGED: [], Mark.IGNORED: [], None: []}
    size = 0

    def add(part: str, *kinds: Mark | None) -> None:
        nonlocal size
        length = len(part.encode())
        for kind in kinds:
            runs = places.get(kind)
            if runs is None:
                continue
            if runs and runs[-1].stop == size:
                runs[-1] = range(runs[-1].start, size + length)
            else:
                runs.append(range(size, size + length))
        text.append(part)
        size += length

    column, following = line.pieces_near(start)
    if start and next(line.pieces(), None):
        first = line.pieces_near(start)[1]
        hidden = next(first, None)
        end = hidden.index if hidden else len(line.marks)
        is_change = line.marks.find(Mark.CHANGED, 0, end) >= 0
        add(CUT_LEFT, Mark.CHANGED if is_change else Mark.IGNORED)
    end = start + columns - len(text)
    for piece in following:
        if column + cell_len(piece.text) > end:
            is_change = line.marks.find(Mark.CHANGED, piece.index) >= 0
            add(CUT_RIGHT, Mark.CHANGED if is_change else Mark.IGNORED)
            break
        if column >= start:
            add(piece.text, piece.mark, *([None] if piece.stand_in else []))
        column += cell_len(piece.text)
    return StyledText(
        "".join(text),
        tuple(places[Mark.CHANGED]),
        tuple(places[Mark.IGNORED]),
        tuple(places[None]),
    )


@dataclass(frozen=True, slots=True)
class Cell:
    """One file in one row."""

    number: int | None
    text: StyledText
    status: Status | None
    is_note: bool
    """Whether the text comes from the program and not from the file."""


@dataclass(frozen=True, slots=True)
class RowContent:
    left: Cell
    right: Cell
    signs: str
    label: str
    """The status in words."""

    def spoken(self) -> str:
        """Return the row as a screen reader reads it."""
        lines = [
            f"{cell.number or ''} {cell.text.text}".strip() for cell in (self.left, self.right)
        ]
        return "; ".join([self.label, *filter(None, lines)])


def row_content(
    session: Session, position: int, shift: int, merge: Merge | None, columns: int
) -> RowContent:
    """Return everything that is visible in one row of the list."""
    view = session.view
    item = view.visible[position]

    def note(texts: Iterable[str], status: Status | None) -> Cell:
        return Cell(None, StyledText(describe.longest(texts, columns)), status, is_note=True)

    if isinstance(item, HiddenRows):
        left, right = (note(describe.hidden_notes(view, item, file), None) for file in view.columns)
        return RowContent(left, right, "", "hidden lines")
    row = view.table.rows[item]

    def cell(file: int) -> Cell:
        status = describe.color_status(view, item, file)
        line = view.line(row.entry, file)
        number = row.numbers[file]
        if number is None or line is None:
            return note(describe.empty_notes(view, item, file), status)
        start = shift + (line.ignored_columns() if session.is_short else 0)
        return Cell(number, styled(line, start, columns), status, is_note=False)

    statuses = {view.table.status(item, file) for file in describe.compared_files(view)}
    names = [status.value.replace("_", " and ") for status in Status if status in statuses]
    return RowContent(
        cell(view.columns[0]),
        cell(view.columns[1]),
        describe.signs(view, item, merge),
        ", ".join(names) or "no line of these files",
    )


class RowItem(GObject.Object):
    """The list only needs to know which row it is; the content is made when it becomes visible."""

    def __init__(self, position: int) -> None:
        super().__init__()
        self.position = position


if TYPE_CHECKING:
    # Only the type stubs know what is in a list.
    Items = Gio.ListModel["RowItem"]
else:
    Items = Gio.ListModel


class RowList(GObject.Object, Items):
    """A list of as many rows as the view has, without an object for each."""

    __gtype_name__ = "OddlineRowList"

    def __init__(self) -> None:
        super().__init__()
        self.count = 0

    def do_get_item_type(self) -> type[RowItem]:
        return RowItem

    def do_get_n_items(self) -> int:
        return self.count

    def do_get_item(self, position: int) -> RowItem | None:
        return RowItem(position) if position < self.count else None

    def resize(self, count: int) -> None:
        """Add or remove rows at the end. An item only knows its position, so the others stay.

        GTK would look at every new item to find the selected one again.
        """
        before, self.count = self.count, count
        same = min(before, count)
        self.items_changed(same, before - same, count - same)


class RowWidget(Gtk.Box):
    """Number, text, signs, number, text."""

    def __init__(self) -> None:
        super().__init__(spacing=6)
        self.numbers = [Gtk.Label(xalign=1, css_classes=["number"]) for _ in range(2)]
        self.texts = [
            Gtk.Inscription(
                hexpand=True,
                text_overflow=Gtk.InscriptionOverflow.ELLIPSIZE_END,
                min_chars=4,
                nat_chars=4,
                min_lines=1,
                nat_lines=1,
                xalign=0,
            )
            for _ in range(2)
        ]
        self.signs = Gtk.Label(xalign=0, css_classes=["signs"])
        for widget in (
            self.numbers[0],
            self.texts[0],
            self.signs,
            self.numbers[1],
            self.texts[1],
        ):
            self.append(widget)
        self.content: RowContent | None = None

    def columns(self) -> int:
        """Return how many characters have room, also for the sign for cut off text."""
        text = self.texts[0]
        width = text.get_pango_context().get_metrics(None).get_approximate_digit_width()
        return text.get_width() * Pango.SCALE // width - 1

    def show_content(self, content: RowContent, digits: int, sign_width: int) -> None:
        self.content = content
        cells = content.left, content.right
        for cell, number, text in zip(cells, self.numbers, self.texts, strict=True):
            number.set_width_chars(digits)
            number.set_text("" if cell.number is None else str(cell.number))
            text.set_text(cell.text.text)
            text.set_attributes(cell.text.attributes())
            classes = [cell.status.value] if cell.status else []
            text.set_css_classes([*classes, "note"] if cell.is_note else classes)
        self.signs.set_width_chars(sign_width)
        self.signs.set_text(content.signs)
        self.signs.set_tooltip_text(content.label)
