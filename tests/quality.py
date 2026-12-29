"""Measure how well similar lines are paired. Used by the tests and by ./dev quality."""

import itertools
import json
import re
import subprocess
import tempfile
from collections.abc import Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from rapidfuzz.distance import Indel

from corpus.tools import generate
from oddline.engine.diff import compare, rank, with_quality
from oddline.engine.model import UNREMARKABLE, Comparison, Status
from oddline.engine.optimal import BOUND_PAIRS, Limits
from oddline.engine.profiles import NONE, Profile, select
from oddline.engine.read import source
from oddline.viewmodel.table import Table
from oddline.viewmodel.view import Only, View
from tests.corpus_files import LOGS, compare_cases, config_triples, log, real_pairs

NEW_SEEDS = range(9000, 9050)
"""Not used during development, so that the program is not made to fit it."""


@dataclass(frozen=True)
class Quality:
    right: int
    as_similar: int
    """Found pairs whose lines are at least as similar as in the reference, including right ones."""
    found: int
    expected: int

    def __add__(self, other: "Quality") -> "Quality":
        return Quality(
            self.right + other.right,
            self.as_similar + other.as_similar,
            self.found + other.found,
            self.expected + other.expected,
        )

    @property
    def precision(self) -> float:
        return self.right / self.found if self.found else 1.0

    @property
    def recall(self) -> float:
        return self.right / self.expected if self.expected else 1.0

    def __str__(self) -> str:
        return (
            f"precision {self.precision:.1%}, recall {self.recall:.1%} "
            f"({self.right} of {self.found} found and {self.expected} expected pairs; "
            f"{self.as_similar} found pairs as similar as the reference)"
        )


NOTHING = Quality(0, 0, 0, 0)


def compared(*contents: bytes) -> Comparison:
    sources = [source(f"file {number}", content) for number, content in enumerate(contents, 1)]
    return compare(sources, select("auto", sources))


def quality(comparison: Comparison, reference: Iterable[tuple[int, int]]) -> Quality:
    """Compare the pairs of similar, not equal lines with the reference pairs."""
    keys = [[line.key for line in file.lines] for file in comparison.files]

    def similarity(pair: tuple[int, int]) -> float:
        return Indel.normalized_similarity(keys[0][pair[0] - 1], keys[1][pair[1] - 1])

    expected = {pair for pair in reference if similarity(pair) < 1}
    slots = [entry.slots for entry in comparison.entries]
    pairs = {(left.number, right.number) for left, right in slots if left and right}
    found = {pair for pair in pairs if similarity(pair) < 1}
    best = {left: similarity((left, right)) for left, right in expected}
    as_similar = {pair for pair in found if similarity(pair) >= best.get(pair[0], 2)}
    return Quality(len(found & expected), len(as_similar), len(found), len(expected))


def generated_quality(cases: Iterable[generate.CompareCase]) -> dict[str, Quality]:
    result: dict[str, Quality] = {}
    for case in cases:
        left, right = case.files
        reference = [
            (entry.lines[0], entry.lines[1])
            for entry in case.truth
            if entry.lines[0] and entry.lines[1]
        ]
        measured = quality(compared(left, right), reference)
        result[case.family] = result.get(case.family, NOTHING) + measured
    return result


def real_quality() -> dict[str, Quality]:
    result = {}
    pairs = json.loads((LOGS / "similar-pairs.json").read_text("utf-8"))["pairs"]
    for name, numbers in pairs.items():
        reference = [(left, right) for left, right in numbers]
        result[name] = quality(compared(log("baseline-1"), log(name)), reference)
    return result


def lines_to_read(comparison: Comparison) -> int:
    """Count the lines on both sides that are neither equal nor masked nor only moved."""
    ignored = {Status.EQUAL, Status.MASKED, Status.MOVED}
    return sum(
        sum(slot is not None for slot in entry.slots)
        for entry in comparison.entries
        if comparison.status(entry, 1) not in ignored
    )


def gnu_diff_lines(left: bytes, right: bytes) -> int:
    """Count the lines that diff prints for the same files without timestamps."""
    with tempfile.TemporaryDirectory() as directory:
        paths = [Path(directory, name) for name in ("left", "right")]
        for path, content in zip(paths, (left, right), strict=True):
            path.write_bytes(re.sub(rb"(?m)^\[\s*\d+\.\d+\] ", b"", content))
        output = subprocess.run(["diff", *paths], capture_output=True, check=False).stdout
    return sum(line.startswith((b"<", b">")) for line in output.splitlines())


def filtered_lines(name: str) -> tuple[int, int, int]:
    """Compare a boot with one unchanged boot and with three; count the lines on both sides.

    Return the lines that are not equal or masked against one boot, and with three boots those that
    the filters "only in this file" and "same in all others" show.
    """
    others = [f"baseline-{number}" for number in range(1, 5) if name != f"baseline-{number}"][:3]
    alone = compared(log(others[0]), log(name))
    single = sum(
        sum(slot is not None for slot in entry.slots)
        for entry in alone.entries
        if alone.status(entry, 1) not in UNREMARKABLE
    )
    view = View(Table.of(compared(*map(log, others), log(name))), columns=(0, 3))
    rows = [
        [view.table.rows[item] for item in view.with_only(only).visible if isinstance(item, int)]
        for only in Only
    ]
    counts = [
        sum(row.numbers[file] is not None for row in part for file in (0, 3)) for part in rows
    ]
    return single, counts[0], counts[1]


@dataclass(frozen=True)
class Distance:
    """How far a normal alignment is below the best one."""

    group: str
    best: int
    missing: int
    is_proven: bool


def distance(job: tuple[str, tuple[bytes, ...], Profile | None]) -> Distance:
    group, files, profile = job
    sources = [source(str(number), content) for number, content in enumerate(files)]
    normal = with_quality(compare(sources, profile or select("auto", sources)))
    ranking = rank(normal, 1, Limits(seconds=20))
    best = ranking.alignments[0].value
    assert normal.quality
    return Distance(group, best, best - normal.quality.value, ranking.is_complete)


def small_groups() -> Iterator[tuple[str, tuple[bytes, ...], Profile | None]]:
    """Yield all groups of files that are small enough for the search."""
    for case in compare_cases():
        yield f"generated, {'2' if len(case.files) == 2 else '3+'} files", case.files, None
    for name, pair in real_pairs().items():
        if name.startswith("log-"):
            yield "logs, 2 files", pair, None
    logs = [path.read_bytes() for path in sorted(LOGS.glob("*.log"))]
    for size in range(3, 10):
        yield "logs, 3+ files", tuple(logs[-size:]), None
    for name, triple in config_triples().items():
        lines = [content.count(b"\n") for content in triple]
        if sum(a * b for a, b in itertools.combinations(lines, 2)) <= BOUND_PAIRS:
            yield "configs, 2 files", triple[1:], NONE
            yield "configs, 3 files", triple, NONE
        else:
            print(f"  too large, left out: config {name} with {lines} lines")


def print_distances() -> None:
    print("normal alignment against the best one: groups, not proven, below the best, share of the")
    print("value that is missing on average and at most")
    jobs = list(small_groups())
    with ProcessPoolExecutor() as pool:
        found = list(pool.map(distance, jobs))
    for group in dict.fromkeys(item.group for item in found):
        parts = [item for item in found if item.group == group]
        shares = [item.missing / max(1, item.best) for item in parts]
        print(
            f"  {group:20} {len(parts):4} {sum(not item.is_proven for item in parts):4} "
            f"{sum(item.missing > 0 for item in parts):4} {sum(shares) / len(shares):8.3%} "
            f"{max(shares):8.3%}"
        )


def main() -> None:
    groups = {
        "generated": generated_quality(compare_cases()[:100]),
        "real": real_quality(),
    }
    for title, parts in groups.items():
        print(title)
        for name, part in parts.items():
            print(f"  {name:14} {part}")
        print(f"  {'total':14} {sum(parts.values(), NOTHING)}")
    print("lines to read in real logs: oddline, additionally moved pairs, diff without timestamps")
    for path in sorted(LOGS.glob("*.log")):
        if path.stem != "baseline-1":
            pair = log("baseline-1"), path.read_bytes()
            comparison = compared(*pair)
            moved = sum(comparison.status(e, 1) is Status.MOVED for e in comparison.entries)
            counts = (lines_to_read(comparison), moved, gnu_diff_lines(*pair))
            print(f"  {path.stem:14} {counts[0]:4} {counts[1]:4} {counts[2]:4}")
    print("lines to look at, moved ones included, against one unchanged boot; against three with")
    print("the filter for lines only in this file, and for lines that are the same in all others")
    for path in sorted(LOGS.glob("*.log")):
        print(f"  {path.stem:14} {' '.join(f'{count:4}' for count in filtered_lines(path.stem))}")
    print_distances()


if __name__ == "__main__":
    main()
