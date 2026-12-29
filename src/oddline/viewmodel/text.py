"""Make text from files safe and unambiguous to look at.

Logs of a guest are not trustworthy: an escape sequence could change the terminal, an invisible
character could hide a difference. Every text from a file, a file name or an error message goes
through this module before it is shown.
"""

import re
import unicodedata
from bisect import bisect_right
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from enum import IntEnum
from operator import itemgetter

from rich.cells import cell_len

TAB_SIZE = 8
NO_NEWLINE = "<no newline>"
MAX_ACCENTS = 8
"""No script needs more on one character. A limit keeps the time to draw a line independent of its
length and stops accents from covering the lines above."""

_ESCAPED_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp", "Zs"})
_COMBINING = frozenset({"Mn", "Me"})
"""Without Mc: terminals disagree about the width of these vowel signs."""


class Mark(IntEnum):
    """How a character of a line compares with the line that belongs to it, one byte for each."""

    NORMAL = 0
    IGNORED = 1
    """Hidden from the comparison by a rule of the profile."""
    CHANGED = 2


_MARKS = tuple(Mark)


@dataclass(frozen=True, slots=True)
class Piece:
    """The smallest part that is drawn: one character with its first accents, or one stand-in."""

    text: str
    mark: Mark
    index: int
    """The position of the character in the line."""
    stand_in: bool = False
    """The text does not occur in the file but represents a special character. It is ASCII or a
    single symbol, so it may be cut anywhere."""


_CONFUSING = (
    # Without a width, although Unicode treats some of them like accents or letters
    *(0x034F, *range(0x115F, 0x1161), *range(0x17B4, 0x17B6), *range(0x180B, 0x1810), 0x16FE4),
    *(*range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0)),  # variation selectors
    # Blank, but not spaces
    *(0x2800, 0x3164, 0xFFA0, 0x1D159, 0x1DA7F, 0x1DA80),
    # Terminals disagree about their width.
    *range(0x1F1E6, 0x1F200),  # regional indicators, in pairs a flag
    *range(0x1F3FB, 0x1F400),  # skin tones
    *(0x261D, 0x26F9, 0x270C, 0x270D, *range(0x3248, 0x3250), 0x1171E),
    *(0x1F3CB, 0x1F3CC, 0x1F574, 0x1F575, 0x1F590),
    # Wide only since Unicode 16
    *(*range(0x2630, 0x2638), *range(0x268A, 0x2690), *range(0x4DC0, 0x4E00)),
    *(*range(0x1D300, 0x1D357), *range(0x1D360, 0x1D377)),
)
_IS_CONFUSING = frozenset(map(chr, _CONFUSING))
_RIGHT_TO_LEFT = frozenset({"R", "AL", "AN"})
"""Bidirectional classes. Some terminals reverse everything between two such characters in a row of
the screen, also the line numbers and the border between two files."""


def _stand_in(char: str, column: int) -> str | None:
    """Return what to show instead of a character, or None if it can be shown as it is."""
    code = ord(char)
    if " " <= char <= "~":
        return None
    if char == "\t":
        return "→" + " " * (TAB_SIZE - 1 - column % TAB_SIZE)
    if code < 0x20:
        return chr(0x2400 + code)
    if code == 0x7F:
        return "␡"
    if 0xDC80 <= code <= 0xDCFF:
        return f"<{code - 0xDC00:02X}>"
    category = unicodedata.category(char)
    if (
        category in _ESCAPED_CATEGORIES
        or char in _IS_CONFUSING
        or unicodedata.bidirectional(char) in _RIGHT_TO_LEFT
        # Looks like the other character that Unicode treats as the same
        or not unicodedata.is_normalized("NFC", char)
        or (cell_len(char) == 0 and category not in _COMBINING)
    ):
        return f"<U+{code:04X}>"
    return None


def pieces(text: str, marks: Sequence[int], index: int = 0, column: int = 0) -> Iterator[Piece]:
    """Yield what to draw for one line, from a character on that is drawn in this column.

    There is one mark per character. A line feed is only shown if it is a difference, a missing one
    always.
    """
    base: Piece | None = None  # Accents can still follow.
    for position in range(index, len(text)):
        char, mark = text[position], _MARKS[marks[position]]
        if char == "\n" and mark is not Mark.CHANGED:
            continue
        stand_in = _stand_in(char, column)
        if stand_in is None and unicodedata.category(char) in _COMBINING:
            if (
                base is not None
                and len(base.text) <= MAX_ACCENTS
                # Otherwise the same letter with its accent exists as one character.
                and unicodedata.is_normalized("NFC", base.text + char)
            ):
                both = Mark.CHANGED if Mark.CHANGED in {base.mark, mark} else base.mark
                base = Piece(base.text + char, both, base.index)
                continue
            stand_in = f"<U+{ord(char):04X}>"
        if base is not None:
            yield base
            base = None
        if stand_in is None:
            base = Piece(char, mark, position)
            column += cell_len(char)
        else:
            yield Piece(stand_in, mark, position, stand_in=True)
            column += cell_len(stand_in)
    if base is not None:
        yield base
    if not text.endswith("\n"):
        yield Piece(NO_NEWLINE, Mark.NORMAL, len(text), stand_in=True)


class Line:
    """A line that can be drawn from any column on without going through all of it each time."""

    STEP = 1000

    def __init__(self, text: str, marks: bytes) -> None:
        self.text = text
        self.marks = marks
        body = text.removesuffix("\n")
        self._plain_width = len(body) if body.isascii() and body.isprintable() else None
        """Set if every character is drawn as it is and takes one column."""
        self._places = [(0, 0)]
        """Column and position of the first and of every further STEP-th piece, as far as needed."""
        self._more_places = self._find_places()

    def _find_places(self) -> Iterator[tuple[int, int]]:
        column = 0
        for number, piece in enumerate(self.pieces()):
            if number and number % self.STEP == 0:
                yield column, piece.index
            column += cell_len(piece.text)

    def _last_place(self, limit: int, key: int) -> tuple[int, int]:
        """Return the last place whose column (key 0) or position (key 1) is not above a limit."""
        # Every piece has at least one column and one character.
        while limit >= self._places[-1][key] + self.STEP:
            place = next(self._more_places, None)
            if place is None:
                break
            self._places.append(place)
        return self._places[bisect_right(self._places, limit, key=itemgetter(key)) - 1]

    def pieces(self) -> Iterator[Piece]:
        return pieces(self.text, self.marks)

    def pieces_near(self, column: int) -> tuple[int, Iterator[Piece]]:
        """Return the pieces that begin at this column or shortly before it, and their column."""
        if self._plain_width is not None:
            first = column = min(column, self._plain_width)
        else:
            column, first = self._last_place(column, 0)
        return column, pieces(self.text, self.marks, first, column)

    def ignored_columns(self) -> int:
        """Return the width of the ignored text at the start, usually a timestamp.

        One column less, because the sign for cut off text takes the last one, usually a space.
        """
        ignored = len(self.marks) - len(self.marks.lstrip(bytes([Mark.IGNORED])))
        return max(0, self.column_of(ignored) - 1)

    def column_of(self, position: int) -> int:
        """Return the column where a character is drawn."""
        if self._plain_width is not None:
            return min(position, self._plain_width)
        column, first = self._last_place(position, 1)
        for piece in pieces(self.text, self.marks, first, column):
            if piece.index + (not piece.stand_in) * (len(piece.text) - 1) >= position:
                break
            column += cell_len(piece.text)
        return column


def safe(text: str) -> str:
    """Return a file name or message as one safe line."""
    # Only a line feed that counts as a change is shown.
    marks = bytes([Mark.CHANGED]) * len(text) + bytes([Mark.NORMAL])
    return "".join(piece.text for piece in pieces(text + "\n", marks))


def first_line(text: str) -> str:
    """Return one line of pasted text as it can be found."""
    # Many terminals send the end of a line as a carriage return.
    return searchable(re.split(r"[\r\n]", text.lstrip("\r\n"), maxsplit=1)[0])


def searchable(text: str) -> str:
    """Spell out each invisible character as on the screen, except that a tab is one space."""
    text = text.replace("\t", " ")
    if text.isprintable():
        return text
    return "".join(char if char.isprintable() else safe(char) for char in text)
