"""No text from a file can reach the terminal unfiltered, and every width is exact."""

import sys
import unicodedata
from importlib import import_module

import pytest
from hypothesis import given
from hypothesis import strategies as st
from rich.cells import cell_len
from rich.segment import Segment
from rich.style import Style

from oddline.engine.read import decode
from oddline.tui.layout import clipped, wrapped
from oddline.viewmodel.text import NO_NEWLINE, Line, Mark, pieces, safe


def drawn(raw: bytes) -> str:
    text = decode(raw)
    return "".join(piece.text for piece in pieces(text, normal(text)))


def normal(text: str) -> bytes:
    return bytes([Mark.NORMAL]) * len(text)


# Default_Ignorable_Code_Point of Unicode without unassigned ones, and blanks that are not spaces
INVISIBLE = [
    *(0x00AD, 0x034F, 0x061C, 0x115F, 0x1160, 0x17B4, 0x17B5, *range(0x180B, 0x1810)),
    *(*range(0x200B, 0x2010), *range(0x202A, 0x202F), *range(0x2060, 0x2070), 0x3164),
    *(*range(0xFE00, 0xFE10), 0xFEFF, 0xFFA0, *range(0x1BCA0, 0x1BCA4), *range(0x1D173, 0x1D17B)),
    *(0xE0001, *range(0xE0020, 0xE0080), *range(0xE0100, 0xE01F0)),
    *(0x2800, 0x1D159, 0x1DA7F, 0x1DA80, 0x16FE4),
]


@pytest.mark.parametrize("code", INVISIBLE, ids=hex)
def test_invisible_characters_are_spelled_out(code: int) -> None:
    """Also after a letter, where Unicode treats some of them as accents."""
    assert drawn(f"x{chr(code)}y\n".encode()) == f"x<U+{code:04X}>y"


def is_harmless(text: str) -> bool:
    """Only spaces and visible characters, accents only on top of another character."""
    return not any(
        ord(char) in INVISIBLE
        or unicodedata.category(char) in {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}
        or (unicodedata.category(char) == "Zs" and char != " ")
        for char in text
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b"plain text\n", "plain text"),
        (b"\x1b[31mred\x1b[0m\n", "␛[31mred␛[0m"),
        (b"\x1b]0;title\x07\n", "␛]0;title␇"),
        ("\x9b31m\n".encode(), "<U+009B>31m"),
        (b"\x9b31m\n", "<9B>31m"),
        (b"a\tb\t\tc\n", "a→      b→      →       c"),
        (b"1234567\tx\n", "1234567→x"),
        ("日本\tx\n".encode(), "日本→   x"),
        (b"windows\r\n", "windows␍"),
        (b"no end", "no end" + NO_NEWLINE),
        (b"\x7f\x00\n", "␡␀"),
        ("a\u202eb\u200bc\u00a0d\n".encode(), "a<U+202E>b<U+200B>c<U+00A0>d"),
        ("x\u0301 \u0301x\n".encode(), "x\u0301 \u0301x"),
        # The same as one character, and characters that are the same as another one
        ("e\u0301x e\u0323\u0302\n".encode(), "e<U+0301>x e<U+0323><U+0302>"),
        ("\u212b\u2126\n".encode(), "<U+212B><U+2126>"),
        ("नमस्ते हिन्दी\n".encode(), "नमस्ते ह<U+093F>न्द<U+0940>"),
        ("✌ 🕴\n".encode(), "<U+270C> <U+1F574>"),
        ("\u0301x\n".encode(), "<U+0301>x"),
        (b"\xff\xcc\x81\n", "<FF><U+0301>"),
        ("❤\ufe0f 🇩🇪 👍🏽\n".encode(), "❤<U+FE0F> <U+1F1E9><U+1F1EA> 👍<U+1F3FD>"),
        ("a\u2028b\n".encode(), "a<U+2028>b"),
    ],
)
def test_special_characters_are_visible(raw: bytes, expected: str) -> None:
    assert drawn(raw) == expected


@given(st.binary(max_size=60))
def test_no_bytes_give_harmful_text(raw: bytes) -> None:
    assert is_harmless(drawn(raw.replace(b"\n", b"")))


@given(st.text(st.characters(exclude_categories=[]), max_size=40))
def test_no_text_gives_harmful_text(text: str) -> None:
    assert is_harmless(safe(text))


@given(st.text(max_size=40), st.text(max_size=40))
def test_different_lines_never_look_the_same_unless_spelled_out(left: str, right: str) -> None:
    """A stand-in is told apart by its style, so compare text together with that information."""

    def look(text: str) -> list[tuple[str, bool]]:
        found = pieces(text + "\n", bytes([Mark.CHANGED]) * (len(text) + 1))
        # The line feed at the end is a stand-in here.
        return [(char, piece.stand_in) for piece in found for char in piece.text]

    if left != right:
        assert look(left) != look(right)


@given(st.text(st.sampled_from("ae\u0301\u0302\u0323éâạ\u212b"), max_size=8))
def test_what_unicode_treats_as_the_same_looks_different(text: str) -> None:
    other = unicodedata.normalize("NFC", text)
    assert (safe(text) == safe(other)) == (text == other)


raw_lines = st.one_of(
    st.binary(max_size=60),
    st.text(st.sampled_from("ab \t日本\u0301\u202e👍é"), max_size=40).map(str.encode),
)


def styled(segments: list[Segment]) -> list[tuple[str, bool]]:
    """Return each character with the information whether it is shown as changed."""
    return [
        (char, bool(segment.style and segment.style.reverse))
        for segment in segments
        for char in segment.text
    ]


marked_lines = raw_lines.map(lambda raw: decode(raw.replace(b"\n", b"") + b"\n")).flatmap(
    lambda text: st.tuples(
        st.just(text),
        st.lists(st.sampled_from(Mark), min_size=len(text), max_size=len(text)).map(bytes),
    )
)


def test_no_row_of_the_screen_can_be_reversed() -> None:
    """A terminal such as VTE would show the text of one file in the column of the other one."""
    for char in map(chr, range(sys.maxunicode + 1)):
        for drawn in safe(f"q{char}"):
            assert unicodedata.bidirectional(drawn) not in {"R", "AL", "AN", "RLE", "RLO", "RLI"}
    assert safe("status: \u05e9\u0644 22 \u0663") == "status: <U+05E9><U+0644> 22 <U+0663>"


@pytest.mark.parametrize("version", ["14-0-0", "15-0-0", "15-1-0", "16-0-0", "17-0-0"])
def test_terminals_of_the_last_years_agree_about_every_width(version: str) -> None:
    """The tables of these Unicode versions, from 2021 on."""
    table = import_module(f"rich._unicode_data.unicode{version}").cell_table
    widths = {code: width for first, last, width in table.widths for code in range(first, last + 1)}
    wrong = [
        hex(code)
        for code in range(0xA0, sys.maxunicode + 1)
        if safe(f"q{chr(code)}") == f"q{chr(code)}" and widths.get(code, 1) != cell_len(chr(code))
    ]
    assert wrong == []


def test_changed_accent_marks_its_letter() -> None:
    marks = bytes([Mark.NORMAL, Mark.CHANGED, Mark.NORMAL])
    assert [piece.mark for piece in pieces("x\u0301\n", marks)] == [Mark.CHANGED]


def test_too_many_accents_are_spelled_out() -> None:
    accent = "\u0301"
    assert safe("x" + accent * 8 + "x") == "x" + accent * 8 + "x"
    assert safe("x" + accent * 10 + "x") == "x" + accent * 8 + "<U+0301>" * 2 + "x"


def test_cut_through_a_wide_character_keeps_the_columns() -> None:
    line = Line("日本ab\n", normal("日本ab\n"))
    texts = ["".join(s.text for s in clipped(line, start, 6, Style())) for start in range(4)]
    assert texts == ["日本ab", "«本ab ", "« ab  ", "«ab   "]


@pytest.mark.parametrize("text", ["0123456789abcdef", "日本日本日本日本"])
def test_signs_tell_whether_there_are_changes_behind_them(text: str) -> None:
    """Also if the only change is in the column that the sign takes."""
    width = 9
    for start in range(4):
        for changed in range(len(text)):
            marks = bytearray(normal(text))
            marks[changed] = Mark.CHANGED
            segments = clipped(Line(text, bytes(marks)), start, width, Style())
            drawn = [(char, segment.style) for segment in segments for char in segment.text]
            first, last = (cell_len(text[: changed + n]) for n in (0, 1))
            is_visible = any(c == text[changed] and style and style.reverse for c, style in drawn)
            signs = {char: bool(style and style.reverse) for char, style in drawn if char in "«»"}
            assert is_visible or signs["«" if first <= start else "»"], (start, changed)
            assert not signs.get("«") or first <= start
            assert not signs["»"] or last >= start + width - 1


@given(marked_lines, st.integers(0, 40), st.integers(5, 30), st.sampled_from([1, 3, 1000]))
def test_clipped_text_is_a_window_of_the_complete_one(
    example: tuple[str, bytes], start: int, width: int, step: int
) -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Line, "STEP", step)
        line = Line(*example)
    columns: list[tuple[str, bool]] = []
    for char, is_changed in styled(wrapped(line.pieces(), 10_000, Style())[0]):
        # A wide character has a second column, an accent has none.
        if cell_len(char):
            columns += [(char, is_changed), ("", is_changed)][: cell_len(char)]
    segments = clipped(line, start, width, Style())
    assert cell_len("".join(segment.text for segment in segments)) == width
    shown = [(char, change) for char, change in styled(segments) if cell_len(char)]
    if not (start and columns) and len(columns) <= width:
        assert [cell for cell in columns if cell[0]] == shown[: len(columns)][
            : len([cell for cell in columns if cell[0]])
        ]
    # Whatever is missing has a sign, and it is only marked if there are changes in it.
    if start and columns:
        sign, is_marked = shown.pop(0)
        assert sign == "«"
        assert is_marked == any(change for _, change in columns[: start + 1]) or (
            cell_len(columns[min(start, len(columns) - 1)][0]) != 1
        )
    if len(columns) > start + width:
        while shown[-1][0] == " ":
            shown.pop()
        sign, is_marked = shown.pop()
        assert sign == "»"
        assert is_marked >= any(change for _, change in columns[start + width - 1 :])


@given(marked_lines, st.sampled_from([1, 3, 1000]))
def test_column_of_every_character(example: tuple[str, bytes], step: int) -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Line, "STEP", step)
        line = Line(*example)
    column = 0
    for piece in line.pieces():
        assert line.column_of(piece.index) == column
        near, rest = line.pieces_near(column)
        complete = "".join(p.text for p in line.pieces())
        shown = "".join(p.text for p in rest)
        assert near <= column
        assert complete.endswith(shown)
        assert cell_len(complete.removesuffix(shown)) == near
        column += cell_len(piece.text)


@given(raw_lines, st.integers(2, 30))
def test_wrapped_text_is_complete(raw: bytes, width: int) -> None:
    text = decode(raw)
    line = list(pieces(text, normal(text)))
    rows = ["".join(segment.text for segment in row) for row in wrapped(line, width, Style())]
    assert "".join(rows) == "".join(piece.text for piece in line)
    assert max(map(cell_len, rows)) <= width
