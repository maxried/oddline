"""Data model of a comparison of two or more files.

Two files are not a special case: every structure has one position per file. Statuses are not
stored; they follow from an entry and the choice of the reference file, see `status`.
"""

from dataclasses import dataclass
from enum import Enum

from oddline.engine.optimal import Ranking
from oddline.engine.profiles import Profile

MAX_FILES = 9
"""One digit key chooses a file."""


class Status(Enum):
    """How a line of one file relates to the reference file."""

    EQUAL = "equal"
    MASKED = "masked"
    MOVED = "moved"
    CHANGED = "changed"
    MOVED_CHANGED = "moved_changed"
    ADDED = "added"
    REMOVED = "removed"


UNREMARKABLE = frozenset({Status.EQUAL, Status.MASKED})
"""Statuses that do not count as a difference."""


@dataclass(frozen=True, slots=True)
class Line:
    number: int
    """Position in the file, starting at 1."""
    raw: bytes
    """Original bytes including the line ending."""
    key: str
    """What is compared. Never shown in place of the original."""


@dataclass(frozen=True, slots=True)
class TextFile:
    name: str
    lines: tuple[Line, ...]

    @property
    def content(self) -> bytes:
        return b"".join(line.raw for line in self.lines)


@dataclass(frozen=True, slots=True)
class Slot:
    """The place of one file in an entry."""

    number: int
    in_order: bool
    """Whether the line belongs to the alignment that keeps the order; otherwise it moved."""


@dataclass(frozen=True, slots=True)
class Entry:
    """Lines that belong together: one slot, or None, per file. At least one slot is filled."""

    slots: tuple[Slot | None, ...]


@dataclass(frozen=True, slots=True)
class Block:
    """A maximal run of adjacent lines that differ, as half-open 0-based range per file."""

    ranges: tuple[range, ...]


@dataclass(frozen=True, slots=True)
class Quality:
    """How good the alignment of the lines in order is. Moved lines do not count."""

    value: int
    bound: int
    """No alignment of these files has a higher value."""

    def describe(self) -> str:
        if self.value == self.bound:
            return "proven optimal"
        return f"at least {self.percent()} % of optimum"

    def percent(self) -> int:
        """Return the share of the bound, rounded down."""
        return 100 * self.value // self.bound


@dataclass(frozen=True, slots=True)
class Comparison:
    files: tuple[TextFile, ...]
    profile: Profile
    reference: int
    entries: tuple[Entry, ...]
    """Every line of every file belongs to exactly one entry."""
    limited: int = 0
    """For how many lines not all similar lines were looked at, added up over the files."""
    quality: Quality | None = None
    """None if it was not calculated, see with_quality."""
    ranking: Ranking | None = None
    """The best alignments, if they were searched for."""
    rank: int = 0
    """Which one of them this comparison shows."""

    def line(self, file: int, slot: Slot) -> Line:
        return self.files[file].lines[slot.number - 1]

    def status(self, entry: Entry, file: int) -> Status | None:
        """Return the status of a file against the reference, None if neither has a line."""
        old, new = entry.slots[self.reference], entry.slots[file]
        if old is None:
            return None if new is None else Status.ADDED
        if new is None:
            return Status.REMOVED
        before, after = self.line(self.reference, old), self.line(file, new)
        in_order = old.in_order and new.in_order
        if before.key != after.key:
            return Status.CHANGED if in_order else Status.MOVED_CHANGED
        if not in_order:
            return Status.MOVED
        return Status.EQUAL if before.raw == after.raw else Status.MASKED

    def is_different(self) -> bool:
        """Return whether any entry is something else than equal or masked."""
        return any(
            self.status(entry, file) not in UNREMARKABLE
            for entry in self.entries
            for file in range(len(self.files))
            if file != self.reference
        )
