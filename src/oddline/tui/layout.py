"""Turn rows of the view model into styled text of an exact width."""

import itertools
import string
from collections.abc import Iterable, Iterator, Sequence
from functools import cache

from rich.cells import cell_len
from rich.segment import Segment
from rich.style import Style

from oddline.engine.merge import Choice
from oddline.engine.model import Status
from oddline.viewmodel.describe import (
    CHOICE_SIGNS,
    ONE_SIGN,
    PRESET,
    color_status,
    compared_files,
    current_files,
    empty_notes,
    filter_text,
    hidden_notes,
    labels,
    longest,
    missing_counts,
    row_texts,
    status_counts,
)
from oddline.viewmodel.merge import Merge
from oddline.viewmodel.ranking import short_notes
from oddline.viewmodel.table import SYMBOLS
from oddline.viewmodel.text import Line, Mark, Piece, pieces, safe
from oddline.viewmodel.view import HiddenRows, View

CUT_LEFT, CUT_RIGHT = "«", "»"
SYMBOL_WIDTH = 2
HINT = "?: help   n: next difference   U M: hide equal lines"

STATUS_STYLES = {
    Status.EQUAL: Style(),
    Status.MASKED: Style(),
    Status.MOVED: Style(color="bright_cyan"),
    Status.CHANGED: Style(color="bright_yellow"),
    # Textual shows bright_magenta like bright_red.
    Status.MOVED_CHANGED: Style(color="orchid1"),
    Status.ADDED: Style(color="bright_green"),
    Status.REMOVED: Style(color="bright_red"),
}
MARK_STYLES = {
    Mark.NORMAL: Style(),
    Mark.IGNORED: Style(dim=True),
    Mark.CHANGED: Style(bold=True, reverse=True),
}
CHOICES = {
    Choice.TAKE: Segment(CHOICE_SIGNS[Choice.TAKE], Style.parse("bold reverse bright_green")),
    Choice.KEEP: Segment(CHOICE_SIGNS[Choice.KEEP], Style.parse("bold reverse")),
    Choice.UNDECIDED: Segment(CHOICE_SIGNS[Choice.UNDECIDED], Style.parse("bold bright_yellow")),
}
"""What stands between the columns next to the lines of a block."""
BAR = Segment("│", Style(dim=True))
UNCERTAIN = Segment("?", Style(bold=True, color="bright_yellow"))
"""Stands instead of the bar next to lines that could belong to others just as well."""
STAND_IN = Style(italic=True, color="bright_blue")
QUIET = Style(dim=True)
CURSOR = Style(bold=True, reverse=True)


@cache  # Only few combinations exist, but every character on the screen asks for one.
def _style(base: Style, mark: Mark, stand_in: bool) -> Style:
    return base + MARK_STYLES[mark] + (STAND_IN if stand_in else Style())


def _parts(line: Iterable[Piece], base: Style) -> Iterator[tuple[str, int, Style]]:
    """Yield the smallest parts that may be separated, with their width."""
    for piece in line:
        style = _style(base, piece.mark, piece.stand_in)
        if piece.stand_in:
            yield from ((char, cell_len(char), style) for char in piece.text)
        else:
            yield piece.text, cell_len(piece.text), style


def _cut(changes: bool) -> Style:
    """Return the style of a sign for cut off text, which tells whether it contains changes."""
    return CURSOR if changes else QUIET


def clipped(line: Line, start: int, width: int, base: Style) -> list[Segment]:
    """Return exactly the columns from start to start + width; signs show what is cut off."""
    end = start + width
    column, following = line.pieces_near(start)
    shown: list[tuple[str, int, Style, Piece]] = []
    cut_off: Piece | None = None
    for piece in following:
        for text, size, style in _parts([piece], base):
            if column + size > end:
                cut_off = piece
            elif column >= start:
                shown.append((text, size, style, piece))
            elif column + size > start:  # Half of a wide character
                rest = column + size - start
                shown.append((" " * rest, rest, style, piece))
            column += size
        if cut_off:
            break

    def has_changes(first: int, last: int) -> bool:
        return line.marks.find(Mark.CHANGED, first, last) >= 0

    segments: list[tuple[str, Style]] = []
    if start and next(line.pieces(), None):
        replaced = shown[:1]
        size = replaced[0][1] if replaced else 1
        last = replaced[0][3].index if replaced else len(line.marks)
        changes = has_changes(0, last) or any(p.mark is Mark.CHANGED for *_, p in replaced)
        segments.append((CUT_LEFT + " " * (size - 1), _cut(changes)))
        used = size
        del shown[:1]
    else:
        used = 0
    used += sum(size for _, size, *_ in shown)
    behind = []
    if cut_off:
        while used > width - 1 and shown:
            _, size, _, cut_off = shown.pop()
            used -= size
        behind = [
            (" " * (width - 1 - used), base),
            (CUT_RIGHT, _cut(has_changes(cut_off.index, len(line.marks)))),
        ]
        used = width
    segments += [(text, style) for text, _, style, _ in shown] + behind
    return [
        *Segment.simplify(Segment(text, style) for text, style in segments),
        Segment(" " * (width - used)),
    ]


def wrapped(line: Iterable[Piece], width: int, base: Style) -> list[list[Segment]]:
    """Return the complete line, broken where the width ends."""
    result: list[list[Segment]] = [[]]
    used = 0
    for text, size, style in _parts(line, base):
        if used + size > width:
            result.append([])
            used = 0
        result[-1].append(Segment(text, style))
        used += size
    return [list(Segment.simplify(segments)) for segments in result]


def number_width(view: View) -> int:
    return len(str(max(len(file.lines) for file in view.comparison.files)))


def _middle_width(view: View, merge: Merge | None) -> int:
    """Return the width of what stands between the two columns."""
    files = len(view.comparison.files)
    return 1 + SYMBOL_WIDTH if files == 2 else 1 + bool(merge) + files + 1


def _middle(view: View, item: int | HiddenRows, merge: Merge | None) -> list[Segment]:
    """Return the decision, if there is one, and the status of each file."""
    files = range(len(view.comparison.files))
    block = merge.block_of_row[item] if merge and isinstance(item, int) else None
    decision = merge.decisions[block] if merge and block is not None else None
    is_uncertain = isinstance(item, int) and view.table.uncertain[item]
    result = [CHOICES[decision.choice] if decision else UNCERTAIN if is_uncertain else BAR]
    if len(files) == 2:
        status = view.table.status(item, compared_files(view)[0]) if isinstance(item, int) else None
        symbol = SYMBOLS[status] if status else ""
        return [*result, Segment(symbol.ljust(SYMBOL_WIDTH), _status_style(status, bold=True))]
    if merge:
        result.append(Segment(PRESET if decision and decision.is_preset else " "))
    for file in files:
        status = view.table.status(item, file) if isinstance(item, int) else None
        if file == view.comparison.reference:
            has_line = isinstance(item, int) and view.table.rows[item].numbers[file]
            result.append(Segment("R" if has_line else " ", QUIET))
        else:
            is_shown = file in view.columns
            result.append(
                Segment(ONE_SIGN[status] if status else " ", _status_style(status, bold=is_shown))
            )
    return [*result, BAR]


def _status_style(status: Status | None, *, bold: bool) -> Style:
    return (STATUS_STYLES[status] if status else Style()) + Style(bold=bold)


def text_widths(view: View, width: int, merge: Merge | None) -> tuple[int, int]:
    """Divide the width that is left for text between the two columns."""
    fixed = 1 + _middle_width(view, merge) + 2 * (number_width(view) + 1)
    each, rest = divmod(max(0, width - fixed), 2)
    return max(1, each + rest), max(1, each)


def _cell(
    view: View, index: int, file: int, width: int, start: int, is_short: bool, base: Style
) -> list[Segment]:
    """Return line number and text of one file in one row."""
    row = view.table.rows[index]
    digits = number_width(view)
    number = row.numbers[file]
    line = view.line(row.entry, file)
    if number is not None and line:
        if is_short:
            start += line.ignored_columns()
        return [Segment(f"{number:>{digits}} ", QUIET), *clipped(line, start, width, base)]
    note = longest(empty_notes(view, index, file), width)
    return [Segment(" " * (digits + 1)), Segment(note.ljust(width), QUIET)]


def row_segments(
    view: View,
    position: int,
    width: int,
    start: int,
    is_short: bool,
    cursor: bool,
    merge: Merge | None,
) -> list[Segment]:
    """Return one line of the screen.

    start is the first column of the text that is shown, is_short leaves out ignored text in front.
    """
    item = view.visible[position]
    digits = number_width(view)
    result = [Segment("▶" if cursor else " ", CURSOR if cursor else Style())]
    for column, text_width in enumerate(text_widths(view, width, merge)):
        file = view.columns[column]
        if column:
            result += _middle(view, item, merge)
        if isinstance(item, HiddenRows):
            notes = hidden_notes(view, item, file)
            room = digits + 1 + text_width
            result.append(Segment(longest(notes, room).ljust(room), QUIET))
        else:
            base = _status_style(color_status(view, item, file), bold=False)
            result += _cell(view, item, file, text_width, start, is_short, base)
    return result


def _end(name: str, width: int) -> str:
    while cell_len(name) > width:
        name = name[1:]
    return name


def _visible_name(view: View, file: int, room: int) -> str:
    """Return a name that fits, cut at its start, because the end of a path says more.

    If another name has the same end, the common end is cut instead.
    """
    name, *others = dict.fromkeys(
        safe(view.comparison.files[f].name) for f in (file, *range(len(view.comparison.files)))
    )
    if cell_len(name) <= room:
        return name
    for other in others:
        if _end(other, room - 1) == _end(name, room - 1):
            pairs = zip(reversed(name), reversed(other), strict=False)
            same = sum(1 for _ in itertools.takewhile(lambda pair: pair[0] == pair[1], pairs))
            name = name[: len(name) - same + 1] + CUT_RIGHT
    if cell_len(name) <= room:
        return name
    return CUT_LEFT + _end(name, room - 1)


def header_segments(view: View, width: int, active: int, merge: Merge | None) -> list[Segment]:
    """Return the file names above their columns; the active one is what the editor opens."""
    result = [Segment(" ")]
    has_labels = len(view.comparison.files) > 2
    for column, text_width in enumerate(text_widths(view, width, merge)):
        file = view.columns[column]
        if column:
            middle = labels(view).rjust(_middle_width(view, merge) - 2) if has_labels else "  "
            result += [BAR, Segment(middle, Style(bold=True)), *([BAR] if has_labels else [])]
        room = number_width(view) + 1 + text_width
        label = f"{labels(view)[file]}: " if has_labels else ""
        marker = ("▸" if file == active else " ") + label
        name = marker + _visible_name(view, file, room - len(marker))
        style = Style(bold=True, underline=file == active)
        result.append(Segment(name + " " * (room - cell_len(name)), style))
    return result


def _plain(text: str) -> Iterator[Piece]:
    """Return a text of the program itself or a safe one as pieces."""
    return pieces(text + "\n", bytes([Mark.NORMAL]) * (len(text) + 1))


def complete_row(view: View, index: int, width: int) -> list[list[Segment]]:
    """Return all lines that belong together in full length, including the ones of other rows."""
    result: list[list[Segment]] = []
    entry = view.table.rows[index].entry
    for file, slot in enumerate(entry.slots):
        source = view.comparison.files[file]
        place = f"line {slot.number}" if slot else "no such line"
        title = f"{safe(source.name)}, {place}"
        result += wrapped(_plain(title), width, Style(bold=True))
        if line := view.line(entry, file):
            result += wrapped(line.pieces(), width, Style())
        result.append([])
    if uncertain := view.table.uncertain[index]:
        result += paragraphs("Not in all alignments of best value are these together:", width)
    for match in uncertain:
        places = [
            f"line {line + 1} of {safe(view.comparison.files[file].name)}"
            for file, line in (match[:2], match[2:])
        ]
        result += paragraphs("  " + " and ".join(places), width)
    return result


def current_row(view: View, position: int, width: int, start: int) -> list[list[Segment]]:
    """Return one line per file with the text at the cursor in the full width of the screen.

    If the first change would be cut off, the text starts shortly before it.
    """
    files = current_files(view)
    item = view.visible[position] if view.visible else None
    if item is None or isinstance(item, HiddenRows):
        return [[] for _ in files]
    entry = view.table.rows[item].entry
    digits = number_width(view)
    room = max(1, width - digits - 4)
    lines = [(file, entry.slots[file], view.line(entry, file)) for file in files]
    changes = [
        line.column_of(first)
        for *_, line in lines
        if line and (first := line.marks.find(Mark.CHANGED)) >= 0
    ]
    # If the text does not start at the beginning, the first column shows the sign for that.
    if changes and not start + (start > 0) <= min(changes) < start + room - room // 4:
        start = max(0, min(changes) - room // 4)
    return [
        [
            Segment(f"{labels(view)[file]} ", Style(bold=True)),
            Segment(f"{slot.number if slot else '':>{digits}} ", QUIET),
            *(clipped(line, start, room, Style()) if line else [Segment("no such line", QUIET)]),
        ]
        for file, slot, line in lines
    ]


def paragraphs(text: str, width: int) -> list[list[Segment]]:
    """Return text of the program itself, broken where the width ends."""
    result = []
    for line in text.splitlines():
        result += wrapped(_plain(line), width, Style())
    return result


def _fitted(items: Iterable[str], width: int) -> list[str] | None:
    """Distribute items over two lines, or return None if they do not fit."""
    lines = [""]
    for item in items:
        if lines[-1] and cell_len(lines[-1]) + 3 + cell_len(item) > width:
            lines.append("")
        lines[-1] += f"{'   ' if lines[-1] else ' '}{item}"
    if len(lines) > 2 or any(cell_len(line) > width for line in lines):
        return None
    return [*lines, ""][:2]


def best_fitting(texts: Sequence[str], width: int) -> str:
    """Return the first text that fits, or the beginning of the last one."""
    return next((text for text in texts if cell_len(text) <= width), _shortened(texts[-1], width))


def _shortened(text: str, width: int) -> str:
    """Cut the end of a text with a sign if it is too long."""
    if cell_len(text) <= width:
        return text
    while cell_len(text) >= width and text:
        rest = text[-1]
        text = text[:-1]
        if rest.isdigit():
            # A part of a number would be a wrong one.
            text = text.rstrip(string.digits)
    return text + CUT_RIGHT


SEARCHING = "SEARCHING for the best alignment, B: stop   ", "SEARCHING, B: stop   ", "SEARCHING   "


def status_texts(
    view: View,
    position: int,
    width: int,
    note: str,
    message: str,
    hint: str = HINT,
    *,
    is_searching: bool = False,
) -> tuple[str, str, str]:
    """Return the lines of the status bar. Numbers are never cut."""
    limited = view.comparison.limited
    brief = [f"!! {limited} limited"] if limited else []
    # What may be missing on the screen comes before what is there.
    first = missing_counts(view)
    name = safe(view.comparison.profile.name)
    profiles = [f"profile {_shortened(name, room)}" for room in (cell_len(name), 24, 12, 6)]
    short = status_counts(view, with_names=False)
    attempts = [
        [profiles[0], *status_counts(view, with_names=True), *first],
        *([*first, *short, profile] for profile in profiles),
        *([first[0], profile, *first[1:], CUT_RIGHT] for profile in profiles),
        *([first[0], profile, *brief, CUT_RIGHT] for profile in profiles),
        [*first, CUT_RIGHT],
        [first[0], CUT_RIGHT],
    ]
    fitting = (lines for items in attempts if (lines := _fitted(items, width)))
    one, two = next(fitting, [CUT_RIGHT, CUT_RIGHT])
    only = f"{text}   " if (text := filter_text(view)) else ""
    ranks = [f"{text}   " for text in short_notes(view.comparison)] or [""]
    places = [*(f"{text}   " for text in row_texts(view, position)), ""]
    searches = SEARCHING if is_searching else [""]
    # A message is gone after the next key, so it is more important than the rank.
    lasts = [
        f" {place}{rank}{only}{note}{search}{message}"
        for rank in ([*ranks, ""] if message else ranks)
        for search in searches
        for place in places
    ]
    # Without a message one place is left for the sign that the hint is cut.
    room = width if message else width - 1
    fitting_lasts = (last for last in lasts if cell_len(last.rstrip()) <= room)
    last = next(fitting_lasts, f" {only}{note}{searches[-1]}{message or ranks[-1]}")
    return one, two, _shortened(last if message else last + hint, width)
