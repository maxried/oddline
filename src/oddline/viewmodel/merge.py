"""Decisions about the blocks of a merge, with undo and redo."""

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, replace
from itertools import groupby

from oddline.engine.merge import PRESETS, Choice, Origin, merged, origin_of
from oddline.engine.model import Block, Comparison, Entry, Line, Slot, Status
from oddline.viewmodel.table import Table


@dataclass(frozen=True, slots=True)
class Decision:
    choice: Choice
    is_preset: bool = False
    """Whether it follows from the base and nobody has confirmed or changed it."""


Decisions = tuple[Decision, ...]


def _blocks(table: Table) -> tuple[tuple[Block, ...], tuple[int | None, ...]]:
    """Return each run of rows with a difference as a block, and per row the number of its block."""
    found: list[Block] = []
    block_of_row: list[int | None] = []
    for is_equal, group in groupby(table.statuses, key=lambda some: some == {Status.EQUAL}):
        start, stop = len(block_of_row), len(block_of_row) + len(list(group))
        if is_equal:
            block_of_row += [None] * (stop - start)
        else:
            block_of_row += [len(found)] * (stop - start)
            found.append(Block(tuple(range(n[start], n[stop]) for n in table.lines_before)))
    return tuple(found), tuple(block_of_row)


def _lines_of(comparison: Comparison, block: Block) -> Iterator[tuple[bytes, ...]]:
    """Yield the lines that each file has in a block."""
    for file, lines in zip(comparison.files, block.ranges, strict=True):
        yield tuple(line.raw for line in file.lines[lines.start : lines.stop])


@dataclass(frozen=True, slots=True)
class Merge:
    """All decisions at one moment. The last two files are the target and the source."""

    comparison: Comparison
    blocks: tuple[Block, ...]
    origins: tuple[Origin, ...]
    """Who changed the base in each block; empty without a base."""
    block_of_row: tuple[int | None, ...]
    decisions: Decisions
    past: tuple[Decisions, ...] = ()
    future: tuple[Decisions, ...] = ()

    @classmethod
    def of(cls, table: Table) -> "Merge":
        """Start with what follows from the base, or without a base with nothing decided."""
        found, block_of_row = _blocks(table)
        if len(table.comparison.files) == 2:
            undecided = (Decision(Choice.UNDECIDED),) * len(found)
            return cls(table.comparison, found, (), block_of_row, undecided)
        origins = tuple(origin_of(*_lines_of(table.comparison, block)) for block in found)
        presets = tuple(
            Decision(PRESETS[origin], is_preset=origin is not Origin.CONFLICT) for origin in origins
        )
        return cls(table.comparison, found, origins, block_of_row, presets)

    def _content(self, block: Block) -> tuple[object, ...]:
        """Return what makes a block the same in another comparison of a changed target."""
        # Its place in the target can be another one. Python takes two empty ranges at different
        # places for equal.
        *base, _, source = (lines.start for lines in block.ranges)
        return *_lines_of(self.comparison, block), *base, source

    def carried_to(self, table: Table) -> "Merge":
        """Start with another comparison, after saving or editing.

        Decisions about the same lines stay. Apart from that nothing is taken, not even as a preset.
        """
        old = dict(zip(map(self._content, self.blocks), self.decisions, strict=True))
        new = Merge.of(table)
        decisions = []
        for block, start in zip(new.blocks, new.decisions, strict=True):
            otherwise = Decision(Choice.UNDECIDED) if start.choice is Choice.TAKE else start
            decisions.append(old.get(new._content(block), otherwise))
        return replace(new, decisions=tuple(decisions))

    def written(self) -> "Merge":
        """Forget what was taken, because the target has these lines now."""
        decisions = list(self.decisions)
        for block, decision in enumerate(decisions):
            if decision.choice is Choice.TAKE:
                # Such a block stays as it is, so nothing is left to decide about it.
                is_alike = bool(self.origins) and self.origins[block] is Origin.BOTH
                choice = PRESETS[Origin.BOTH] if is_alike else Choice.UNDECIDED
                decisions[block] = Decision(choice, is_preset=is_alike)
        return replace(self, decisions=tuple(decisions))

    def saved_comparison(self) -> Comparison:
        """Compare the result with the other files without looking for pairs again.

        So the groups that were not taken stay exactly the same. A new search could place equal
        lines at their borders differently, and the decisions about them would be lost.
        """
        *others, target, source = self.comparison.files
        lines: list[Line] = []
        entries = []
        for entry, block in zip(self.comparison.entries, self.block_of_row, strict=True):
            *base, old, new = entry.slots
            is_taken = block is not None and self.choices[block] is Choice.TAKE
            file, slot = (source, new) if is_taken else (target, old)
            if slot:
                lines.append(replace(file.lines[slot.number - 1], number=len(lines) + 1))
            slots = (*base, Slot(len(lines), in_order=True) if slot else None, new)
            if any(slots):
                entries.append(Entry(slots))
        files = (*others, replace(target, lines=tuple(lines)), source)
        is_done = not others and set(self.choices) <= {Choice.TAKE}
        limited = 0 if is_done else self.comparison.limited
        return replace(self.comparison, files=files, entries=tuple(entries), limited=limited)

    def place_after_saving(self, row: int) -> tuple[int, int]:
        """Return a file and the number of its line where this row is after saving."""
        kept = [
            entry.slots[-2:][block is not None and self.choices[block] is Choice.TAKE] is not None
            for entry, block in zip(self.comparison.entries, self.block_of_row, strict=True)
        ]
        new = self.comparison.entries[row].slots[-1]
        # A line of the target that is gone leaves its place to the next one.
        return (-1, new.number) if new else (-2, sum(kept[:row]) + 1)

    @property
    def is_base_useless(self) -> bool:
        """Whether the base has the content of the source, so that nothing would be taken."""
        base, *_, source = self.comparison.files
        return bool(self.origins) and base.content == source.content

    @property
    def choices(self) -> tuple[Choice, ...]:
        return tuple(decision.choice for decision in self.decisions)

    def _with(self, decisions: Decisions) -> "Merge":
        if decisions == self.decisions:
            return self
        return replace(self, decisions=decisions, past=(*self.past, self.decisions), future=())

    def decided(self, block: int, choice: Choice) -> "Merge":
        before, after = self.decisions[:block], self.decisions[block + 1 :]
        return self._with((*before, Decision(choice), *after))

    def all_taken(self) -> "Merge":
        return self._with((Decision(Choice.TAKE),) * len(self.decisions))

    def undecided_kept(self) -> "Merge":
        return self._with(
            tuple(
                Decision(Choice.KEEP) if decision.choice is Choice.UNDECIDED else decision
                for decision in self.decisions
            )
        )

    def next_undecided(self, row: int) -> int | None:
        """Return the first row of the next undecided block, starting again at the top."""
        rows = [
            index
            for index, block in enumerate(self.block_of_row)
            if block is not None
            and self.decisions[block].choice is Choice.UNDECIDED
            and (index == 0 or self.block_of_row[index - 1] != block)
        ]
        return next((index for index in rows if index > row), rows[0] if rows else None)

    def undone(self) -> "Merge":
        if not self.past:
            return self
        *past, decisions = self.past
        future = (self.decisions, *self.future)
        return replace(self, decisions=decisions, past=tuple(past), future=future)

    def redone(self) -> "Merge":
        if not self.future:
            return self
        decisions, *future = self.future
        past = (*self.past, self.decisions)
        return replace(self, decisions=decisions, past=past, future=tuple(future))

    def count(self, *, presets: bool = False) -> Counter[Choice]:
        """Count the decisions, or only the ones that are still preset."""
        return Counter(d.choice for d in self.decisions if d.is_preset or not presets)

    def undecided_lines(self) -> tuple[int, ...]:
        """Return the lines of the target where undecided blocks start."""
        return tuple(
            block.ranges[-2].start + 1
            for block, decision in zip(self.blocks, self.decisions, strict=True)
            if decision.choice is Choice.UNDECIDED
        )

    def result(self) -> bytes:
        target, source = ([line.raw for line in file.lines] for file in self.comparison.files[-2:])
        return merged(target, source, self.blocks, self.choices)
