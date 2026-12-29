"""Pair lines that are similar but not equal.

Finding the best pairs exactly would mean comparing every line with every other line. The search is
therefore limited in ways that depend only on the input, never on time, and the limits are reported.
"""

import heapq
import itertools
import re
from bisect import bisect_left
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from operator import attrgetter, itemgetter
from typing import TypeAlias, TypeVar

from rapidfuzz import process
from rapidfuzz.distance import Indel

from oddline.engine.profiles import Profile

SCALE = 1_000_000
KEPT = 16
"""Number of best partners that are remembered per line."""
ROUNDS = 4
"""Lines whose remembered partners were all taken get another chance with the lines left over."""
FULL_SEARCH = 25_000_000
"""Every pair is scored until this number is reached for all gaps, and again for the whole file."""
WINDOW = 128
"""Otherwise only about this many lines nearby and with common words each are scored per line."""
RARE_WORDS = 4
"""Lines with common words are found with this many of the rarest words."""
RANKED = 3_000_000
"""Limit for the number of similar pairs that are ranked, which takes a few microseconds each, or 35
for lines of 280 words."""
FRAMED = 1_000_000
"""Limit for the number of pairs of lines among which the frame is chosen."""
WORK = 10**12
"""Limit for the sum of len(left) * len(right) over all scored pairs. It only matters for very long
lines. Scoring takes about ten seconds for them; ranking comes on top of it."""

_WORD = re.compile(r"\w+")
_DIGIT = re.compile(r"\d")

_T = TypeVar("_T")
_Sides: TypeAlias = tuple[Mapping[str, list[int]], Mapping[str, list[int]]]
"""The positions of the lines with each key, in ascending order, on the left and on the right."""
_Scored: TypeAlias = tuple[str, float, int]
"""A key that was compared with another one, the similarity, and its position among the choices."""
_Rank: TypeAlias = tuple[int, float, float]
"""The higher the better: number of equal words at the beginning after leading numbers, similarity
of the words without digits, share of equal words.

Lines name first what they are about, and states and values follow. A word with a digit is often a
value that has changed, so how much two of them differ says nothing.
"""


@dataclass(frozen=True, slots=True)
class Pair:
    left: int
    right: int
    points: int
    """The similarity as an integer, at least 1."""


@dataclass(frozen=True, slots=True)
class SimilarPairs:
    in_order: tuple[Pair, ...]
    """Do not cross each other nor any anchor."""
    moved: tuple[Pair, ...]
    limited: set[int]
    """Left lines that were not compared with all others, so a better partner may exist, or whose
    only remembered partners are taken."""


@dataclass(frozen=True, slots=True)
class _Match:
    """Two similar keys."""

    rank: _Rank
    points: int
    left: str
    right: str


@dataclass(frozen=True, slots=True)
class _Link:
    pair: Pair
    previous: "_Link | None"


def visible_characters(key: str) -> int:
    return sum(map(len, key.split()))


def heaviest_chain(pairs: Iterable[Pair], beside: int = 0) -> list[Pair]:
    """Return pairs that increase on both sides and have the largest possible sum of points.

    Two pairs of the chain whose lines follow each other directly on both sides add extra points. Of
    two chains with the same sum and the same last right line, the one with the earlier left line
    wins.
    """
    # The best chains found so far by the right position of their last pair. A chain is only kept if
    # it is heavier than all chains that end further left, so ends and sums both increase.
    ends: list[int] = []
    sums: list[int] = []
    chains: list[_Link] = []
    # The best chain for each last pair whose left line is this one or the one before
    line = -1
    here: dict[int, tuple[int, _Link]] = {}
    before: dict[int, tuple[int, _Link]] = {}
    # Descending right positions keep two pairs with the same left line out of one chain.
    for pair in sorted(pairs, key=lambda pair: (pair.left, -pair.right)):
        at = bisect_left(ends, pair.right)
        total, previous = (sums[at - 1], chains[at - 1]) if at else (0, None)
        if beside:
            if pair.left != line:
                before = here if pair.left == line + 1 else {}
                line, here = pair.left, {}
            if pair.right - 1 in before and before[pair.right - 1][0] + beside > total:
                total, previous = before[pair.right - 1]
                total += beside
        total += pair.points
        link = _Link(pair, previous)
        if beside:
            here[pair.right] = total, link
        if at < len(ends) and ends[at] == pair.right and sums[at] >= total:
            continue
        stop = at
        while stop < len(ends) and sums[stop] <= total:
            stop += 1
        ends[at:stop], sums[at:stop], chains[at:stop] = [pair.right], [total], [link]
    result = []
    last = chains[-1] if chains else None
    while last is not None:
        result.append(last.pair)
        last = last.previous
    return result[::-1]


def _around(items: Sequence[_T], at: int, size: int) -> Sequence[_T]:
    """Return the items around an index, but as many as there are up to the size."""
    start = min(at - size // 2, len(items) - size)
    return items[max(0, start) :][:size]


def _rare_words(left: Sequence[str], right: Sequence[str]) -> Iterator[list[list[str]]]:
    """Yield for each side, per key, its rarest words that both sides have.

    How rare a word is depends on the right side, where the candidates are.
    """
    words = [[set(_WORD.findall(key)) for key in keys] for keys in (left, right)]
    known = set(itertools.chain.from_iterable(words[0]))
    counts = Counter(itertools.chain.from_iterable(words[1]))
    common = {word: count for word, count in counts.items() if word in known}
    for side in words:
        # The word itself makes the order independent of the random order of a set.
        yield [
            sorted(line & common.keys(), key=lambda w: (common[w], w))[:RARE_WORDS] for line in side
        ]


def _candidates(
    left: Sequence[str], right: list[str], window: int
) -> Iterator[tuple[list[str], int]]:
    """Yield for each left key all right keys or those that it is worth comparing with.

    The number says which of them is at the corresponding place.
    """
    expected_ranks = [rank * len(right) // len(left) for rank in range(len(left))]
    if window >= len(right):
        yield from ((right, expected) for expected in expected_ranks)
        return
    rare_left, rare_right = _rare_words(left, right)
    places: defaultdict[str, list[int]] = defaultdict(list)
    for rank, words in enumerate(rare_right):
        for word in words:
            places[word].append(rank)
    for words, expected in zip(rare_left, expected_ranks, strict=True):
        common: set[int] = set()
        for ranks in [places[word] for word in words if word in places]:
            if len(common) >= window:
                break
            common.update(_around(ranks, bisect_left(ranks, expected), window))
        ranks = sorted(common.union(_around(range(len(right)), expected, window)))
        yield [right[rank] for rank in ranks], bisect_left(ranks, expected)


class _Texts:
    """The parts of a key that decide which of several similar keys fits best."""

    def __init__(self, key: str) -> None:
        words = _WORD.findall(key)
        self.names = " ".join(word for word in words if not _DIGIT.search(word))
        self.sequence = list(itertools.dropwhile(str.isdigit, words))
        """Without numbers in front of the first name, which are values like a count or an hour."""
        occurrences: Counter[str] = Counter()
        numbered = []
        for word in words:
            numbered.append((word, occurrences[word]))
            occurrences[word] += 1
        self.words = frozenset(numbered)
        """The number of the occurrence makes a word that occurs twice count twice."""


def positions(lines: Mapping[int, str]) -> dict[str, list[int]]:
    result: defaultdict[str, list[int]] = defaultdict(list)
    for position, key in lines.items():
        result[key].append(position)
    return dict(result)


class _Ranking:
    """Chooses the best of the similar keys."""

    def __init__(self, left: Iterable[str], right: Iterable[str], is_complete: bool) -> None:
        self.texts = {key: _Texts(key) for key in (*left, *right)}
        self.is_complete = is_complete
        """Every left key is compared with all right keys."""
        self.earlier: Counter[tuple[_Rank, int]] = Counter()
        """How many left lines have chosen from a group so far, by rank and first position."""

    def best(self, key: str, similar: Iterable[_Scored], count: int, near: int) -> Iterator[_Match]:
        """Yield the KEPT best matches for each of count lines with the similar keys in order.

        Of more equally good ones than fit in, the n-th left line with this problem takes those
        around the n-th. In an incomplete search it takes those around the position near.
        """
        limit = KEPT * count
        own = self.texts[key]
        names: dict[str, float] = {}
        groups: defaultdict[_Rank, list[_Scored]] = defaultdict(list)
        for scored in similar:
            other = self.texts[scored[0]]
            if other.names not in names:
                names[other.names] = Indel.normalized_similarity(own.names, other.names)
            beginning = 0
            for word, other_word in zip(own.sequence, other.sequence, strict=False):
                if word != other_word:
                    break
                beginning += 1
            common = len(own.words & other.words) / max(1, len(own.words) + len(other.words))
            groups[beginning, names[other.names], common].append(scored)
        for rank in sorted(groups, reverse=True):
            group: Sequence[_Scored] = groups[rank]
            if len(group) > limit:
                at = bisect_left(group, near, key=itemgetter(2))
                if self.is_complete:
                    choice = rank, group[0][2]
                    at = self.earlier[choice]
                    self.earlier[choice] += count
                group = _around(group, at, limit)
            for right, similarity, _ in group:
                yield _Match(rank, max(1, round(similarity * SCALE)), key, right)
            limit -= len(group)
            if limit == 0:
                break


def _places(matches: Iterable[_Match], lines: _Sides) -> dict[int, int]:
    """Return for each left line the right line at the corresponding place.

    Only lines that are connected by matches, also over several lines, count for the place.
    """
    parents: dict[tuple[int, str], tuple[int, str]] = {}

    def root(node: tuple[int, str]) -> tuple[int, str]:
        while (parent := parents.setdefault(node, node)) != node:
            parents[node] = parents[parent]
            node = parent
        return node

    for match in matches:
        parents[root((0, match.left))] = root((1, match.right))
    groups: defaultdict[tuple[int, str], tuple[list[list[int]], list[list[int]]]] = defaultdict(
        lambda: ([], [])
    )
    for side, key in list(parents):
        groups[root((side, key))][side].append(lines[side][key])
    result = {}
    for group in groups.values():
        left, right = map(_merged, group)
        for rank, position in enumerate(left):
            result[position] = right[rank * len(right) // len(left)]
    return result


def _graded(matches: Sequence[_Match], lines: _Sides) -> Iterator[tuple[_Match, int]]:
    """Yield the matches that are the best ones for one key (1), for both (2), or beyond doubt (3).

    There is no doubt if there is only one best partner for each of the two lines.
    """
    best: dict[tuple[int, str], _Rank] = {}
    partners: Counter[tuple[int, str]] = Counter()
    for match in sorted(matches, key=attrgetter("rank"), reverse=True):
        for own, other in (
            ((0, match.left), (1, match.right)),
            ((1, match.right), (0, match.left)),
        ):
            if best.setdefault(own, match.rank) == match.rank:
                partners[own] += len(lines[other[0]][other[1]])
    for match in matches:
        sides = (0, match.left), (1, match.right)
        grade = sum(best[side] == match.rank for side in sides)
        if grade:
            yield (
                match,
                3 if grade == 2 and partners[sides[0]] == partners[sides[1]] == 1 else grade,
            )


def _frame(graded: Iterable[tuple[_Match, int]], lines: _Sides) -> list[Pair]:
    """Return a chain with as many pairs of the highest grade as possible, then of the others.

    Their points are the grades. If that is the same, lines stay beside each other.
    """
    # One of each grade weighs more than a whole chain can have of the lower ones.
    base = sum(map(len, lines[0].values())) + 1
    offers = (
        Pair(i, j, base**grade)
        for match, grade in graded
        for i, j in itertools.product(lines[0][match.left], lines[1][match.right])
    )
    grades = {base**grade: grade for grade in (1, 2, 3)}
    chain = heaviest_chain(offers, beside=1)
    return [Pair(pair.left, pair.right, grades[pair.points]) for pair in chain]


def _places_in(frame: Sequence[Pair], left: Iterable[int], last: int) -> dict[int, int]:
    """Return for left lines in ascending order the right line at the corresponding place.

    A line is as far behind the last pair of the frame in front of it as in the left file, but not
    behind the next pair. The lines before the first pair are as far in front of it.
    """
    result = {}
    behind = 0
    for i in left:
        while behind < len(frame) and frame[behind].left <= i:
            behind += 1
        start = frame[max(0, behind - 1)]
        limit = frame[behind].right if behind < len(frame) else last
        result[i] = max(0, min(i + start.right - start.left, limit))
    return result


def _merged(lists: Sequence[list[int]]) -> list[int]:
    return lists[0] if len(lists) == 1 else sorted(itertools.chain.from_iterable(lists))


def _remove(positions: list[int], position: int) -> None:
    at = bisect_left(positions, position)
    if at < len(positions) and positions[at] == position:
        del positions[at]


def nearest(
    lists: Iterable[list[int]], place: int, count: int, place_of: Callable[[int], int] = int
) -> list[int]:
    """Return the positions closest to a place from lists in ascending order.

    A position can have another place than itself, but the places have to ascend as well.
    """
    near = []
    for positions in lists:
        at = bisect_left(positions, place, key=place_of)
        near += positions[max(0, at - count) : at + count]
    return heapq.nsmallest(count, near, key=lambda item: (abs(place_of(item) - place), item))


def _uncrossed(
    pairs: Collection[tuple[int, int]], key_of: Sequence[Mapping[int, str]]
) -> list[tuple[int, int]]:
    """Pair the same lines again so that no two pairs with an equal line cross.

    Each two keys stay combined as often as before. Among the keys that a left line can get, it
    takes the one with the first free line.
    """
    counts: Counter[tuple[str, str]] = Counter()
    free: defaultdict[str, list[int]] = defaultdict(list)
    for left, right in sorted(pairs, key=itemgetter(1), reverse=True):
        counts[key_of[0][left], key_of[1][right]] += 1
        free[key_of[1][right]].append(right)
    # Per left key the first free line of each right key, which can meanwhile be paired
    firsts: defaultdict[str, list[tuple[int, str]]] = defaultdict(list)
    for own, other in counts:
        heapq.heappush(firsts[own], (free[other][-1], other))
    result = []
    for left in sorted(left for left, _ in pairs):
        own = key_of[0][left]
        first, other = firsts[own][0]
        while first != free[other][-1]:
            heapq.heapreplace(firsts[own], (free[other][-1], other))
            first, other = firsts[own][0]
        result.append((left, free[other].pop()))
        counts[own, other] -= 1
        if counts[own, other] == 0:
            heapq.heappop(firsts[own])
    return result


def _best_pairs(matches: Sequence[_Match], lines: _Sides, frame: Sequence[Pair]) -> list[Pair]:
    """Pair the lines of similar keys from the highest rank down.

    The lines are given by their positions in ascending order and removed when they are paired. The
    pairs of the frame that are the best ones for both lines come first.
    Of the pairs of one rank as many as possible stand side by side without crossing, and among
    those the ones closest to the corresponding places. The other lines take what is left.
    """
    key_of = [{i: key for key, positions in side.items() for i in positions} for side in lines]
    if frame:
        places = _places_in(frame, sorted(key_of[0]), max(key_of[1]))
    else:
        places = _places(matches, lines)
    # One pair more always counts more than the distances of all pairs together.
    much = (len(key_of[0]) + 1) * (max(key_of[1], default=0) + 1)
    points = {(match.left, match.right): match.points for match in matches}
    result: list[tuple[int, int]] = []

    def accept(*pair: int) -> None:
        for side, position in enumerate(pair):
            _remove(lines[side][key_of[side][position]], position)
        result.append((pair[0], pair[1]))

    def nearby(left: str, rights: Sequence[str], *, one: bool) -> Iterator[tuple[int, int]]:
        """Yield the nearest free partners of each free line on the side with fewer free lines.

        If it is only one, the caller pairs these two before it asks for more.
        """
        count = 1 if one else KEPT
        own, free = lines[0][left], [lines[1][right] for right in rights]
        total = sum(map(len, free))
        if total < len(own):
            for j in list(_merged(free)):
                for i in nearest([own], j, count, places.__getitem__):
                    yield i, j
            return
        if len(own) * len(free) * 2 * count > total:
            free = [_merged(free)]
        for i in list(own):
            for j in nearest(free, places[i], count):
                yield i, j
                if one:
                    for positions in free:
                        _remove(positions, j)

    for pair in frame:
        if pair.points > 1:
            accept(pair.left, pair.right)
    ranking = sorted(matches, key=attrgetter("rank"), reverse=True)
    for _, ranked in itertools.groupby(ranking, key=attrgetter("rank")):
        rights_of: defaultdict[str, list[str]] = defaultdict(list)
        for match in ranked:
            rights_of[match.left].append(match.right)
        offers = [
            Pair(i, j, much - abs(j - places[i]))
            for left, rights in rights_of.items()
            for i, j in nearby(left, rights, one=False)
        ]
        for pair in heaviest_chain(offers):
            accept(pair.left, pair.right)
        for left, rights in rights_of.items():
            for i, j in nearby(left, rights, one=True):
                accept(i, j)
    return [Pair(i, j, points[key_of[0][i], key_of[1][j]]) for i, j in result]


class _Search:
    """Finds the best pairs and remembers for which lines the search was limited."""

    def __init__(self, minimum: float) -> None:
        self.minimum = minimum
        self.work = WORK
        self.ranked = RANKED
        self.full = FULL_SEARCH
        self.framed = FRAMED
        self.limited: set[int] = set()
        self.many: set[int] = set()
        """Left lines with more similar lines than are remembered."""

    def pairs(self, left: Mapping[int, str], right: Mapping[int, str]) -> list[Pair]:
        """Return the best pairs of these lines, each line once."""
        free_left, free_right = dict(left), dict(right)
        result: list[Pair] = []
        waiting = set(left)
        for _ in range(ROUNDS):
            lines = {i: key for i, key in free_left.items() if i in waiting}
            if not lines or not free_right:
                break
            found, waiting = self._round(lines, free_right)
            for pair in found:
                del free_left[pair.left], free_right[pair.right]
            result += found
        else:
            self.limited |= waiting
        return result

    def _round(
        self, left: Mapping[int, str], right: Mapping[int, str]
    ) -> tuple[list[Pair], set[int]]:
        """Return pairs, and the left lines whose remembered partners were all taken."""
        lines = positions(left), positions(right)
        keys = list(lines[1])
        work = sum(map(len, lines[0])) * sum(map(len, keys))
        window = len(keys)
        if len(lines[0]) * len(keys) <= self.full and work <= self.work:
            self.full -= len(lines[0]) * len(keys)
        else:
            # Long lines are compared with fewer others, but with at least one, so that some work is
            # left for each. A line has fewer than three times as many candidates as the window.
            window = min(WINDOW, max(1, self.work * len(keys) // (3 * max(1, work))))
        ranking = _Ranking(lines[0], keys, window >= len(keys))
        matches: list[_Match] = []
        many: set[int] = set()
        candidates = _candidates(list(lines[0]), keys, window)
        for key, (choices, expected) in zip(lines[0], candidates, strict=True):
            work = len(key) * sum(map(len, choices))
            if len(choices) < len(keys) or work > self.work:
                self.limited.update(lines[0][key])
            if work > self.work:
                continue
            self.work -= work
            similar = process.extract(
                key,
                choices,
                scorer=Indel.normalized_similarity,
                score_cutoff=self.minimum,
                limit=None,
            )
            if len(similar) > KEPT and len(similar) > self.ranked:
                self.limited.update(lines[0][key])
                similar = heapq.nsmallest(
                    KEPT, similar, key=lambda item: (-item[1], abs(item[2] - expected))
                )
            self.ranked -= len(similar)
            similar.sort(key=itemgetter(2))
            if len(similar) > KEPT * len(lines[0][key]):
                many.update(lines[0][key])
            matches += ranking.best(key, similar, len(lines[0][key]), expected)
        self.many |= many
        graded = list(_graded(matches, lines))
        number = sum(len(lines[0][m.left]) * len(lines[1][m.right]) for m, _ in graded)
        frame: list[Pair] = []
        if number <= self.framed:
            self.framed -= number
            frame = _frame(graded, lines)
        else:
            self.limited.update(i for match, _ in graded for i in lines[0][match.left])
        result = _best_pairs(matches, lines, frame)
        return result, many - {pair.left for pair in result}


def gaps(
    left: Mapping[int, str], right: Mapping[int, str], fixed: Sequence[tuple[int, int]]
) -> Iterator[tuple[dict[int, str], dict[int, str]]]:
    """Yield the lines of both sides in front of, between and behind the fixed pairs."""
    sides = []
    for side, lines in enumerate((left, right)):
        items = list(lines.items())
        positions = list(lines)
        cuts = [0, *(bisect_left(positions, pair[side]) for pair in fixed), len(items)]
        sides.append([items[start:stop] for start, stop in itertools.pairwise(cuts)])
    for gap_left, gap_right in zip(*sides, strict=True):
        if gap_left and gap_right:
            yield dict(gap_left), dict(gap_right)


def pair_similar(
    left: Mapping[int, str],
    right: Mapping[int, str],
    anchors: Sequence[tuple[int, int]],
    profile: Profile,
) -> SimilarPairs:
    """Pair free lines, given by position in ascending order together with their key.

    Anchors are the pairs that already belong together in the order of both files. The lines between
    two neighboring anchors form a gap; lines in the same gap are at corresponding places.
    """
    free_left, free_right = dict(left), dict(right)
    in_order: list[Pair] = []
    moved: list[Pair] = []
    search = _Search(profile.similarity)

    def accept(pairs: Iterable[Pair], accepted: list[Pair]) -> None:
        for pair in pairs:
            del free_left[pair.left], free_right[pair.right]
            accepted.append(pair)

    def can_move(lines: Mapping[int, str]) -> dict[int, str]:
        return {i: k for i, k in lines.items() if visible_characters(k) >= profile.min_chars}

    best = [pair for gap in gaps(left, right, anchors) for pair in search.pairs(*gap)]
    # The lines of crossing pairs stay free and find each other again in the whole file.
    accept(heaviest_chain(best), in_order)
    search.full, search.ranked, search.framed = FULL_SEARCH, RANKED, FRAMED
    found = search.pairs(can_move(free_left), can_move(free_right))
    # Equal lines can find their partners in different rounds.
    points = {(left[pair.left], right[pair.right]): pair.points for pair in found}
    pairs = _uncrossed([(pair.left, pair.right) for pair in found], (left, right))
    accept((Pair(i, j, points[left[i], right[j]]) for i, j in pairs), moved)
    # Some of the pairs found last do fit in order, since their former rivals went elsewhere.
    fixed = sorted([*anchors, *((pair.left, pair.right) for pair in in_order)])
    fitting = heaviest_chain(
        pair
        for pair in moved
        if bisect_left(fixed, (pair.left,)) == bisect_left(fixed, pair.right, key=itemgetter(1))
    )
    in_order = sorted([*in_order, *fitting], key=attrgetter("left"))
    remaining = set(moved) - set(fitting)
    # If the chain rejected its partner, a line might have kept one that it did not remember.
    limited = search.limited | (search.many & {pair.left for pair in best} & free_left.keys())
    return SimilarPairs(
        tuple(in_order), tuple(pair for pair in moved if pair in remaining), limited
    )
