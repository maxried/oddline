"""The view model shows every line exactly once and counts everything that it hides."""

import itertools
import re
from collections.abc import Iterable, Sequence
from dataclasses import replace

import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from rapidfuzz.distance import LCSseq

from corpus.tools.generate import CompareCase
from oddline.engine.diff import compare
from oddline.engine.model import UNREMARKABLE, Entry, Slot, Status
from oddline.engine.profiles import (
    NONE,
    Profile,
    Rule,
    RuleKind,
    _spans,
    comparison_key,
    key_parts,
    select,
)
from oddline.engine.read import decode, source
from oddline.viewmodel import highlight
from oddline.viewmodel.highlight import line_marks
from oddline.viewmodel.table import MOVED, Table
from oddline.viewmodel.text import Mark
from oddline.viewmodel.view import HiddenRows, Only, View
from tests.corpus_files import all_pairs, compare_cases, log
from tests.quality import compared

FILTERS = (Status.EQUAL, Status.MASKED, Status.MOVED)


def shown_numbers(view: View, file: int) -> list[int]:
    rows = (view.table.rows[item] for item in view.visible if isinstance(item, int))
    return [number for row in rows if (number := row.numbers[file])]


def is_special(table: Table, index: int, file: int, only: Only) -> bool:
    """Say what the two filters promise, straight from the lines."""
    if only is Only.HERE:
        *others, own_file = sorted(
            table.comparison.files, key=lambda f: f is table.comparison.files[file]
        )
        number = table.rows[index].numbers[file]
        return number is not None and all(
            own_file.lines[number - 1].key != line.key for other in others for line in other.lines
        )
    entry = table.rows[index].entry
    lines = [slot and table.comparison.line(f, slot).key for f, slot in enumerate(entry.slots)]
    own = lines.pop(file)
    return lines[0] is not None and set(lines) == {lines[0]} and own != lines[0]


def assert_special_filters_are_right(table: Table) -> None:
    for file in range(1, len(table.comparison.files)):
        for only, hidden in itertools.product(Only, ((), (Status.MOVED,))):
            view = View(table, frozenset(hidden), (0, file)).with_only(only)
            shown = {item for item in view.visible if isinstance(item, int)}
            assert shown == {
                index
                for index, statuses in enumerate(table.statuses)
                if is_special(table, index, file, only) and not (hidden and statuses <= set(hidden))
            }
            assert view.with_only(only).visible == View(table, frozenset(hidden)).visible
            for number, text in enumerate(table.comparison.files):
                lines = shown_numbers(view, number)
                assert len(lines) + view.hidden_lines[number] == len(text.lines)


def assert_nothing_is_lost(table: Table) -> None:
    for size in range(len(FILTERS) + 1):
        for hidden in itertools.combinations(FILTERS, size):
            view = View(table, frozenset(hidden))
            for file, text in enumerate(table.comparison.files):
                shown = shown_numbers(view, file)
                assert shown == sorted(set(shown))
                assert len(shown) + view.hidden_lines[file] == len(text.lines)
                if not hidden:
                    assert shown == list(range(1, len(text.lines) + 1))
            done = [0] * len(table.comparison.files)
            for item in view.visible:
                # At every place the lines above, shown or counted there, are all of the file.
                if isinstance(item, HiddenRows):
                    done = [
                        number + more
                        for number, more in zip(done, view.lines_in(item), strict=True)
                    ]
                else:
                    for file, number in enumerate(table.rows[item].numbers):
                        if number is not None:
                            done[file] += 1
                            assert number == done[file]
                if isinstance(item, HiddenRows):
                    # The run says how many of the lines from its first row on are hidden.
                    assert table.statuses[item.rows.start] <= set(hidden)
                else:
                    assert not hidden or not table.statuses[item] <= set(hidden)


@pytest.mark.parametrize("name", all_pairs())
def test_visible_and_hidden_lines_add_up_to_the_file(name: str) -> None:
    assert_nothing_is_lost(Table.of(compared(*all_pairs()[name])))


lines = st.lists(
    st.sampled_from([b"alpha one\n", b"alpha two\n", b"beta three\n", b"}\n", b"gamma\n"]),
    max_size=9,
)


def table_of(left: Iterable[bytes], right: Iterable[bytes]) -> Table:
    files = source("left", b"".join(left)), source("right", b"".join(right))
    return Table.of(compare(files, NONE))


@given(lines, lines)
def test_random_files(left: list[bytes], right: list[bytes]) -> None:
    assert_nothing_is_lost(table_of(left, right))
    assert_rows_agree_with_the_comparison(table_of(left, right))


@pytest.mark.parametrize("case", compare_cases()[100:], ids=lambda case: case.name)
def test_three_to_five_files(case: CompareCase) -> None:
    table = Table.of(compared(*case.files))
    assert_nothing_is_lost(table)
    assert_special_filters_are_right(table)


several = st.lists(lines, min_size=2, max_size=5)


@given(several)
def test_random_groups_of_files(contents: list[list[bytes]]) -> None:
    files = [source(str(n), b"".join(content)) for n, content in enumerate(contents)]
    table = Table.of(compare(files, NONE))
    assert_nothing_is_lost(table)
    assert_special_filters_are_right(table)


def assert_views_are_right(table: Table) -> None:
    """Statuses, differences and moved lines for every two files, whatever the reference is."""
    reference = table.comparison.reference
    files = range(len(table.comparison.files))
    for index, row in enumerate(table.rows):
        has_line = [number is not None for number in row.numbers]
        expected = [
            table.comparison.status(row.entry, file)
            if has_line[file] or has_line[reference]
            else None
            for file in files
        ]
        assert [table.status(index, file) for file in files] == expected
        assert table.statuses[index] == {*expected[:reference], *expected[reference + 1 :]} - {None}
    for columns in itertools.permutations(files, 2):
        view = View(table, frozenset({Status.EQUAL}), columns)
        marked = [
            {table.status(item, file) for file in columns if file != reference}
            if isinstance(item, int)
            else set()
            for item in view.visible
        ]
        assert [place for run in view.differences for place in run] == [
            place for place, statuses in enumerate(marked) if statuses - {*UNREMARKABLE, None}
        ]
        assert all(a.stop < b.start for a, b in itertools.pairwise(view.differences))
        moved = [place for place, statuses in enumerate(marked) if statuses & MOVED]
        for position in range(-1, len(marked)):
            later = [place for place in moved if place > position]
            assert view.next_moved(position) == next(iter([*later, *moved]), None)


@given(several, st.integers(0, 4))
def test_views_with_every_reference(contents: list[list[bytes]], reference: int) -> None:
    files = [source(str(n), b"".join(content)) for n, content in enumerate(contents)]
    table = Table.of(compare(files, NONE, reference % len(files)))
    assert_nothing_is_lost(table)
    assert_views_are_right(table)


def test_rule_counts_belong_to_their_file() -> None:
    logs = [log(name) for name in ("baseline-1", "cpu-model", "machine-type", "ram")]
    sources = [source(str(n), content) for n, content in enumerate(logs)]
    table = Table.of(compare(sources, select("dmesg", sources), reference=2))
    alone = [Table.of(compared(logs[2], other)).rule_counts[1] for other in logs]
    assert list(table.rule_counts) == alone
    assert len(set(alone)) == len(logs)


def test_search_covers_every_file() -> None:
    table = Table.of(compared(b"a\n", b"a\nb\n", b"a\nc\n", b"a\nd\n"))
    for file, text in enumerate("bcd", start=1):
        (row,) = table.search(text)
        assert table.rows[row].numbers[file] == 2


def test_changes_are_marked_against_the_reference_or_else_the_file_next_to_it() -> None:
    def changed(table: Table, columns: tuple[int, int]) -> list[str]:
        view = View(table, columns=columns)
        result = []
        for file in columns:
            line = view.line(view.table.rows[1].entry, file)
            assert line
            marked = zip(line.text, line.marks, strict=True)
            result.append("".join(char for char, mark in marked if mark == Mark.CHANGED))
        return result

    contents = [b"same\n%s\n" % line for line in (b"use 1 of a", b"use 2 of a", b"use 1 of b")]
    table = Table.of(compared(*contents))
    # The same table is used again when another file is shown.
    for _ in range(2):
        assert changed(table, (0, 1)) == ["1", "2"]
        assert changed(table, (0, 2)) == ["a", "b"]
        assert changed(table, (1, 2)) == ["2", "b"]
    # Without a line of the reference only the other one is left to compare with.
    contents = [b"same\n", b"same\nuse 1 of a\n", b"same\nuse 2 of a\n"]
    assert changed(Table.of(compared(*contents)), (1, 2)) == ["1", "2"]


def test_all_places_of_a_line_that_has_moved_in_two_files() -> None:
    lines = [b"this is line %d\n" % number for number in range(7)]
    first, *rest = lines
    contents = [lines, [*rest, first], [*rest[:3], first, *rest[3:]]]
    table = Table.of(compared(*(b"".join(content) for content in contents)))
    places = [index for index, row in enumerate(table.rows) if row.entry == table.rows[0].entry]
    assert len(places) == 3
    index: int | None = 0
    visited = []
    for _ in range(4):
        assert index is not None
        visited.append(index)
        index = table.counterpart(index)
    assert sorted(visited[:3]) == places
    assert visited[3] == 0


CHANGED_LOGS = ("cpu-count", "cpu-model", "machine-type", "ram", "virtio-blk")


@pytest.mark.parametrize("name", CHANGED_LOGS)
@pytest.mark.parametrize("place", range(4))
def test_new_lines_of_one_boot_stand_out_from_three_others(name: str, place: int) -> None:
    logs = [log(other) for other in ("baseline-1", "baseline-2", "baseline-3")]
    logs.insert(place, log(name))
    table = Table.of(compared(*logs))
    view = View(table, columns=(1 if place == 0 else 0, place)).with_only(Only.HERE)
    known = {
        line.key
        for n, file in enumerate(table.comparison.files)
        if n != place
        for line in file.lines
    }
    lines = table.comparison.files[place].lines
    new = [number for number, line in enumerate(lines, start=1) if line.key not in known]
    assert shown_numbers(view, place) == new
    assert len(new) >= 7


def test_navigation_follows_the_file_on_the_right() -> None:
    view = View(Table.of(compared(b"1\n2\n3\n", b"x\n2\n3\n", b"1\n2\ny\n")))
    first = [
        view.table.rows[i].numbers for i in (view.row_at(run.start) for run in view.differences)
    ]
    second = replace(view, columns=(0, 2))
    last = [
        view.table.rows[i].numbers for i in (second.row_at(run.start) for run in second.differences)
    ]
    assert (first, last) == ([(1, None, 1)], [(3, 3, None)])


PARTS = 16


@pytest.mark.parametrize("part", range(PARTS))
def test_all_short_files(part: int) -> None:
    """All pairs of files up to 5 lines over 3 lines, two of them similar to each other."""
    symbols = (b"alpha one\n", b"alpha two\n", b"}\n")
    files = [chosen for size in range(6) for chosen in itertools.product(symbols, repeat=size)]
    for left, right in itertools.islice(itertools.product(files, repeat=2), part, None, PARTS):
        table = table_of(left, right)
        assert_nothing_is_lost(table)
        assert_rows_agree_with_the_comparison(table)


def assert_rows_agree_with_the_comparison(table: Table) -> None:
    """Moved lines have a row of their own on each side, and these refer to each other."""
    for index, row in enumerate(table.rows):
        other = table.counterpart(index)
        status = table.status(index, 1)
        assert table.statuses[index] == {status}
        assert status is table.comparison.status(row.entry, 1)
        if status in {Status.MOVED, Status.MOVED_CHANGED}:
            assert other is not None
            assert table.counterpart(other) == index
            (missing,) = (file for file in range(2) if row.numbers[file] is None)
            assert table.elsewhere(index, missing) == (
                table.rows[other].numbers[missing],
                other > index,
            )
        else:
            assert other is None
            assert row.numbers == tuple(slot and slot.number for slot in row.entry.slots)
    total = sum((sum(counts.values()) for counts in table.counts[1:]), 0)
    assert total == len(table.comparison.entries)


def test_navigation_reaches_every_difference_in_both_directions() -> None:
    table = Table.of(compared(log("baseline-1"), log("machine-type")))
    for hidden in ((), FILTERS[:1], FILTERS[:2], FILTERS):
        view = View(table, frozenset(hidden))

        def walk(position: int | None, forward: bool, view: View = view) -> Iterable[int]:
            while position is not None:
                yield position
                step = view.next_difference if forward else view.previous_difference
                position = step(position)

        down = list(walk(view.next_difference(-1), True))
        assert down == list(walk(view.previous_difference(len(view.visible)), False))[::-1]
        starts = [
            position
            for position, item in enumerate(view.visible)
            if isinstance(item, int)
            and not table.statuses[item] <= UNREMARKABLE
            and (
                position == 0
                or not isinstance(before := view.visible[position - 1], int)
                or table.statuses[before] <= UNREMARKABLE
            )
        ]
        assert down == starts == [run.start for run in view.differences]
        assert starts


def test_every_moved_line_can_be_reached() -> None:
    view = View(Table.of(compared(log("baseline-1"), log("machine-type"))))
    moved = [
        position
        for position, statuses in enumerate(view.table.statuses)
        if statuses & {Status.MOVED, Status.MOVED_CHANGED}
    ]
    assert len(moved) == 4  # Both places of two lines
    position, seen = 0, []
    for _ in range(len(moved) + 1):
        position = view.next_moved(position) or 0
        seen.append(position)
    # After the last one it starts again.
    assert seen == [*moved, moved[0]]
    nothing = View(Table.of(compared(b"a\n", b"b\n")))
    assert nothing.next_moved(0) is None


def test_positions_stay_when_a_filter_changes() -> None:
    view = View(Table.of(compared(log("baseline-1"), log("ram"))))
    filtered = view.with_toggled(Status.MASKED)
    for index in range(len(view.table.rows)):
        position = filtered.position_of(index)
        item = filtered.visible[position]
        if isinstance(item, HiddenRows):
            assert filtered.row_at(position) <= index
            assert view.table.statuses[index] == {Status.MASKED}
        else:
            assert item == index
    assert filtered.with_toggled(Status.MASKED) == view


def test_search_covers_both_files_and_ignores_case() -> None:
    table = Table.of(compared(b"Alpha\nbeta\n", b"beta\nGAMMA alpha\n"))
    assert [table.rows[index].numbers for index in table.search("ALPHA")] == [(1, None), (None, 2)]
    assert table.search("nothing") == ()


def test_search_finds_what_is_shown() -> None:
    lines = "Tab\there\nstra\u00dfe\r\n\x1b[31mred\u202e\n".encode() + b"\xff\n"
    table = Table.of(compare([source("a", lines), source("b", lines)], NONE))
    for row, text in enumerate(("tab HERE", "STRASSE\u240d", "\u241b[31mRED<u+202e>", "<ff>")):
        assert table.search(text) == (row,)


def test_search_finds_spaces_and_a_missing_newline() -> None:
    lines = b"a b\nend  \nend\nlast"
    table = Table.of(compare([source("a", lines), source("b", lines)], NONE))
    assert table.search("end ") == (1,)
    assert table.search("end") == (1, 2)
    assert table.search("last<no newline>") == table.search("<NO") == (3,)


def marked(left: bytes, right: bytes, mark: Mark) -> list[str]:
    """Return the marked text of the first line of both files."""
    comparison = compared(left, right)
    entry = comparison.entries[0]
    result = []
    for file in range(2):
        text = comparison.files[file].lines[0].raw.decode()
        marks = line_marks(comparison, entry, file, 1 - file)
        assert len(marks) == len(text)
        result.append("".join(c for c, m in zip(text, marks, strict=True) if m == mark))
    return result


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (
            b"AuthenticationMethods for group staff: publickey password\n",
            b"AuthenticationMethods for group staff: password publickey\n",
        ),
        (
            b"Spectre V2 : Enabling Speculation Barrier for firmware calls\n",
            b"Spectre V2 : Enabling Restricted Speculation for firmware calls\n",
        ),
    ],
)
def test_both_sides_agree_on_what_has_changed(left: bytes, right: bytes) -> None:
    """There are several longest common parts, and each line alone could choose another one."""
    for pair in ((left, right), (right, left)):
        unchanged, same = marked(*pair, Mark.NORMAL)
        assert unchanged == same
        assert all(marked(*pair, Mark.CHANGED))


def test_changes_are_marked_but_never_what_the_profile_ignores() -> None:
    left = b"[    1.000001] BAR 0 [mem 0xfebd4000] at 2400.1 MHz\n"
    right = b"[    2.000002] BAR 0 [mem 0xfebd5000] at 2399.8 MHz\n"
    assert marked(left, right, Mark.CHANGED) == ["0xfebd4000", "0xfebd5000"]
    assert marked(left, right, Mark.IGNORED) == ["[    1.000001] 2400.1", "[    2.000002] 2399.8"]


def test_only_the_changed_words_of_a_long_line_are_marked() -> None:
    words = [f"word{n}" for n in range(100)]
    changed = [
        "first" if n == 10 else "second" if n == 90 else word for n, word in enumerate(words)
    ]
    left, right = (" ".join(line).encode() + b"\n" for line in (words, changed))
    assert marked(left, right, Mark.CHANGED) == ["word10word90", "firstsecond"]


def test_a_value_that_only_one_side_has_is_a_change() -> None:
    left = b"[    1.0] clock runs at 2400.1 MHz now\n"
    right = b"[    1.0] clock runs at MHz now\n"
    assert "2400.1" in marked(left, right, Mark.CHANGED)[0]


def test_text_next_to_an_ignored_value_does_not_mark_it() -> None:
    left = b"[    1.0] cpufreq: limit 2400.1 MHz reached\n"
    right = b"[    1.0] cpufreq: limit <2400.1 MHz reached\n"
    assert marked(left, right, Mark.CHANGED) == ["", "<"]


TOKENS = st.lists(st.sampled_from(["<", ">", "N", " ", "12", "3"]), max_size=8)


@pytest.mark.parametrize("stand_in", ["<N>", "N"])
@given(left=TOKENS, right=TOKENS)
def test_placeholders_are_marked_like_words(
    stand_in: str, left: list[str], right: list[str]
) -> None:
    """The lines contain the characters of the placeholder as well."""
    numbers = replace(NONE, rules=(Rule("number", RuleKind.MASK, re.compile(r"\d+"), stand_in),))
    # Neighboring numbers, letters and spaces are one word.
    words = [re.findall(r"\d+|N+|[<>]|\s+", f"{''.join(side)}\n") for side in (left, right)]
    kinds = [["number" if word.isdigit() else word for word in side] for side in words]
    texts = ["".join(side).encode() for side in words]
    comparison = compare([source("a", texts[0]), source("b", texts[1])], numbers)
    entry = Entry((Slot(1, in_order=True), Slot(1, in_order=True)))
    if len({file.lines[0].key for file in comparison.files}) == 1:
        return
    unchanged = []
    for file, own in enumerate(kinds):
        marks = iter(line_marks(comparison, entry, file, 1 - file))
        per_word = [{next(marks) for _ in word} for word in words[file]]
        assert all(len(found) == 1 for found in per_word)
        same = []
        for kind, (mark,) in zip(own, per_word, strict=True):
            if mark != Mark.CHANGED:
                same.append(kind)
                assert mark == (Mark.IGNORED if kind == "number" else Mark.NORMAL)
        unchanged.append(same)
    assert unchanged[0] == unchanged[1]
    assert len(unchanged[0]) == LCSseq.similarity(*kinds)


def test_a_different_line_ending_is_marked() -> None:
    assert marked(b"the same text\r\n", b"the same text\n", Mark.CHANGED) == ["\r\n", "\n"]


words = st.lists(st.sampled_from(["a", "b", "12", " "]), max_size=12)


def assert_changed_words_are_right(own: list[str], other: list[str], is_long: bool) -> None:
    changed = highlight._changed_words(own, other)
    marked, other_marked = ({index for some in side for index in some} for side in changed)
    same = [word for index, word in enumerate(own) if index not in marked]
    assert same == [word for index, word in enumerate(other) if index not in other_marked]
    if is_long:
        # Only the common beginning and the common end are the same.
        differ = [a != b for a, b in zip(own, other, strict=False)]
        start = differ.index(True) if True in differ else len(differ)
        ends = zip(own[start:][::-1], other[start:][::-1], strict=False)
        assert same[start:][::-1] == [
            a for a, _ in itertools.takewhile(lambda p: p[0] == p[1], ends)
        ]
        assert same[:start] == own[:start]
    else:
        assert len(same) == LCSseq.similarity(own, other)
    assert marked or other_marked or own == other


@given(words, words, st.booleans())
def test_what_is_not_marked_occurs_in_both_lines(
    own: list[str], other: list[str], is_long: bool
) -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(highlight, "MAX_WORDS", 0 if is_long else 100)
        assert_changed_words_are_right(own, other, is_long)


@pytest.mark.parametrize("is_long", [True, False])
def test_changed_words_of_every_short_pair(is_long: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """Up to length 5 over 3 words"""
    monkeypatch.setattr(highlight, "MAX_WORDS", 0 if is_long else 100)
    lines = [list(line) for size in range(6) for line in itertools.product("ab ", repeat=size)]
    for own, other in itertools.product(lines, repeat=2):
        assert_changed_words_are_right(own, other, is_long)


RULES = (
    Rule("time", RuleKind.PREFIX, re.compile(r"\[\d+\] "), ""),
    Rule("number", RuleKind.MASK, re.compile(r"\d+"), "<N>"),
    Rule("word", RuleKind.MASK, re.compile(r"x(?P<hide>[a<N>]+)"), "~"),
    Rule("nothing", RuleKind.MASK, re.compile(r"b+"), ""),
    Rule("optional", RuleKind.PREFIX, re.compile(r"1*(?=x)"), ""),
)


@given(
    st.text(st.sampled_from("[1] xab<N>~\r"), max_size=20),
    st.sampled_from(["", "\n", "\r\n"]),
    st.lists(st.sampled_from(RULES), max_size=4),
)
@example("xa1a", "\n", [RULES[1], RULES[2]])  # a rule that hides more than one part
def test_parts_of_the_comparison_key(body: str, ending: str, rules: list[Rule]) -> None:
    assert_parts_are_right((body + ending).encode(), rules)


def test_parts_of_every_short_key() -> None:
    """Texts up to length 5 over 3 characters with every order of up to 3 rules"""
    texts = ["".join(text) for size in range(6) for text in itertools.product("1xb", repeat=size)]
    orders = [order for size in range(4) for order in itertools.permutations(RULES, size)]
    for text, rules in itertools.product(texts, orders):
        assert_parts_are_right(text.encode(), rules)


def assert_parts_are_right(raw: bytes, rules: Sequence[Rule]) -> None:
    """Compare with a mapping of every single character."""
    profile = Profile("test", tuple(rules), 0.8, 4)
    key = comparison_key(profile, raw)
    text = raw.decode()
    has_line_feed = text.endswith("\n")
    size = len(text) - has_line_feed - (has_line_feed and text.endswith("\r\n"))
    origins = [range(i, i + 1) for i in range(len(text))]
    placed = [False] * len(text)
    current = text[:size]
    for rule in rules:
        for start, stop in reversed(_spans(rule, current)):
            hidden = range(origins[start].start, origins[stop - 1].stop)
            origins[start:stop] = [hidden] * len(rule.replace)
            placed[start:stop] = [True] * len(rule.replace)
            current = current[:start] + rule.replace + current[stop:]
    parts = key_parts(profile, raw)
    assert [i for part in parts for i in part.key] == list(range(len(key)))
    for part in parts:
        for i in part.key:
            assert part.is_placeholder == placed[i]
            if part.is_placeholder:
                assert part.line == origins[i]
            else:
                assert part.line[i - part.key.start] == origins[i].start
                assert key[i] == text[origins[i].start]


@pytest.mark.parametrize("name", [name for name in all_pairs() if not name.startswith("compare")])
def test_lines_have_marks_exactly_if_their_keys_differ(name: str) -> None:
    """And what is not marked is the same text on both sides."""
    comparison = compared(*all_pairs()[name])
    for entry in comparison.entries:
        slots = [slot for slot in entry.slots if slot]
        if len(slots) == 2:
            keys = {comparison.line(file, slot).key for file, slot in enumerate(slots)}
            marks = [line_marks(comparison, entry, file, 1 - file) for file in range(2)]
            assert any(Mark.CHANGED in side for side in marks) == (len(keys) == 2)
            left, right = (
                [
                    char
                    for char, mark in zip(
                        decode(comparison.line(file, slot).raw), side, strict=True
                    )
                    if mark == Mark.NORMAL
                ]
                for file, (slot, side) in enumerate(zip(slots, marks, strict=True))
            )
            assert left == right
