"""Longest common subsequences of any items."""

from array import array
from collections.abc import Hashable, Iterable, Sequence
from dataclasses import dataclass

from rapidfuzz.distance import LCSseq


@dataclass(frozen=True, slots=True)
class Section:
    """Half-open ranges of both sides that are either equal item by item or have no common item."""

    left: range
    right: range
    equal: bool


def sections(left: Sequence[Hashable], right: Sequence[Hashable]) -> list[Section]:
    """Split both sides into alternating equal and different sections.

    The equal sections form a longest common subsequence, so no comparison that keeps the order has
    fewer changed lines. Items are numbered first because rapidfuzz compares integers exactly but
    other objects only by their hash.
    """
    numbers: dict[Hashable, int] = {}
    a = array("Q", (numbers.setdefault(item, len(numbers)) for item in left))
    b = array("Q", (numbers.setdefault(item, len(numbers)) for item in right))
    result: list[Section] = []
    for operation in LCSseq.opcodes(a, b):
        equal = operation.tag == "equal"
        start = (operation.src_start, operation.dest_start)
        if result and result[-1].equal == equal:
            last = result.pop()
            start = (last.left.start, last.right.start)
        result.append(
            Section(range(start[0], operation.src_end), range(start[1], operation.dest_end), equal)
        )
    return result


def equal_pairs(found: Iterable[Section]) -> list[tuple[int, int]]:
    """Return the positions of the common items."""
    return [
        pair for part in found if part.equal for pair in zip(part.left, part.right, strict=True)
    ]
