"""The result of a merge is what the decisions say, and undo leads back to the start."""

import itertools
import random
from collections.abc import Sequence

import pytest
from hypothesis import given
from hypothesis import strategies as st

from corpus.tools import generate
from oddline.engine import similar
from oddline.engine.diff import blocks, compare
from oddline.engine.merge import Choice, Origin
from oddline.engine.model import Block, Status
from oddline.engine.profiles import FOR_MERGE
from oddline.engine.read import source, split_lines
from oddline.viewmodel.merge import Decision, Merge
from oddline.viewmodel.table import Table
from oddline.viewmodel.view import View
from tests.corpus_files import all_pairs, config_triples


def merge_table(*contents: bytes) -> Table:
    """Compare a target and a source, or a base, a target and a source."""
    names = ("base", "target", "source")[-len(contents) :]
    return Table.of(
        compare([source(*file) for file in zip(names, contents, strict=True)], FOR_MERGE)
    )


def merge_of(*contents: bytes) -> Merge:
    return Merge.of(merge_table(*contents))


def reference(
    target: bytes, other: bytes, blocks: Sequence[Block], choices: Sequence[Choice]
) -> bytes:
    """Replace the taken blocks from the last one to the first, so that the numbers stay right."""
    lines = list(split_lines(target))
    for block, choice in reversed(list(zip(blocks, choices, strict=True))):
        if choice is Choice.TAKE:
            old, new = block.ranges[-2:]
            lines[old.start : old.stop] = split_lines(other)[new.start : new.stop]
    return b"".join(lines)


def limits(lines: range) -> tuple[int, int]:
    """Python takes two empty ranges at different places for equal, but they are not."""
    return lines.start, lines.stop


def places(blocks: Sequence[Block]) -> list[list[tuple[int, int]]]:
    return [list(map(limits, block.ranges)) for block in blocks]


def assert_rows_know_their_block(merge: Merge, table: Table) -> None:
    """A row has a block if and only if its lines differ, and all lines of a block have its rows."""
    files = range(len(table.comparison.files))
    lines: list[set[tuple[int, int]]] = [set() for _ in merge.blocks]
    for row, block in zip(table.rows, merge.block_of_row, strict=True):
        numbers = [(file, n - 1) for file, n in enumerate(row.numbers) if n is not None]
        if block is None:
            content = {table.comparison.files[file].lines[n].raw for file, n in numbers}
            assert (len(numbers), len(content)) == (len(files), 1)
        else:
            lines[block].update(numbers)
    for found, expected in zip(lines, merge.blocks, strict=True):
        assert found == {(file, n) for file, side in enumerate(expected.ranges) for n in side}


def assert_start_follows_from_the_base(merge: Merge, *contents: bytes) -> None:
    sides = [split_lines(content) for content in contents]
    for block, origin, decision in zip(merge.blocks, merge.origins, merge.decisions, strict=True):
        base, target, source = (
            side[lines.start : lines.stop] for side, lines in zip(sides, block.ranges, strict=True)
        )
        expected = {
            (False, True): (Origin.SOURCE, Decision(Choice.TAKE, is_preset=True)),
            (True, False): (Origin.TARGET, Decision(Choice.KEEP, is_preset=True)),
            (True, True): (Origin.CONFLICT, Decision(Choice.UNDECIDED)),
        }[target != base, source != base]
        if target == source:
            expected = (Origin.BOTH, Decision(Choice.KEEP, is_preset=True))
        assert (origin, decision) == expected


def assert_undo_follows_a_list(steps: list[Merge], rng: random.Random) -> None:
    """Undo, redo and decide in any order, and compare with a list and a place in it."""
    merge = steps[-1]
    states = [step.decisions for step in steps]
    place = len(states) - 1
    for action in rng.choices("uuurrd", k=12) if steps[0].blocks else ():
        if action == "d":
            block, choice = rng.randrange(len(merge.blocks)), rng.choice(list(Choice))
            merge = merge.decided(block, choice)
            if merge.decisions != states[place]:
                states[place + 1 :] = [merge.decisions]
                place += 1
        elif action == "u":
            merge, place = merge.undone(), max(0, place - 1)
        else:
            merge, place = merge.redone(), min(len(states) - 1, place + 1)
        assert merge.decisions == states[place]
    # All the way back, forth and back again
    for step, target_place in ((-1, 0), (1, len(states) - 1), (-1, 0)):
        while place != target_place:
            place += step
            merge = merge.undone() if step < 0 else merge.redone()
            assert merge.decisions == states[place]
        assert (merge.undone() if step < 0 else merge.redone()) is merge


def assert_merge_is_right(*contents: bytes, seed: int) -> None:
    target, other = contents[-2:]
    table = merge_table(*contents)
    start = Merge.of(table)
    assert_rows_know_their_block(start, table)
    if len(contents) == 2:
        # A second, independent way to find them
        assert places(start.blocks) == places(blocks(split_lines(target), split_lines(other)))
        assert set(start.decisions) <= {Decision(Choice.UNDECIDED)}
        assert start.result() == target
    else:
        assert_start_follows_from_the_base(start, *contents)
    # No filter hides a line that somebody decides about.
    visible = View(table, frozenset({Status.EQUAL})).visible
    assert {i for i, block in enumerate(start.block_of_row) if block is not None} == {
        item for item in visible if isinstance(item, int)
    }
    assert start.result() == reference(target, other, start.blocks, start.choices)
    assert start.all_taken().result() == other
    assert not any(decision.is_preset for decision in start.all_taken().decisions)
    kept = start.undecided_kept()
    assert kept.decisions == tuple(
        Decision(Choice.KEEP) if decision.choice is Choice.UNDECIDED else decision
        for decision in start.decisions
    )
    rng = random.Random(seed)
    merge, steps = start, [start]
    for _ in range(min(10, 3 * len(start.blocks))):
        merge = merge.decided(rng.randrange(len(start.blocks)), rng.choice(list(Choice)))
        if merge is not steps[-1]:
            steps.append(merge)
        assert merge.result() == reference(target, other, merge.blocks, merge.choices)
    choices = tuple(rng.choice(list(Choice)) for _ in start.blocks)
    for block, choice in enumerate(choices):
        merge = merge.decided(block, choice)
        if merge is not steps[-1]:
            steps.append(merge)
    assert merge.decisions == tuple(map(Decision, choices))
    assert merge.result() == reference(target, other, merge.blocks, choices)
    assert_undo_follows_a_list(steps, rng)


@pytest.mark.parametrize("name", all_pairs())
def test_every_pair_of_the_corpus(name: str) -> None:
    files = [content for content in all_pairs()[name] if b"\0" not in content]
    if len(files) == 2:
        for seed, (target, other) in enumerate((files, files[::-1])):
            assert_merge_is_right(target, other, seed=seed)


@pytest.mark.parametrize("name", config_triples())
def test_every_triple_of_the_corpus(name: str) -> None:
    for seed, contents in enumerate(itertools.permutations(config_triples()[name])):
        assert_merge_is_right(*contents, seed=seed)


def test_generated_merges() -> None:
    for seed, case in enumerate(generate.merge_cases(generate.DEFAULT_SEED)):
        assert_merge_is_right(case.base, case.target, case.source, seed=seed)


PARTS = 16


@pytest.mark.parametrize("part", range(PARTS))
def test_every_short_input_with_every_decision(part: int) -> None:
    """All pairs up to length 5 over 3 lines, of which one has no line end if it is the last."""
    texts = [
        "".join(lines)
        for size in range(6)
        for lines in itertools.product(("a\n", "b\n", "c\n"), repeat=size)
    ]
    texts = [text[:-1] if text.endswith("c\n") else text for text in texts]
    for one, two in itertools.islice(itertools.product(texts, repeat=2), part, None, PARTS):
        target, other = one.encode(), two.encode()
        merge = merge_of(target, other)
        assert merge.all_taken().result() == other
        assert merge.undecided_kept().result() == merge.result() == target
        for choices in itertools.product((Choice.TAKE, Choice.KEEP), repeat=len(merge.blocks)):
            decided = merge
            for block, choice in enumerate(choices):
                decided = decided.decided(block, choice)
            assert decided.result() == reference(target, other, merge.blocks, choices)


contents = st.lists(
    st.sampled_from([b"alpha one\n", b"alpha two\n", b"alpha two", b"}\n", b"\r\n", b"gamma\n"]),
    max_size=12,
).map(b"".join)


@given(contents, contents, st.integers(0, 99))
def test_random_input(target: bytes, other: bytes, seed: int) -> None:
    assert_merge_is_right(target, other, seed=seed)


@given(contents, contents, contents, st.integers(0, 99))
def test_random_input_with_a_base(base: bytes, target: bytes, other: bytes, seed: int) -> None:
    assert_merge_is_right(base, target, other, seed=seed)


@given(contents, contents, st.integers(0, 99))
def test_no_line_of_a_merge_counts_as_moved(target: bytes, other: bytes, seed: int) -> None:
    """Whoever takes one half of a moved line must see that it is only one half."""
    lines = [*split_lines(target), *(b"a line that is long enough %d\n" % n for n in range(4))]
    random.Random(seed).shuffle(lines)
    comparison = compare([source("t", b"".join(lines)), source("s", other + target)], FOR_MERGE)
    assert not {Status.MOVED, Status.MOVED_CHANGED} & {
        comparison.status(entry, 1) for entry in comparison.entries
    }


@given(contents, contents, st.integers(0, 99))
def test_only_kept_blocks_are_decided_after_comparing_again(
    target: bytes, other: bytes, seed: int
) -> None:
    before = merge_of(target, other)
    rng = random.Random(seed)
    for block in range(len(before.blocks)):
        before = before.decided(block, rng.choice(list(Choice)))

    def content(merge: Merge) -> list[tuple[object, Choice]]:
        lines = [line.raw for line in merge.comparison.files[0].lines]
        return [
            ((lines[block.ranges[0].start : block.ranges[0].stop], limits(block.ranges[1])), choice)
            for block, choice in zip(merge.blocks, merge.choices, strict=True)
        ]

    kept = [block for block, choice in content(before) if choice is Choice.KEEP]
    # Somebody else can restore the old content. Then nothing may seem to be taken without a key.
    assert content(before.written().carried_to(merge_table(target, other))) == [
        (found, choice if choice is Choice.KEEP else Choice.UNDECIDED)
        for found, choice in content(before)
    ]
    after = before.carried_to(merge_table(before.result(), other))
    for found, choice in content(after):
        assert choice is (Choice.KEEP if found in kept else Choice.UNDECIDED)
    assert (after.past, after.future) == ((), ())
    assert after.result() == before.result()


def assert_nothing_is_lost_by_saving(before: Merge) -> None:
    """All groups that were not taken are still there with their decisions, and nothing else is."""
    saved = before.saved_comparison()
    *base, target, other = saved.files
    assert b"".join(line.raw for line in target.lines) == before.result()
    assert (*base, other) == (*before.comparison.files[:-2], before.comparison.files[-1])
    # Every line once and in order
    for file, lines in enumerate(file.lines for file in saved.files):
        assert [line.number for line in lines] == list(range(1, len(lines) + 1))
        slots = [slot for entry in saved.entries if (slot := entry.slots[file])]
        assert [slot.number for slot in slots] == list(range(1, len(lines) + 1))
        assert all(slot.in_order for slot in slots)

    def groups(merge: Merge) -> list[tuple[list[bytes], list[tuple[int, int]], Decision]]:
        lines = merge.comparison.files[-2].lines
        return [
            (
                [line.raw for line in lines[old.start : old.stop]],
                [*map(limits, others), limits(new)],
                decision,
            )
            for (*others, old, new), decision in zip(
                (block.ranges for block in merge.blocks), merge.decisions, strict=True
            )
        ]

    after = before.carried_to(Table.of(saved))
    wanted = [group for group in groups(before) if group[2].choice is not Choice.TAKE]
    assert [group for group in groups(after) if group in wanted] == wanted
    # With a base a taken change is still a difference from it.
    for found, ranges, _ in (group for group in groups(after) if group not in wanted):
        assert found == [line.raw for line in other.lines[slice(*ranges[-1])]]
    assert (after.past, after.future) == ((), ())
    assert after.result() == before.result()
    assert after.all_taken().result() == b"".join(line.raw for line in other.lines)


def assert_every_row_is_found_after_saving(merge: Merge) -> None:
    """Counted from the end of the result, and every line has to be the one that is there."""
    *_, old, new = merge.comparison.files
    lines = split_lines(merge.result())
    below = len(lines) + 1
    rows = list(zip(merge.comparison.entries, merge.block_of_row, strict=True))
    for row, (entry, block) in reversed(list(enumerate(rows))):
        target, other = entry.slots[-2:]
        is_taken = block is not None and merge.choices[block] is Choice.TAKE
        slot, file = (other, new) if is_taken else (target, old)
        if slot:
            below -= 1
            assert lines[below - 1] == file.lines[slot.number - 1].raw
        index, number = merge.place_after_saving(row)
        assert (merge.comparison.files[index], number) == (
            (new, other.number) if other else (old, below)
        )
    assert below == 1


def with_random_decisions(merge: Merge, seed: int) -> Merge:
    rng = random.Random(seed)
    for block in range(len(merge.blocks)):
        merge = merge.decided(block, rng.choice(list(Choice)))
    return merge


@given(contents, contents, st.integers(0, 99))
def test_saving_random_input(target: bytes, other: bytes, seed: int) -> None:
    merge = with_random_decisions(merge_of(target, other), seed)
    assert_nothing_is_lost_by_saving(merge)
    assert_every_row_is_found_after_saving(merge)


@given(contents, contents, contents, st.integers(0, 99))
def test_saving_random_input_with_a_base(
    base: bytes, target: bytes, other: bytes, seed: int
) -> None:
    merge = merge_of(base, target, other)
    assert_nothing_is_lost_by_saving(merge)
    merge = with_random_decisions(merge, seed)
    assert_nothing_is_lost_by_saving(merge)
    assert_every_row_is_found_after_saving(merge)


@pytest.mark.parametrize("name", all_pairs())
def test_saving_every_pair_of_the_corpus(name: str) -> None:
    files = [content for content in all_pairs()[name] if b"\0" not in content]
    if len(files) == 2:
        merge = merge_of(files[0], files[1])
        for seed in range(5):
            assert_nothing_is_lost_by_saving(with_random_decisions(merge, seed))


@pytest.mark.parametrize("name", config_triples())
def test_saving_every_triple_of_the_corpus(name: str) -> None:
    for seed, contents in enumerate(itertools.permutations(config_triples()[name])):
        merge = merge_of(*contents)
        assert_nothing_is_lost_by_saving(merge)
        assert_nothing_is_lost_by_saving(with_random_decisions(merge, seed))


def test_equal_removed_lines_are_not_mistaken_for_each_other() -> None:
    merge = merge_of(b"a\nb\na\nb\na\nb\n", b"a\na\na\n")
    for kept in range(3):
        decided = merge.decided(kept, Choice.KEEP)
        assert decided.carried_to(Table.of(decided.saved_comparison())).choices == decided.choices


def test_equal_groups_are_not_mistaken_for_each_other() -> None:
    """Only the place in the source tells the first two apart."""
    merge = merge_of(
        b"[a]\nenabled=0\n[b]\nenabled=0\n[c]\nx\n", b"[a]\nenabled=1\n[b]\nenabled=1\n[c]\ny\n"
    ).decided(2, Choice.TAKE)
    for kept, other in ((0, 1), (1, 0)):
        after = merge.decided(kept, Choice.KEEP).carried_to(
            merge_table(merge.result(), b"[a]\nenabled=1\n[b]\nenabled=1\n[c]\ny\n")
        )
        assert (after.choices[kept], after.choices[other]) == (Choice.KEEP, Choice.UNDECIDED)


@given(contents, contents, contents, st.integers(0, 99))
def test_nothing_is_taken_by_itself_after_saving(
    base: bytes, target: bytes, other: bytes, seed: int
) -> None:
    before = merge_of(base, target, other)
    rng = random.Random(seed)
    for block in range(len(before.blocks)):
        if rng.random() < 0.7:
            before = before.decided(block, rng.choice(list(Choice)))
    after = before.written().carried_to(merge_table(base, before.result(), other))
    assert (after.past, after.future) == ((), ())
    # So saving twice never writes a line twice or what somebody has refused in the first place.
    assert after.result() == before.result()


def test_a_line_that_was_written_is_not_taken_again() -> None:
    """A new search can put the added line behind the one that was written just before."""
    base, other = b"alpha one\n", b"alpha one\nalpha one\n"
    before = merge_of(base, b"alpha two\nalpha one\n", other)
    assert before.result() == b"alpha two\nalpha one\nalpha one\n"
    after = before.written().carried_to(merge_table(base, before.result(), other))
    assert after.result() == before.result()


def test_nothing_is_undecided_after_taking_everything() -> None:
    base, other = b"one\n-\ntwo\n", b"ONE\n-\nTWO\n"
    before = merge_of(base, b"ONE\n-\ntwo\n", other)
    assert before.origins == (Origin.BOTH, Origin.SOURCE)
    before = before.all_taken()
    assert before.result() == other
    after = before.written().carried_to(Table.of(before.saved_comparison()))
    assert after.decisions == (Decision(Choice.KEEP, is_preset=True),) * 2


def test_rejected_change_stays_rejected_after_saving() -> None:
    base, other = b"one\n-\ntwo\n-\nthree\n", b"ONE\n-\nTWO\n-\nTHREE\n"
    before = merge_of(base, base, other)
    assert before.choices == (Choice.TAKE,) * 3
    before = before.decided(0, Choice.KEEP)
    after = before.written().carried_to(merge_table(base, before.result(), other))
    assert after.decisions == (
        Decision(Choice.KEEP),
        Decision(Choice.KEEP, is_preset=True),
        Decision(Choice.KEEP, is_preset=True),
    )
    # A change of the source that comes back after editing is only offered.
    after = after.carried_to(merge_table(base, b"ONE\n-\ntwo\n-\nTHREE\n", other))
    assert after.choices == (Choice.KEEP, Choice.UNDECIDED, Choice.KEEP)


def test_confirming_a_preset_is_a_step() -> None:
    start = merge_of(b"a\n", b"a\n", b"b\n")
    confirmed = start.decided(0, Choice.TAKE)
    assert start.count(presets=True) == {Choice.TAKE: 1}
    assert confirmed.count(presets=True) == {}
    assert confirmed.decided(0, Choice.TAKE) is confirmed
    assert confirmed.undone().decisions == start.decisions


def test_lines_of_conflicts_are_those_of_the_target() -> None:
    merge = merge_of(b"1\n2\n3\n4\n5\n", b"new\nnew\n1\n2\n3\nT\n5\n", b"1\n2\n3\nS\n5\n")
    assert merge.undecided_lines() == (6,)


def test_kept_block_is_undecided_again_if_its_lines_change() -> None:
    before = merge_of(b"a\nx\nb\ny\n", b"a\n1\nb\n2\n").undecided_kept()
    keep, undecided = Choice.KEEP, Choice.UNDECIDED
    for target, source_text, choices in (
        (b"new\na\nx\nb\ny\n", b"a\n1\nb\n2\n", (undecided, keep, keep)),
        (b"a\nz\nb\ny\n", b"a\n1\nb\n2\n", (undecided, keep)),
        (b"a\nx\nb\ny\n", b"a\n3\nb\n2\n", (undecided, keep)),
    ):
        assert before.carried_to(merge_table(target, source_text)).choices == choices


def test_limited_search_is_forgotten_when_nothing_is_left(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(similar, "FULL_SEARCH", 0)
    monkeypatch.setattr(similar, "WORK", 0)
    target = b"".join(b"a long line with number %d\n" % n for n in range(4)) + b"same\nleft\n"
    start = merge_of(target, target.replace(b"line", b"text").replace(b"left", b"right"))
    limited = start.comparison.limited
    assert limited > 0
    assert start.decided(0, Choice.TAKE).saved_comparison().limited == limited
    assert start.all_taken().saved_comparison().limited == 0
    # The groups follow from the comparison with the base, which has not changed.
    files = [target, target, target.replace(b"line", b"text")]
    sources = [source(str(number), content) for number, content in enumerate(files)]
    with_base = Merge.of(Table.of(compare(sources, FOR_MERGE)))
    assert with_base.comparison.limited > 0
    saved = with_base.all_taken().saved_comparison()
    assert saved.limited == with_base.comparison.limited


def test_steps_of_undo_and_redo() -> None:
    start = merge_of(b"1\nx\n2\ny\n3\nz\n", b"1\nX\n2\nY\n3\nZ\n")
    assert len(start.blocks) == 3
    taken = start.decided(0, Choice.TAKE)
    kept = taken.undecided_kept()
    assert kept.choices == (Choice.TAKE, Choice.KEEP, Choice.KEEP)
    everything = kept.all_taken()
    assert everything.count() == {Choice.TAKE: 3}
    # "All" is one step, and a decision that changes nothing is none.
    assert everything.undone().choices == kept.choices
    assert everything.all_taken() is everything
    assert everything.undone().undone().undone().choices == start.choices
    assert everything.undone().undone().redone().redone().choices == everything.choices
    # A new decision ends the possibility to redo the old ones.
    other = everything.undone().decided(1, Choice.UNDECIDED)
    assert other.redone() is other
    assert other.undone().choices == kept.choices


def test_next_undecided_block() -> None:
    merge = merge_of(b"1\nx\nxx\n2\ny\n3\n", b"1\nX\n2\n3\nZ\n")
    first_rows = [merge.block_of_row.index(block) for block in range(3)]
    assert [merge.next_undecided(row) for row in (0, *first_rows)] == [*first_rows, first_rows[0]]
    merge = merge.decided(1, Choice.KEEP)
    assert merge.next_undecided(first_rows[0]) == first_rows[2]
    assert merge.all_taken().next_undecided(0) is None
    # The first group begins in the first row.
    merge = merge_of(b"x\na\n", b"y\na\n")
    assert [merge.next_undecided(row) for row in range(3)] == [0, 0, 0]
