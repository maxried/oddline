"""Two-way comparison: minimal, complete and with correct merge blocks."""

import itertools
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from oddline.engine.diff import blocks, compare
from oddline.engine.model import Comparison, Status
from oddline.engine.profiles import NONE
from oddline.engine.read import source, split_lines
from oddline.engine.sections import sections
from tests.corpus_files import all_pairs

contents = st.lists(
    st.sampled_from([b"a", b"b", b"", b"\r", b"\xff", b"\xc3\xa9", b"c d"]), max_size=12
).map(b"\n".join)


def compared(left: bytes, right: bytes) -> Comparison:
    return compare([source("left", left), source("right", right)], NONE)


def statuses(comparison: Comparison) -> list[Status | None]:
    return [comparison.status(entry, 1) for entry in comparison.entries]


def assert_every_line_once(comparison: Comparison) -> None:
    for file, text in enumerate(comparison.files):
        numbers = [entry.slots[file] for entry in comparison.entries]
        found = sorted(slot.number for slot in numbers if slot is not None)
        assert found == [line.number for line in text.lines]
    assert all(any(entry.slots) for entry in comparison.entries)


def common_length(left: Sequence[object], right: Sequence[object]) -> int:
    """Length of a longest common subsequence by the textbook recurrence."""
    above = [0] * (len(right) + 1)
    for item in left:
        row = [0]
        for j, other in enumerate(right):
            row.append(above[j] + 1 if item == other else max(above[j + 1], row[j]))
        above = row
    return above[-1]


def assert_sections_are_right(left: Sequence[str], right: Sequence[str]) -> None:
    """Check the documented contract of sections, independent of how they were found."""
    found = sections(left, right)
    assert [i for section in found for i in section.left] == list(range(len(left)))
    assert [j for section in found for j in section.right] == list(range(len(right)))
    for previous, current in itertools.pairwise(found):
        assert previous.equal != current.equal
    for section in found:
        old = [left[i] for i in section.left]
        new = [right[j] for j in section.right]
        assert (old == new) if section.equal else not set(old) & set(new)
        assert old or new
    assert sum(len(s.left) for s in found if s.equal) == common_length(left, right)


def test_all_short_inputs_against_the_textbook_recurrence() -> None:
    words = ["".join(p) for n in range(6) for p in itertools.product("abc", repeat=n)]
    for left, right in itertools.product(words, repeat=2):
        assert_sections_are_right(left, right)


@given(st.text("abcd", max_size=80), st.text("abcd", max_size=80))
def test_random_inputs_against_the_textbook_recurrence(left: str, right: str) -> None:
    assert_sections_are_right(left, right)


@given(contents, contents)
def test_every_line_has_exactly_one_entry(left: bytes, right: bytes) -> None:
    assert_every_line_once(compared(left, right))


@pytest.mark.parametrize("name", all_pairs())
def test_corpus_pair(name: str) -> None:
    left, right = all_pairs()[name]
    assert_every_line_once(compared(left, right))
    for content in (left, right):
        assert set(statuses(compared(content, content))) <= {Status.EQUAL}


@pytest.mark.parametrize("name", all_pairs())
def test_not_more_changed_lines_than_gnu_diff(name: str) -> None:
    """The limit is 10 % more. The sections are a longest common subsequence, so it is 0 %."""
    left, right = (split_lines(content) for content in all_pairs()[name])
    changed = sum(len(lines) for block in blocks(left, right) for lines in block.ranges)
    with tempfile.TemporaryDirectory() as directory:
        paths = [Path(directory, "left"), Path(directory, "right")]
        for path, content in zip(paths, all_pairs()[name], strict=True):
            path.write_bytes(content)
        command = ["diff", "--text", "--minimal", *map(str, paths)]
        output = subprocess.run(command, capture_output=True, check=False).stdout
    minimal = sum(line.startswith((b"< ", b"> ")) for line in output.split(b"\n"))
    assert changed <= minimal


def test_blocks_refer_to_original_bytes_and_separate_at_equal_lines() -> None:
    left = split_lines(b"same\nold\nsame 2\ngone\nend")
    right = split_lines(b"new 1\nsame\nnew 2\nnew 3\nsame 2\nend\n")
    # Two empty ranges would be equal wherever they are.
    assert [[(r.start, r.stop) for r in block.ranges] for block in blocks(left, right)] == [
        [(0, 0), (0, 1)],
        [(1, 2), (2, 4)],
        [(3, 5), (5, 6)],
    ]


def test_different_bytes_are_never_equal() -> None:
    """Decoding must not make invalid UTF-8 look the same, and line endings count."""
    for left, right in [
        (b"\xff\n", b"\xfe\n"),
        (b"\xff\n", "\ufffd\n".encode()),
        (b"a", b"a\n"),
        (b"a\r\n", b"a\n"),
    ]:
        assert not {Status.EQUAL, Status.MASKED} & set(statuses(compared(left, right)))
