"""The best alignments, their ranking and what is said about their quality."""

import itertools
import json
import math
import random
import signal
import string
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from types import FrameType
from typing import TYPE_CHECKING

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from rapidfuzz.distance import LCSseq

from oddline.engine import diff, optimal, similar
from oddline.engine.diff import aligned, compare, rank, to_rank, with_quality
from oddline.engine.errors import InputError
from oddline.engine.model import Comparison, Quality, Status
from oddline.engine.optimal import (
    Alignment,
    Column,
    LimitReachedError,
    Limits,
    Match,
    Ranking,
    best_alignments,
    value_and_bound,
    weigh,
)
from oddline.engine.profiles import NONE
from oddline.engine.read import source
from oddline.engine.report import to_json
from oddline.engine.worker import Worker
from oddline.viewmodel.ranking import better, quality_report, short_notes, uncertain_matches
from tests.corpus_files import compare_cases
from tests.enumeration import Listed, ambiguous, list_all
from tests.large_inputs import log_lines

if TYPE_CHECKING:
    from _typeshed import TraceFunction

DIFFERENT = {"a": "aaaa", "b": "bbbb", "c": "cccc"}
SIMILAR = {"a": "xxxxxxxyyy", "b": "xxxxxxxzzz", "c": "xxxzzzwwww"}
"""a and b are similar, b and c as well, but not a and c."""
SIMILAR_POINTS = {"ab": 700, "bc": 600}
MINIMUM = 0.6
NO_LIMITS = Limits(10**6, 10**6)

Files = Sequence[str]
"""Each letter is a line."""


def points(first: str, second: str) -> int:
    return 1000 if first == second else SIMILAR_POINTS.get("".join(sorted(first + second)), 0)


def equal_points(first: str, second: str) -> int:
    return 1000 * (first == second)


def bound_of(files: Sequence[Sequence[str]], minimum: float) -> int:
    found = value_and_bound(files, minimum, ())
    assert found
    return found[1]


def assert_ranking_is_right(files: Files, *, is_similar: bool, count: int) -> None:
    texts = SIMILAR if is_similar else DIFFERENT
    listed = list_all(files, points if is_similar else equal_points)
    keys = [[texts[letter] for letter in file] for file in files]
    ranking = best_alignments(keys, MINIMUM, (), count, NO_LIMITS)
    found = [(item.value, item.blocks, item.columns) for item in ranking.alignments]
    assert found == [(item.value, item.blocks, item.columns) for item in listed[:count]]
    assert ranking.ambiguous == ambiguous(listed)
    assert ranking.is_complete
    assert ranking.bound == listed[0].value <= bound_of(keys, MINIMUM)
    for alignment in ranking.alignments:
        assert weigh(keys, MINIMUM, alignment.columns) == alignment


def texts(most: int) -> list[str]:
    """Return all files of up to so many lines with three different ones."""
    sizes = range(most + 1)
    return ["".join(lines) for size in sizes for lines in itertools.product("abc", repeat=size)]


PARTS = 8


def is_first_of_its_kind(files: Files) -> bool:
    """Of files that only differ in the names of different lines, take those in order."""
    return "abc".startswith("".join(dict.fromkeys("".join(files))))


@pytest.mark.parametrize("part", range(PARTS))
def test_all_triples_up_to_three_lines(part: int) -> None:
    triples = [
        files for files in itertools.product(texts(3), repeat=3) if is_first_of_its_kind(files)
    ]
    for files in triples[part::PARTS]:
        assert_ranking_is_right(files, is_similar=False, count=4)


@pytest.mark.parametrize("part", range(PARTS))
def test_all_pairs_up_to_five_lines(part: int) -> None:
    pairs = [
        files for files in itertools.product(texts(5), repeat=2) if is_first_of_its_kind(files)
    ]
    for files in pairs[part::PARTS]:
        assert_ranking_is_right(files, is_similar=False, count=4)


@pytest.mark.parametrize("part", range(PARTS))
def test_all_pairs_up_to_four_similar_lines(part: int) -> None:
    for files in list(itertools.product(texts(4), repeat=2))[part::PARTS]:
        assert_ranking_is_right(files, is_similar=True, count=10)


@pytest.mark.parametrize(("size", "most"), [(2, 5), (3, 3), (4, 3), (5, 2)])
@settings(max_examples=60)
@given(data=st.data())
def test_random_files_with_similar_lines(size: int, most: int, data: st.DataObject) -> None:
    lines = st.text("abc", max_size=most)
    files = data.draw(st.lists(lines, min_size=size, max_size=size))
    count = data.draw(st.sampled_from([1, 6, 10**6]))
    with pytest.MonkeyPatch.context() as patch:
        # The lines are compared in portions of one, a few or all.
        portion = data.draw(st.sampled_from([1, 2 * (optimal.PER_LINE + 10) ** 2, 10**9]))
        patch.setattr(optimal, "PORTION", portion)
        assert_ranking_is_right(files, is_similar=True, count=count)


def compared(files: Sequence[Sequence[str]]) -> Comparison:
    sources = [
        source(str(number), "".join(f"{line}\n" for line in file).encode())
        for number, file in enumerate(files)
    ]
    return with_quality(compare(sources, NONE))


def test_example_of_every_criterion() -> None:
    # Value: two equal lines instead of one. Blocks: one instead of two. Then the earlier line.
    keys = [["x1", "same", "x2", "same"], ["same", "y"]]
    first, second = best_alignments(keys, 0.9, (), 2, NO_LIMITS).alignments
    assert first.columns == ((1, 0),)
    assert second.columns == ((3, 0),)
    assert first.value == second.value == 1000


def words(rng: random.Random, count: int) -> str:
    return " ".join(f"{rng.getrandbits(24):06x}" for _ in range(count))


def changed_files(files: int, lines: int, share: float, seed: int) -> list[list[str]]:
    """Return versions of the same file; in each of them this share of the lines is different."""
    rng = random.Random(seed)
    repeated = [words(rng, 4) for _ in range(12)]
    base = [rng.choice(repeated) if rng.random() < 0.15 else words(rng, 5) for _ in range(lines)]
    result = []
    for _ in range(files):
        version = []
        for line in base:
            kind = rng.randrange(3) if rng.random() < share else -1
            if kind == 0:
                continue
            version.append(f"{line[:-6]}{rng.getrandbits(24):06x}" if kind == 1 else line)
            if kind == 2:
                version.append(words(rng, 5))
        result.append(version)
    return result


@pytest.mark.timing
@pytest.mark.parametrize(("files", "lines", "share"), [(3, 1000, 0.1), (5, 300, 0.3)])
def test_time_until_the_best_alignment_is_proven(files: int, lines: int, share: float) -> None:
    for seed in range(5):
        comparison = compared(changed_files(files, lines, share, seed))
        start = time.monotonic()
        ranking = rank(comparison, 1, Limits())
        seconds = time.monotonic() - start
        print(f"{files} x {lines}, {share:.0%} changed, seed {seed}: {seconds:.2f} s")
        assert ranking.is_complete
        assert ranking.alignments[0].value == ranking.bound
        assert seconds < 5


def hard_files() -> list[list[str]]:
    """Few different lines in random order, so that very many alignments are nearly as good."""
    rng = random.Random(8)
    return [[f"{rng.randrange(6)}" * 5 for _ in range(150)] for _ in range(6)]


def assert_quality_is_honest(ranking: Ranking, files: Sequence[Sequence[str]]) -> None:
    assert not ranking.is_complete
    assert ranking.ambiguous is None
    (best,) = ranking.alignments
    assert best.value < ranking.bound <= bound_of(files, NONE.similarity)
    assert weigh(files, NONE.similarity, best.columns) == best


def test_hard_case_keeps_the_time_limit() -> None:
    files = hard_files()
    comparison = compared(files)
    start = time.monotonic()
    ranking = rank(comparison, 1, Limits(seconds=3))
    # The rest is for the last step and a busy computer.
    assert 3 <= time.monotonic() - start < 6
    assert_quality_is_honest(ranking, files)
    result = aligned(comparison, ranking, 0)
    assert result.quality
    assert comparison.quality
    assert result.quality.value >= comparison.quality.value
    percent = 100 * result.quality.value // ranking.bound
    assert short_notes(result) == [
        f"rank 1 of 1: at least {percent} % of optimum, ambiguity NOT CHECKED",
        f"1/1 \N{GREATER-THAN OR EQUAL TO}{percent} %, ambiguity NOT CHECKED",
        f"1/1 \N{GREATER-THAN OR EQUAL TO}{percent} %, ambiguity ?",
    ]
    report = " ".join(quality_report(result))
    assert "optimal" not in report
    assert "The search was stopped, so there can be better or more alignments." in report
    document = json.loads(to_json(result))["alignment"]
    assert document["ranking_is_complete"] is False
    assert document["ambiguous"] is None
    assert document["quality"] == f"at least {percent} % of optimum"


def test_memory_limit() -> None:
    files = hard_files()
    comparison = compared(files)
    # Less than this process already has
    ranking = rank(comparison, 1, Limits(megabytes=1))
    assert not ranking.is_complete
    # Not even the best values of two files are known, so only the numbers of lines count.
    assert ranking.bound == 15 * 150 * 1000
    assert comparison.quality
    assert ranking.alignments[0].value == comparison.quality.value > 0


def test_result_after_cancelling_is_the_best_one_so_far() -> None:
    files = hard_files()
    comparison = compared(files)
    cancelled = CancelledAt(time.monotonic() + 1)
    ranking = best_alignments(*to_rank(comparison), 1, NO_LIMITS, cancelled)
    assert not ranking.is_complete
    assert_quality_is_honest(ranking, files)


class CancelledAt:
    def __init__(self, end: float) -> None:
        self.end = end

    def __call__(self) -> bool:
        return time.monotonic() > self.end


class Interruption:
    """Interrupts the search after a number of single steps of Python, as the timer could."""

    def __init__(self, most: float, *, is_outer: bool = False) -> None:
        self.most = most
        self.is_outer = is_outer
        """Whether only the steps of the function count that puts the results together."""
        self.steps = 0
        self.is_working = False

    def enter(self, frame: FrameType, event: str, _: object) -> "TraceFunction | None":
        if event != "call" or frame.f_code.co_filename != optimal.__file__:
            return None
        self.is_working |= frame.f_code.co_name == "work"
        if not self.is_working:
            return None
        frame.f_trace_opcodes = True
        return self.step

    def step(self, frame: FrameType, event: str, _: object) -> "TraceFunction":
        if event == "return" and frame.f_code.co_name == "work":
            self.is_working = False
        elif event == "opcode" and self.is_working:
            if self.is_outer and frame.f_code.co_qualname != "best_alignments.<locals>.work":
                return self.step
            self.steps += 1
            if self.steps > self.most:
                self.is_working = False
                raise LimitReachedError
        return self.step


def stopped_at(
    keys: Sequence[Sequence[str]],
    known: Sequence[Column],
    count: int,
    most: float,
    *,
    is_outer: bool = False,
) -> tuple[Ranking, int]:
    # What is remembered from another search would change the number of steps.
    optimal._files_before.cache_clear()
    interruption = Interruption(most, is_outer=is_outer)
    before = sys.gettrace()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(optimal, "TICK", 3600)  # Only the steps count, not the time.
        sys.settrace(interruption.enter)
        try:
            ranking = best_alignments(keys, MINIMUM, known, count, NO_LIMITS)
        finally:
            sys.settrace(before)
    return ranking, interruption.steps


def assert_nothing_is_wrong(ranking: Ranking, listed: Sequence[Listed], known: Listed) -> None:
    """Compare the result of a search that was stopped with all alignments, the best ones first."""
    assert not ranking.is_complete
    assert ranking.bound >= listed[0].value
    assert ranking.alignments[0].value >= known.value
    assert ranking.ambiguous in (None, ambiguous(listed))
    all_columns = {frozenset(item.columns): item for item in listed}
    for alignment in ranking.alignments:
        item = all_columns[frozenset(alignment.columns)]
        assert (item.value, item.blocks) == (alignment.value, alignment.blocks)
    if len(ranking.alignments) > 1:
        found = [item.columns for item in ranking.alignments]
        assert found == [item.columns for item in listed[: len(found)]]


@pytest.mark.parametrize("files", [("a", "aaa", "bac", "ba"), ("ac", "ca"), ("aa", "a", "b")])
def test_a_search_that_is_stopped_between_its_parts(files: Files) -> None:
    """Every single step at which one result is there and the next one is not."""
    listed = list_all(files, points)
    assert ambiguous(listed)
    keys = [[SIMILAR[letter] for letter in file] for file in files]
    known = listed[-1]
    _, steps = stopped_at(keys, known.columns, 5, math.inf, is_outer=True)
    assert steps > 200
    for most in range(steps):
        ranking, _ = stopped_at(keys, known.columns, 5, most, is_outer=True)
        assert_nothing_is_wrong(ranking, listed, known)


@pytest.mark.parametrize("size", [2, 3, 4])
@settings(max_examples=60, deadline=None)
@given(data=st.data())
def test_a_search_that_is_stopped_at_any_moment_says_nothing_wrong(
    size: int, data: st.DataObject
) -> None:
    lines = st.text("abc", max_size=3)
    files = data.draw(st.lists(lines, min_size=size, max_size=size))
    listed = list_all(files, points)
    keys = [[SIMILAR[letter] for letter in file] for file in files]
    known = data.draw(st.sampled_from(listed))
    _, calls = stopped_at(keys, known.columns, 5, math.inf)
    for most in data.draw(st.lists(st.integers(0, calls - 1), min_size=1, max_size=8)):
        ranking, _ = stopped_at(keys, known.columns, 5, most)
        assert_nothing_is_wrong(ranking, listed, known)


@pytest.mark.parametrize(
    ("files", "values"),
    [
        # The search finds a better one than the first good one, long before there is a proof.
        (["acbcacca", "bbacbacc", "cbaabbbb"], 3),
        (["bbabcbbb", "bbcacaba", "acbcccab", "acacbbca"], 2),
        (["acababbb", "cbaababb", "cacbbcac", "abaaacca"], 2),
        (["abbaacaa", "aacabcab", "bbbbcaba", "baacbcbb"], 2),
    ],
)
def test_bound_and_best_alignment_during_a_longer_search(files: Files, values: int) -> None:
    """The bound is above the optimum for most of the time."""
    texts = SIMILAR if values == 3 else DIFFERENT
    keys = [[texts[letter] for letter in file] for file in files]
    complete, calls = stopped_at(keys, (), 1, math.inf)
    best = complete.alignments[0].value
    assert complete.bound == best
    unproven = set()
    for most in range(0, calls, calls // 80 + 1):
        ranking, _ = stopped_at(keys, (), 1, most)
        value = ranking.alignments[0].value
        assert ranking.bound >= best >= value
        if value < ranking.bound:
            unproven.add(value)
    assert len(unproven) >= values


def test_stopped_ranking_has_the_best_ones_in_order() -> None:
    """Many equal lines have so many alignments that ranking them takes most of the time."""
    texts = [["a line", "b line", "a line"] * size for size in (2, 2, 3)]
    complete, steps = stopped_at(texts, (), 500, math.inf)
    assert complete.is_complete
    assert len(complete.alignments) == 500
    lengths = set()
    for part in range(10, 40):
        stopped, _ = stopped_at(texts, (), 500, steps * part // 40)
        assert not stopped.is_complete
        assert stopped.ambiguous in (None, complete.ambiguous)
        assert stopped.bound >= complete.bound
        size = len(stopped.alignments)
        if size > 1:
            assert stopped.alignments == complete.alignments[:size]
        lengths.add(size)
    assert len(lengths) > 2


def test_limits_on_the_command_line(tmp_path: Path) -> None:
    """These files have so many equally good alignments that the search needs far more of both."""
    names = [tmp_path / str(size) for size in (150, 155, 160)]
    for path in names:
        path.write_text("one line\n" * int(path.name), "ascii")

    def run(seconds: int, megabytes: int) -> tuple[float, float]:
        options = ["--rank", "1000", "--time-limit", str(seconds), "--memory-limit", str(megabytes)]
        start = time.monotonic()
        # The peak of a process is at least the one of the process that has started it.
        measure = (
            "import resource, subprocess, sys;"
            "assert subprocess.run(sys.argv[1:]).returncode == 1;"
            "print(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss, file=sys.stderr)"
        )
        command = [sys.executable, "-m", "oddline", "diff", "--json", *options, *map(str, names)]
        result = subprocess.run(
            [sys.executable, "-c", measure, *command], capture_output=True, check=True
        )
        document = json.loads(result.stdout)
        assert document["alignment"]["ranking_is_complete"] is False
        assert document["search_for_best_alignment"] == {
            "rank": 1000,
            "time_limit": seconds,
            "memory_limit": megabytes,
        }
        return time.monotonic() - start, int(result.stderr) * 1024 / 1e6

    seconds, _ = run(3, 1000)
    assert 3 <= seconds < 8
    seconds, megabytes = run(100, 150)
    assert seconds < 50
    # The result needs a little more.
    assert 140 < megabytes < 190


@pytest.mark.parametrize("seed", range(5))
def test_two_large_files_against_the_longest_common_subsequence(seed: int) -> None:
    """The best alignment can skip many lines at once, in the last case a block of 70."""
    rng = random.Random(seed)
    files = [[f"{rng.randrange(40):05}" * 3 for _ in range(200)] for _ in range(2)]
    if seed == 4:
        lines = [f"{number:05}" * 3 for number in range(130)]
        files = [lines, lines[70:] + lines[:70]]
    ranking = best_alignments(files, 1, (), 1, NO_LIMITS)
    assert ranking.is_complete
    assert ranking.alignments[0].value == ranking.bound == 1000 * LCSseq.similarity(*files)


def test_result_of_a_search_that_ends_while_it_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    answer = "import sys, pickle; sys.stdout.buffer.write(pickle.dumps(list(range(1000)))[:999])"
    start = subprocess.Popen
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda _, **options: start([sys.executable, "-c", answer], **options),
    )
    worker = Worker(compared([["a"], ["a"]]), 1, Limits())
    worker._process.wait()
    with pytest.raises(EOFError):
        worker.result()
    worker.stop()


def test_modules_in_the_current_directory_are_not_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "pickle.py").write_text("raise SystemExit", "ascii")
    monkeypatch.chdir(tmp_path)
    comparison = compared([["a"], ["a"]])
    worker = Worker(comparison, 1, Limits())
    worker._process.wait()
    assert worker.result() == rank(comparison, 1, Limits())
    worker.stop()


def long_lines(count: int, size: int) -> Comparison:
    rng = random.Random(size)
    lines = ["".join(rng.choices(string.ascii_lowercase, k=size)) for _ in range(count)]
    return compared([lines, [f"{line}!" if n % 10 == 0 else line for n, line in enumerate(lines)]])


@pytest.mark.parametrize(("count", "size"), [(100, 50_000), (20, 100_000)])
def test_limits_and_cancelling_with_long_lines(count: int, size: int) -> None:
    comparison = long_lines(count, size)
    start = time.monotonic()
    ranking = rank(comparison, 1, Limits(seconds=1))
    assert time.monotonic() - start < 3
    assert not ranking.is_complete
    assert ranking.alignments[0].value > 0
    worker = Worker(comparison, 1, Limits())
    time.sleep(1)
    assert worker.result() is None
    worker.cancel()
    start = time.monotonic()
    worker._process.stdout.peek()  # type: ignore[union-attr]  # waits for the result
    assert time.monotonic() - start < 2
    worker.stop()


def test_files_for_which_no_limit_could_be_kept_are_refused() -> None:
    lines = ["a line"] * 7_000
    assert not optimal.is_too_large([lines] * 9, [(line,) * 9 for line in range(6_900)])
    assert optimal.is_too_large([lines] * 9, [(line,) * 9 for line in range(7_000)])
    # Lines that stand alone do not have to be looked at.
    alone = [(line, *[optimal.ABSENT] * 8) for line in range(7_000)]
    assert not optimal.is_too_large([lines] * 9, alone)
    # Bytes that are no valid text can be compared as well.
    assert not optimal.is_too_large([["\udcff"], ["\udcfe"]], [(0, 0)])
    # Letters of other scripts take longer to compare.
    assert not optimal.is_too_large([["a" * 120_000], ["b" * 120_000]], [(0, 0)])
    assert optimal.is_too_large([["а" * 120_000], ["б" * 120_000]], [(0, 0)])  # noqa: RUF001  # Cyrillic
    with pytest.raises(InputError, match="too large to search"):
        rank(long_lines(2, 400_000), 1, Limits())
    # Each pair is short enough, but not all of the known alignment together.
    comparison = long_lines(300, 100_000)
    with pytest.raises(InputError, match="too large to search"):
        rank(comparison, 1, Limits())


ALPHABETS = {
    "Latin": string.ascii_lowercase,
    "Cyrillic": "".join(map(chr, range(0x430, 0x450))),
    "Chinese": "".join(map(chr, range(0x4E00, 0x9F00))),
}


@pytest.mark.timing
@pytest.mark.parametrize("alphabet", ALPHABETS)
@pytest.mark.parametrize(
    ("files", "size", "most"),
    [(9, 70, 6_900), (2, 70, 250_000), (9, 500, 6_900), (9, 50_000, 5), (2, 230_000, 1)],
)
def test_time_to_weigh_the_largest_alignment_that_is_accepted(
    files: int, size: int, most: int, alphabet: str
) -> None:
    """Nothing can interrupt that, so no more than about a second is lost."""
    rng = random.Random(size)
    texts = ["".join(rng.choices(ALPHABETS[alphabet], k=size - 10)) for _ in range(min(most, 100))]

    def keys_of(lines: int, size: int) -> list[list[str]]:
        # The lines are similar, but differ at both ends in all files.
        return [
            [f"{file}{line:7}{texts[line % len(texts)][:size]}{file}" for line in range(lines)]
            for file in range(files)
        ]

    # First as few lines as necessary, then as short lines as necessary.
    lines, known = most, [(line,) * files for line in range(most)]
    keys = keys_of(lines, size)
    while optimal.is_too_large(keys, known[:lines]):
        lines, size = (lines * 9 // 10, size) if lines > 1 else (1, size * 9 // 10)
        keys = keys_of(lines, size)
    start = time.monotonic()
    alignment = weigh(keys, NONE.similarity, known[:lines])
    seconds = time.monotonic() - start
    print(f"{files} x {lines} {alphabet} lines of {size}: weighed in {seconds:.2f} s")
    assert alignment.value
    assert seconds < 1.5


@given(st.data())
def test_points_of_two_lines(data: st.DataObject) -> None:
    """The points are the same as calculated with integers alone."""
    letters = st.text(data.draw(st.sampled_from(["ab", "aä日😀\udcff"])))
    size = data.draw(st.sampled_from([1, 1, 1000, 30_000]))
    left, right = (data.draw(letters) + "x" * data.draw(st.integers(0, size)) for _ in range(2))
    points = weigh([[left], [right]], 0, [(0, 0)]).value
    total = len(left) + len(right)
    common = 2 * LCSseq.similarity(left, right)
    assert points == (1000 if left == right else max(1, min(1000 * common // total, 999)))


def test_two_long_lines_that_are_never_compared_do_not_matter() -> None:
    same, other = "a" * 400_001, "b" * 400_000
    for files in ([[same, other, "c"], ["c"]], [[same, "c"], ["c", same]]):
        ranking = rank(compared(files), 1, Limits())
        assert ranking.is_complete
        assert ranking.alignments[0].value == 1000
    with pytest.raises(InputError):
        rank(compared([[same, same, other], [same]]), 1, Limits())


def test_value_of_long_lines_that_are_compared_in_portions() -> None:
    rng = random.Random(1)
    lines = ["".join(rng.choices(string.ascii_lowercase, k=10_000)) for _ in range(30)]
    ranking = rank(compared([lines, [f"{line[:-1]}!" for line in lines]]), 1, Limits())
    assert ranking.is_complete
    assert ranking.alignments[0].value == ranking.bound == 30 * 999
    assert ranking.ambiguous == frozenset()


def assert_limits_are_kept(files: Sequence[Sequence[str]], seconds: float) -> None:
    end = time.monotonic() + seconds
    assert not best_alignments(files, MINIMUM, (), 1, Limits(seconds)).is_complete
    assert end < time.monotonic() < end + 3
    cancelled = CancelledAt(time.monotonic() + seconds)
    assert not best_alignments(files, MINIMUM, (), 1, NO_LIMITS, cancelled).is_complete
    assert cancelled.end < time.monotonic() < cancelled.end + 3


def test_limits_and_cancelling_with_many_lines_from_few_texts() -> None:
    """Every line fits many others, but there are only few different ones."""
    rng = random.Random(1)
    text = "kernel: cpu {} temperature above threshold {}".format
    files = []
    for _ in range(2):
        lines = [text(rng.randrange(10**5), rng.randrange(100)) for _ in range(1500)]
        files.append(rng.choices(lines, k=50_000))
    for seconds in (1, 3, 5):
        assert_limits_are_kept(files, seconds)


def test_nothing_goes_on_after_the_search() -> None:
    """The timer that ends the preparation must not interrupt what comes later."""
    before = signal.getsignal(signal.SIGALRM)
    for limits in (Limits(), Limits(seconds=0.1), Limits(seconds=0)):
        rank(compared(hard_files() if limits.seconds < 1 else [["a"], ["b"]]), 1, limits)
        assert signal.getitimer(signal.ITIMER_REAL) == (0, 0)
        assert signal.getsignal(signal.SIGALRM) is before


def test_quality_up_to_the_largest_number_of_matches(monkeypatch: pytest.MonkeyPatch) -> None:
    files = [[f"some line {number}" for number in range(10)] for _ in range(2)]
    monkeypatch.setattr(optimal, "BOUND_MATCHES", 100)
    assert value_and_bound(files, MINIMUM, [(0, 0), (1, 2)]) == (1000 + 909, 10_000)
    monkeypatch.setattr(optimal, "BOUND_MATCHES", 99)
    assert value_and_bound(files, MINIMUM, ()) is None


def test_the_known_alignment_is_replaced_by_one_with_fewer_blocks() -> None:
    files = [["a", "b", "a", "b"], ["a", "b"]]
    torn = ((0, 0), (3, 1))
    _, calls = stopped_at(files, torn, 1, math.inf)
    for most, blocks in ((0, 2), (calls // 2, 1)):
        ranking, _ = stopped_at(files, torn, 1, most)
        assert not ranking.is_complete
        assert ranking.bound == 2000
        (alignment,) = ranking.alignments
        assert (alignment.value, alignment.blocks) == (2000, blocks)


def test_what_is_known_if_the_search_ends_before_it_begins(monkeypatch: pytest.MonkeyPatch) -> None:
    def stop(_: object) -> None:
        raise LimitReachedError

    monkeypatch.setattr(optimal, "_greedy", stop)
    files = [["a", "b", "c"], ["c", "b", "a"]]
    ranking = best_alignments(files, 1, (), 1, NO_LIMITS)
    assert (ranking.is_complete, ranking.bound) == (False, 1000)


def moved_block(count: int, message: str) -> list[list[str]]:
    """Lines that all fit each other moved behind many others, and the beginning is reversed."""
    rng = random.Random(1)
    head, rest = (
        [" ".join(f"{rng.getrandbits(32):08x}" for _ in range(4)) for _ in range(size)]
        for size in (60, 900)
    )
    first, second = ([message.format(rng.randrange(1000)) for _ in range(count)] for _ in range(2))
    return [head + first + rest, head[::-1] + rest + second]


@pytest.mark.parametrize(
    "message", ["the same message again", "audit: denied operation on file number {} by user root"]
)
def test_limits_and_cancelling_if_single_steps_of_the_search_take_long(message: str) -> None:
    files = moved_block(800, message)
    for seconds in (3, 6):
        assert_limits_are_kept(files, seconds)


def test_memory_while_the_tables_are_built() -> None:
    """The peak also counts what the parent had before, so there is a small process between."""
    search = (
        "import random, resource; from oddline.engine.optimal import Limits, best_alignments;"
        "rng = random.Random(1);"
        "texts = [f'text {rng.randrange(10**6):06} is a line' for _ in range(1500)];"
        "files = [rng.choices(texts, k=20_000) for _ in range(2)];"
        "assert not best_alignments(files, 1, (), 1, Limits(60, 300)).is_complete;"
        "print(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024)"
    )
    between = (
        f"import subprocess, sys; subprocess.run([sys.executable, '-c', {search!r}], check=True)"
    )
    peak = int(
        subprocess.run([sys.executable, "-c", between], capture_output=True, check=True).stdout
    )
    print(f"peak: {peak / 1e6:.0f} MB")
    assert 250_000_000 < peak < 400_000_000


def test_a_line_that_fits_thousands_of_others() -> None:
    files = [["a common beginning"], [f"a common beginning {number}" for number in range(3000)]]
    keys = optimal._Keys(files)
    scores = keys.scores(MINIMUM, math.inf)
    assert len(scores[keys.files[0][0]]) == 3001


def test_search_goes_on_from_the_best_alignment_that_is_known() -> None:
    comparison = compared(changed_files(3, 50, 0.2, 1))
    ranking = rank(comparison, 5, Limits())
    worst = aligned(comparison, ranking, 4)
    assert ranking.alignments[4].value < ranking.alignments[0].value
    assert to_rank(worst)[2] == ranking.alignments[0].columns


def test_better_of_two_results() -> None:
    first, second = Alignment((), 1000, 1), Alignment((), 2000, 1)
    old = Ranking((second,), 2000, None, False, 5, Limits())
    assert better(None, old) is old
    for worse in (
        replace(old, bound=3000),
        replace(old, alignments=(first,)),
        replace(old, alignments=(first, first)),
    ):
        assert better(old, worse) is old
        assert better(worse, old) is old
    higher = replace(old, alignments=(Alignment((), 3000, 1),), bound=4000)
    assert better(old, higher) is higher
    checked = replace(old, ambiguous=frozenset())
    longer = replace(old, alignments=(second, first))
    assert better(old, checked) is checked
    assert better(longer, checked) is checked
    assert better(old, longer) is longer
    assert better(old, complete := replace(old, is_complete=True)) is complete


def test_worker_gives_the_same_result_and_can_be_cancelled() -> None:
    def wait(worker: Worker) -> Ranking:
        end = time.monotonic() + 60
        while time.monotonic() < end:
            if ranking := worker.result():
                return ranking
            time.sleep(0.05)
        raise AssertionError("no result")

    comparison = compared(changed_files(3, 50, 0.2, 1))
    worker = Worker(comparison, 3, Limits())
    assert wait(worker) == rank(comparison, 3, Limits())
    worker.stop()
    worker = Worker(compared(hard_files()), 1, Limits(seconds=10**6))
    assert worker.result() is None
    time.sleep(1)
    worker.cancel()
    start = time.monotonic()
    assert not wait(worker).is_complete
    assert time.monotonic() - start < 3
    worker.stop()


def test_nothing_is_left_of_a_search_that_is_stopped() -> None:
    worker = Worker(compared(hard_files()), 1, Limits())
    worker.stop()
    assert worker._process.returncode is not None


def test_comparison_shows_the_alignment_and_looks_for_moved_lines_afterwards() -> None:
    for case in compare_cases()[::10]:
        files = [source(str(number), content) for number, content in enumerate(case.files)]
        normal = with_quality(compare(files, NONE))
        assert normal.quality
        ranking = rank(normal, 2, Limits())
        for number, alignment in enumerate(ranking.alignments):
            result = aligned(normal, ranking, number)
            assert result.quality
            assert result.quality.value == alignment.value
            assert normal.quality.value <= ranking.bound
            for file, text in enumerate(result.files):
                slots = [slot for entry in result.entries if (slot := entry.slots[file])]
                assert sorted(slot.number for slot in slots) == list(range(1, len(text.lines) + 1))
                ascending = [slot.number for slot in slots if slot.in_order]
                assert ascending == sorted(ascending)
            # The lines in order are exactly the ones of the alignment.
            assert sorted(diff._columns_of(result.entries)) == sorted(alignment.columns)


def test_moved_lines_are_found_after_the_search() -> None:
    normal = compared(
        [["line one", "line two is here", "third"], ["line two is here", "third", "line one"]]
    )
    result = aligned(normal, rank(normal, 1, Limits()), 0)
    found = [
        (result.status(entry, 1), *(s and s.number for s in entry.slots))
        for entry in result.entries
    ]
    assert found == [(Status.MOVED, 1, 3), (Status.EQUAL, 2, 1), (Status.EQUAL, 3, 2)]


def test_lines_that_could_belong_to_others_are_marked() -> None:
    normal = compared([["first", "same line", "last"], ["first", "same line", "same line", "last"]])
    result = aligned(normal, rank(normal, 5, Limits()), 0)
    first, second, added, last = uncertain_matches(result)
    assert first == last == ()
    # Line 2 on the left belongs to line 2 or 3 on the right, so the added line is uncertain too.
    assert second == ((0, 1, 1, 1), (0, 1, 1, 2))
    assert added == ((0, 1, 1, 2),)
    assert not any(uncertain_matches(normal))


def test_pairs_that_no_best_alignment_has_are_marked() -> None:
    normal = compared([["one", "two"], ["two", "one", "two"]])
    ranking = rank(normal, 10, Limits())
    numbers = [alignment.columns for alignment in ranking.alignments]
    worse = aligned(normal, ranking, numbers.index(((1, 0),)))
    assert ranking.ambiguous == frozenset()
    assert [pairs for pairs in uncertain_matches(worse) if pairs] == [((0, 1, 1, 0),)]
    assert not any(uncertain_matches(aligned(normal, ranking, 0)))


@pytest.mark.parametrize("name", ["large files", "many equal lines", "long lines"])
def test_quality_that_takes_too_long_is_missing(name: str) -> None:
    lines = [line.decode().rstrip("\n") for line in log_lines(random.Random(1), 3000)]
    if name == "many equal lines":
        lines = ["the same line"] * 800
    if name == "long lines":
        lines = [line * 10 for line in lines[:1000]]
    comparison = compared([lines, lines[1:]])
    assert comparison.quality is None
    assert quality_report(comparison) == [
        "Alignment: quality not calculated. Without a search only small files get one."
    ]
    assert json.loads(to_json(comparison))["alignment"]["quality"] is None


def test_quality_of_the_normal_alignment() -> None:
    comparison = compared([["one", "two", "three"], ["one", "two", "three"]])
    assert comparison.quality
    assert comparison.quality.describe() == "proven optimal"
    # 2 of 3 is 66.6 %, which must not be rounded up.
    assert Quality(2, 3).describe() == "at least 66 % of optimum"


@pytest.mark.timing
@pytest.mark.parametrize(("files", "lines"), [(2, 2200), (9, 370), (2, 700)])
def test_quality_of_many_similar_lines(files: int, lines: int) -> None:
    """Lines that nearly all fit each other are given up early."""
    rng = random.Random(1)
    text = "usb 1-1: device number {} state ok".format
    contents = [[text(rng.randrange(10**6)) for _ in range(lines)] for _ in range(files)]
    comparison = compared(contents)
    start = time.monotonic()
    comparison = with_quality(comparison)
    seconds = time.monotonic() - start
    print(f"{files} x {lines} similar lines: {seconds:.2f} s, {comparison.quality}")
    assert seconds < 3


@pytest.mark.timing
@pytest.mark.parametrize("size", [2_000_000, 5_000_000])
@pytest.mark.parametrize("is_first", [True, False])
def test_quality_with_one_huge_line(size: int, is_first: bool) -> None:
    rng = random.Random(1)
    short = ["".join(rng.choices(string.ascii_lowercase, k=10)) for _ in range(300)]
    huge = ["a", "".join(rng.choices(string.ascii_lowercase, k=size)), "b"]
    comparison = compared([huge, short] if is_first else [short, huge])
    start = time.monotonic()
    comparison = with_quality(comparison)
    seconds = time.monotonic() - start
    print(f"a line of {size} characters: {seconds:.2f} s, {comparison.quality}")
    assert comparison.quality
    assert seconds < 3


@pytest.mark.timing
@pytest.mark.parametrize("size", [10, 80, 500, 1000, 5000])
def test_time_for_the_quality_of_the_normal_alignment(size: int) -> None:
    """The files are as large as they can be while the quality is still calculated."""
    rng = random.Random(size)
    characters = math.isqrt(2 * optimal.BOUND_CHARACTERS)
    lines = [
        "".join(rng.choices(string.ascii_lowercase, k=size))
        for _ in range(min(characters // (size + optimal.PER_LINE) * 9 // 10, 2200))
    ]
    changed = [f"{line[:-1]}!" if number % 10 == 0 else line for number, line in enumerate(lines)]
    start = time.monotonic()
    comparison = compared([lines, changed])
    seconds = time.monotonic() - start
    print(f"2 x {len(lines)} lines of {size} characters: {seconds:.2f} s")
    assert comparison.quality
    assert seconds < 5


def test_what_is_said_about_a_worse_alignment_and_the_ambiguity() -> None:
    normal = compared([["first", "same line", "last"], ["first", "same line", "same line", "last"]])
    ranking = rank(normal, 4, Limits())
    assert short_notes(aligned(normal, ranking, 0)) == [
        "rank 1 of 4: proven optimal, 2 ambiguous",
        "1/4 optimal, 2 ambiguous",
        "1/4 optimal, 2 ambiguous",
    ]
    result = aligned(normal, ranking, 3)
    assert ranking.is_complete
    assert short_notes(result)[0] == "rank 4 of 4: at least 66 % of optimum, 2 ambiguous"
    assert "optimal" not in " ".join(short_notes(result))
    document = json.loads(to_json(result))["alignment"]
    assert (document["value"], document["upper_bound"]) == (2000, 3000)
    for ambiguous_ones, text in (
        (None, "It was NOT CHECKED which lines could belong to others just as well."),
        (frozenset[Match](), "0 pairs of lines are not in all alignments of best value"),
        (ranking.ambiguous, "2 pairs of lines are not in all alignments of best value"),
    ):
        changed = replace(result, ranking=replace(ranking, ambiguous=ambiguous_ones))
        report = " ".join(quality_report(changed))
        assert text in report
        assert ("NOT CHECKED" in report) == (ambiguous_ones is None)


def test_empty_files_are_proven() -> None:
    comparison = compared([[], []])
    ranking = rank(comparison, 3, Limits())
    assert aligned(comparison, ranking, 0).quality == Quality(0, 0)
    assert len(ranking.alignments) == 1
    assert optimal.weigh([[], []], 0.5, ()).value == 0


def test_a_line_with_limited_search_for_moved_ones_counts_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every file has the block at another place, so its lines can only be found as moved."""
    block = [letter * 30 for letter in string.ascii_lowercase]
    fixed = [f"fixed {number} {'=' * 40}" for number in range(40)]
    changed = [f"{line}!" for line in block]
    two = compared([[*block, *fixed], [*fixed, *changed]])
    three = compared([[*block, *fixed], [*fixed, *changed], [*fixed, *changed]])
    rankings = [rank(comparison, 1, Limits()) for comparison in (two, three)]
    monkeypatch.setattr(similar, "WORK", 10 * 30 * 31)
    counts = [aligned(c, r, 0).limited for c, r in zip((two, three), rankings, strict=True)]
    assert counts == [26, 26]
