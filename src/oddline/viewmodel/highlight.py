"""Find the places inside a line that differ from the line that belongs to it."""

import itertools
import re
from array import array
from collections.abc import Hashable, Iterable, Sequence
from operator import attrgetter
from typing import TypeAlias

from rapidfuzz.distance import LCSseq

from oddline.engine.model import Comparison, Entry
from oddline.engine.profiles import Part, key_parts, parts_between
from oddline.engine.read import decode
from oddline.viewmodel.text import Mark

MAX_WORDS = 20_000
"""In longer lines everything between the common start and end counts as changed."""

_WORD = re.compile(r"\w+|\s+|.", re.DOTALL)


_Word: TypeAlias = tuple[str, bool]
"""Text of a key and whether it is a placeholder, which is never the same as text of the line."""


def _words(key: str, parts: Iterable[Part]) -> list[_Word]:
    """Divide a key into words, each placeholder as a whole."""
    words: list[_Word] = []
    for is_placeholder, group in itertools.groupby(parts, key=attrgetter("is_placeholder")):
        some = list(group)
        if is_placeholder:
            words += [(key[part.key.start : part.key.stop], True) for part in some]
        else:
            text = key[some[0].key.start : some[-1].key.stop]
            words += [(word, False) for word in _WORD.findall(text)]
    return words


def _changed_words(
    left: Sequence[Hashable], right: Sequence[Hashable]
) -> tuple[list[range], list[range]]:
    """Return for both lines the ranges of words that do not belong to the common ones."""
    if max(len(left), len(right)) > MAX_WORDS:
        limit = min(len(left), len(right))
        start = next((i for i in range(limit) if left[i] != right[i]), limit)
        differ = (i for i in range(limit - start) if left[-1 - i] != right[-1 - i])
        same = next(differ, limit - start)
        return [range(start, len(left) - same)], [range(start, len(right) - same)]
    numbers: dict[Hashable, int] = {}
    coded = [array("Q", [numbers.setdefault(w, len(numbers)) for w in ws]) for ws in (left, right)]
    changes = [operation for operation in LCSseq.opcodes(*coded) if operation.tag != "equal"]
    return (
        [range(change.src_start, change.src_end) for change in changes],
        [range(change.dest_start, change.dest_end) for change in changes],
    )


def line_marks(comparison: Comparison, entry: Entry, file: int, other: int) -> bytes:
    """Return the Mark of each character of the line that the file has in this entry.

    The line is compared with the one of the other file. What is marked as changed follows from the
    comparison keys, so a value that a rule ignores is only marked if the other line has nothing in
    its place.
    """
    slot = entry.slots[file]
    if slot is None:
        raise ValueError("the file has no line in this entry")
    line = comparison.line(file, slot)
    parts = key_parts(comparison.profile, line.raw)
    marks = bytearray([Mark.IGNORED]) * len(decode(line.raw))

    def mark(some: Iterable[Part], value: Mark) -> None:
        for part in some:
            marks[part.line.start : part.line.stop] = bytes([value]) * len(part.line)

    mark((part for part in parts if not part.is_placeholder), Mark.NORMAL)
    other_slot = entry.slots[other]
    other_line = comparison.line(other, other_slot) if other_slot else line
    if other_line.key != line.key:
        words = _words(line.key, parts)
        other_words = _words(other_line.key, key_parts(comparison.profile, other_line.raw))
        # Often several choices of common words are equally long. Both lines have to show the same.
        if file < other:
            changes, _ = _changed_words(words, other_words)
        else:
            _, changes = _changed_words(other_words, words)
        ends = list(itertools.accumulate((len(text) for text, _ in words), initial=0))
        for change in changes:
            mark(parts_between(parts, ends[change.start], ends[change.stop]), Mark.CHANGED)
    return bytes(marks)
