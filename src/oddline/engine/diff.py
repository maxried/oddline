"""Comparison of two files that keeps the order of the lines, and of more files built from it."""

from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace

from oddline.engine.anchors import well_placed
from oddline.engine.errors import InputError
from oddline.engine.model import (
    MAX_FILES,
    Block,
    Comparison,
    Entry,
    Line,
    Quality,
    Slot,
    TextFile,
)
from oddline.engine.optimal import (
    ABSENT,
    Column,
    Limits,
    Ranking,
    best_alignments,
    is_too_large,
    value_and_bound,
)
from oddline.engine.profiles import NONE, Profile, comparison_key, differing_rules
from oddline.engine.read import Source, decode
from oddline.engine.sections import equal_pairs, sections
from oddline.engine.similar import gaps, pair_similar, visible_characters


def blocks(left: Sequence[bytes], right: Sequence[bytes]) -> tuple[Block, ...]:
    """Return the merge blocks. They always refer to the original bytes, never to keys."""
    keys = [list(map(decode, side)) for side in (left, right)]
    sides = dict(enumerate(keys[0])), dict(enumerate(keys[1]))
    pairs, _ = well_placed(*sides, equal_pairs(sections(*keys)), (), NONE.similarity)
    result = []
    start = 0, 0
    for i, j in [*pairs, (len(left), len(right))]:
        if (i, j) != start:
            result.append(Block((range(start[0], i), range(start[1], j))))
        start = i + 1, j + 1
    return tuple(result)


def _moved(left: Mapping[int, str], right: dict[int, str], min_chars: int) -> list[tuple[int, int]]:
    """Pair equal keys one after the other. The surplus on one side stays without partner."""
    places: defaultdict[str, list[int]] = defaultdict(list)
    for j in reversed(right):
        places[right[j]].append(j)
    return [
        (i, places[key].pop())
        for i, key in left.items()
        if places.get(key) and visible_characters(key) >= min_chars
    ]


@dataclass(frozen=True, slots=True)
class _Pairs:
    in_order: dict[int, int]
    moved: dict[int, int]
    limited: frozenset[int]
    """Positions on the left for which not all similar lines were looked at."""

    def at(self, places: Sequence[int]) -> "_Pairs":
        """Return the same pairs with other positions on the left."""
        return _Pairs(
            {places[i]: j for i, j in self.in_order.items()},
            {places[i]: j for i, j in self.moved.items()},
            frozenset(places[i] for i in self.limited),
        )


def _pair_up(
    left: Mapping[int, str],
    right: Mapping[int, str],
    anchors: Sequence[tuple[int, int]],
    profile: Profile,
) -> _Pairs:
    """Pair lines, given by position in ascending order together with their key.

    Anchors are pairs of positions that already belong together in the order of both sides. No pair
    that is in order crosses them.
    """
    equal = []
    for gap_left, gap_right in gaps(left, right, anchors):
        places = list(gap_left), list(gap_right)
        common = equal_pairs(sections(list(gap_left.values()), list(gap_right.values())))
        equal += [(places[0][a], places[1][b]) for a, b in common]
    chosen, limited = well_placed(left, right, equal, anchors, profile.similarity)
    in_order = dict(chosen)
    paired = set(in_order.values())
    free_left = {i: key for i, key in left.items() if i not in in_order}
    free_right = {j: key for j, key in right.items() if j not in paired}
    moved = dict(_moved(free_left, free_right, profile.min_chars))
    for i, j in moved.items():
        del free_left[i], free_right[j]
    similar = pair_similar(free_left, free_right, sorted([*anchors, *chosen]), profile)
    in_order |= {pair.left: pair.right for pair in similar.in_order}
    moved |= {pair.left: pair.right for pair in similar.moved}
    return _Pairs(in_order, moved, frozenset(similar.limited | limited))


@dataclass(frozen=True, slots=True)
class _Column:
    """An entry that still grows. Its place is that of its first line, which never changes."""

    first: int
    """The file of the first line."""
    key: str
    """The key of the first line."""
    slots: tuple[Slot | None, ...]

    @property
    def line(self) -> tuple[int, Slot | None]:
        """The first line, which no other column has."""
        return self.first, self.slots[self.first]

    def with_line(self, file: int, line: int, in_order: bool) -> "_Column":
        slot = Slot(line + 1, in_order)
        return replace(self, slots=(*self.slots[:file], slot, *self.slots[file + 1 :]))

    def entry(self) -> Entry:
        """Return the finished entry. The first line has moved if all others have moved to it."""
        others = [slot for file, slot in enumerate(self.slots) if slot and file != self.first]
        slot = self.slots[self.first]
        if slot and others and not any(other.in_order for other in others):
            return Entry(self.with_line(self.first, slot.number - 1, in_order=False).slots)
        return Entry(self.slots)


def _joined(
    columns: Sequence[_Column], file: int, keys: Sequence[str], pairs: _Pairs, file_count: int
) -> Iterator[_Column]:
    """Add a file: pairs join their column, every other line gets a column at its place."""
    arrived = set(pairs.moved.values())
    behind = 0

    def new_columns(stop: int) -> Iterator[_Column]:
        for j in range(behind, stop):
            if j not in arrived:
                yield _Column(file, keys[j], (None,) * file_count).with_line(file, j, in_order=True)

    for i, column in enumerate(columns):
        if i in pairs.moved:
            yield column.with_line(file, pairs.moved[i], in_order=False)
        elif i in pairs.in_order:
            yield from new_columns(pairs.in_order[i])
            yield column.with_line(file, pairs.in_order[i], in_order=True)
            behind = pairs.in_order[i] + 1
        else:
            yield column
    yield from new_columns(len(keys))


def _entries(
    files: Sequence[TextFile], reference: int, profile: Profile
) -> tuple[tuple[Entry, ...], int]:
    """Return the entries of all files and the number of lines with an incomplete search.

    Each file is compared with the reference as if there were no other files. Lines that are left
    over are then compared with those that the earlier files have left over.
    """
    reference_keys = [line.key for line in files[reference].lines]
    nothing = _Pairs({}, {}, frozenset())
    columns = list(_joined([], reference, reference_keys, nothing, len(files)))
    limited: set[tuple[int, Slot | None]] = set()
    """File and place, so that a line counts once, however many files it is compared with."""
    for file in range(len(files)):
        if file == reference:
            continue
        keys = [line.key for line in files[file].lines]
        with_reference = [i for i, column in enumerate(columns) if column.first == reference]
        without = {i: c.key for i, c in enumerate(columns) if c.first != reference}
        # The numbers of the columns would hide which lines of the reference follow each other.
        lines = dict(enumerate(reference_keys)), dict(enumerate(keys))
        known = _pair_up(*lines, (), profile).at(with_reference)
        found = {*known.in_order.values(), *known.moved.values()}
        rest = {j: key for j, key in enumerate(keys) if j not in found}
        new = _pair_up(without, rest, sorted(known.in_order.items()), profile)
        unsure = known.limited | new.limited
        limited.update(columns[i].line for i in unsure)
        pairs = _Pairs(known.in_order | new.in_order, known.moved | new.moved, unsure)
        columns = list(_joined(columns, file, keys, pairs, len(files)))
    return tuple(column.entry() for column in columns), len(limited)


def _columns_of(entries: Sequence[Entry]) -> tuple[Column, ...]:
    """Return the lines that are in order and belong together."""
    columns = (
        tuple(slot.number - 1 if slot and slot.in_order else ABSENT for slot in entry.slots)
        for entry in entries
    )
    return tuple(column for column in columns if column.count(ABSENT) < len(column) - 1)


def _keys_of(files: Sequence[TextFile]) -> list[list[str]]:
    return [[line.key for line in file.lines] for file in files]


def with_quality(comparison: Comparison) -> Comparison:
    """Return the comparison with the quality of its alignment, if the files are small enough."""
    keys, minimum = _keys_of(comparison.files), comparison.profile.similarity
    found = value_and_bound(keys, minimum, _columns_of(comparison.entries))
    return replace(comparison, quality=Quality(*found) if found else None)


def to_rank(comparison: Comparison) -> tuple[list[list[str]], float, tuple[Column, ...]]:
    """Return what best_alignments has to know: all keys, the similarity and one alignment.

    Raises:
        InputError: The files are so large that no limit could be kept.
    """
    ranking = comparison.ranking
    known = ranking.alignments[0].columns if ranking else _columns_of(comparison.entries)
    keys = _keys_of(comparison.files)
    if is_too_large(keys, known):
        raise InputError("the files are too large to search for the best alignment")
    return keys, comparison.profile.similarity, known


def rank(comparison: Comparison, count: int, limits: Limits) -> Ranking:
    """Search for the best alignments, starting from the one of a comparison."""
    return best_alignments(*to_rank(comparison), count, limits)


def _all_columns(
    files: Sequence[TextFile], order: Sequence[int], alignment: Sequence[Column]
) -> Iterator[_Column]:
    """Yield the columns of an alignment, and each other line alone in front of the next one."""
    done = [0] * len(files)

    def column(lines: Mapping[int, int]) -> _Column:
        first = next(file for file in order if file in lines)
        slots = (
            Slot(lines[f] + 1, in_order=True) if f in lines else None for f in range(len(done))
        )
        return _Column(first, files[first].lines[lines[first]].key, tuple(slots))

    end = tuple(len(file.lines) for file in files)
    for lines in (*alignment, end):
        for file in order:
            if lines[file] != ABSENT:
                for line in range(done[file], lines[file]):
                    yield column({file: line})
                done[file] = lines[file] + 1
        if lines is not end:
            yield column({file: line for file, line in enumerate(lines) if line != ABSENT})


def aligned(comparison: Comparison, ranking: Ranking, number: int) -> Comparison:
    """Return the comparison with one of the best alignments.

    Moved lines are searched among the others afterwards. Two lines that would fit in order are
    left alone, because this alignment has decided against them.
    """
    files, reference, profile = comparison.files, comparison.reference, comparison.profile
    order = sorted(range(len(files)), key=lambda file: file != reference)
    alignment = ranking.alignments[number]
    columns = list(_all_columns(files, order, alignment.columns))
    limited: set[tuple[int, Slot | None]] = set()
    for place, file in enumerate(order):
        rest: dict[int, str] = {}
        anchors: list[tuple[int, int]] = []
        others: dict[bool, dict[int, str]] = {True: {}, False: {}}
        for i, column in enumerate(columns):
            slot, is_alone = column.slots[file], column.slots.count(None) == len(files) - 1
            if slot and is_alone:
                rest[slot.number - 1] = column.key
            elif slot:
                anchors.append((i, slot.number - 1))
            elif not is_alone or column.first in order[:place]:
                others[column.first == reference][i] = column.key
        moved: dict[int, int] = {}
        for some in others.values():
            pairs = _pair_up(some, rest, anchors, profile)
            moved |= pairs.moved
            limited.update(columns[i].line for i in pairs.limited)
            rest = {j: key for j, key in rest.items() if j not in pairs.moved.values()}
        arrived = {Slot(j + 1, in_order=True) for j in moved.values()}
        columns = [
            column.with_line(file, moved[i], in_order=False) if i in moved else column
            for i, column in enumerate(columns)
            if column.first != file or column.slots[file] not in arrived
        ]
    entries = tuple(column.entry() for column in columns)
    quality = Quality(alignment.value, ranking.bound)
    return Comparison(files, profile, reference, entries, len(limited), quality, ranking, number)


def _text_file(source: Source, profile: Profile) -> TextFile:
    lines = (
        Line(number, raw, comparison_key(profile, raw))
        for number, raw in enumerate(source.lines, start=1)
    )
    return TextFile(source.name, tuple(lines))


def compare(sources: Sequence[Source], profile: Profile, reference: int = 0) -> Comparison:
    if not 2 <= len(sources) <= MAX_FILES:
        raise InputError(f"{len(sources)} files given, but 2 to {MAX_FILES} can be compared")
    files = tuple(_text_file(source, profile) for source in sources)
    entries, limited = _entries(files, reference, profile)
    return Comparison(files, profile, reference, entries, limited)


def rule_counts(comparison: Comparison, file: int) -> tuple[int, ...]:
    """Return per rule in how many pairs with the reference file the hidden text differs."""
    profile = comparison.profile
    counts = [0] * len(profile.rules)
    for entry in comparison.entries:
        old, new = entry.slots[comparison.reference], entry.slots[file]
        if old is None or new is None:
            continue
        before, after = comparison.line(comparison.reference, old), comparison.line(file, new)
        if before.raw != after.raw:
            for rule in differing_rules(profile, before.raw, after.raw):
                counts[rule] += 1
    return tuple(counts)
