"""The best alignments of all files at once, for small files.

An alignment is a set of columns. A column has at most one line per file, and all columns are in the
order of every file. Two lines of a column are a match if they are equal or similar, and the lines
of a column are connected by matches. The best alignment has

1. the highest value, the sum of the scores of all matches,
2. of those the fewest blocks, that is runs of matches of adjacent lines per pair of files,
3. of those the earliest lines, see `Alignment.columns`.

Both numbers are combined in one weight, value * VALUE - blocks. Weights are exact integers.
"""

import heapq
import itertools
import math
import resource
import signal
import time
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import NamedTuple

from rapidfuzz import process
from rapidfuzz.distance import Indel

EQUAL = 1000
"""Score of two equal keys. Similar ones have fewer points."""
VALUE = 1 << 30
"""More than the number of blocks can be, so that one point of value always counts more."""
ABSENT = 1 << 40
"""Stands for a missing line. It is larger than any line number, so missing lines come last."""

BOUND_PAIRS = 5_000_000
"""Up to so many pairs of lines of two files the bound is calculated for a normal alignment."""
BOUND_CHARACTERS = 200_000_000_000
"""The same for pairs of bytes of different lines, which are compared to score the lines."""
PER_LINE = 100
"""Comparing two short lines takes as long as if both had so many bytes more."""
PORTION = 1_000_000_000
"""So many pairs of bytes are compared at once. It takes 0.02 s and cannot be interrupted."""
LONGEST = 50_000_000_000
"""More are never needed at once or before the search begins; they take less than a second."""
PER_PAIR = 200_000
"""Weighing a match takes as long as comparing so many pairs of bytes, 3 microseconds."""
BOUND_MATCHES = 500_000
"""The same for pairs of lines that fit, which take a few microseconds each."""

TICK = 0.05
"""Seconds between two looks at the limits."""
PAGE = resource.getpagesize()

Column = tuple[int, ...]
"""The line of each file, counted from 0, or ABSENT."""
Match = tuple[int, int, int, int]
"""File and line, and another file behind it and its line."""
_Node = tuple[tuple[int, ...], int]
"""The first line of each file that is still free, and one bit per pair of files.

The bit says that the lines before are a match and that a match of the next ones goes on with it.
"""


class LimitReachedError(Exception):
    """The time or memory for the search is used up, or it was cancelled."""


@dataclass(frozen=True, slots=True)
class Limits:
    seconds: float = 60
    megabytes: int = 1000


@dataclass(frozen=True, slots=True)
class Alignment:
    columns: tuple[Column, ...]
    """In a complete ranking they are in the lexicographically smallest order: if two columns have
    no file in common and nothing else decides, the one with the earlier file comes first."""
    value: int
    blocks: int


@dataclass(frozen=True, slots=True)
class Ranking:
    """The best alignments that were found, and what is proven about them."""

    alignments: tuple[Alignment, ...]
    """The best one first."""
    bound: int
    """No alignment has a higher value."""
    ambiguous: frozenset[Match] | None
    """Matches that some, but not all alignments with the best value have. None: not checked."""
    is_complete: bool
    """Whether these are really the best ones in this order, and there are only fewer than count if
    no more exist."""
    count: int
    """How many were searched for."""
    limits: Limits


def _value(weight: int) -> int:
    return -(-weight // VALUE)


def _threshold(value: int) -> int:
    """Return what every alignment with this value weighs at least."""
    return max(0, (value - 1) * VALUE + 1)


def _blocks(weight: int) -> int:
    return -weight % VALUE


def _never() -> bool:
    return False


def _is_finished(
    work: Callable[[], None], limits: Limits, is_cancelled: Callable[[], bool]
) -> bool:
    """Do the work, but end it between any two steps of Python when a limit is reached.

    So the work must leave nothing behind that is wrong if it ends anywhere. Python allows this
    only in the main thread.
    """
    end = time.monotonic() + limits.seconds
    most_pages = limits.megabytes * 1_000_000 // PAGE

    def look(*_: object) -> None:
        pages = int(Path("/proc/self/statm").read_text("ascii").split()[1])
        if time.monotonic() > end or pages > most_pages or is_cancelled():
            raise LimitReachedError

    before = signal.signal(signal.SIGALRM, look)
    try:
        try:
            look()
            signal.setitimer(signal.ITIMER_REAL, TICK, TICK)
            work()
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
    except LimitReachedError:
        return False
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)  # The last look can come just before the other one.
        signal.signal(signal.SIGALRM, before)
    return True


def _score(similarity: float, characters: int) -> int:
    """Return the points for a match of two keys that have so many characters together."""
    if similarity == 1:
        return EQUAL
    # The similarity is the quotient of two integers, and this is the first one again.
    common = round(similarity * characters)
    return max(1, EQUAL * common // characters)


def _size(key: str) -> int:
    """Return the number of bytes, because other than Latin letters take longer to compare."""
    return len(key) if key.isascii() else len(key.encode("utf-8", "surrogatepass"))


class _TooManyPairsError(Exception):
    """More lines fit each other than the caller can use."""


@dataclass(frozen=True, slots=True)
class _Partners:
    """Keys, by their positions in the list of all, that one can be compared with."""

    numbers: list[int]
    sizes: list[int]
    """What comparing with all keys in front of each one costs, in bytes."""


class _Keys:
    """The different keys of all files, the shortest first."""

    def __init__(self, files: Sequence[Sequence[str]]) -> None:
        self.texts = sorted(dict.fromkeys(itertools.chain(*files)), key=_size)
        numbers = {key: number for number, key in enumerate(self.texts)}
        self.files = [[numbers[key] for key in file] for file in files]
        everywhere = [set(file) for file in self.files]
        only_in: dict[int, int] = {}
        for file, keys in enumerate(everywhere):
            others = set[int]().union(*everywhere[:file], *everywhere[file + 1 :])
            only_in |= dict.fromkeys(keys - others, file)
        self.partners: list[_Partners] = []
        """Per key those that can stand in another file than this one."""
        shared = {
            file: self._partners(n for n in range(len(self.texts)) if only_in.get(n) != file)
            for file in range(len(files))
        }
        every = self._partners(range(len(self.texts)))
        self.partners = [
            shared[only_in[number]] if number in only_in else every
            for number in range(len(self.texts))
        ]

    def _partners(self, numbers: Iterable[int]) -> _Partners:
        chosen = list(numbers)
        costs = (_size(self.texts[number]) + PER_LINE for number in chosen)
        return _Partners(chosen, list(itertools.accumulate(costs, initial=0)))

    def work(self) -> int:
        """Return how many pairs of bytes are compared to score all pairs of keys."""
        return sum(
            (_size(key) + PER_LINE)
            * (partners.sizes[-1] - partners.sizes[bisect_right(partners.numbers, number)])
            for number, (key, partners) in enumerate(zip(self.texts, self.partners, strict=True))
        )

    def scores(self, minimum: float, most: float) -> list[dict[int, int]]:
        """Return per key the keys that fit, given by their positions, with the points for a match.

        Keys that are only in one and the same file are left out.

        Raises:
            _TooManyPairsError: There are more than most pairs.
        """
        result = [{number: EQUAL} for number in range(len(self.texts))]
        count = 0
        for number, key in enumerate(self.texts):
            partners = self.partners[number]
            # Each pair is compared once, from the shorter one, which has to be prepared for that.
            start = bisect_right(partners.numbers, number)
            while start < len(partners.numbers):
                end = partners.sizes[start] + PORTION // (_size(key) + PER_LINE)
                stop = max(start + 1, bisect_right(partners.sizes, end) - 1)
                portion = partners.numbers[start:stop]
                similar = process.extract(
                    key,
                    [self.texts[other] for other in portion],
                    scorer=Indel.normalized_similarity,
                    score_cutoff=minimum,
                    limit=None,
                )
                for other_key, similarity, place in similar:
                    other = portion[place]
                    score = _score(similarity, len(key) + len(other_key))
                    result[number][other] = result[other][number] = score
                count += len(similar)
                if count > most:
                    raise _TooManyPairsError
                start = stop
        return result


def is_too_large(files: Sequence[Sequence[str]], known: Sequence[Column]) -> bool:
    """Return whether single steps of the search would take seconds, so that no limit can be kept.

    These are to score two lines and to weigh the known alignment.
    """
    pairs = sum(math.comb(len(column) - column.count(ABSENT), 2) for column in known)
    work = pairs * PER_PAIR
    if work > LONGEST:
        return True  # Otherwise the rest would take long as well.
    # Equal lines are not compared, but then one of them and the next one are the longest pair.
    longest = [heapq.nlargest(2, set(file), key=_size) for file in files]
    work += max(
        (
            _size(key) * _size(other)
            for keys, others in itertools.combinations(longest, 2)
            for key, other in itertools.product(keys, others)
            if key != other
        ),
        default=0,
    )
    for column in known:
        lines = [file[line] for file, line in zip(files, column, strict=True) if line != ABSENT]
        work += sum(_size(a) * _size(b) for a, b in itertools.combinations(lines, 2) if a != b)
    return work > LONGEST


def _weighed(columns: Sequence[Column], points: Callable[[Match], int]) -> Alignment:
    matches: dict[Match, int] = {}
    for column in columns:
        lines = [(file, line) for file, line in enumerate(column) if line != ABSENT]
        for (file, line), (other, other_line) in itertools.combinations(lines, 2):
            match = file, line, other, other_line
            if score := points(match):
                matches[match] = score
    blocks = sum(
        (file, line - 1, other, other_line - 1) not in matches
        for file, line, other, other_line in matches
    )
    return Alignment(tuple(columns), sum(matches.values()), blocks)


def weigh(files: Sequence[Sequence[str]], minimum: float, columns: Sequence[Column]) -> Alignment:
    """Return an alignment with its value and its number of blocks."""

    def points(match: Match) -> int:
        file, line, other, other_line = match
        key, other_key = files[file][line], files[other][other_line]
        if key == other_key:
            return EQUAL
        similarity = Indel.normalized_similarity(key, other_key)
        return _score(similarity, len(key) + len(other_key)) if similarity >= minimum else 0

    return _weighed(columns, points)


@dataclass(frozen=True, slots=True)
class _Pair:
    """What the rest of two files can weigh at most, if only they are aligned."""

    first: int
    second: int
    rest: list[list[int]]
    """rest[i][k]: the most for the lines from i on and the last k lines of the second file."""
    begun: list[dict[int, int]]
    """begun[i][j]: the most for the lines from i and j on if these two match and the match belongs
    to a block that was counted before."""


@dataclass(frozen=True, slots=True)
class _Step:
    """The next column of an alignment."""

    loss: int
    """How much the bound sinks."""
    files: int
    """The files that have a line, as bits."""
    node: _Node


class _Problem:
    """All files without the lines that fit no line of another file."""

    def __init__(self, files: Sequence[Sequence[int]], points: Sequence[Mapping[int, int]]) -> None:
        self.files = files
        self.points = points
        files_with: defaultdict[int, set[int]] = defaultdict(set)
        """Per key the files that have a line with it or with one that fits it."""
        for number, file in enumerate(files):
            for key in set(file):
                for other in points[key]:
                    files_with[other].add(number)
        self.kept = [
            [line for line, key in enumerate(file) if files_with[key] != {number}]
            for number, file in enumerate(files)
        ]
        """Per file the original numbers of the lines that are left."""
        self.sizes = tuple(map(len, self.kept))
        self.follows = [
            [False, *(b == a + 1 for a, b in itertools.pairwise(kept)), False] for kept in self.kept
        ]
        """Per file whether the line before in the original file is also the one before here."""
        self.partners: list[list[list[tuple[int, int]]]] = [[[] for _ in k] for k in self.kept]
        """Per file and line the lines of other files that match."""
        self.pairs = [
            self._pair(first, second)
            for first, second in itertools.combinations(range(len(files)), 2)
        ]
        self.pair_number = {(p.first, p.second): n for n, p in enumerate(self.pairs)}
        self.start: _Node = ((0,) * len(files), 0)
        self.bound = self.bound_of(self.start)

    def _pair(self, first: int, second: int) -> _Pair:
        size, other_size = self.sizes[first], self.sizes[second]
        places: defaultdict[int, list[int]] = defaultdict(list)
        for j, line in enumerate(self.kept[second]):
            places[self.files[second][line]].append(j)
        rest = [[0] * (other_size + 1)] * (size + 1)
        begun: list[dict[int, int]] = [{} for _ in range(size + 1)]
        for i in reversed(range(size)):
            below = rest[i + 1]
            row = below[:]
            fitting = self.points[self.files[first][self.kept[first][i]]]
            found = sorted((j, p) for key, p in fitting.items() for j in places.get(key, ()))
            for j, score in found:
                weight = below[other_size - j - 1]
                if self.follows[first][i + 1] and self.follows[second][j + 1]:
                    weight = max(weight, begun[i + 1].get(j + 1, 0))
                weight += score * VALUE
                begun[i][j] = weight
                # The row ascends, so the places that become larger are next to each other.
                start = other_size - j
                stop = bisect_left(row, weight - 1, start)
                row[start:stop] = [weight - 1] * (stop - start)
                self.partners[first][i].append((second, j))
                self.partners[second][j].append((first, i))
            rest[i] = row
        return _Pair(first, second, rest, begun)

    def can_go_on(self, pair: _Pair, free: Sequence[int]) -> bool:
        """Return whether the next lines match and follow the ones before in the original files."""
        i, j = free[pair.first], free[pair.second]
        return self.follows[pair.first][i] and self.follows[pair.second][j] and j in pair.begun[i]

    def bounds_of(self, node: _Node) -> list[int]:
        """Return per pair of files the most that the rest can weigh."""
        free, goes_on = node
        result = []
        for number, pair in enumerate(self.pairs):
            i, j = free[pair.first], free[pair.second]
            bound = pair.rest[i][self.sizes[pair.second] - j]
            if goes_on >> number & 1:
                bound = max(bound, pair.begun[i][j])
            result.append(bound)
        return result

    def bound_of(self, node: _Node) -> int:
        return sum(self.bounds_of(node))

    def rest_of(self, file: int, line: int, other: int, other_line: int) -> int:
        """Return the most for the lines of two files from these on, if a new block starts."""
        if file < other:
            pair = self.pairs[self.pair_number[file, other]]
            return pair.rest[line][self.sizes[other] - other_line]
        pair = self.pairs[self.pair_number[other, file]]
        return pair.rest[other_line][self.sizes[file] - line]

    def column(self, before: _Node, after: _Node) -> Column:
        """Return the column of a step, with the original line numbers."""
        return tuple(
            self.kept[file][new - 1] if new > old else ABSENT
            for file, (old, new) in enumerate(zip(before[0], after[0], strict=True))
        )

    def weigh(self, columns: Sequence[Column]) -> Alignment:
        """The same as the function, without scoring long lines again."""

        def points(match: Match) -> int:
            file, line, other, other_line = match
            return self.points[self.files[file][line]].get(self.files[other][other_line], 0)

        return _weighed(columns, points)

    def matches(self, column: Column) -> Iterator[Match]:
        """Yield all matches of a column with the original line numbers."""
        for pair in self.pairs:
            line, other = column[pair.first], column[pair.second]
            if (
                ABSENT not in (line, other)
                and self.files[pair.second][other] in self.points[self.files[pair.first][line]]
            ):
                yield pair.first, line, pair.second, other


class _NextColumns:
    """Finds all columns that can come after a node if the bound sinks by at most slack."""

    def __init__(self, problem: _Problem, node: _Node, slack: int) -> None:
        self.problem = problem
        self.free, self.goes_on = node
        self.slack = slack
        self.files = range(len(self.free))
        self.bounds = problem.bounds_of(node)
        self.chosen = [-1] * len(self.free)
        """The line of each file in the column that is being built, -1 for none."""
        self.links = [0] * len(self.free)
        """Per file the files with which it has a match in this column, as bits."""
        self.result: list[_Step] = []
        self.candidates = [self._candidates(file) for file in self.files]
        self._choose(0, 0)

    def _starts(self, number: int, i: int, j: int) -> bool:
        """Return whether a match of these lines starts a new block."""
        pair = self.problem.pairs[number]
        return not (
            self.goes_on >> number & 1
            and i == self.free[pair.first]
            and j == self.free[pair.second]
        )

    def _candidates(self, file: int) -> list[int]:
        """Return the lines of a file that can be in the column without losing too much."""
        free, problem = self.free, self.problem
        others = [other for other in self.files if other != file]
        numbers = {o: problem.pair_number[min(file, o), max(file, o)] for o in others}
        result = []
        for line in range(free[file], problem.sizes[file]):
            skipped = dict.fromkeys(others, 0)
            if line > free[file]:
                for other in others:
                    rest = problem.rest_of(file, line, other, free[other])
                    skipped[other] = self.bounds[numbers[other]] - rest
            loss = sum(skipped.values())
            if loss > self.slack:
                break
            for other, other_line in problem.partners[file][line]:
                if other_line >= free[other]:
                    i, j = (line, other_line) if file < other else (other_line, line)
                    if loss - skipped[other] + self._match_loss(numbers[other], i, j) <= self.slack:
                        result.append(line)
                        break
        return result

    def _match_loss(self, number: int, i: int, j: int) -> int:
        """Return how much the bound of a pair of files sinks if these lines match."""
        begun = self.problem.pairs[number].begun[i][j]
        return self.bounds[number] - begun + self._starts(number, i, j)

    def _choose(self, file: int, loss: int) -> None:
        """Go through the lines of this file and of the ones behind it."""
        if file == len(self.free):
            self._finish(loss)
            return
        for line in (-1, *self.candidates[file]):
            link, more = self._extend(file, line, self.slack - loss)
            if more > self.slack - loss:
                continue
            self.chosen[file], self.links[file] = line, link
            for other in range(file):
                self.links[other] |= (link >> other & 1) << file
            self._choose(file + 1, loss + more)
            for other in range(file):
                self.links[other] &= ~(1 << file)
        self.chosen[file], self.links[file] = -1, 0

    def _extend(self, file: int, line: int, slack: int) -> tuple[int, int]:
        """Return the files before this one that match its line, and the loss.

        The loss is not complete if it is larger than slack.
        """
        problem, free = self.problem, self.free
        link = loss = 0
        for other in range(file):
            number, other_line = problem.pair_number[other, file], self.chosen[other]
            pair = problem.pairs[number]
            if line >= 0 and other_line >= 0 and line in pair.begun[other_line]:
                link |= 1 << other
                loss += self._match_loss(number, other_line, line)
            elif line >= 0 or other_line >= 0:
                i = other_line + 1 if other_line >= 0 else free[other]
                j = line + 1 if line >= 0 else free[file]
                loss += self.bounds[number] - pair.rest[i][problem.sizes[file] - j]
            if loss > slack:
                break
        return link, loss

    def _finish(self, loss: int) -> None:
        """Keep the column if matches connect all of its lines."""
        used = sum(1 << file for file in self.files if self.chosen[file] >= 0)
        seen = used & -used
        waiting = [file for file in self.files if seen >> file & 1]
        while waiting:
            new = self.links[waiting.pop()] & ~seen
            seen |= new
            waiting += [file for file in self.files if new >> file & 1]
        if seen != used or used.bit_count() < 2:
            return
        now = tuple(
            line + 1 if line >= 0 else free
            for line, free in zip(self.chosen, self.free, strict=True)
        )
        goes_on = 0
        for number, pair in enumerate(self.problem.pairs):
            is_used = used >> pair.first & 1, used >> pair.second & 1
            if is_used == (1, 1) and self.links[pair.second] >> pair.first & 1:
                goes_on |= self.problem.can_go_on(pair, now) << number
            elif is_used == (0, 0):
                goes_on |= self.goes_on & 1 << number
        self.result.append(_Step(loss, used, (now, goes_on)))


def _greedy(problem: _Problem) -> tuple[Column, ...]:
    """Return a good alignment: always take the next column that costs least."""
    node = problem.start
    columns: list[Column] = []
    while True:
        rest = problem.bound_of(node)
        slack = 0
        steps = _NextColumns(problem, node, slack).result
        while not steps and slack < rest:
            slack = min(rest, 4 * slack + EQUAL // 20 * VALUE)
            steps = _NextColumns(problem, node, slack).result
        if not steps:
            return tuple(columns)
        after = min(steps, key=lambda step: (step.loss, -sum(step.node[0]))).node
        columns.append(problem.column(node, after))
        node = after


class _Search:
    """A* search for all alignments that weigh at least a threshold."""

    def __init__(self, problem: _Problem, threshold: int) -> None:
        self.problem = problem
        self.threshold = threshold
        self.best = 0
        """The highest weight that was found."""
        self.best_node = problem.start
        self.weights: dict[_Node, int] = {problem.start: problem.bound}
        """The most that an alignment through this node can weigh, by the best way found to it."""
        self.before: dict[_Node, _Node] = {}
        """The node before on this way."""
        self.rests: dict[_Node, int] = {}
        """The bound of each node whose steps are complete."""
        self.steps: dict[_Node, list[_Step]] = {}
        self.queue = [(-problem.bound, 0, problem.start)]
        self.bound = problem.bound
        """What no alignment exceeds that weighs more than the best one or the threshold."""

    def run(self, *, only_best: bool) -> None:
        """Complete the graph down to the threshold, which rises to all alignments of best value."""
        problem = self.problem
        # Between two rounds every open way is in the queue. The bound only changes there, so it is
        # right wherever the search is interrupted.
        while self.queue:
            self.bound = -self.queue[0][0]
            if self.bound < self.threshold:
                return
            negative, _, node = heapq.heappop(self.queue)
            steps: list[_Step] = []
            if node not in self.steps:
                rest = problem.bound_of(node)
                if -negative - rest > self.best:
                    # The alignment that ends here
                    self.best, self.best_node = -negative - rest, node
                if only_best:
                    self.threshold = max(self.threshold, _threshold(_value(self.best)))
                steps = _NextColumns(problem, node, -negative - self.threshold).result
                self.steps[node], self.rests[node] = steps, rest
            for step in steps:
                weight = -negative - step.loss
                if weight > self.weights.get(step.node, -1):
                    self.weights[step.node] = weight
                    self.before[step.node] = node
                    heapq.heappush(self.queue, (-weight, -sum(step.node[0]), step.node))
        self.bound = 0

    def best_columns(self) -> tuple[Column, ...]:
        """Return the best alignment that was found, in the order in which it was found."""
        columns = []
        node = self.best_node
        while node in self.before:
            before = self.before[node]
            columns.append(self.problem.column(before, node))
            node = before
        return tuple(reversed(columns))


class _Way(NamedTuple):
    loss: int
    column: Column
    rank: int
    after: tuple[_Node, int]


class _Graph:
    """The part of a completed search that leads to alignments above the threshold."""

    def __init__(self, search: _Search) -> None:
        self.problem = search.problem
        self.threshold = search.threshold
        self.rests = search.rests
        self.steps: dict[_Node, list[_Step]] = {}
        least: dict[_Node, int] = {}
        for node in sorted(search.steps, key=lambda node: -sum(node[0])):
            slack = search.weights[node] - search.threshold
            steps = [
                step
                for step in search.steps[node]
                if step.node in least and step.loss + least[step.node] <= slack
            ]
            loss = min([self.rests[node], *(step.loss + least[step.node] for step in steps)])
            if loss <= slack:
                least[node] = loss
                self.steps[node] = steps
        """The nodes, those behind others first."""

    def ambiguous(self, value: int) -> frozenset[Match]:
        """Return the matches that some, but not all alignments with the best value have."""
        problem = self.problem
        gains: dict[_Node, list[tuple[int, _Node]]] = {}
        behind: dict[_Node, int] = {}
        for node, steps in self.steps.items():
            gains[node] = [
                (_value(self.rests[node] - step.loss - self.rests[step.node]), step.node)
                for step in steps
            ]
            behind[node] = max([0, *(gain + behind[after] for gain, after in gains[node])])
        ahead = {problem.start: 0}
        for node in reversed(gains):
            if node in ahead:
                for gain, after in gains[node]:
                    ahead[after] = max(ahead.get(after, 0), ahead[node] + gain)
        best: dict[_Node, list[_Node]] = {}
        ways_on: dict[_Node, int] = {}
        for node, following in gains.items():
            if node in ahead:
                best[node] = [
                    after
                    for gain, after in following
                    if ahead[node] + gain + behind[after] == value
                ]
                ways_on[node] = int(ahead[node] == value) + sum(ways_on[n] for n in best[node])
        ways_to: defaultdict[_Node, int] = defaultdict(int, {problem.start: 1})
        uses: defaultdict[Match, int] = defaultdict(int)
        for node in reversed(best):
            for after in best[node]:
                ways_to[after] += ways_to[node]
                for match in problem.matches(problem.column(node, after)):
                    uses[match] += ways_to[node] * ways_on[after]
        total = ways_on[problem.start]
        return frozenset(match for match, count in uses.items() if count < total)

    def ranking(self, count: int) -> Iterator[Alignment]:
        """Yield the best alignments, each once although its columns can have several orders."""
        problem = self.problem
        start = problem.start, 0
        following: dict[tuple[_Node, int], list[tuple[_Step, tuple[_Node, int]]]] = {}
        waiting = [start]
        while waiting:
            state = waiting.pop()
            if state in following:
                continue
            node, blocked = state
            following[state] = [
                (step, (step.node, _blocked(blocked, step.files, len(node[0]))))
                for step in self.steps[node]
                if not blocked >> step.files & 1
            ]
            waiting += [after for _, after in following[state]]
        # Per state its best ways on: loss, first column, and the state behind it with the rank
        # of the way from there.
        ways: dict[tuple[_Node, int], list[_Way]] = {}
        for state in sorted(following, key=lambda state: -sum(state[0][0])):
            node, _ = state
            end = _Way(self.rests[node], (), 0, state)
            ways_on = (
                self._ways_through(step, problem.column(node, after[0]), after, ways[after])
                for step, after in following[state]
            )
            ways[state] = list(itertools.islice(heapq.merge([end], *ways_on), count))
        for way in ways[start]:
            columns = []
            weight = problem.bound - way.loss
            if weight < self.threshold:
                # The search is not complete down there.
                return
            while way.column:
                columns.append(way.column)
                way = ways[way.after][way.rank]  # noqa: PLW2901  # follows the way to its end
            yield Alignment(tuple(columns), _value(weight), _blocks(weight))

    def _ways_through(
        self, step: _Step, column: Column, after: tuple[_Node, int], ways: Sequence[_Way]
    ) -> Iterator[_Way]:
        """Yield the ways that begin with a step, the best one first."""
        for rank, way in enumerate(ways):
            yield _Way(step.loss + way.loss, column, rank, after)


@cache
def _files_before(files: int, count: int) -> tuple[int, int]:
    """Return which sets of files have no file in common with these: all, and the smaller ones.

    Each set of files is a number, and the set of these numbers is one as well.
    """
    apart = [other for other in range(1 << count) if other.bit_count() > 1 and not other & files]
    smaller = [other for other in apart if other & -other < files & -files]
    return sum(1 << other for other in apart), sum(1 << other for other in smaller)


def _blocked(blocked: int, files: int, count: int) -> int:
    """Return the sets of files that cannot come next in the smallest order of the columns."""
    apart, smaller = _files_before(files, count)
    return blocked & apart | smaller


def value_and_bound(
    files: Sequence[Sequence[str]], minimum: float, columns: Sequence[Column]
) -> tuple[int, int] | None:
    """Return the value of an alignment and one that no alignment exceeds.

    The bound is the value if every two files are aligned as well as possible. The result is None
    if that would take more than a few seconds.
    """
    if sum(len(a) * len(b) for a, b in itertools.combinations(files, 2)) > BOUND_PAIRS:
        return None
    keys = _Keys(files)
    if keys.work() > BOUND_CHARACTERS:
        return None
    try:
        points = keys.scores(minimum, BOUND_MATCHES)
    except _TooManyPairsError:
        return None
    matches = sum(
        count * others[other]
        for some, others in itertools.combinations(map(Counter, keys.files), 2)
        for key, count in some.items()
        for other in points[key]
    )
    if matches > BOUND_MATCHES:
        return None
    problem = _Problem(keys.files, points)
    return problem.weigh(columns).value, _value(problem.bound)


def best_alignments(
    files: Sequence[Sequence[str]],
    minimum: float,
    known: Sequence[Column],
    count: int,
    limits: Limits,
    is_cancelled: Callable[[], bool] = _never,
) -> Ranking:
    """Return the best alignments of the keys of all files.

    Keys are similar from the similarity minimum on. If a limit is reached, the result is the best
    alignment that was found, at least the known one.
    """
    best = weigh(files, minimum, known)
    bound = EQUAL * sum(min(map(len, pair)) for pair in itertools.combinations(files, 2))
    ambiguous = None
    found: list[Alignment] = []
    problem: _Problem | None = None
    first: _Search | None = None

    def improved(problem: _Problem, columns: Sequence[Column]) -> Alignment:
        return min(best, problem.weigh(columns), key=lambda a: (-a.value, a.blocks))

    def work() -> None:
        nonlocal best, bound, ambiguous, problem, first
        keys = _Keys(files)
        problem = _Problem(keys.files, keys.scores(minimum, math.inf))
        bound = _value(problem.bound)
        best = improved(problem, _greedy(problem))
        search = first = _Search(problem, _threshold(best.value))
        search.run(only_best=True)
        graph = _Graph(search)
        ambiguous = graph.ambiguous(_value(search.best))
        step = EQUAL // 4 * VALUE
        while True:
            for alignment in itertools.islice(graph.ranking(count), len(found), None):
                found.append(alignment)  # a limit must not lose the earlier ones
            if len(found) == count or search.threshold == 0:
                break
            search = _Search(problem, max(0, search.threshold - step))
            search.run(only_best=False)
            graph = _Graph(search)
            step *= 2

    is_complete = _is_finished(work, limits, is_cancelled)
    if problem and first:
        best = improved(problem, first.best_columns())
        bound = max(best.value, _value(first.bound))
    return Ranking(tuple(found) or (best,), bound, ambiguous, is_complete, count, limits)
