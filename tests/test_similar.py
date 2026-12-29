"""Moved and similar lines."""

import heapq
import itertools
import os
import random
import re
import string
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from rapidfuzz.distance import Indel

from corpus.tools import generate
from oddline.engine import anchors, similar
from oddline.engine.diff import blocks, compare
from oddline.engine.model import Comparison, Status
from oddline.engine.profiles import NONE, select
from oddline.engine.read import source
from oddline.engine.sections import equal_pairs, sections
from oddline.engine.similar import (
    Pair,
    _best_pairs,
    _candidates,
    _frame,
    _graded,
    _Match,
    _places,
    _places_in,
    _Ranking,
    _uncrossed,
    heaviest_chain,
    nearest,
    pair_similar,
    visible_characters,
)
from tests.corpus_files import LOGS, compare_cases, log, real_pairs
from tests.quality import (
    NEW_SEEDS,
    NOTHING,
    compared,
    generated_quality,
    gnu_diff_lines,
    lines_to_read,
    real_quality,
)

CHANGED = {Status.CHANGED, Status.MOVED_CHANGED}


def statuses(comparison: Comparison) -> Counter[Status | None]:
    return Counter(comparison.status(entry, 1) for entry in comparison.entries)


# --- Criteria of the brief ------------------------------------------------------------------------


def assert_unique_keys_are_paired(comparison: Comparison) -> int:
    """Check 100 % of the keys that occur exactly once on both sides; return their number."""
    keys = [[line.key for line in file.lines] for file in comparison.files]
    counts = [Counter(side) for side in keys]
    unique = {
        key
        for key, count in counts[0].items()
        if count == counts[1][key] == 1 and visible_characters(key) >= comparison.profile.min_chars
    }
    paired = {
        keys[0][left.number - 1]
        for left, right in (entry.slots for entry in comparison.entries)
        if left and right and keys[0][left.number - 1] == keys[1][right.number - 1]
    }
    assert unique <= paired
    return len(unique)


def test_unique_keys_are_always_paired() -> None:
    checked = 0
    for case in compare_cases():
        for left, right in itertools.combinations(case.files, 2):
            checked += assert_unique_keys_are_paired(compared(left, right))
    for path in LOGS.glob("*.log"):
        checked += assert_unique_keys_are_paired(compared(log("baseline-1"), path.read_bytes()))
    assert checked > 10_000


@pytest.mark.parametrize("seed", range(20))
def test_shuffled_unique_lines_are_only_moved(seed: int) -> None:
    lines = [line for line in dict.fromkeys(log("ram").splitlines(True)) if len(line) > 40]
    mixed = random.Random(seed).sample(lines, len(lines))
    found = statuses(compared(b"".join(lines), b"".join(mixed)))
    assert set(found) <= {Status.EQUAL, Status.MASKED, Status.MOVED}
    assert found[Status.MOVED] > len(lines) // 2


def test_similar_pairs_in_generated_cases() -> None:
    parts = generated_quality(case for case in compare_cases() if len(case.files) == 2)
    assert set(parts) == {"kernel", "config", "templated"}
    for part in parts.values():
        assert part.expected > 100
        assert min(part.precision, part.recall) >= 0.95


@pytest.mark.parametrize("seed", NEW_SEEDS)
def test_similar_pairs_with_new_seeds(seed: int) -> None:
    total = sum(generated_quality(generate.two_file_cases(seed)).values(), NOTHING)
    assert total.expected > 500
    assert min(total.precision, total.recall) >= 0.95


def test_similar_pairs_in_real_logs() -> None:
    total = sum(real_quality().values(), NOTHING)
    assert total.expected > 100
    assert min(total.precision, total.recall) >= 0.95


@pytest.mark.parametrize(
    ("name", "evidence"),
    [
        ("cpu-model", r"smpboot: CPU0: "),
        ("cpu-count", r"smpboot: Total of 4 processors|smp: Brought up 1 node, 4 CPUs"),
        ("ram", r"Memory: \d+K/\d+K available"),
        ("machine-type", r"DMI: .*i440FX"),
        ("virtio-blk", r"virtio_blk"),
    ],
)
def test_deliberate_change_of_the_guest_is_visible(name: str, evidence: str) -> None:
    comparison = compared(log("baseline-1"), log(name))
    visible = [
        comparison.files[1].lines[entry.slots[1].number - 1].key
        for entry in comparison.entries
        if entry.slots[1]
        and comparison.status(entry, 1) in {Status.CHANGED, Status.MOVED_CHANGED, Status.ADDED}
    ]
    assert any(re.search(evidence, key) for key in visible)


def test_there_is_less_to_read_than_with_diff() -> None:
    for path in LOGS.glob("*.log"):
        if path.stem != "baseline-1":
            pair = log("baseline-1"), path.read_bytes()
            assert lines_to_read(compared(*pair)) <= gnu_diff_lines(*pair)


# --- Algorithms -----------------------------------------------------------------------------------


def is_chain(pairs: tuple[Pair, ...] | list[Pair]) -> bool:
    return all(a.left < b.left and a.right < b.right for a, b in itertools.pairwise(pairs))


def heaviest_sum(pairs: list[Pair]) -> int:
    """Try every subset."""
    ordered = sorted(pairs, key=lambda pair: (pair.left, pair.right))
    return max(
        sum(pair.points for pair in chosen)
        for size in range(len(ordered) + 1)
        for chosen in itertools.combinations(ordered, size)
        if is_chain(chosen)
    )


def test_heaviest_chain_on_every_small_grid() -> None:
    """Every choice of no pair or one of two weights for each cell of a 3 x 3 grid."""
    cells = list(itertools.product(range(3), repeat=2))
    for weights in itertools.product((0, 1, 3), repeat=len(cells)):
        pairs = [Pair(i, j, w) for (i, j), w in zip(cells, weights, strict=True) if w]
        chain = heaviest_chain(pairs)
        assert is_chain(chain)
        assert set(chain) <= set(pairs)
        # The recurrence over prefixes is a second, independent solution.
        best = [[0] * 4 for _ in range(4)]
        for (i, j), weight in zip(cells, weights, strict=True):
            best[i + 1][j + 1] = max(best[i][j + 1], best[i + 1][j], best[i][j] + weight)
        assert sum(pair.points for pair in chain) == best[3][3]


@given(
    st.dictionaries(
        st.tuples(st.integers(0, 8), st.integers(0, 8)), st.integers(1, 1000), max_size=11
    )
)
def test_heaviest_chain_against_every_subset(weights: dict[tuple[int, int], int]) -> None:
    pairs = [Pair(i, j, weight) for (i, j), weight in weights.items()]
    chain = heaviest_chain(pairs)
    assert is_chain(chain)
    assert set(chain) <= set(pairs)
    assert sum(pair.points for pair in chain) == heaviest_sum(pairs)


Anchors = tuple[tuple[int, int], ...]


def assert_result_is_valid(left: list[str], right: list[str], anchors: Anchors = ()) -> None:
    """Check P1 to P6 of the proof. The lines of the anchors are not free."""
    free = [
        {i: key for i, key in enumerate(side) if i not in {anchor[n] for anchor in anchors}}
        for n, side in enumerate((left, right))
    ]
    found = pair_similar(free[0], free[1], anchors, NONE)
    pairs = [*found.in_order, *found.moved]
    assert len({pair.left for pair in pairs}) == len({pair.right for pair in pairs}) == len(pairs)
    assert {pair.left for pair in pairs} <= set(free[0])
    assert {pair.right for pair in pairs} <= set(free[1])
    fixed = sorted([*anchors, *((pair.left, pair.right) for pair in found.in_order)])
    assert all(a[0] < b[0] and a[1] < b[1] for a, b in itertools.pairwise(fixed))
    for pair in pairs:
        assert Indel.normalized_similarity(left[pair.left], right[pair.right]) >= NONE.similarity
    for pair in found.moved:
        shorter = min(visible_characters(left[pair.left]), visible_characters(right[pair.right]))
        assert shorter >= NONE.min_chars
        # It cannot stand side by side, or it would only be changed.
        assert any((pair.left < i) != (pair.right < j) for i, j in fixed)
    if not found.limited:
        # Nothing similar may be left over on both sides.
        free_left = set(free[0]) - {pair.left for pair in pairs}
        free_right = set(free[1]) - {pair.right for pair in pairs}
        for i, j in itertools.product(free_left, free_right):
            if min(map(visible_characters, (left[i], right[j]))) >= NONE.min_chars:
                assert Indel.normalized_similarity(left[i], right[j]) < NONE.similarity


PARTS = 16


@pytest.mark.parametrize("part", range(PARTS))
def test_every_short_input_gives_a_valid_result(part: int) -> None:
    """All pairs of sequences up to length 5 over 3 lines, two of them similar to each other."""
    symbols = ("enabled device 1\n", "enabled device 2\n", "nothing in common\n")
    sequences = [
        list(chosen) for size in range(6) for chosen in itertools.product(symbols, repeat=size)
    ]
    for left, right in itertools.islice(itertools.product(sequences, repeat=2), part, None, PARTS):
        assert_result_is_valid(left, right)


def test_every_short_input_of_similar_lines_gives_a_valid_result() -> None:
    """Up to length 4 over 3 lines that are all similar."""
    symbols = [f"enabled device {n}\n" for n in range(3)]
    sequences = [
        list(chosen) for size in range(5) for chosen in itertools.product(symbols, repeat=size)
    ]
    for left, right in itertools.product(sequences, repeat=2):
        assert_result_is_valid(left, right, tuple(equal_pairs(sections(left, right))))


# A line can have an empty key: a log that ends directly behind a timestamp.
lines_of_text = st.lists(st.text("ab1 ", max_size=12), max_size=25)
similar_lines = st.lists(
    st.text("abc12 ", max_size=4).map("a long text in common, value {}".format), max_size=25
)
sides = st.tuples(lines_of_text, lines_of_text) | st.tuples(similar_lines, similar_lines)


@st.composite
def with_anchors(draw: st.DrawFn) -> tuple[list[str], list[str], Anchors]:
    left, right = draw(sides)
    places = [
        st.sets(st.integers(0, len(side) - 1)) if side else st.just(set()) for side in (left, right)
    ]
    anchors = tuple(zip(*(sorted(draw(place)) for place in places), strict=False))
    for i, j in anchors:
        right[j] = left[i]
    return left, right, anchors


@given(with_anchors())
def test_random_input_gives_a_valid_result(example: tuple[list[str], list[str], Anchors]) -> None:
    assert_result_is_valid(*example)


@given(with_anchors(), st.sampled_from([1, 2, 16]), st.sampled_from([1, 3, 128]))
def test_limited_search_gives_a_valid_result(
    example: tuple[list[str], list[str], Anchors], kept: int, window: int
) -> None:
    with pytest.MonkeyPatch.context() as patch:
        for name, value in (("FULL_SEARCH", 0), ("WINDOW", window), ("KEPT", kept)):
            patch.setattr(similar, name, value)
        assert_result_is_valid(*example)


@given(sides)
def test_incomplete_search_is_always_reported(example: tuple[list[str], list[str]]) -> None:
    """P5: with these limits every left line is only compared with a few of the right lines."""
    left, right = example
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(similar, "FULL_SEARCH", 0)
        patch.setattr(similar, "WINDOW", 1)
        compared_keys: defaultdict[str, set[str]] = defaultdict(set)
        original = similar._candidates

        def candidates(
            keys: Sequence[str], others: list[str], window: int
        ) -> Iterator[tuple[list[str], int]]:
            for key, choices in zip(keys, original(keys, others, window), strict=True):
                compared_keys[key].update(choices[0])
                yield choices

        patch.setattr(similar, "_candidates", candidates)
        found = pair_similar(dict(enumerate(left)), dict(enumerate(right)), (), NONE)
    if right:
        assert len(found.limited) >= sum(not set(right) <= compared_keys[key] for key in left)


Choice = tuple[int, int, int]
"""Number of a left key, number of a right key, rank"""


def assert_frame_is_best(
    left: list[int], right: list[int], ranks: Mapping[tuple[int, int], int], frame: Sequence[Pair]
) -> None:
    """Check F1 and F2 of the proof with a second implementation."""
    ranked = {
        (i, j): ranks[a, b]
        for (i, a), (j, b) in itertools.product(enumerate(left), enumerate(right))
        if (a, b) in ranks
    }
    best_of: defaultdict[tuple[str, int], int] = defaultdict(int)
    for (i, j), rank in ranked.items():
        best_of["L", i] = max(best_of["L", i], rank)
        best_of["R", j] = max(best_of["R", j], rank)
    grades = {}
    for (i, j), rank in ranked.items():
        good = [best_of["L", i] == rank, best_of["R", j] == rank]
        rivals = sum(
            (other[0] == i and best_of["L", i] == value)
            or (other[1] == j and best_of["R", j] == value)
            for other, value in ranked.items()
        )
        if any(good):
            grades[i, j] = 1 if not all(good) else 3 if rivals == 1 else 2

    Value = tuple[int, int, int, int]
    ending: dict[tuple[int, int], Value] = {}
    for (i, j), grade in sorted(grades.items()):
        values = [(0, 0, 0, 0)]
        for (k, m), (a, b, c, beside) in ending.items():
            if k < i and m < j:
                values.append((a, b, c, beside + ((k, m) == (i - 1, j - 1))))
        a, b, c, beside = max(values)
        ending[i, j] = a + (grade == 3), b + (grade == 2), c + (grade == 1), beside
    assert all(grades[pair.left, pair.right] == pair.points for pair in frame)
    following = list(itertools.pairwise((pair.left, pair.right) for pair in frame))
    assert all(a[0] < b[0] and a[1] < b[1] for a, b in following)
    count = Counter(pair.points for pair in frame)
    beside = sum(b == (a[0] + 1, a[1] + 1) for a, b in following)
    assert (count[3], count[2], count[1], beside) == max(ending.values(), default=(0, 0, 0, 0))


def assert_best_pairs(left: list[int], right: list[int], choices: list[Choice]) -> None:
    """Check B1 to B3 of the proof. The lines are given by the number of their key."""
    choices = [(a, b, rank) for a, b, rank in choices if a in left and b in right]
    matches = [_Match((rank, 0, 0), 1 + a + b, f"L{a}", f"R{b}") for a, b, rank in choices]
    places: list[defaultdict[str, list[int]]] = [defaultdict(list), defaultdict(list)]
    for side, name, numbers in zip(places, "LR", (left, right), strict=True):
        for position, number in enumerate(numbers):
            side[f"{name}{number}"].append(position)
    ranks = {(a, b): rank for a, b, rank in choices}
    lines = places[0], places[1]
    frame = _frame(_graded(matches, lines), lines)
    for some_frame in ([], frame):  # Without one if there are too many offers
        copies = tuple({key: list(at) for key, at in side.items()} for side in lines)
        pairs = _best_pairs(matches, (copies[0], copies[1]), some_frame)
        rank_left = {pair.left: ranks[left[pair.left], right[pair.right]] for pair in pairs}
        rank_right = {pair.right: ranks[left[pair.left], right[pair.right]] for pair in pairs}
        assert len(rank_left) == len(rank_right) == len(pairs)
        for (i, a), (j, b) in itertools.product(enumerate(left), enumerate(right)):
            if (a, b) in ranks:
                assert max(rank_left.get(i, 0), rank_right.get(j, 0)) >= ranks[a, b]
    assert_frame_is_best(left, right, ranks, frame)


@pytest.mark.parametrize("part", range(PARTS))
def test_best_pairs_of_every_small_input(part: int) -> None:
    """Up to four lines of two keys per side and every combination of ranks from 0 (none) to 2."""
    lines = [list(some) for size in range(5) for some in itertools.product((0, 1), repeat=size)]
    cells = list(itertools.product((0, 1), repeat=2))
    for left, right in itertools.islice(itertools.product(lines, repeat=2), part, None, PARTS):
        for ranks in itertools.product(range(3), repeat=len(cells)):
            choices = [(a, b, rank) for (a, b), rank in zip(cells, ranks, strict=True) if rank]
            assert_best_pairs(left, right, choices)


def test_line_with_many_partners_is_only_paired_once() -> None:
    """After the pairs side by side, two lines are left that are closest to the same partner."""
    ranks = {(2, 0): 2, (0, 3): 2, (0, 2): 2, (2, 2): 1, (1, 0): 2, (2, 1): 2}
    choices = [(a, b, rank) for (a, b), rank in sorted(ranks.items())]
    assert_best_pairs([2, 2, 0, 2, 0], [2, 3, 1, 1, 1, 1], choices)


numbers = st.lists(st.integers(0, 5), max_size=40)


@given(
    numbers,
    numbers,
    st.dictionaries(st.tuples(st.integers(0, 5), st.integers(0, 5)), st.integers(1, 4)),
)
def test_best_pairs_of_random_input(
    left: list[int], right: list[int], ranks: dict[tuple[int, int], int]
) -> None:
    assert_best_pairs(left, right, [(a, b, rank) for (a, b), rank in ranks.items()])


@given(
    numbers.map(lambda n: n[:6]),
    numbers.map(lambda n: n[:6]),
    st.sets(st.tuples(*[st.integers(0, 5)] * 2)),
)
def test_pairs_of_one_rank_keep_the_order_and_their_place(
    left: list[int], right: list[int], combined: set[tuple[int, int]]
) -> None:
    """As many as possible without crossing, and of those the ones with the smallest distances."""
    lines: tuple[dict[str, list[int]], dict[str, list[int]]] = {}, {}
    for side, name, keys in zip(lines, "LR", (left, right), strict=True):
        for position, number in enumerate(keys):
            side.setdefault(f"{name}{number}", []).append(position)
    matches = [
        _Match((1, 0, 0), 1, f"L{a}", f"R{b}")
        for a, b in sorted(combined)
        if a in left and b in right
    ]
    places = _places(matches, lines)
    allowed = [
        (i, j)
        for (i, a), (j, b) in itertools.product(enumerate(left), enumerate(right))
        if (a, b) in combined
    ]

    def value(chain: Iterable[tuple[int, int]]) -> tuple[int, int]:
        chosen = list(chain)
        return len(chosen), -sum(abs(j - places[i]) for i, j in chosen)

    best = {(-1, -1): (0, 0)}
    """The best value of all chains that end with a pair"""
    for i, j in allowed:
        count, distance = max(best[pair] for pair in best if pair[0] < i and pair[1] < j)
        best[i, j] = count + 1, distance - abs(j - places[i])
    chains = []

    def chain(pairs: Iterable[Pair]) -> list[Pair]:
        chains.append(heaviest_chain(pairs))
        return chains[-1]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(similar, "heaviest_chain", chain)
        _best_pairs(matches, lines, [])
    found = [(pair.left, pair.right) for some in chains for pair in some]
    assert value(found) == max(best.values())


def test_few_partners_are_shared_among_the_lines_at_the_same_place() -> None:
    """Also if other lines in front make all numbers of one side larger."""
    for left, right in ((0, 540), (1000, 40)):
        lines = {"L": list(range(left, left + 100))}, {"R": [right, right + 10, right + 20]}
        pairs = _best_pairs([_Match((1, 0, 0), 1, "L", "R")], lines, [])
        assert [pair.right for pair in pairs] == [right, right + 10, right + 20]
        assert [(pair.left - left) * 3 // 100 for pair in pairs] == [0, 1, 2]


@given(st.data())
def test_equal_lines_are_paired_again_without_crossing(data: st.DataObject) -> None:
    """C1 and C2 of the proof."""
    size = data.draw(st.integers(0, 12))
    sides = [
        data.draw(st.lists(st.sampled_from("abc"), min_size=size, max_size=size)) for _ in "LR"
    ]
    places = [data.draw(st.permutations(range(20)))[:size] for _ in "LR"]
    keys = [
        dict(zip(where, names, strict=True)) for where, names in zip(places, sides, strict=True)
    ]
    pairs = list(zip(*places, strict=True))
    result = _uncrossed(pairs, keys)
    for side in range(2):
        assert sorted(pair[side] for pair in result) == sorted(places[side])
    assert Counter((keys[0][i], keys[1][j]) for i, j in result) == Counter(
        (keys[0][i], keys[1][j]) for i, j in pairs
    )
    for one, two in itertools.combinations(result, 2):
        if keys[0][one[0]] == keys[0][two[0]] or keys[1][one[1]] == keys[1][two[1]]:
            assert (one[0] < two[0]) == (one[1] < two[1])


def test_effort_for_pairing_equal_lines_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exchanging crossing pairs again and again took minutes for the chain."""
    size = 10_000
    steps = 0
    original = heapq.heapreplace

    def replace_first(heap: list[tuple[int, str]], item: tuple[int, str]) -> tuple[int, str]:
        nonlocal steps
        steps += 1
        return original(heap, item)

    monkeypatch.setattr(heapq, "heapreplace", replace_first)
    rng = random.Random(5)
    # Each line is similar to two others, and these again to another one.
    half = size // 2
    chain = [n % half for n in range(size)], [(n // 2 + n % 2) % half for n in range(size)][::-1]
    inputs = [chain] + [
        ([rng.randrange(few) for _ in range(size)], [rng.randrange(many) for _ in range(size)])
        for few, many in ((3, 3), (30, 30), (100, 100), (1000, 1000), (2, 5000), (5000, 2))
    ]
    most = 0
    for names in inputs:
        keys = [dict(enumerate(map(str, side))) for side in names]
        steps = 0
        assert len(_uncrossed(list(enumerate(rng.sample(range(size), size))), keys)) == size
        assert steps <= 2 * size**1.5
        most = max(most, steps)
    assert most > size


def test_corresponding_places() -> None:
    """The n-th of m lines belongs to the line n*k/m of the k lines of its own component."""
    matches = [_Match((1, 0, 0), 1, left, right) for left, right in ("ax", "bx", "by", "cz")]
    lines = {"a": [0, 7], "b": [3, 9, 11], "c": [5]}, {"x": [2, 4], "y": [8], "z": [1, 6]}
    assert _places(matches, lines) == {0: 2, 3: 2, 7: 4, 9: 4, 11: 8, 5: 1}


@given(st.lists(st.sets(st.integers(0, 30))), st.integers(0, 30), st.integers(1, 5))
def test_nearest_positions(sets: list[set[int]], place: int, count: int) -> None:
    distances = sorted(abs(position - place) for some in sets for position in some)
    found = nearest(map(sorted, sets), place, count)
    assert [abs(position - place) for position in found] == distances[:count]


WORDS = ("a", "b", "c", "1", "2", "a1", "b1", "2c")


def naive_rank(own: str, other: str) -> tuple[int, float, float]:
    """The rank as docs/proofs/similar.md defines it, for words between single spaces."""
    names = [" ".join(word for word in key.split() if word.isalpha()) for key in (own, other)]
    words = [Counter(key.split()) for key in (own, other)]
    sequences = [itertools.dropwhile(str.isdigit, key.split()) for key in (own, other)]
    pairs = zip(*sequences, strict=False)
    beginning = sum(1 for _ in itertools.takewhile(lambda pair: pair[0] == pair[1], pairs))
    common = (words[0] & words[1]).total()
    share = common / max(1, len(own.split()) + len(other.split()))
    return beginning, Indel.normalized_similarity(*names), share


def assert_best_matches(keys: list[str], count: int, kept: int) -> None:
    keys = list(dict.fromkeys(keys))
    for near, own in enumerate(keys):
        scored = [(key, 0.9, place) for place, key in enumerate(keys)]
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(similar, "KEPT", kept)
            ranking = _Ranking(keys[::2], keys[1::2], is_complete=False)
            found = list(ranking.best(own, scored, count, near))
        expected = sorted((naive_rank(own, key) for key in keys), reverse=True)
        assert [match.rank for match in found] == expected[: count * kept]
        assert all(match.rank == naive_rank(own, match.right) for match in found)
        assert len({match.right for match in found}) == len(found)


def test_best_matches_of_every_small_input() -> None:
    """All sets of up to three lines with up to three words from a name and two values."""
    lines = [
        " ".join(words)
        for size in range(4)
        for words in itertools.product(("a", "1", "b2"), repeat=size)
    ]
    for size in range(1, 4):
        for keys in itertools.combinations(lines, size):
            assert_best_matches(list(keys), 1, 2)


@given(
    st.lists(st.lists(st.sampled_from(WORDS), max_size=6).map(" ".join), min_size=1, max_size=12),
    st.integers(1, 3),
    st.integers(1, 3),
)
def test_best_matches_of_random_input(keys: list[str], count: int, kept: int) -> None:
    assert_best_matches(keys, count, kept)


@pytest.mark.parametrize("count", [1, 10, 200])
def test_repeated_lines_do_not_cross_beside_lines_without_a_partner(count: int) -> None:
    old = ["nfs: server alpha not responding, still trying\n"] * (count + 1)
    new = ["nfs: server alpha is not responding, still trying\n"] * (count + 1)
    ports = [
        f"nfs: server alpha port {port} not responding, still trying\n"
        for port in range(2000, 2000 + count)
    ]
    size = len(old)
    assert changed_pairs(old + ports, new) == ({n: n for n in range(size)}, 0)
    assert changed_pairs(new, old + ports) == ({n: n for n in range(size)}, 0)
    assert changed_pairs(ports + old, new) == ({count + n: n for n in range(size)}, 0)


def test_equally_good_partners_do_not_cross_because_a_better_pair_goes_first() -> None:
    old = [f"switch port 1001: link lost, trying{end}\n" for end in (" again", "")]
    new = [f"switch port {port}: link lost, trying\n" for port in (2005, 2006)]
    assert changed_pairs(old, new) == ({0: 0, 1: 1}, 0)


def test_number_at_the_beginning_counts_more_than_equal_values() -> None:
    rng = random.Random(4)
    text = "request {} handled in {} ms with status {}\n"
    old, new = (
        [text.format(n, rng.randrange(1, 500), rng.choice((200, 404, 500))) for n in range(1000)]
        for _ in range(2)
    )
    assert changed_pairs(old, new) == ({n: n for n in range(1000)}, 0)


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("0 {} * * * root /usr/local/sbin/backup-{}\n", ("db", "www", "home", "etc")),
        ("{} I/O errors on dev {}1, logical block 231, read\n", ("sda", "sdb", "sdc", "sdd")),
        ("{} C on sensor {}\n", ("board", "core", "memory", "disk")),
    ],
)
def test_numbers_in_front_of_the_name_are_values(text: str, names: tuple[str, ...]) -> None:
    """Each line gets the number that the next one had before, as jobs that start an hour later."""
    old, new = (
        [text.format(hour, name) for hour, name in enumerate(names, start)] for start in (1, 2)
    )
    assert changed_pairs(old, new) == ({n: n for n in range(len(names))}, 0)
    inserted = [text.format(1, "new"), *new]
    assert changed_pairs(old, inserted) == ({n: n + 1 for n in range(len(names))}, 0)


def audit_lines(names: Sequence[str], epoch: int, pid: int) -> bytes:
    return "".join(
        f"[    3.{number:06}] audit: type=1400 audit({epoch}.500:{number}): "
        f'apparmor="STATUS" operation="profile_load" profile="unconfined" name="{name}" '
        f'pid={pid + number} comm="apparmor_parser"\n'
        for number, name in enumerate(names, 2)
    ).encode()


def test_audit_lines_are_paired_by_the_name_and_not_by_the_serial_number() -> None:
    names = ["lsb_release", "nvidia_modprobe", "/usr/bin/man", "man_filter", "man_groff", "tcpdump"]
    old = audit_lines(names, 1700000003, 430)
    rng = random.Random(1)
    orders = [["/usr/sbin/sssd", *names], *(rng.sample(names, len(names)) for _ in range(30))]
    for order in orders:
        comparison = compared(old, audit_lines(order, 1700009003, 441))
        pairs = {
            (names[left.number - 1], order[right.number - 1])
            for left, right in (entry.slots for entry in comparison.entries)
            if left and right
        }
        assert pairs == {(name, name) for name in names}


@pytest.mark.parametrize("swapped", [False, True])
def test_pcie_ports_keep_their_names_when_all_addresses_move(swapped: bool) -> None:
    """Lines that name a device should be paired with lines of the same device.

    The few others are the only ones with this text in their gap, and gaps come first.
    """
    files = [real_pairs()["log-pcie-ports"][side ^ swapped] for side in range(2)]
    comparison = compared(files[0], files[1])
    names = [
        [re.search(rb"\] (?:pci|pcieport) (0000:\S+):", line) for line in file.split(b"\n")]
        for file in files
    ]
    same = []
    for entry in comparison.entries:
        left, right = entry.slots
        if left and right and comparison.status(entry, 1) in CHANGED:
            one, two = names[0][left.number - 1], names[1][right.number - 1]
            if one and two:
                same.append(one[1] == two[1])
    assert len(same) == 73
    assert same.count(False) <= 5


@pytest.mark.parametrize("framed", [0, similar.FRAMED])
def test_effort_for_repeated_lines(framed: int, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each line only looks at a few others, however many equally good ones there are."""
    count = 320
    text = "{}: connection from port {} closed by peer {}\n"
    steps = {"offered": 0, "merged": 0, "searched": 0}
    originals = similar._merged, similar.nearest

    def chain(pairs: Iterable[Pair], beside: int = 0) -> list[Pair]:
        listed = list(pairs)
        # The pairs for the frame have their own limit.
        steps["offered"] += 0 if beside else len(listed)
        return heaviest_chain(listed, beside)

    def merged(lists: Sequence[list[int]]) -> list[int]:
        steps["merged"] += sum(map(len, lists)) if len(lists) > 1 else 0
        return originals[0](lists)

    def nearest(
        lists: Iterable[list[int]], place: int, limit: int, place_of: Callable[[int], int] = int
    ) -> list[int]:
        listed = list(lists)
        steps["searched"] += sum(min(2 * limit, len(positions)) for positions in listed)
        return originals[1](listed, place, limit, place_of)

    monkeypatch.setattr(similar, "FRAMED", framed)
    monkeypatch.setattr(similar, "heaviest_chain", chain)
    monkeypatch.setattr(similar, "_merged", merged)
    monkeypatch.setattr(similar, "nearest", nearest)
    repeated = {name: [text.format(name, 1, "a")] * count for name in ("alpha", "gamma")}
    numbered = {name: [text.format(name, 1000 + n, "b") for n in range(count)] for name in repeated}
    few = [text.format("alpha", 9, letter) for _ in range(count // 4) for letter in "cdef"]
    rng = random.Random(1)
    long = (
        "using a degraded feature set for the name server after the query timed out, trying again"
    )
    variants = []
    for _ in range(count):
        words = long.split()
        for place in rng.sample(range(len(words)), rng.randint(1, 3)):
            words[place] = "".join(rng.choices("abcdefghij", k=rng.randint(1, 9)))
        variants.append(" ".join(words) + "\n")
    cases = [
        (repeated["alpha"] + numbered["gamma"], numbered["alpha"] + repeated["gamma"]),
        (numbered["alpha"], few),
        (few, numbered["alpha"]),
        # Partners of many different ranks
        ([long + "\n"] * count, variants),
        (variants, [long + "\n"] * count),
        # Many different lines that are all repeated
        (
            [text.format("alpha", 1000 + n, "b") for n in range(40)] * 40,
            [text.format("alpha", 5000 + n, "b") for n in range(40)] * 40,
        ),
    ]
    for left, right in cases:
        steps.update(dict.fromkeys(steps, 0))
        pairs, limited = changed_pairs(left, right)
        # Without a frame equal lines can get the wrong partner, which is reported.
        assert (len(pairs), limited) == (
            len(left),
            0 if len(left) * len(right) <= framed else len(left),
        )
        assert steps["offered"] <= 2 * similar.KEPT * len(left), steps
        assert steps["merged"] + steps["searched"] <= 10 * similar.KEPT * len(left), steps


def test_swapped_blocks_of_repeated_lines_are_all_paired() -> None:
    """All pairs have the same rank. The chain takes one block, the other lines what is left."""
    names, count = ("alpha", "gamma"), 40
    left = [
        f"{name}: connection from port closed by peer\n" for name in names for _ in range(count)
    ]
    right = [
        f"{name}: connection from port {1000 + n} closed by peer\n"
        for name in names[::-1]
        for n in range(count // 2)
    ]
    pairs, limited = changed_pairs(left, right)
    assert (len(pairs), limited) == (len(right), 0)
    assert all(left[i][:5] == right[j][:5] for i, j in pairs.items())


def changed_pairs(left: list[str], right: list[str]) -> tuple[dict[int, int], int]:
    """Return the pairs of lines, counted from 0, and how many lines had a limited search."""
    found = compare(
        [source("left", "".join(left).encode()), source("right", "".join(right).encode())], NONE
    )
    slots = [entry.slots for entry in found.entries]
    return {a.number - 1: b.number - 1 for a, b in slots if a and b}, found.limited


SECTIONS = {
    "one setting": ("[backup-{}-server] keep={}", "    retention_days = 1{1}"),
    "two settings": (
        "Host {}.example.org port 2{}",
        "    ConnectTimeout {1}0",
        "    ServerAliveInterval {1}5 seconds",
    ),
    "log": ("{} worker started with pid 30{}", "loaded module core version 5.{1} successfully"),
    "compose": ("  {0}: image registry/{0}:{1}", "    restart: on-failure:{1}"),
}
"""The first line of a section with its name and version, and lines that all sections have."""


@pytest.mark.parametrize("kind", SECTIONS)
@pytest.mark.parametrize("swapped", [False, True])
def test_every_line_of_all_sections_was_edited(kind: str, swapped: bool) -> None:
    """Some sections are new or, if the files are swapped, deleted. Nothing has moved."""
    rng = random.Random(5)
    names = "web mail db proxy cache queue search auth files print metrics build chat dns".split()
    for _ in range(40):
        files: tuple[list[str], list[str]] = ["# start\n"], ["# start\n"]
        expected = {0: 0}
        for name in rng.sample(names, rng.randint(1, len(names))):
            old, new = ([f"{x.format(name, v)}\n" for x in SECTIONS[kind]] for v in (7, 9))
            if rng.random() < 0.7:
                for n in range(len(old)):
                    expected[len(files[0]) + n] = len(files[1]) + n
                files[0].extend(old)
            files[1].extend(new)
        expected[len(files[0])] = len(files[1])
        for lines in files:
            lines.append("# end\n")
        if swapped:
            expected, files = {j: i for i, j in expected.items()}, files[::-1]
        assert changed_pairs(*files) == (expected, 0)


UNCHANGED_HEADERS = {
    "ini": ("[{}]", ("timeout = {}5",), ("",)),
    "yaml": ("  {}:", ("    mem_limit: {}28m", "    cpus: 0.{}5"), ()),
    "ssh": ("Host {}", ("    Port 22{}2", "    IdentityFile ~/.ssh/{}/key"), ()),
    "unit": ("[Service {}]", ("RestartSec=1{}", "TimeoutStopSec={}0", "Nice=1{}"), ("",)),
}


@pytest.mark.parametrize("kind", UNCHANGED_HEADERS)
@pytest.mark.parametrize("swapped", [False, True])
def test_a_deleted_section_does_not_give_its_values_to_its_neighbor(
    kind: str, swapped: bool
) -> None:
    """Every section is deleted once while one or all settings of every other one are edited."""
    header, settings, end = UNCHANGED_HEADERS[kind]
    names = ("web", "cache", "mail", "queue")

    def section(number: int, edited: Sequence[int]) -> list[str]:
        values = (2 * number + (n in edited) for n in range(len(settings)))
        lines = (text.format(value) for text, value in zip(settings, values, strict=True))
        return [f"{line}\n" for line in (header.format(names[number]), *lines, *end)]

    choices = [(n,) for n in range(len(settings))] + [tuple(range(len(settings)))]
    for gone, changed in itertools.permutations(range(len(names)), 2):
        for edited in choices:
            files: tuple[list[str], list[str]] = [], []
            expected: dict[int, int] = {}
            for number in range(len(names)):
                old, new = section(number, ()), section(number, edited if number == changed else ())
                if number != gone:
                    expected |= {len(files[0]) + n: len(files[1]) + n for n in range(len(old))}
                    files[1].extend(new)
                files[0].extend(old)
            left, right = files[::-1] if swapped else files
            if swapped:
                expected = {j: i for i, j in expected.items()}
            pairs, _ = changed_pairs(left, right)
            assert {i: pairs.get(i) for i, j in expected.items() if left[i] != right[j]} == {
                i: j for i, j in expected.items() if left[i] != right[j]
            }


@pytest.mark.parametrize("swapped", [False, True])
def test_edited_and_deleted_section_are_blocks_of_their_own(swapped: bool) -> None:
    old = "[web]\ntimeout = 30\n\n[cache]\ntimeout = 60\n\n[mail]\ntimeout = 90\n"
    new = "[web]\ntimeout = 45\n\n[mail]\ntimeout = 90\n"
    left, right = (new, old) if swapped else (old, new)
    found = blocks(*(text.encode().splitlines(keepends=True) for text in (left, right)))
    ranges = [block.ranges[::-1] if swapped else block.ranges for block in found]
    assert ranges == [(range(1, 2), range(1, 2)), (range(3, 6), range(3, 3))]


def test_new_device_in_front_of_edited_ones() -> None:
    """The bridge behind each device has no name of its own."""
    device = "[    1.{:06}] virtio-pci 0000:00:{:02x}.0: revision {}, {} queues ready\n"
    bridge = "[    1.{:06}] pcieport: link behind this device is up with speed {} GT/s\n"
    old, new = ["[    0.100000] start\n"], ["[    0.200000] start\n"]
    for n, (address, kind) in enumerate([(2, "net"), (3, "block"), (4, "rng")]):
        old += [device.format(n, address, 1, kind), bridge.format(n, 5)]
        new += [device.format(n + 7, address, 2, kind), bridge.format(n + 7, 8)]
    new[1:1] = [device.format(5, 1, 2, "gpu"), bridge.format(5, 8)]
    for left, right in ((old, new), (new, old)):
        sources = source("a", "".join(left).encode()), source("b", "".join(right).encode())
        comparison = compare(sources, select("dmesg", sources))
        slots = [entry.slots for entry in comparison.entries]
        pairs = {a.number - b.number for a, b in slots if a and b}
        assert pairs == ({0, -2} if left is old else {0, 2})
        statuses = Counter(comparison.status(entry, 1) for entry in comparison.entries)
        assert statuses[Status.MOVED_CHANGED] == statuses[Status.MOVED] == 0


@given(
    st.lists(st.tuples(st.integers(0, 9), st.integers(0, 9)), min_size=1, max_size=6),
    st.lists(st.integers(0, 30), max_size=20, unique=True),
)
def test_places_ascend_and_stay_in_the_file(
    steps: list[tuple[int, int]], lines_left: list[int]
) -> None:
    """The search for the nearest line relies on it."""
    frame, left, right = [], -1, -1
    for more_left, more_right in steps:
        left, right = left + 1 + more_left, right + 1 + more_right
        frame.append(Pair(left, right, 2))
    last = right + 3
    places = _places_in(frame, sorted({*lines_left, *(pair.left for pair in frame)}), last)
    assert all(places[pair.left] == pair.right for pair in frame)
    assert list(places.values()) == sorted(places.values())
    assert all(0 <= place <= last for place in places.values())


def test_all_gaps_together_have_one_limit_for_the_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each gap has 3 x 3 pairs of lines. What moved has a limit of its own."""
    text = "unit web: health check state {}\n"
    old, new = [text.format("good")] * 3, [text.format("poor")] * 3
    left, right = [*old, "between\n", *old], [*new, "between\n", *new]
    monkeypatch.setattr(similar, "FRAMED", 18)
    assert changed_pairs(left, right) == ({n: n for n in range(7)}, 0)
    monkeypatch.setattr(similar, "FRAMED", 17)
    assert changed_pairs(left, right) == ({n: n for n in range(7)}, 3)
    # The gap in front needs 9 pairs, and the lines that have changed places 9 more.
    left = [*old, "between\n", "in the middle of both files\n", *(f"m{x}" for x in old)]
    right = [*new, "between\n", *(f"m{x}" for x in new), "in the middle of both files\n"]
    monkeypatch.setattr(similar, "FRAMED", 9)
    pairs, limited = changed_pairs(left, right)
    assert (len(pairs), limited) == (8, 0)


def test_a_line_with_two_limited_searches_counts_once(monkeypatch: pytest.MonkeyPatch) -> None:
    left = ["\n", "\n", *(f"host {n:03} port 22\n" for n in range(50))]
    right = ["\n", *(f"host {n:03} port 2222\n" for n in range(50))]
    assert changed_pairs(left, right)[1] == 0
    monkeypatch.setattr(anchors, "PAIRS", 0)
    monkeypatch.setattr(similar, "FULL_SEARCH", 0)
    monkeypatch.setattr(similar, "WINDOW", 1)
    # The second blank line can have no partner any more, but only the search can tell.
    assert changed_pairs(left, right)[1] == 51


def test_changed_lines_in_another_order_find_their_partner() -> None:
    """Several poor pairs that keep the order must not win against good ones that do not."""
    rng = random.Random(3)
    for _ in range(300):
        count = rng.randint(3, 8)
        devices = [f"{number:04x}" for number in rng.sample(range(0x10000), count)]
        order = rng.sample(range(count), count)
        left = [f"pci 0000:{device}: BAR 0 assigned, state old\n" for device in devices]
        right = [f"pci 0000:{devices[i]}: BAR 0 assigned, state new\n" for i in order]
        assert changed_pairs(left, right) == ({i: j for j, i in enumerate(order)}, 0)


@pytest.mark.parametrize("end", ["", " by peer after it had been idle for a very long time" * 4])
@pytest.mark.parametrize("ports", [("9012", "9018"), ("902", "9018")])
def test_the_more_similar_one_of_two_crossing_pairs_stays_in_place(
    end: str, ports: tuple[str, str]
) -> None:
    """Also if the similarities differ only a little."""
    texts = [
        ("sda: port {} closed" + end + "\n", ("1234", "1239")),
        ("nvme: port {} closed" + end + "\n", ports),
    ]
    similar_ones = [Indel.normalized_similarity(*map(t.format, values)) for t, values in texts]
    assert similar_ones[0] != similar_ones[1]
    expected = "sda" if similar_ones[0] > similar_ones[1] else "nvm"
    for first in (texts, texts[::-1]):
        left = [text.format(values[0]) for text, values in first]
        right = [text.format(values[1]) for text, values in first[::-1]]
        found = compare(
            [source("a", "".join(left).encode()), source("b", "".join(right).encode())], NONE
        )
        in_place = [
            left[entry.slots[0].number - 1][:3]
            for entry in found.entries
            if entry.slots[0] and found.status(entry, 1) is Status.CHANGED
        ]
        assert in_place == [expected]


def test_long_lines_that_differ_only_far_behind_find_their_partner() -> None:
    """Every word counts, wherever it stands."""
    for size in (300, 900, 5000):
        start = ("audit rule set by the admin of this host " * 200)[:size]
        left = [f"{start} unit alpha server state old\n", f"{start} unit gamma router state old\n"]
        right = [line.replace("old", "new") for line in left[::-1]]
        assert changed_pairs(left, right) == ({0: 1, 1: 0}, 0)
    # The right partner is not among the first ones that are remembered.
    body = ("driver reports a normal condition of this controller again " * 12)[:370]
    others = [f"{a}{b}" for a in "bcd" for b in "klmnpr"]
    right = [f"nic state {other} up {body} controller\n" for other in others]
    right.append(f"nic state 12345678 is up {body} controller\n")
    assert changed_pairs([f"nic state is up {body} controller\n"], right) == ({0: len(others)}, 0)


def test_words_count_more_than_numbers() -> None:
    """Twice the memory: the old first line shares more characters with the new second one."""
    text = "{} cache hash table entries: {} (order: {}, {} bytes, linear)\n"
    old = [text.format("Dentry", 131072, 8, 1048576), text.format("Inode", 65536, 7, 524288)]
    new = [text.format("Dentry", 262144, 9, 2097152), text.format("Inode", 131072, 8, 1048576)]
    assert changed_pairs(old, new) == ({0: 0, 1: 1}, 0)


FIXED = [f"unchanged line number {number}\n" for number in range(1000, 1200)]


Lines = Callable[[random.Random, int], list[str]]


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        pytest.param(
            ["pci 0000:00:02.0: [1af4:1041] type 00 class 0x020000 conventional PCI endpoint\n"],
            [
                "pci 0000:00:02.0: [1af4:1041] type 00 class 0x020000 PCIe Endpoint\n",
                "pci 0000:00:03.0: [1af4:1042] type 00 class 0x010000 conventional PCI endpoint\n",
            ],
            {0: 0},
            id="new device",
        ),
        pytest.param(
            ["ssl_enabled = true\n"],
            ["ssl_enabled = false\n", "log_enabled = true\n"],
            {0: 0},
            id="new option",
        ),
        pytest.param(
            [
                "pci 0000:00:02.0: BAR 4 [mem 0xfe000000-0xfe003fff 64bit pref]\n",
                "pci 0000:00:03.0: BAR 4 [mem 0xfe004000-0xfe007fff 64bit]\n",
            ],
            [
                "pci 0000:00:02.0: BAR 4 [mem 0xfe000000-0xfe003fff 64bit]\n",
                "pci 0000:00:03.0: BAR 4 [mem 0xfe004000-0xfe007fff 64bit pref]\n",
            ],
            {0: 0, 1: 1},
            id="exchanged property",
        ),
    ],
)
def test_state_does_not_outvote_the_name(
    old: list[str], new: list[str], expected: dict[int, int]
) -> None:
    assert changed_pairs(old, new)[0] == expected
    assert changed_pairs(new, old)[0] == {right: left for left, right in expected.items()}


@pytest.mark.parametrize(
    ("text", "states"),
    [
        ("smpboot: node {0} CPU {0} is now {1}\n", ("online", "offline")),
        ("ixgbe 0000:{0:02x}:00.0 eth{0}: NIC Link is {1}\n", ("Up", "Down")),
        ("option_{0}.{0} = {1}\n", ("on", "off")),
    ],
)
def test_lines_that_only_change_their_state_stay_in_place(
    text: str, states: tuple[str, str]
) -> None:
    rng = random.Random(4)
    for count in (2, 8, 50):
        first = [rng.randrange(2) for _ in range(count)]
        old = [text.format(number, states[state]) for number, state in enumerate(first)]
        new = [text.format(number, states[1 - state]) for number, state in enumerate(first)]
        assert changed_pairs(old, new)[0] == {number: number for number in range(count)}


def with_values(text: str, limit: int) -> Lines:
    """Return a function for lines that name a different device each and a random value."""
    return lambda rng, count: [
        text.format(number, rng.randrange(limit)) + "\n" for number in range(count)
    ]


def with_addresses(rng: random.Random, count: int) -> list[str]:
    starts = [0xFE800000 + rng.randrange(0x800) * 0x1000 for _ in range(count)]
    return [
        f"pci 0000:00:{number:02x}.0: BAR 0 [mem {start:#010x}-{start + 0xFFF:#010x}]\n"
        for number, start in enumerate(starts)
    ]


VALUES = {
    "irq": with_values("irq {}: affinity mask set, {} interrupts handled", 100_000),
    "cpu": with_values("cpu{}: local timer calibrated to {} ticks", 100_000),
    "memory": with_values("Node {} DMA32 free:{}kB boost:0kB min:44kB", 1_000_000),
    "word twice": with_values("cache-{} hash table entries: {} (order: 7, linear)", 100_000),
    "temperature": with_values("nvme n{}: queue depth set, state ready, temperature {} C", 100),
    "no name": lambda rng, count: [
        f"clock is wrong by {rng.randrange(10**11, 10**12)} ns, which will be corrected\n"
        for _ in range(count)
    ],
    "address": with_addresses,
}


@pytest.mark.parametrize("name", VALUES)
def test_new_values_do_not_mix_up_lines(name: str) -> None:
    """Which digits two random values have in common must not decide about the partner."""
    right = total = 0
    for seed, count in itertools.product(range(20), (2, 4, 8, 16, 64)):
        rng = random.Random(seed)
        pairs, _ = changed_pairs(VALUES[name](rng, count), VALUES[name](rng, count))
        right += sum(i == j for i, j in pairs.items())
        total += count
    # Two devices can by chance swap their addresses, which looks as if the lines had moved.
    assert right == total if name != "address" else right / total > 0.95


def test_rare_name_finds_its_partner_in_another_order() -> None:
    """Many lines have the same new temperature, but only one has the same name."""
    rng = random.Random(8)
    names = [f"{name:06x}" for name in rng.sample(range(1 << 24), 1500)]
    order = rng.sample(range(1500), 1500)
    text = "nvme {}: queue depth set, state ready, temperature {} C\n"
    left = [text.format(name, rng.randrange(20, 55)) for name in names]
    right = [text.format(names[i], rng.randrange(55, 90)) for i in order]
    assert changed_pairs(left, right) == ({i: j for j, i in enumerate(order)}, 0)


def test_order_of_the_criteria_for_the_best_partner() -> None:
    """In each case the partner in the first place on the right is only better by a later rule."""
    # An equal beginning, against more similar words
    left = ["unit 7 port 8 speed low\n"]
    right = ["unit 6 port 8 speed low\n", "unit 7 port 8 speeds slow\n"]
    assert changed_pairs(left, right)[0] == {0: 1}
    # Similar words, against more equal words
    left = ["unit 1 port 2 3 4 low\n"]
    right = ["unit 9 port 2 3 4 slow\n", "unit 9 port 7 7 7 low\n"]
    assert changed_pairs(left, right)[0] == {0: 1}
    text = "unit {} port {} lane {} slot {}\n"
    # A larger share of equal words, against a line in front
    left = [text.format(1, 2, 3, 4)]
    right = [text.format(9, 7, 7, 4), text.format(9, 2, 3, 7)]
    assert changed_pairs(left, right)[0] == {0: 1}


def test_share_of_equal_words_is_relative_to_the_length() -> None:
    """Both partners have the same words without digits and as many equal words."""
    left = ["values 0 1 2 of the unit\n"]
    right = ["values 5 1 2 3 4 6 of the unit\n", "values 5 1 2 of the unit\n"]
    assert changed_pairs(left, right)[0] == {0: 1}


def test_equal_words_do_not_replace_the_required_similarity() -> None:
    left = [f"one two three {'x' * 40}{letter}\n" for letter in "ab"]
    right = [f"one two three {'y' * 40}\n", f"one two three {'x' * 40}c\n"]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(similar, "KEPT", 1)
        assert list(changed_pairs(left, right)[0].values()) == [1]


def test_full_search_is_limited_for_all_gaps_together() -> None:
    def block(name: str, value: int) -> list[str]:
        return [f"{name * 9} {letter * 9} has the value {value}\n" for letter in "abcdefgh"]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(similar, "WINDOW", 1)
        patch.setattr(similar, "FULL_SEARCH", 100)
        # Every gap has 64 possible pairs, so only one of them is searched completely.
        old, new = ([*block("x", v), *FIXED, *block("y", v)] for v in (111, 222))
        assert changed_pairs(old, new)[1] == 8
        # The whole file has its own limit.
        old = [*block("x", 111), *FIXED[:100], *block("y", 111), *FIXED[100:]]
        new = [*block("x", 222), *FIXED, *block("y", 222)]
        assert changed_pairs(old, new)[1] == 0


def test_repeated_lines_are_all_paired() -> None:
    old, new = ["retrying connection to host alpha\n"], ["retrying connection to host beta1\n"]
    pairs, limited = changed_pairs(old * 100 + FIXED, FIXED + new * 100)
    assert limited == 0
    assert all(pairs[number] == 200 + number for number in range(100))
    assert changed_pairs(old * 1000, new * 1000) == ({n: n for n in range(1000)}, 0)


@pytest.mark.parametrize("count", [2, 3, 300])
def test_different_lines_keep_their_place_beside_a_repeated_one(count: int) -> None:
    repeated = ["sshd: connection from port closed by peer\n"] * count
    numbered = [
        f"sshd: connection from port {n} closed by peer\n" for n in range(1000, 1000 + count)
    ]
    names = string.ascii_lowercase
    named = [
        f"sshd: connection from port {names[n % 26] * (n % 7)} {n} closed by peer\n"
        for n in range(1000, 1000 + count)
    ]
    for different in (numbered, named):
        for sides in itertools.permutations((different, repeated)):
            assert changed_pairs(*sides) == ({n: n for n in range(count)}, 0)


def test_place_does_not_depend_on_the_number_of_other_similar_lines() -> None:
    """In front of the lines in question the right side has 30 more lines of another kind."""
    other = "usb hub number {} was found during the scan\n"
    left = [other.format(number) for number in range(100, 110)]
    right = [other.format(number) for number in range(200, 240)]
    left += [
        f"sshd: connection from port {number} closed by peer\n" for number in range(1000, 1030)
    ]
    right += ["sshd: connection from port closed by peer\n"] * 30
    pairs, _ = changed_pairs(left, right)
    assert {i: j for i, j in pairs.items() if i >= 10} == {10 + n: 40 + n for n in range(30)}


def test_best_partner_is_found_among_many_more_similar_texts() -> None:
    text = "slab: cache {} objects {} limit {} order {}\n"
    new = [text.format(f"{letter}host", 131072, 1048576, 8) for letter in string.ascii_lowercase]
    assert len(new) > similar.KEPT
    left, right = (
        text.format("dentry", 131072, 1048576, 8),
        text.format("dentry", 262144, 2097152, 9),
    )
    assert changed_pairs([left], [*new, right]) == ({0: 26}, 0)


def test_line_is_only_changed_if_it_fits_after_a_rival_went_elsewhere() -> None:
    usb = "usb 1-1: new device found, vendor alpha, speed {}, rev {}\n"
    disk = "EXT4-fs (vda1): mounted filesystem with ordered data mode, quota {}\n"
    audit = "audit: initializing netlink subsystem, state {}\n"
    left = [
        usb.format("low", 11),
        *(text.format("old") for text in (disk, audit)),
        usb.format("high", 22),
        FIXED[0],
    ]
    right = [
        usb.format("high", 23),
        *(text.format("new") for text in (disk, audit)),
        FIXED[0],
        usb.format("high", "22."),
    ]
    comparison = compare(
        [source("left", "".join(left).encode()), source("right", "".join(right).encode())], NONE
    )
    found = {
        entry.slots[0].number: (entry.slots[1].number, comparison.status(entry, 1))
        for entry in comparison.entries
        if entry.slots[0] and entry.slots[1]
    }
    assert found == {
        1: (1, Status.CHANGED),
        2: (2, Status.CHANGED),
        3: (3, Status.CHANGED),
        4: (5, Status.MOVED_CHANGED),
        5: (4, Status.EQUAL),
    }


def test_short_line_that_loses_its_only_remembered_partner_is_reported() -> None:
    """Short lines cannot move, so the search in the whole file does not help them."""
    space = " " * 20
    left = [f"{letters}{space}\n" for letters in ("ab", "ac")]
    right = [f"{letters}{space} \n" for letters in ("ba", "abc")]
    assert changed_pairs(left, right) == ({0: 0, 1: 1}, 0)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(similar, "KEPT", 1)
        for behind in ([], FIXED[:1]):  # Also if it is not the last gap
            pairs, limited = changed_pairs(left + behind, right + behind)
            assert (len(pairs), limited) == (1 + len(behind), 1)


def test_line_that_still_waits_after_the_last_round_is_reported() -> None:
    old = [f"option abcdefg{letter}\n" for letter in "hik"]
    new = ["option abcdefg\n", "option abcdef\n"]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(similar, "KEPT", 1)
        patch.setattr(similar, "ROUNDS", 1)
        for behind in ([], FIXED[:1]):
            assert changed_pairs(old + behind, new + behind)[1] > 0


@pytest.mark.parametrize("order", ["block", "block behind", "mixed"])
def test_many_equally_good_partners_beside_lines_of_another_kind(order: str) -> None:
    """Every line has more equally good partners than are remembered."""
    count = 10 * similar.KEPT
    text = "switch port {}: link lost, trying{}\n"
    old = [text.format(1000 + n, "") for n in range(count)]
    others = [text.format(3000 + n, " again") for n in range(count)]
    new = [text.format(5000 + n, "") for n in range(count)]
    side = {
        "block": old + others,
        "block behind": others + old,
        "mixed": [line for both in zip(old, others, strict=True) for line in both],
    }[order]
    expected = {side.index(line): n for n, line in enumerate(old)}
    assert changed_pairs(side, new) == (expected, 0)
    assert changed_pairs(new, side) == ({n: i for i, n in expected.items()}, 0)


def test_few_similar_lines_are_always_ranked() -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(similar, "RANKED", 0)
        old = [f"setting {letter} has a value\n" for letter in string.ascii_lowercase[:16]]
        assert changed_pairs(old, [line.replace("value", "values") for line in old])[1] == 0


def test_two_blocks_with_more_equally_good_partners_than_are_remembered() -> None:
    """The lines of the second block are counted from its beginning."""
    text = "{}: connection from port {} closed by peer\n"
    old, new = (
        [text.format(name, first + n) for name in ("alpha", "gamma") for n in range(50)]
        for first in (1000, 5000)
    )
    assert changed_pairs(old, new) == ({n: n for n in range(100)}, 0)


def test_repeated_lines_with_more_equally_good_partners_than_are_remembered() -> None:
    text = "alpha: connection from port {} closed by peer\n"
    old = [text.format(1000 + n // 2) for n in range(100)]
    new = [text.format(5000 + n) for n in range(100)]
    assert changed_pairs(old, new) == ({n: n for n in range(100)}, 0)


def test_limited_search_takes_equally_good_partners_nearby(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(similar, "FULL_SEARCH", 0)
    monkeypatch.setattr(similar, "WINDOW", 40)
    # The lines of the other kind make the place in the file differ from the place among equals.
    old, new = (
        [f"port {first + n} is open\nunit {first + n} was shut by admin\n" for n in range(200)]
        for first in (1000, 5000)
    )
    old, new = ("".join(lines).splitlines(keepends=True) for lines in (old, new))
    assert changed_pairs(old, new) == ({n: n for n in range(400)}, 400)


def test_words_without_a_counterpart_do_not_count_as_rare(monkeypatch: pytest.MonkeyPatch) -> None:
    """New numbers in every line would otherwise hide the name that both lines have."""
    monkeypatch.setattr(similar, "FULL_SEARCH", 0)
    monkeypatch.setattr(similar, "WINDOW", 8)
    rng = random.Random(3)
    names = [f"zz{rng.randbytes(4).hex()}" for _ in range(300)]
    order = rng.sample(range(300), 300)
    text = "device {} attached to the main controller of this host, state "
    left = [f"{text.format(name)}old\n" for name in names]
    right = [f"{text.format(names[n])}n{n} p{n} q{n} r{n}\n" for n in order]
    assert changed_pairs(left, right)[0] == {n: place for place, n in enumerate(order)}


def test_line_that_was_never_compared_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    """Also if there is only one other line, so that the number of candidates is complete."""
    line = "a line that is too long for the work that is left"
    work = len(f"{line}\n") * len(f"{line} end\n")
    monkeypatch.setattr(similar, "WORK", work - 1)
    assert changed_pairs([f"{line}\n"], [f"{line} end\n"]) == ({}, 1)
    monkeypatch.setattr(similar, "WORK", work)
    assert changed_pairs([f"{line}\n"], [f"{line} end\n"]) == ({0: 0}, 0)


def test_limited_search_in_files_of_different_length(monkeypatch: pytest.MonkeyPatch) -> None:
    """The corresponding place moves away from the same line number."""
    monkeypatch.setattr(similar, "FULL_SEARCH", 0)
    monkeypatch.setattr(similar, "WINDOW", 8)
    rng = random.Random(1)
    left = [f"{rng.randbytes(20).hex()}\n" for _ in range(200)]
    right = []
    for line in left:
        right += [f"{line[:20]}z{line[21:]}", f"{rng.randbytes(20).hex()}\n"]
    pairs, limited = changed_pairs(left, right)
    assert ({i: j for i, j in pairs.items() if j == 2 * i}, limited) == (
        {i: 2 * i for i in range(200)},
        200,
    )


def test_limited_search_takes_the_nearest_lines_with_a_common_word(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each kind has more lines than the window, and new lines above shift all places."""
    monkeypatch.setattr(similar, "FULL_SEARCH", 0)
    monkeypatch.setattr(similar, "WINDOW", 8)
    rng = random.Random(1)
    left = [f"kind{n % 10} {rng.randbytes(10).hex()}\n" for n in range(900)]
    new = [f"{rng.randbytes(12).hex()}\n" for _ in range(20)]
    right = [*new, *(f"{line[:12]}zx{line[13:]}" for line in left)]
    assert changed_pairs(left, right)[0] == {n: n + len(new) for n in range(900)}


def test_number_of_lines_that_a_limited_search_compares() -> None:
    """The bound of the proof, also for lines with several common words in different places."""
    names = "abcd"
    right = [f"{name * 3} {number}" for name in names for number in range(10)]
    left = [" ".join(name * 3 for name in some) for some in itertools.permutations(names)]
    for window in (1, 2, 5, 8):
        for choices, _ in _candidates(left, right, window):
            assert window <= len(choices) < 3 * window


def test_as_many_equally_good_pairs_as_possible_stand_side_by_side() -> None:
    """Three pairs far from their places are better than two at their places."""
    names = ("alpha", "beta", "gamma")
    old = [f"{name}: link state {number}\n" for number, name in enumerate(names)]
    others = [letter * 30 for letter in string.ascii_lowercase]
    new = [
        f"{name}: link state {number}\n" if name in names else f"{name}\n"
        for number, name in enumerate(("beta", "gamma", *others, *names, "alpha"), 5)
    ]
    assert changed_pairs(old, new) == ({n: 2 + len(others) + n for n in range(3)}, 0)
    comparison = compared("".join(old).encode(), "".join(new).encode())
    statuses = Counter(comparison.status(entry, 1) for entry in comparison.entries)
    assert statuses == {Status.CHANGED: 3, Status.ADDED: 3 + len(others)}


def test_distances_never_outweigh_another_pair() -> None:
    """The places are far apart, so a chain of two pairs has much smaller distances."""
    left = [0, 0, 3, 1, 0]
    right = {3: 3, 5: 3, 13: 3, 18: 1, 32: 3, 37: 3, 57: 0, 58: 2, 59: 3}
    combined = [(0, 0), (0, 2), (1, 0), (1, 3), (2, 0), (2, 1), (2, 2)]
    lines: tuple[dict[str, list[int]], dict[str, list[int]]] = {}, {}
    for side, name, keys in zip(lines, "LR", (dict(enumerate(left)), right), strict=True):
        for position, number in keys.items():
            side.setdefault(f"{name}{number}", []).append(position)
    matches = [_Match((1, 0, 0), 1, f"L{a}", f"R{b}") for a, b in combined if a in left]
    chains = []

    def chain(pairs: Iterable[Pair]) -> list[Pair]:
        chains.append(heaviest_chain(pairs))
        return chains[-1]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(similar, "heaviest_chain", chain)
        _best_pairs(matches, lines, [])
    assert len(chains[0]) == 3


@pytest.mark.parametrize("kept", [1, 2, similar.KEPT])
def test_equal_lines_that_have_moved_never_cross(
    kept: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also if they find their partners in different rounds or with different ranks."""
    monkeypatch.setattr(similar, "KEPT", kept)
    rng = random.Random(1)
    for _ in range(1000):
        left, right = (
            [
                f"a long text in common with value {rng.choice('abcd')} {rng.choice(ENDS)}{version}"
                for _ in range(rng.randint(2, 14))
            ]
            for version in (1, 2)
        )
        found = pair_similar(dict(enumerate(left)), dict(enumerate(right)), (), NONE)
        for one, two in itertools.combinations(found.moved, 2):
            if left[one.left] == left[two.left] or right[one.right] == right[two.right]:
                assert (one.left < two.left) == (one.right < two.right)


ENDS = ("x", "xx", "xxx", "y", "yy", "yyy")


def test_equal_lines_that_find_partners_in_different_rounds_stay_in_place() -> None:
    """With 31 other lines only one of the two remembers a partner that is still free."""
    text = "link lost on the uplink of the main switch, trying again now"
    letters = string.ascii_lowercase
    names = [f"{one}{two}" for two in "abc" for one in letters][:31]
    left = [f"{text} {name} {name} old\n" for name in names] + [f"{text}\n"] * 2
    right = [f"{text} {name} {name} new\n" for name in names]
    right += [f"{text} zz zz new\n", f"{text.replace('trying', 'retrying')}\n"]
    assert changed_pairs(left, right) == ({n: n for n in range(33)}, 0)


@pytest.mark.parametrize("is_reversed", [False, True])
def test_words_that_are_rare_only_on_the_left_do_not_hide_the_partner(
    is_reversed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Five words are in few lines of one file and in nearly all of the other one.

    The words that lead to the partner are more frequent than them in the first file.
    """
    monkeypatch.setattr(similar, "FULL_SEARCH", 0)
    rng = random.Random(5)
    hosts = "hosta hostb hostc hostd hoste"

    def line(words: str, end: str) -> str:
        return f"x{rng.randbytes(5).hex()} {words} {end}\n"

    def other_words() -> str:
        return " ".join(f"w{number}" for number in sorted(rng.sample(range(60), 3)))

    texts = [other_words() for _ in range(10)]
    few = [line(words, hosts) for words in texts]
    few += [line(other_words(), str(rng.randrange(10**9))) for _ in range(600)]
    many = [line(other_words(), hosts) for _ in range(600)]
    many += [line(words, hosts) for words in reversed(texts)]
    if is_reversed:
        found = {right: left for left, right in changed_pairs(many, few)[0].items()}
    else:
        found = changed_pairs(few, many)[0]
    assert {n: found.get(n) for n in range(10)} == {n: 609 - n for n in range(10)}


def test_limited_search_uses_more_than_the_rarest_word(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(similar, "FULL_SEARCH", 0)
    monkeypatch.setattr(similar, "WINDOW", 2)
    others = [f"{letter * 9} {letter * 7}\n" for letter in string.ascii_lowercase]
    left = ["unique special text of this one line\n"]
    # The only other line with the rarest word is quite different.
    more = ["this\n", "unique text\n", "special of\n", "one line\n"]
    right = [*others, "unique special text of that one line\n", *more]
    assert changed_pairs(left, right)[0] == {0: len(others)}


def test_later_rounds_only_search_the_lines_that_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    searched = []
    original = similar._candidates

    def candidates(
        keys: Sequence[str], others: list[str], window: int
    ) -> Iterator[tuple[list[str], int]]:
        searched.append(len(keys))
        return original(keys, others, window)

    monkeypatch.setattr(similar, "_candidates", candidates)
    monkeypatch.setattr(similar, "KEPT", 1)
    old = ["option abcdefgh\n", "option abcdefgi\n", "nothing is like this\n"]
    pairs, _ = changed_pairs(old, ["option abcdefg\n", "option abcdef\n", "???????? ???\n"])
    assert len(pairs) == 2
    assert searched[:2] == [3, 1]


def test_line_without_a_partner_that_is_not_remembered_is_reported() -> None:
    """The first short line on the right is similar to all others, but not remembered at first.

    Its pair crosses all others. With a longer memory all lines could have stayed in order.
    """
    letters = string.ascii_letters
    left = [f"abc        {letter}\n" for letter in letters[:17]]
    right = ["xbc        \n"] + [f"abc        {letter}\n" for letter in letters[17:33]]
    pairs, limited = changed_pairs(left, right)
    assert (len(pairs), limited) == (16, 1)
    # The same lines without this one: it is not the memory that leaves a line over.
    pairs, limited = changed_pairs(left, right[1:])
    assert (len(pairs), limited) == (16, 0)


def test_number_of_similar_pairs_that_are_all_ranked() -> None:
    """2.25 million pairs are ranked completely, and more than three million are not."""
    text = "sshd: connection from port {} closed by peer\n"
    for count, is_limited in ((1500, False), (2000, True)):
        left, right = ([text.format(start + n) for n in range(count)] for start in (10000, 50000))
        assert bool(changed_pairs(left, right)[1]) is is_limited


def test_too_many_similar_pairs_are_reported() -> None:
    old = [f"setting {letter} has a value\n" for letter in string.ascii_lowercase]
    new = [f"setting {letter} has a value\n" for letter in string.ascii_uppercase]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(similar, "RANKED", 10 * 26)
        assert changed_pairs(old, new) == ({number: number for number in range(26)}, 16)
        # Every line counts, also if its text is repeated.
        assert changed_pairs(old * 2, new)[1] == 32


def test_more_equally_good_partners_than_are_remembered() -> None:
    """All of these lines are equally similar, so every line remembers the same partners."""
    old = [f"setting {letter} has a value\n" for letter in string.ascii_lowercase]
    new = [f"setting {letter} has a value\n" for letter in string.ascii_uppercase]
    assert len(old) > similar.KEPT
    assert changed_pairs(old, new) == ({number: number for number in range(26)}, 0)
    pairs, limited = changed_pairs(old + FIXED, FIXED + new)
    assert (len(pairs), limited) == (226, 0)


def test_as_many_neighbors_as_there_are() -> None:
    neighbors = [list(similar._around(range(6), at, 4)) for at in (0, 3, 6)]
    assert neighbors == [[0, 1, 2, 3], [1, 2, 3, 4], [2, 3, 4, 5]]
    assert list(similar._around(range(3), 2, 4)) == [0, 1, 2]


def test_second_choice_if_the_remembered_partner_is_taken() -> None:
    old = ["option abcdefgh\n", "option abcdefgi\n", "option abcdefgk\n"]
    new = ["option abcdefg\n", "option abcdef\n", "option abcde\n"]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(similar, "KEPT", 1)
        pairs, limited = changed_pairs(old, new)
        assert (len(pairs), limited) == (3, 0)
        patch.setattr(similar, "ROUNDS", 1)
        # One pair in the gap and one in the whole file; two lines had to wait in the gap.
        pairs, limited = changed_pairs(old, new)
        assert (len(pairs), limited) == (2, 2)


def rotated_sessions(count: int) -> tuple[list[str], list[str]]:
    rng = random.Random(5)
    lines = [
        f"sshd: session user{rng.randrange(20)} port {rng.randrange(100)} state "
        f"{rng.randrange(20)} method {rng.randrange(20)} closed by remote peer\n"
        for _ in range(count)
    ]
    changed = [line.replace("remote", "the") for line in lines]
    return lines, changed[count // 3 :] + changed[: count // 3]


def test_limited_search_is_reported_even_if_every_line_finds_its_partner() -> None:
    left, right = rotated_sessions(5200)
    assert len(left) * len(right) > similar.FULL_SEARCH
    pairs, limited = changed_pairs(left, right)
    assert limited == len(left)
    assert len(pairs) == len(left)
    assert all(left[i].replace("remote", "the") == right[j] for i, j in pairs.items())


def test_limited_search_finds_lines_nearby_without_common_words() -> None:
    rng = random.Random(6)
    left = [f"{rng.getrandbits(160):040x}\n" for _ in range(5200)]
    right = [f"{line[:20]}-{line[21:]}".replace("-", "z") for line in left]
    assert changed_pairs(left, right) == ({n: n for n in range(5200)}, 5200)


def test_log_that_ends_behind_a_timestamp() -> None:
    """Its last line has an empty key, so there is nothing to score in the last gap."""
    left = [f"[{n:5}.000000] {n} left" for n in range(100)]
    right = [f"[{n:5}.000000] {n} right" for n in range(100)]
    same = ["[  100.000000] boot stage done"]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(similar, "FULL_SEARCH", 100 * 100)
        comparison = compare(
            [
                source("left", "\n".join([*left, *same, "[  101.000000] "]).encode()),
                source("right", "\n".join([*right, *same, "[  101.000000] next line\n"]).encode()),
            ],
            select("dmesg", ()),
        )
    # Only the line in the middle is the same, and none is similar to another one.
    assert statuses(comparison) == {Status.EQUAL: 1, Status.REMOVED: 101, Status.ADDED: 101}


def test_limited_work_is_reported() -> None:
    """If there is not enough work left for all pairs, every line gets a part of it."""
    left = [f"{letter * 30}\n" for letter in string.ascii_lowercase]
    right = [line.replace("\n", "!\n") for line in left]
    whole_line = 31 * 32 * 26
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(similar, "WORK", 26 * whole_line)
        assert changed_pairs(left, right) == ({n: n for n in range(26)}, 0)
        patch.setattr(similar, "WORK", 26 * whole_line - 1)
        patch.setattr(similar, "WINDOW", 5)
        assert changed_pairs(left, right) == ({n: n for n in range(26)}, 26)
        # Enough for about ten pairs
        patch.setattr(similar, "WORK", 10 * 31 * 32)
        pairs, limited = changed_pairs(left, right)
        assert len(pairs) in range(5, 11)
        assert limited == 26


def test_every_line_gets_a_part_of_the_work(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each line has the largest possible number of candidates."""
    rng = random.Random(1)
    words = [f"{one}{two}" for one in string.ascii_lowercase for two in "abcdefgh"]
    lines = [" ".join(rng.choices(words, k=300)) for _ in range(60)]
    compared_with: list[int] = []
    original = similar._candidates

    def candidates(
        left: Sequence[str], right: list[str], window: int
    ) -> Iterator[tuple[list[str], int]]:
        for choices, expected in original(left, right, window):
            compared_with.append(sum(map(len, choices)))
            yield choices, expected

    monkeypatch.setattr(similar, "_candidates", candidates)
    whole = len(lines[0]) * len(lines[0]) * len(lines) ** 2
    for part in (2, 4, 8, 16):
        compared_with.clear()
        monkeypatch.setattr(similar, "WORK", whole // part)
        pairs, limited = changed_pairs(
            [f"{line}\n" for line in lines], [f"{line} end\n" for line in lines]
        )
        assert pairs == {n: n for n in range(60)}
        assert limited == 60
        used = sum(size * len(line) for size, line in zip(compared_with, lines, strict=True))
        assert used <= whole // part


def test_equally_good_partners_keep_the_order() -> None:
    """Ten new lines above shift the places, so the closest numbers would give crossing pairs."""
    old = [f"setting {letter} has a value\n" for letter in "abc"]
    new = [f"setting {letter} has a value\n" for letter in "xyz"]
    added = [f"{letter * 30}\n" for letter in "ABCDEFGHIJ"]
    pairs, _ = changed_pairs(FIXED + old, added + FIXED + new)
    assert [pairs[number] for number in (200, 201, 202)] == [210, 211, 212]


def test_result_does_not_depend_on_the_order_of_sets(tmp_path: Path) -> None:
    """Python orders sets of strings differently in every process.

    The first line has six equally rare words, of which four are used. Each of them occurs in more
    lines than are compared, so the choice of the words decides which partner is found.
    """
    rng = random.Random(7)
    words = ["alpha", "bravo", "charlie", "delta", "eagle", "foxtrot"]
    similar_lines = [
        " ".join(word if word == kept else f"{word}{number}" for word in words) + "\n"
        for kept in words
        for number in range(similar.WINDOW + 2)
    ]
    noise = [f"{rng.getrandbits(120):030x}\n" for _ in range(12_000)]
    left = [" ".join(words) + "\n", *noise[:6000]]
    right = noise[6000:6200] + similar_lines + noise[6200:]
    paths = [tmp_path / "left", tmp_path / "right"]
    for path, lines in zip(paths, (left, right), strict=True):
        path.write_text("".join(lines), "ascii")
    command = [sys.executable, "-m", "oddline", "diff", "--json", *map(str, paths)]
    outputs = {
        subprocess.run(
            command, env={**os.environ, "PYTHONHASHSEED": seed}, capture_output=True, check=False
        ).stdout
        for seed in "1234"
    }
    assert len(outputs) == 1


# --- Rules ----------------------------------------------------------------------------------------


def test_duplicates_are_paired_in_order_and_the_surplus_stays() -> None:
    fixed = b"".join(b"unchanged line number %d\n" % n for n in range(9))
    moved = b"this line occurs often\n"
    comparison = compared(moved * 3 + fixed, fixed + moved * 2)
    pairs = [
        tuple(slot and slot.number for slot in entry.slots)
        for entry in comparison.entries
        if comparison.status(entry, 1) is not Status.EQUAL
    ]
    assert pairs == [(1, 10), (2, 11), (3, None)]


def test_short_lines_never_move_but_can_change_in_place() -> None:
    fixed = b"".join(b"unchanged line number %d\n" % n for n in range(9))
    assert statuses(compared(b"}\n" + fixed, fixed + b"}\n")) == {
        Status.EQUAL: 9,
        Status.REMOVED: 1,
        Status.ADDED: 1,
    }
    assert statuses(compared(fixed + b"abcdef\n", fixed + b"abcdeg\n"))[Status.CHANGED] == 1


@pytest.mark.parametrize("text", ["a b c", "a b c d"])
def test_shortest_line_that_can_move(text: str) -> None:
    """The profile without rules asks for four visible characters."""
    fixed = "".join(FIXED[:9]).encode()
    line = f"{text}\n".encode()
    moves = visible_characters(text) == 4
    found = statuses(compared(line + fixed, fixed + line))
    assert (found[Status.MOVED], found[Status.REMOVED]) == ((1, 0) if moves else (0, 1))


def test_line_of_exactly_the_required_length_moves_although_a_similar_one_took_its_place() -> None:
    fixed = "".join(FIXED[:9]).encode()
    found = statuses(compared(b"abcd\n" + fixed, b"abcx\n" + fixed + b"abcd\n"))
    assert (found[Status.MOVED], found[Status.ADDED], found[Status.CHANGED]) == (1, 1, 0)


REPEATED = "e1000 0000:00:03.0 eth0: Link is {}\n"


@pytest.mark.parametrize("place", range(4))
@pytest.mark.parametrize("swapped", [False, True])
def test_line_that_changes_beside_equal_ones_has_not_moved(place: int, swapped: bool) -> None:
    """Which of the equal lines are anchors is arbitrary, and one of them has no partner."""
    lines = [REPEATED.format("Up")] * 4
    changed = [*lines[:place], REPEATED.format("Down"), *lines[place + 1 :]]
    files = [
        "".join([f"version {n}\n", *part, f"end {n}\n"]).encode()
        for n, part in enumerate((lines, changed))
    ]
    comparison = compared(*(files[::-1] if swapped else files))
    assert [entry.slots[0] for entry in comparison.entries] == [
        entry.slots[1] for entry in comparison.entries
    ]
    found = statuses(comparison)
    assert (found[Status.EQUAL], found[Status.CHANGED]) == (3, 3)


@given(st.integers(0, 10**6))
def test_lines_that_change_in_place_beside_equal_ones_never_move(seed: int) -> None:
    """Lines of other kinds stand between some of the equal ones."""
    rng = random.Random(seed)
    left, right = ["start 1\n"], ["start 2\n"]
    for n in range(8):
        for _ in range(rng.randint(1, 5)):
            is_changed = rng.random() < 0.3
            left.append(f"unit web{n}: health check state good\n")
            right.append(f"unit web{n}: health check state {'poor' if is_changed else 'good'}\n")
        left.append(FIXED[n])
        right.append(FIXED[n])
    found = statuses(compared("".join(left).encode(), "".join(right).encode()))
    assert (found[Status.MOVED_CHANGED], found[Status.ADDED], found[Status.REMOVED]) == (0, 0, 0)


@pytest.mark.parametrize("sides", [(True, True), (True, False), (False, True)])
def test_both_lines_of_a_moved_and_changed_pair_must_be_long_enough(
    sides: tuple[bool, bool],
) -> None:
    # Spaces make the lines similar but do not count.
    lines = [("abcd" if is_long else "abc") + " " * 20 + "\n" for is_long in sides]
    left, right = lines[0].encode(), lines[1].replace(" \n", "  \n").encode()
    fixed = "".join(FIXED[:9]).encode()
    found = statuses(compared(left + fixed, fixed + right))
    assert found[Status.MOVED_CHANGED] == all(sides)
    # The same lines may cross within a gap, where the rule holds as well.
    other = "a much longer second setting, which is more similar, has {}\n"
    found = statuses(
        compared(left + other.format(200).encode(), other.format(201).encode() + right)
    )
    assert found[Status.MOVED_CHANGED] == all(sides)


def test_crossing_similar_lines_cannot_both_be_changed_in_place() -> None:
    left = b"first option is 100\nsecond setting has 200\n"
    right = b"second setting has 201\nfirst option is 101\n"
    assert statuses(compared(left, right)) == {Status.CHANGED: 1, Status.MOVED_CHANGED: 1}
