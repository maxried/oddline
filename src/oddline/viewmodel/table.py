"""The rows of a comparison and everything about them that does not depend on a filter.

A row has one cell per file. Every line of every file is in exactly one row, at its own place in its
file; so a line that moved has a row of its own on each side, and the rows refer to each other.
"""

from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import accumulate

from oddline.engine.diff import rule_counts
from oddline.engine.model import UNREMARKABLE, Comparison, Entry, Status
from oddline.engine.optimal import Match
from oddline.engine.read import decode
from oddline.viewmodel.highlight import line_marks
from oddline.viewmodel.ranking import uncertain_matches
from oddline.viewmodel.text import NO_NEWLINE, Line, searchable

KEPT_LINES = 2000
"""More than a screen can show, so that moving by one row only prepares the new lines."""

MOVED = frozenset({Status.MOVED, Status.MOVED_CHANGED})
SYMBOLS: Mapping[Status, str] = {
    Status.EQUAL: "",
    Status.MASKED: "~",
    Status.MOVED: "↕",
    Status.CHANGED: "≠",
    Status.MOVED_CHANGED: "↕≠",
    Status.ADDED: "+",
    Status.REMOVED: "-",
}


def _searchable_line(text: str) -> str:
    """Return a line as the search compares it: as shown, but without a line feed."""
    body = text.removesuffix("\n")
    return (searchable(body) + (NO_NEWLINE if body == text else "")).casefold()


@dataclass(frozen=True, slots=True)
class Row:
    entry: Entry
    numbers: tuple[int | None, ...]
    """The line number per file, None if the file has no line in this row."""


def build_rows(entries: Sequence[Entry], file_count: int) -> tuple[Row, ...]:
    """Arrange the lines so that each file is in its original order from top to bottom."""
    moved: list[dict[int, Row]] = [{} for _ in range(file_count)]
    for entry in entries:
        for file, slot in enumerate(entry.slots):
            if slot is not None and not slot.in_order:
                alone = tuple(slot.number if f == file else None for f in range(file_count))
                moved[file][slot.number] = Row(entry, alone)
    done = [0] * file_count
    result: list[Row] = []

    def moved_lines_before(file: int, number: int) -> Iterator[Row]:
        """Yield the rows of the lines that come next in this file; all of them have moved."""
        while done[file] + 1 < number:
            done[file] += 1
            yield moved[file][done[file]]

    for entry in entries:
        numbers = tuple(slot.number if slot and slot.in_order else None for slot in entry.slots)
        for file, number in enumerate(numbers):
            if number is not None:
                result += moved_lines_before(file, number)
                done[file] = number
        if any(numbers):
            result.append(Row(entry, numbers))
    for file, rows in enumerate(moved):
        result += moved_lines_before(file, max(rows, default=0) + 1)
    return tuple(result)


def _row_status(comparison: Comparison, row: Row, file: int) -> Status | None:
    """Return the status to show for a file in this row; None if it plays no part in the row."""
    if row.numbers[file] is None and row.numbers[comparison.reference] is None:
        return None
    return comparison.status(row.entry, file)


def _odd_files(comparison: Comparison, entry: Entry) -> frozenset[int]:
    """Return the files whose line is different or missing while all others have the same one.

    With more than two files this is at most one. Lines are the same if their keys are, wherever
    they are in their files.
    """
    keys = [
        None if slot is None else comparison.line(file, slot).key
        for file, slot in enumerate(entry.slots)
    ]
    if len(set(keys)) != 2:
        return frozenset()
    return frozenset(
        file
        for file, key in enumerate(keys)
        if None not in (others := {*keys[:file], *keys[file + 1 :]}) and len(others) == 1
        if key not in others
    )


def _own_lines(comparison: Comparison, rows: Sequence[Row]) -> tuple[bytes, ...]:
    """Return per file and row whether its line there has a key that no other file has."""
    files_with = Counter(
        key for file in comparison.files for key in {line.key for line in file.lines}
    )
    return tuple(
        bytes(
            (n := row.numbers[index]) is not None and files_with[file.lines[n - 1].key] == 1
            for row in rows
        )
        for index, file in enumerate(comparison.files)
    )


@dataclass(frozen=True, slots=True)
class Table:
    """All rows of a comparison with indexes, built at once so that no key press waits for them."""

    comparison: Comparison
    rows: tuple[Row, ...]
    file_statuses: tuple[tuple[Status | None, ...], ...]
    """Per file its status in each row, None if it plays no part there."""
    statuses: tuple[frozenset[Status], ...]
    """Per row the statuses of all files compared with the reference."""
    different: tuple[bytes, ...]
    """Per file and row whether it differs from the reference there. With one byte for each a filter
    for 100,000 rows needs only a few operations."""
    moved: tuple[bytes, ...]
    """Per file and row whether it has moved."""
    odd: tuple[bytes, ...]
    """Per file and row whether it differs there while all others are the same."""
    own_lines: tuple[bytes, ...]
    """Per file and row whether its line there has a key that no other file has."""
    uncertain: tuple[tuple[Match, ...], ...]
    """Per row the lines that could belong to others just as well, see ranking.py."""
    counts: tuple[Counter[Status], ...]
    """Per file how many entries have each status."""
    rule_counts: tuple[tuple[int, ...], ...]
    """Per file how many lines have a difference that each rule of the profile hides."""
    lines_before: tuple[tuple[int, ...], ...]
    """Per file how many of its lines are above each row, with the total at the end."""
    rows_of_lines: tuple[tuple[int, ...], ...]
    """Per file the row of each line, in the order of the file."""
    rows_of_entry: Mapping[Entry, Sequence[int]]
    folded: tuple[tuple[str, ...], ...]
    """Per file the lines as the search compares them."""
    _drawn: dict[tuple[int, int, int], Line] = field(
        default_factory=dict, compare=False, repr=False
    )
    """Lines that were needed before, by file, number and the file they are compared with."""

    @classmethod
    def of(cls, comparison: Comparison) -> "Table":
        files = range(len(comparison.files))
        others = [file for file in files if file != comparison.reference]
        rows = build_rows(comparison.entries, len(files))
        rows_of_entry: dict[Entry, list[int]] = {}
        for index, row in enumerate(rows):
            rows_of_entry.setdefault(row.entry, []).append(index)
        uncertain = dict(zip(comparison.entries, uncertain_matches(comparison), strict=True))
        file_statuses = tuple(
            tuple(_row_status(comparison, row, file) for row in rows) for file in files
        )
        odd = [_odd_files(comparison, row.entry) for row in rows]
        return cls(
            comparison,
            rows,
            file_statuses,
            statuses=tuple(
                frozenset(s for file in others if (s := file_statuses[file][index]))
                for index in range(len(rows))
            ),
            different=tuple(
                bytes(s is not None and s not in UNREMARKABLE for s in statuses)
                for statuses in file_statuses
            ),
            moved=tuple(bytes(s in MOVED for s in statuses) for statuses in file_statuses),
            odd=tuple(bytes(file in some for some in odd) for file in files),
            uncertain=tuple(uncertain[row.entry] for row in rows),
            own_lines=_own_lines(comparison, rows),
            counts=tuple(
                Counter(s for e in comparison.entries if (s := comparison.status(e, file)))
                for file in files
            ),
            rule_counts=tuple(rule_counts(comparison, file) for file in files),
            lines_before=tuple(
                tuple(accumulate((r.numbers[file] is not None for r in rows), initial=0))
                for file in files
            ),
            rows_of_lines=tuple(
                tuple(i for i, row in enumerate(rows) if row.numbers[file] is not None)
                for file in files
            ),
            rows_of_entry=rows_of_entry,
            folded=tuple(
                tuple(_searchable_line(decode(line.raw)) for line in file.lines)
                for file in comparison.files
            ),
        )

    def status(self, index: int, file: int) -> Status | None:
        return self.file_statuses[file][index]

    def line(self, entry: Entry, file: int, other: int) -> Line | None:
        """Return the line of a file in an entry, ready to be drawn next to the one of another."""
        slot = entry.slots[file]
        if slot is None:
            return None
        place = file, slot.number, other
        if place not in self._drawn:
            if len(self._drawn) == KEPT_LINES:
                self._drawn.clear()
            text = decode(self.comparison.line(file, slot).raw)
            self._drawn[place] = Line(text, line_marks(self.comparison, entry, file, other))
        return self._drawn[place]

    def counterpart(self, index: int) -> int | None:
        """Return the next row, in turns, with lines that belong to the ones in this row."""
        same = self.rows_of_entry[self.rows[index].entry]
        return same[(same.index(index) + 1) % len(same)] if len(same) > 1 else None

    def elsewhere(self, index: int, file: int) -> tuple[int, bool] | None:
        """Return the number of the line that a file has for this row in another one.

        The second value says whether that row is further down.
        """
        row = self.rows[index]
        slot = row.entry.slots[file]
        if slot is None or row.numbers[file] is not None:
            return None
        return slot.number, self.rows_of_lines[file][slot.number - 1] > index

    def nearest_line(self, index: int, file: int) -> int:
        """Return the number of the line that a file has in this row or last before it, or 1."""
        return max(1, self.lines_before[file][index + 1]) if self.rows else 1

    def row_of_line(self, file: int, number: int) -> int:
        """Return the row with this line, or with the last one if the file is shorter."""
        rows = self.rows_of_lines[file]
        return rows[min(number, len(rows)) - 1] if rows else 0

    def search(self, text: str) -> tuple[int, ...]:
        """Return the rows in which a line contains the text, ignoring upper and lower case."""
        wanted = text.casefold()
        found = {
            row
            for rows, lines in zip(self.rows_of_lines, self.folded, strict=True)
            for row, line in zip(rows, lines, strict=True)
            if wanted in line
        }
        return tuple(sorted(found))
