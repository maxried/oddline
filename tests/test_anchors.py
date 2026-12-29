"""Tests for the choice among equal lines, see docs/proofs/anchors.md."""

import itertools
import random
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import replace
from time import perf_counter

import pytest
from hypothesis import given
from hypothesis import strategies as st
from rapidfuzz.distance import Indel, LCSseq

from oddline.engine import anchors
from oddline.engine.anchors import well_placed
from oddline.engine.diff import compare
from oddline.engine.model import Comparison, Status
from oddline.engine.profiles import NONE
from oddline.engine.read import source
from oddline.engine.sections import equal_pairs, sections
from oddline.engine.similar import SCALE
from tests.corpus_files import all_pairs

Pairs = list[tuple[int, int]]


def chosen(left: Sequence[str], right: Sequence[str]) -> tuple[Pairs, set[int]]:
    equal = equal_pairs(sections(left, right))
    return well_placed(dict(enumerate(left)), dict(enumerate(right)), equal, (), NONE.similarity)


def certain(left: Sequence[str], right: Sequence[str], pairs: Pairs) -> Pairs:
    counts = Counter(left), Counter(right)
    return [(i, j) for i, j in pairs if counts[0][left[i]] == counts[1][right[j]] == 1]


Value = tuple[int, int, int, int]


def best_value(
    left: Sequence[str], right: Sequence[str], borders: tuple[bool, bool], allowed: Pairs | None
) -> Value:
    """Return the best value of a chain by trying every pair of lines.

    It has the equal pairs, how many of these occur once, the similar pairs, and their similarity
    plus the pairs beside another. The borders say whether there is a fixed pair in front of the
    first lines or behind the last.
    """

    def add(a: Value, b: Value) -> Value:
        return (a[0] + b[0], a[1] + b[1], a[2] + b[2], a[3] + b[3])

    counts = Counter(left), Counter(right)
    nothing = (0, 0, 0, 0)
    best = [[nothing] * (len(right) + 1) for _ in range(len(left) + 1)]
    ending: dict[tuple[int, int], Value] = {}
    for i, a in enumerate(left):
        for j, b in enumerate(right):
            best[i + 1][j + 1] = max(best[i][j + 1], best[i + 1][j])
            similarity = Indel.normalized_similarity(a, b)
            if similarity < NONE.similarity or (
                a == b and allowed is not None and (i, j) not in allowed
            ):
                continue
            own = (0, 0, 1, round(similarity * SCALE))
            if a == b:
                own = (1, int(counts[0][a] == counts[1][b] == 1), 0, 0)
            beside = int(borders[0] and i == j == 0)
            beside += borders[1] and (i, j) == (len(left) - 1, len(right) - 1)
            before = max(best[i][j], add(ending.get((i - 1, j - 1), nothing), (0, 0, 0, 1)))
            if (i - 1, j - 1) not in ending:
                before = best[i][j]
            ending[i, j] = add(add(before, own), (0, 0, 0, beside))
            best[i + 1][j + 1] = max(best[i + 1][j + 1], ending[i, j])
    return best[-1][-1]


def assert_choice_is_best(left: list[str], right: list[str]) -> None:
    """Check A1 to A3 of the proof."""
    before = equal_pairs(sections(left, right))
    after, limited = chosen(left, right)
    assert not limited
    assert all(left[i] == right[j] for i, j in after)
    assert all(a[0] < b[0] and a[1] < b[1] for a, b in itertools.pairwise(after))
    assert len(after) == LCSseq.similarity(left, right)
    fixed = certain(left, right, before)
    assert set(fixed) <= set(after)
    first, last = (-1, -1), (len(left), len(right))
    for start, end in itertools.pairwise([first, *fixed, last]):
        parts = left[start[0] + 1 : end[0]], right[start[1] + 1 : end[1]]
        old, new = (
            [(i - start[0] - 1, j - start[1] - 1) for i, j in pairs if start[0] < i < end[0]]
            for pairs in (before, after)
        )
        if old and len(old) < max(map(len, parts)):
            borders = start != first, end != last
            assert best_value(*parts, borders, new) == best_value(*parts, borders, None)
        else:
            assert new == old


@pytest.mark.parametrize("part", range(4))
def test_every_short_input_gets_the_best_choice(part: int) -> None:
    """Up to length 5 over 3 symbols, of which two are similar."""
    symbols = ["port 22 open", "port 23 open", "#"]
    sequences = [
        list(items) for size in range(6) for items in itertools.product(symbols, repeat=size)
    ]
    for left in sequences[part::4]:
        for right in sequences:
            assert_choice_is_best(left, right)


texts = st.lists(
    st.sampled_from(["", "#", "only", *(f"port {n} open" for n in range(4))]), max_size=16
)


@given(texts, texts)
def test_every_input_gets_the_best_choice(left: list[str], right: list[str]) -> None:
    assert_choice_is_best(left, right)


@given(
    st.lists(st.sampled_from(["", "a b c 1", "a b c 2", "x"]), max_size=80),
    st.lists(st.sampled_from(["", "a b c 1", "a b c 3", "x"]), max_size=80),
    st.sampled_from([1, anchors.NEAR]),
)
def test_as_many_lines_stay_equal_in_a_limited_search(
    left: list[str], right: list[str], near: int
) -> None:
    assert_all_lines_stay_equal_in_a_limited_search(left, right, near)


@pytest.mark.parametrize("near", [1, anchors.NEAR])
def test_as_many_lines_stay_equal_in_a_limited_search_of_long_files(near: int) -> None:
    rng = random.Random(1)
    for _ in range(300):
        left = rng.choices(["", "a b c 1", "a b c 2", "x"], k=rng.randint(20, 80))
        right = rng.choices(["", "a b c 1", "a b c 3", "x"], k=rng.randint(20, 80))
        assert_all_lines_stay_equal_in_a_limited_search(left, right, near)


def assert_all_lines_stay_equal_in_a_limited_search(
    left: list[str], right: list[str], near: int
) -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(anchors, "PAIRS", 0)
        patch.setattr(anchors, "NEAR", near)
        patch.setattr(anchors, "SIMILAR", min(near, anchors.SIMILAR))
        after, _ = chosen(left, right)
    assert len(after) == LCSseq.similarity(left, right)
    assert all(left[i] == right[j] for i, j in after)
    assert all(a[0] < b[0] and a[1] < b[1] for a, b in itertools.pairwise(after))


def test_no_pair_crosses_the_known_pairs() -> None:
    """With more than two files some lines already have a partner that is not in the texts."""
    left = {0: "", 1: "host alpha 22", 2: "", 4: ""}
    right = {0: "", 1: "user anna", 2: "", 3: "host alpha 2222", 5: "", 6: ""}
    equal = [(0, 0), (2, 2), (4, 5)]
    better = [(0, 2), (2, 5), (4, 6)]
    assert well_placed(left, right, equal, [], NONE.similarity) == (better, set())
    assert well_placed(left, right, equal, [(3, 4)], NONE.similarity) == (equal, set())


@pytest.mark.parametrize("known", [(0, 0), (3, 3)])
def test_equal_lines_stay_beside_a_known_pair(known: tuple[int, int]) -> None:
    beside = 1 if known == (0, 0) else 2
    left, right = {beside: ""}, {1: "", 2: ""}
    for other in (1, 2):
        found = well_placed(left, right, [(beside, other)], [known], NONE.similarity)
        assert found == ([(beside, beside)], set())


def test_many_similar_lines_do_not_outweigh_an_equal_one() -> None:
    text = "the quick brown fox jumps over the lazy dog number {} and runs away {}"
    left = [*(text.format(n, "now") for n in range(20)), "#"]
    right = ["#", "#", *(text.format(n, "new") for n in range(20))]
    assert len(chosen(left, right)[0]) == 1


@pytest.fixture(params=["complete", "limited"])
def both_searches(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The limited search for large files has to find the same in these cases."""
    if request.param == "limited":
        monkeypatch.setattr(anchors, "PAIRS", 0)


def compared(left: Sequence[str], right: Sequence[str]) -> Comparison:
    files = ("".join(f"{line}\n" for line in side).encode() for side in (left, right))
    return compare((source("left", next(files)), source("right", next(files))), NONE)


def counts(comparison: Comparison) -> Counter[Status | None]:
    return Counter(comparison.status(entry, 1) for entry in comparison.entries)


def partners(comparison: Comparison) -> dict[int, int]:
    return {
        old.number: new.number
        for old, new in (entry.slots for entry in comparison.entries)
        if old and new
    }


@pytest.mark.usefixtures("both_searches")
@pytest.mark.parametrize("separator", ["", "#", "}", "-----"])
@pytest.mark.parametrize("new", [1, 25])
def test_new_paragraph_leaves_the_edited_ones_opposite_their_old_version(
    separator: str, new: int
) -> None:
    hosts = ["alpha", "beta", "gamma", "delta", "kappa"]
    left, right = (
        [
            separator,
            *itertools.chain(*((f"host {n} port {port} weight 1", separator) for n in names)),
        ]
        for names, port in ((hosts, 22), ([*(f"n{k}ew" for k in range(new)), *hosts], 2222))
    )
    found = partners(compared(left, right))
    assert [found[2 * n] for n in range(1, 6)] == [2 * (n + new) for n in range(1, 6)]


def server(name: str, port: int) -> list[str]:
    return ["server {", f"  listen {port};", f"  server_name {name};", "}"]


def stanza(name: str, count: int) -> list[str]:
    return [f"/var/log/{name} {{", "    weekly", f"    rotate {count}", "    compress", "}", ""]


@pytest.mark.parametrize(
    ("short", "long", "expected"),
    [
        (server("beta", 80), server("alpha", 81) + server("beta", 81), [5, 6, 7, 8]),
        (server("beta", 80), server("beta", 81) + server("alpha", 81), [1, 2, 3, 4]),
        (stanza("one", 30), stanza("one", 14) + stanza("two", 14), [1, 2, 3, 4, 5, 6]),
        (stanza("two", 30), stanza("one", 14) + stanza("two", 14), [7, 8, 9, 10, 11, 12]),
    ],
)
def test_edited_setting_that_other_paragraphs_have_too(
    short: list[str], long: list[str], expected: list[int]
) -> None:
    """All lines of a paragraph stay together, whether the other one is new or deleted.

    With an unchanged paragraph in front this needs a header in front of the setting, see
    test_a_setting_in_front_of_its_name_can_get_the_value_of_a_new_paragraph.
    """
    assert partners(compared(short, long)) == dict(enumerate(expected, 1))
    assert partners(compared(long, short)) == {j: i for i, j in enumerate(expected, 1)}


@pytest.mark.parametrize(
    ("new", "pairs"), [(1, anchors.PAIRS), (5, anchors.PAIRS), (30, anchors.PAIRS), (1, 0)]
)
def test_many_edited_lines_that_are_all_equally_similar(
    monkeypatch: pytest.MonkeyPatch, new: int, pairs: int
) -> None:
    monkeypatch.setattr(anchors, "PAIRS", pairs)
    rng = random.Random(1)

    def lines(symbols: str) -> list[str]:
        tokens = ("".join(rng.choices(symbols, k=5)) for _ in range(50))
        return ["", *itertools.chain(*((f"access token for the backup <{t}>", "") for t in tokens))]

    left, right = lines("abcdefgh"), lines("0123456789")
    longer = [*itertools.chain(*(("", f"brand new {7919 * n}") for n in range(new))), *right]
    found = partners(compared(left, longer))
    assert found == {n: n + 2 * new for n in range(1, 102)}


def test_two_changed_lines_are_better_than_one_that_changed_less() -> None:
    left = ["#", "Listen on port 5185", "#", "Listen on port 6874", "#"]
    right = ["#", "include local settings", "#", "Listen on port 9684", "#"]
    right += ["Listen on port 1475", "#"]
    assert partners(compared(left, right)) == {1: 3, 2: 4, 3: 5, 4: 6, 5: 7}


@pytest.mark.parametrize(("count", "length", "changed"), [(6, 20, 4), (14, 40, 7)])
def test_more_similar_lines_are_better_than_fewer_that_are_more_similar(
    count: int, length: int, changed: int
) -> None:
    """The only equal line can leave all lines beside others, or one less that changed less."""
    new = [chr(ord("a") + n) * length for n in range(count)]
    little = [text + "+" for text in new[:-1]]
    much = [text[:-changed] + "-" * changed for text in new]
    # Together the smaller number has the higher similarity.
    sums = [sum(map(Indel.normalized_similarity, lines, new)) for lines in (little, much)]
    assert sums[0] > sums[1]
    assert chosen([*little, "#", *much], ["#", *new, "#"]) == ([(count - 1, 0)], set())


def test_the_similarity_of_the_profile_counts() -> None:
    left = ["", "host alpha 22", "", "disk gamma 22", ""]
    right = ["", "entirely other", "", "host alpha port 2222 x", "", "disk gamma port 2222 x", ""]
    files = ("".join(f"{line}\n" for line in side).encode() for side in (left, right))
    profile = replace(NONE, similarity=0.6)
    comparison = compare((source("left", next(files)), source("right", next(files))), profile)
    assert counts(comparison)[Status.CHANGED] == 2


def test_lines_edited_beside_comment_signs_have_not_moved() -> None:
    left = [
        "#",
        "# The timeout in seconds",
        "timeout 30",
        "#",
        "# The number of workers",
        "workers 4",
        "#",
    ]
    right = [
        "#",
        "# Where to log",
        "logfile /var/log/x",
        "#",
        "# The timeout in seconds.",
        "timeout 60",
    ]
    right += ["#", "# The number of workers.", "workers 8", "#"]
    assert counts(compared(left, right)) == {Status.EQUAL: 3, Status.CHANGED: 4, Status.ADDED: 3}


def test_no_line_is_used_twice() -> None:
    """An earlier version exchanged partners afterwards and let two pairs cross."""
    up, disk = "link of eth0 is up", "disk sdc mounted on {} state {}"
    left = [f"{up}!", up, *(disk.format(name, "x") for name in ("srv", "var", "srv"))]
    right = [
        up,
        disk.format("var", "old"),
        up,
        disk.format("var", "old"),
        disk.format("srv", "x"),
        up,
    ]
    comparison = compared(left, right)
    for file, count in enumerate((5, 6)):
        used = [slot.number for entry in comparison.entries if (slot := entry.slots[file])]
        assert sorted(used) == list(range(1, count + 1))


@given(st.integers(0, 10**6), st.sampled_from(["", "#"]), st.booleans())
def test_edited_paragraphs_keep_their_place(seed: int, separator: str, is_new: bool) -> None:
    """Some paragraphs are edited, and some are either new or deleted."""
    rng = random.Random(seed)
    short, long = [separator], [separator]
    expected = {}
    for _ in range(100):
        text = f"{rng.getrandbits(80):x} port {rng.randrange(1000)}"
        long += [text, separator]
        if (kind := rng.random()) > 0.1:
            short += [text + str(rng.randrange(10)) if kind < 0.4 else text, separator]
            expected[len(short) - 1] = len(long) - 1
    if is_new:
        comparison = compared(short, long)
    else:
        comparison = compared(long, short)
        expected = {j: i for i, j in expected.items()}
    found = partners(comparison)
    assert {i: found.get(i) for i in expected} == expected
    assert counts(comparison)[Status.MOVED_CHANGED] == 0


def test_no_equal_line_is_given_up_for_a_changed_one() -> None:
    """The known limit in docs/decisions.md: one paragraph is deleted, and another one is new."""
    left = ["", "host beta port 22", "", "disk sda is full", ""]
    right = ["", "disk sda is fuller", "", "user anna was here", ""]
    assert counts(compared(left, right)) == {
        Status.EQUAL: 3,
        Status.MOVED_CHANGED: 1,
        Status.REMOVED: 1,
        Status.ADDED: 1,
    }


def test_a_setting_in_front_of_its_name_can_get_the_value_of_a_new_paragraph() -> None:
    """The known limit in docs/decisions.md for files such as those of nginx."""

    def host(name: str, port: int) -> list[str]:
        return ["server {", f"    listen {port};", f"    server_name {name};", "}"]

    left = host("www", 80) + host("beta", 80)
    right = host("www", 80) + host("alpha", 81) + host("beta", 82)
    found = partners(compared(left, right))
    assert (found[6], found[7]) == (6, 11)  # The port of alpha, but the name of beta


@pytest.mark.usefixtures("both_searches")
def test_edited_lines_have_many_similar_neighbors() -> None:
    """Each line is more similar to the same state on ten other hosts than to its new version."""
    rng = random.Random(1)
    old = [f"unit web{n // 100}: health check state good" for n in range(2000)]
    new = [text.replace("good", rng.choice(["good", "good", "poor", "bad"])) for text in old]
    for left, right in ((old, new), (new, old)):
        assert partners(compared(left, right)) == {n: n for n in range(1, 2001)}


@pytest.mark.usefixtures("both_searches")
def test_edited_lines_of_several_similar_texts() -> None:
    """Every state is most similar to the one before it."""
    rng = random.Random(1)
    states = ["up", "up 1", "up 1 23", "up 1 23 456"]
    after = {0: [0, 1], 2: [1, 3]}
    text = "unit web{}: health check says that the state is {}"
    old = [rng.choice(list(after)) for _ in range(2000)]
    left = [text.format(n // 100, states[state]) for n, state in enumerate(old)]
    right = [text.format(n // 100, states[rng.choice(after[s])]) for n, s in enumerate(old)]
    for files in ((left, right), (right, left)):
        assert partners(compared(*files)) == {n: n for n in range(1, 2001)}


@pytest.mark.usefixtures("both_searches")
@pytest.mark.parametrize("new", [0, 500])
def test_every_third_line_of_long_runs_changes(new: int) -> None:
    """The first and the last equal line of a run are far away from their place at first."""
    old = [f"unit web{n // 100}: health check state good" for n in range(1000)]
    edited = [text if n % 3 else text.replace("good", "poor") for n, text in enumerate(old)]
    longer = [*(f"{n:x} is new" for n in range(new)), *edited]
    assert partners(compared(old, longer)) == {n: n + new for n in range(1, 1001)}
    assert partners(compared(longer, old)) == {n + new: n for n in range(1, 1001)}


@pytest.mark.parametrize("swapped", [False, True])
@pytest.mark.parametrize("name", [n for n in all_pairs() if not n.startswith("local")])
def test_moved_lines_of_the_corpus_do_not_fit_in_order(name: str, swapped: bool) -> None:
    """No line may be called moved if it fits in without losing an equal or a changed pair.

    There is one exception, see "Which of two unique lines has moved" in docs/decisions.md.
    """
    left, right = all_pairs()[name][:: -1 if swapped else 1]
    comparison = compare((source("left", left), source("right", right)), NONE)
    keys: list[list[object]] = [[line.key for line in file.lines] for file in comparison.files]
    crossing = []
    for number, entry in enumerate(comparison.entries):
        old, new = entry.slots
        if old and new:
            status = comparison.status(entry, 1)
            if status is Status.CHANGED:
                keys[0][old.number - 1] = keys[1][new.number - 1] = number
            elif status is Status.MOVED_CHANGED:
                crossing.append((old.number - 1, new.number - 1))
    pairs = equal_pairs(sections(*keys))
    fitting = []
    for i, j in crossing:
        around = [(keys[0][:i], keys[1][:j]), (keys[0][i + 1 :], keys[1][j + 1 :])]
        if sum(len(equal_pairs(sections(*part))) for part in around) >= len(pairs):
            fitting.append((i + 1, j + 1))
    known = [(34, 28), (37, 30)] if (name, swapped) == ("compare-4-templated-049", True) else []
    assert fitting == known


@pytest.mark.parametrize(("limit", "value"), [("PAIRS", 19), ("SCORED", 8), ("WORK", 483)])
def test_limits_are_reported(monkeypatch: pytest.MonkeyPatch, limit: str, value: int) -> None:
    """There are 3 x 3 texts with 22 x 22 characters, and 16 + 4 pairs of lines that fit."""
    left = ["", "port 1 open", "", "port 2 open", "", ""]
    right = ["", "port 3 open", "", "", "port 4 open", ""]
    monkeypatch.setattr(anchors, limit, value + 1)
    assert chosen(left, right)[1] == set()
    monkeypatch.setattr(anchors, limit, value)
    assert chosen(left, right)[1] == {1, 3}
    assert compared(left, right).limited == 2


def test_lines_without_a_possible_partner_are_not_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    left, right = ["", "port 1 open", "", "port 2 open", ""], ["", "", ""]
    monkeypatch.setattr(anchors, "PAIRS", 0)
    assert chosen(left, right)[1] == set()


@pytest.mark.parametrize(("limit", "value"), [("SCORED", 3), ("WORK", 483)])
def test_nothing_is_tried_beyond_the_last_limit(
    monkeypatch: pytest.MonkeyPatch, limit: str, value: int
) -> None:
    left = ["", "host beta 22", "", "host gamma 22", ""]
    right = ["", "host alpha 2222", "", "host beta 2222", "", "host gamma 2222", ""]
    equal = equal_pairs(sections(left, right))
    assert chosen(left, right)[0] != equal
    monkeypatch.setattr(anchors, limit, value)
    assert chosen(left, right) == (equal, {1, 3})


@pytest.mark.parametrize(("limit", "value"), [("PAIRS", 13), ("SCORED", 9), ("WORK", 22 * 22)])
def test_all_gaps_together_have_one_limit(
    monkeypatch: pytest.MonkeyPatch, limit: str, value: int
) -> None:
    left = ["", "port 1 open", "", "port 2 open", "", "only once"] * 2
    right = ["", "port 3 open", "", "port 4 open", "", "only once"] * 2
    left[5] = right[5] = "between"
    monkeypatch.setattr(anchors, limit, 2 * value)
    assert chosen(left, right)[1] == set()
    monkeypatch.setattr(anchors, limit, 2 * value - 1)
    assert chosen(left, right)[1] == {7, 9}


def test_a_large_gap_does_not_use_up_the_limit_for_small_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(anchors, "SCORED", 12)
    big = [f"port {n} open" for n in range(4)], [f"port {n} open" for n in range(5, 9)]
    left = ["", *big[0], "", "only once", "", "host beta 22", "", "host gamma 22", ""]
    right = ["", *big[1], "", "only once", "", "host alpha 2222", "", "host beta 2222"]
    right += ["", "host gamma 2222", ""]
    after, limited = chosen(left, right)
    assert limited == {1, 2, 3, 4}
    # The line between beta and gamma
    assert (9, 11) in after


def test_a_complete_search_in_vain_leaves_enough_for_the_limited_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    left = ["", "host beta 22", "", "host gamma 22", ""]
    right = ["", "host alpha 2222", "", "host beta 2222", "", "host gamma 2222", ""]
    best = chosen(left, right)[0]
    monkeypatch.setattr(anchors, "PAIRS", 10)
    monkeypatch.setattr(anchors, "SCORED", 3 * 4)
    assert chosen(left, right) == (best, {1, 3})


def test_a_gap_with_nearly_a_million_pairs_is_searched_completely() -> None:
    """The real limits. One line is new, and all others have changed."""
    left = [text for n in range(330) for text in ("", f"unit web: state good {n % 9}", "")]
    right = ["", "unit web: state poor 5", "", *(text.replace("good", "poor") for text in left)]
    comparison = compared(left, right)
    assert comparison.limited == 0
    assert counts(comparison)[Status.MOVED_CHANGED] == 0


def test_a_section_stays_beside_a_deleted_and_a_new_one() -> None:
    """Its header occurs once and shows where it belongs, unlike the blank lines."""
    ends = "command = /usr/bin/{0} --level {1}", "restart delay = {1}", ""
    old, new = (
        {
            name: [f"[service {name}]", *(end.format(name, level) for end in ends)]
            for name in ("print", "db", "git", "chat")
        }
        for level in (31, 57)
    )
    left = [*old["print"], *old["db"], *old["git"], "last"]
    right = [*old["print"], *new["git"], *new["chat"], "last"]
    expected = {**{n: n for n in range(4)}, **{8 + n: 4 + n for n in range(4)}, 12: 12}
    for files, pairs in (
        ((left, right), expected),
        ((right, left), {j: i for i, j in expected.items()}),
    ):
        slots = [entry.slots for entry in compared(*files).entries]
        found = {a.number - 1: b.number - 1 for a, b in slots if a and b}
        assert found.items() >= pairs.items()


@pytest.mark.parametrize("seed", [1, 3])
def test_long_runs_of_which_lines_are_missing_on_both_sides(seed: int) -> None:
    """The limited search. A line without a partner counts as behind the last one that has one."""
    rng = random.Random(seed)
    left, right = [], []
    for unit in range(30):
        text = f"unit web{unit}: health check state good"
        for _ in range(rng.randint(50, 150)):
            kind = rng.random()
            if kind > 0.05:
                left.append(text)
            if not 0.05 < kind < 0.1:
                right.append(text.replace("good", "poor") if rng.random() < 0.33 else text)
    comparison = compared(left, right)
    assert comparison.limited > 0
    assert counts(comparison)[Status.MOVED_CHANGED] < 50


def test_the_limited_search_offers_few_pairs() -> None:
    """The proof promises at most 41 per line, however often a text occurs or has similar ones."""
    often = dict(enumerate(["a text that comes again and again"] * 400 + [""] * 600))
    others = dict(enumerate([*(f"a text that comes again and {n}" for n in range(999)), ""]))
    for left, right in ((often, others), (others, often)):
        texts = list(dict.fromkeys(left.values())), list(dict.fromkeys(right.values()))
        found = anchors._similar(*texts, NONE.similarity, anchors.SIMILAR)
        back = anchors._similar(texts[1], texts[0], NONE.similarity, anchors.SIMILAR)
        similar = [*found, *((own, other, similarity) for other, own, similarity in back)]
        pairs = anchors._near_pairs(left, right, [], similar)
        assert 0 < len(pairs) <= 41 * 1000


def test_the_limited_search_needs_little_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nearly all memory is for the offers. All 40 texts are similar to each other."""
    offers = []
    best_choice = anchors._best_choice

    def counted(
        left: Mapping[int, str],
        right: Mapping[int, str],
        pairs: Mapping[tuple[int, int], float],
        fixed: set[tuple[int, int]],
    ) -> Pairs:
        offers.append(len(pairs))
        return best_choice(left, right, pairs, fixed)

    monkeypatch.setattr(anchors, "_best_choice", counted)
    left = [f"unit web{n // 50}: health check state good" for n in range(2000)]
    right = [text.replace("good", "poor") if n % 2 else text for n, text in enumerate(left)]
    assert compared(left, right).limited == 1000
    assert 0 < sum(offers) <= 20 * len(left)


@pytest.mark.timing
def test_time_for_long_runs() -> None:
    """Measured: 4 to 6 seconds, see docs/proofs/anchors.md."""
    left = [f"unit web{n // 100}: health check state good" for n in range(50_000)]
    right = [text if n % 3 else text.replace("good", "poor") for n, text in enumerate(left)]
    start = perf_counter()
    comparison = compared(left, right)
    assert perf_counter() - start < 30
    assert counts(comparison)[Status.MOVED_CHANGED] == 0
