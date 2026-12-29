"""What is on the screen: filters and navigation on top of the table of all rows."""

import re
from bisect import bisect_left, bisect_right
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from functools import cached_property
from operator import and_

from oddline.engine.model import Comparison, Entry, Status
from oddline.viewmodel.table import Table
from oddline.viewmodel.text import Line


class Only(Enum):
    """Filters that leave only what is special about the file on the right."""

    HERE = "only in"
    """No other file has a line with the same key, not even at another place."""
    ODD = "same in all but"
    """All other files have the same line; here it is different or missing."""


@dataclass(frozen=True, slots=True)
class HiddenRows:
    """Stands for a run of rows that a filter hides."""

    rows: range
    """Positions in the list of all rows."""


def _runs(marks: bytes) -> Iterator[range]:
    """Yield the longest runs of equal bytes, of which there are only 0 and 1."""
    return (range(*found.span()) for found in re.finditer(rb"\x00+|\x01+", marks))


@dataclass(frozen=True)
class View:
    """What is visible with a certain filter. Changing the filter gives a new view."""

    table: Table
    hidden: frozenset[Status] = frozenset()
    """A row is hidden if all files have one of these statuses there."""
    columns: tuple[int, int] = (0, 1)
    """The files on the left and on the right."""
    only: Only | None = None

    @property
    def comparison(self) -> Comparison:
        return self.table.comparison

    def with_toggled(self, status: Status) -> "View":
        """Return a view that hides rows with only this status, or shows them again."""
        return replace(self, hidden=self.hidden ^ {status})

    def with_only(self, only: Only) -> "View":
        """Return a view with this filter, or without it if it is active."""
        return replace(self, only=None if self.only is only else only)

    def line(self, entry: Entry, file: int) -> Line | None:
        """Return a line ready to be drawn, compared with the reference if possible."""
        reference = self.comparison.reference
        left, right = self.columns
        next_to_it = left if file == right else right
        has_reference = file != reference and entry.slots[reference] is not None
        return self.table.line(entry, file, reference if has_reference else next_to_it)

    @cached_property
    def visible(self) -> tuple[int | HiddenRows, ...]:
        """The rows on the screen: a position in the list of all rows, or a hidden run."""
        statuses = self.table.statuses
        is_shown = {s: not s <= self.hidden for s in set(statuses)}
        shown = bytes(map(is_shown.__getitem__, statuses))
        if self.only is not None:
            filters = {Only.HERE: self.table.own_lines, Only.ODD: self.table.odd}
            shown = bytes(map(and_, shown, filters[self.only][self.columns[1]]))
        result: list[int | HiddenRows] = []
        for run in _runs(shown):
            result += run if shown[run.start] else [HiddenRows(run)]
        return tuple(result)

    def lines_in(self, run: HiddenRows) -> tuple[int, ...]:
        """Return how many lines of each file are hidden there."""
        start, stop = run.rows.start, run.rows.stop
        return tuple(before[stop] - before[start] for before in self.table.lines_before)

    @cached_property
    def hidden_lines(self) -> tuple[int, ...]:
        """How many lines of each file are hidden."""
        runs = [item.rows for item in self.visible if isinstance(item, HiddenRows)]
        return tuple(
            sum(before[run.stop] - before[run.start] for run in runs)
            for before in self.table.lines_before
        )

    @cached_property
    def _first_rows(self) -> tuple[int, ...]:
        return tuple(i.rows.start if isinstance(i, HiddenRows) else i for i in self.visible)

    def position_of(self, index: int) -> int:
        """Return where a row is on the screen; if it is hidden, where its hidden run is."""
        return bisect_right(self._first_rows, index) - 1

    def row_at(self, position: int) -> int:
        """Return the row on the screen at this position, or the first one of a hidden run."""
        return self._first_rows[position]

    def _rows(self, rows_of_files: Sequence[bytes]) -> bytes:
        """Return per row whether it is marked for one of the two files."""
        compared = [
            rows_of_files[file] for file in self.columns if file != self.comparison.reference
        ]
        return bytes(map(max, *compared)) if len(compared) == 2 else compared[0]

    def _positions(self, rows_of_files: Sequence[bytes]) -> bytes:
        """Return per position whether it is a row that is marked for one of the two files."""
        marked = self._rows(rows_of_files)
        return bytes(isinstance(item, int) and marked[item] for item in self.visible)

    @cached_property
    def differences(self) -> tuple[range, ...]:
        """Runs of differences as positions on the screen."""
        different = self._positions(self.table.different)
        return tuple(run for run in _runs(different) if different[run.start])

    def next_moved(self, position: int) -> int | None:
        """Return the next position with a moved line, starting again at the top."""
        moved = self._positions(self.table.moved)
        place = moved.find(1, position + 1)
        if place < 0:
            place = moved.find(1)
        return place if place >= 0 else None

    def difference_at(self, position: int) -> range | None:
        """Return the run of differences that contains a position."""
        at = bisect_right(self.differences, position, key=lambda run: run.start) - 1
        return self.differences[at] if at >= 0 and position in self.differences[at] else None

    def next_difference(self, position: int) -> int | None:
        """Return the start of the next run of differences."""
        at = bisect_right(self.differences, position, key=lambda run: run.start)
        return self.differences[at].start if at < len(self.differences) else None

    def previous_difference(self, position: int) -> int | None:
        """Return the start of this or the previous run of differences, always further up."""
        at = bisect_left(self.differences, position, key=lambda run: run.start)
        return self.differences[at - 1].start if at else None

    def _hidden_rows(self) -> set[int]:
        return set(range(len(self.table.rows))).difference(self.visible)

    def hides_difference(self, position: int, forward: bool) -> bool:
        """Say whether a filter hides a difference below or above this position."""
        different = self._rows(self.table.different)
        here = self.row_at(position) if self.visible else 0
        return any(different[row] and (row >= here) == forward for row in self._hidden_rows())

    def hides_moved(self) -> bool:
        moved = self._rows(self.table.moved)
        return any(moved[row] for row in self._hidden_rows())
