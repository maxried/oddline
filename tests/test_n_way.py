"""Three to nine files: every line once, and each file as if it were compared alone."""

import itertools
import json
import random
import string
from collections.abc import Sequence
from dataclasses import replace
from operator import itemgetter

import pytest
from hypothesis import given
from hypothesis import strategies as st

from corpus.tools.generate import DEFAULT_SEED, CompareCase
from oddline.engine import similar
from oddline.engine.diff import compare
from oddline.engine.errors import InputError
from oddline.engine.model import Comparison, Status
from oddline.engine.profiles import NONE, Profile, select
from oddline.engine.read import source
from oddline.engine.report import to_json
from oddline.engine.similar import visible_characters
from tests.contract import raw
from tests.corpus_files import LOGS, compare_cases, log
from tests.large_inputs import unrelated_lines

Pairs = list[tuple[int | None, int | None, Status | None]]


def compared(files: Sequence[bytes], profile: Profile | None = None, ref: int = 0) -> Comparison:
    sources = [source(str(number), content) for number, content in enumerate(files)]
    return compare(sources, profile or select("auto", sources), ref)


def pairs_with_reference(comparison: Comparison, file: int) -> Pairs:
    """Return what the comparison says about one file, in a fixed order."""
    result: Pairs = []
    for entry in comparison.entries:
        old, new = entry.slots[comparison.reference], entry.slots[file]
        if old or new:
            status = comparison.status(entry, file)
            result.append((old.number if old else None, new.number if new else None, status))
    return sorted(result, key=repr)


def assert_comparison_is_right(files: Sequence[bytes], comparison: Comparison) -> None:
    """Check the properties W1 to W4 in docs/proofs/n-way.md."""
    reference, profile = comparison.reference, comparison.profile
    for file, text in enumerate(comparison.files):
        slots = [slot for entry in comparison.entries if (slot := entry.slots[file])]
        assert sorted(slot.number for slot in slots) == list(range(1, len(text.lines) + 1))
        ascending = [slot.number for slot in slots if slot.in_order]
        assert ascending == sorted(ascending)
        if file != reference:
            alone = compared([files[reference], files[file]], profile)
            assert pairs_with_reference(comparison, file) == pairs_with_reference(alone, 1)
    # A long enough line that several files have, but not the reference, is found as the same.
    order = sorted(range(len(files)), key=lambda file: file != reference)
    seen: list[tuple[str, tuple[bool, ...]]] = []
    for entry in comparison.entries:
        if entry.slots[reference] is None:
            first = next(file for file in order if entry.slots[file])
            slot = entry.slots[first]
            assert slot
            key = comparison.line(first, slot).key
            if visible_characters(key) >= profile.min_chars:
                seen.append((key, tuple(slot is not None for slot in entry.slots)))
            others = [s for file, s in enumerate(entry.slots) if s and file != first]
            assert slot.in_order == (not others or any(s.in_order for s in others))
    alone_in = {(key, has.index(True)) for key, has in seen if sum(has) == 1}
    for key, has in seen:
        assert not any(
            (key, file) in alone_in
            for file in range(len(files))
            if not has[file]
            and order.index(file) > min(order.index(f) for f in range(len(files)) if has[f])
        )


@pytest.mark.parametrize("case", compare_cases(DEFAULT_SEED)[100:], ids=lambda case: case.name)
def test_generated_cases(case: CompareCase) -> None:
    files = case.files
    for reference in range(len(files)):
        assert_comparison_is_right(files, compared(files, ref=reference))


@pytest.mark.parametrize("reference", range(9))
def test_nine_real_logs(reference: int) -> None:
    files = [log(path.stem) for path in sorted(LOGS.glob("*.log"))]
    assert len(files) == 9
    assert_comparison_is_right(files, compared(files, ref=reference))


def test_all_short_inputs() -> None:
    texts = [
        b"".join(lines)
        for size in range(4)
        for lines in itertools.product((b"aaaaa\n", b"aaaab\n", b"}\n"), repeat=size)
    ]
    for files in itertools.product(texts, repeat=3):
        assert_comparison_is_right(files, compared(files, NONE))


lines = st.sampled_from(
    [b"alpha one two\n", b"alpha one three\n", b"beta 1 gamma\n", b"beta 2 gamma\n", b"}\n", b"x"]
)
many_files = st.lists(st.lists(lines, max_size=8).map(b"".join), min_size=3, max_size=9)


@given(many_files, st.integers(0, 2))
def test_random_files(files: list[bytes], reference: int) -> None:
    assert_comparison_is_right(files, compared(files, NONE, reference))


def test_number_of_files() -> None:
    for count in (0, 1, 10):
        with pytest.raises(InputError, match=f"{count} files given, but 2 to 9"):
            compared([b"a\n"] * count, NONE)


def test_lines_that_the_reference_lacks() -> None:
    """The third file is compared with the second one only where the first has nothing."""
    start, end = b"the first line\n", b"the last line\n"
    new, other = b"device eth0 is up\n", b"something else entirely\n"
    files = [start + end, start + new + end, start + end + new, start + other + new + end]
    slots = [entry.slots for entry in compared(files, NONE).entries]
    numbers = [tuple(slot and (slot.number, slot.in_order) for slot in s) for s in slots]
    assert numbers == [
        ((1, True), (1, True), (1, True), (1, True)),
        (None, None, None, (2, True)),
        (None, (2, True), (3, False), (3, True)),
        ((2, True), (3, True), (2, True), (4, True)),
    ]


def test_line_that_moved_only_in_one_file() -> None:
    parts = [b"line %d with text %d\n" % (n, n * n * 977) for n in range(4)]
    random.Random(1).shuffle(parts)
    moved = [*parts[1:], parts[0]]
    entries = compared([b"".join(parts), b"".join(parts), b"".join(moved)], NONE)
    first = entries.entries[0]
    assert [slot and slot.in_order for slot in first.slots] == [True, True, False]
    assert [entries.status(first, file) for file in (1, 2)] == [Status.EQUAL, Status.MOVED]


def test_json_describes_every_file() -> None:
    files = compare_cases()[100].files
    comparison = compared(files, ref=1)
    document = json.loads(to_json(comparison))
    assert document["reference"] == 1
    assert "merge_blocks" not in document
    assert len(document["files"]) == len(files) >= 3
    for file, content in enumerate(files):
        lines = [entry["lines"][file] for entry in document["entries"] if entry["lines"][file]]
        assert b"".join(raw(line) for line in sorted(lines, key=itemgetter("number"))) == content
    for entry, found in zip(document["entries"], comparison.entries, strict=True):
        statuses = [comparison.status(found, file) for file in range(len(files))]
        statuses[1] = None
        assert entry["status"] == [status and status.value for status in statuses]


@pytest.mark.parametrize("count", range(2, 10))
def test_a_difference_in_the_last_file_alone_counts(count: int) -> None:
    files = [b"this is line one\n"] * count
    assert not compared(files).is_different()
    changed = compared([*files[1:], b"this is line two\n"])
    assert len(changed.entries) == 1
    assert changed.is_different()
    assert json.loads(to_json(changed))["different"] is True


def test_the_profile_also_counts_among_the_files_without_the_reference() -> None:
    """These lines are similar for most profiles, but not for one that is so strict."""
    alpha, zeta = b"alpha beta gamma %s\n", b"zeta zeta zeta\n"
    files = [b"x\n", b"x\n" + alpha % b"one" + zeta, b"x\n" + zeta + alpha % b"two"]
    loose = compared(files, NONE)
    strict = compared(files, replace(NONE, similarity=0.95, min_chars=30))
    together = [
        [entry for entry in comparison.entries if entry.slots[1] and entry.slots[2]]
        for comparison in (loose, strict)
    ]
    assert list(map(len, together)) == [3, 2]


def test_limited_search_among_the_files_without_the_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reference is empty, so all lines are only compared with those of the other files."""
    monkeypatch.setattr(similar, "FULL_SEARCH", 0)
    monkeypatch.setattr(similar, "WINDOW", 1)
    rng = random.Random(1)
    files = [b"", *(b"".join(unrelated_lines(rng, 5)) for _ in range(3))]
    # The lines of files 2 and 3 are the left side of a search, the ones of file 4 never are.
    assert compared(files, NONE).limited == 10


def test_a_line_with_limited_search_counts_once_for_all_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """There is not enough work for 26 lines, however many files they are compared with."""
    monkeypatch.setattr(similar, "WORK", 10 * 31 * 32)
    old = "".join(f"{letter * 30}\n" for letter in string.ascii_lowercase).encode()
    new = old.replace(b"\n", b"!\n")
    for count in range(1, 9):
        assert compared([old, *[new] * count], NONE).limited == 26
