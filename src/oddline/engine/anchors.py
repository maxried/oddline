"""Choose which of several equal lines belong together.

Files have many equal lines, such as blank ones or a message that comes again and again. So there
are several longest common subsequences, and only some of them leave a line that was edited in place
opposite its old version.
"""

import heapq
import itertools
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence

from rapidfuzz import process
from rapidfuzz.distance import Indel

from oddline.engine.sections import equal_pairs, sections
from oddline.engine.similar import SCALE, Pair, gaps, heaviest_chain, nearest, positions

PAIRS = 1_000_000
"""Limit for the number of pairs of lines among which the best choice is looked for."""
SCORED = 25_000_000
"""Limit for the number of pairs of texts that are compared."""
WORK = 10**12
"""Limit for the sum of len(left) * len(right) over these pairs. It only matters for long lines."""
NEAR = 8
"""Number of lines with the same text that are considered for a line if there are too many pairs."""
SIMILAR = 4
"""Number of similar texts that are then considered for a text, and of their lines for a line."""

_Lines = Mapping[int, str]
_Pairs = list[tuple[int, int]]
_Similar = tuple[str, str, float]
"""A left text, a right text and their similarity."""


class _Limits:
    """What one of both searches may still spend. The limits are for all gaps together."""

    def __init__(self) -> None:
        self.pairs = PAIRS
        self.scored = SCORED
        self.work = WORK

    def allow(self, left: Collection[str], right: Collection[str]) -> bool:
        """Say whether these texts can be compared, and count that."""
        number = len(left) * len(right)
        work = sum(map(len, left)) * sum(map(len, right))
        is_allowed = number <= self.scored and work <= self.work
        if is_allowed:
            self.scored -= number
            self.work -= work
        return is_allowed


def _similar(
    left: Iterable[str], right: Sequence[str], minimum: float, count: int | None = None
) -> Iterator[_Similar]:
    """Yield for each left text all similar right ones or the most similar ones."""
    for number, key in enumerate(left):
        found = process.extract(
            key, right, scorer=Indel.normalized_similarity, score_cutoff=minimum, limit=None
        )
        if count is not None:
            found = heapq.nsmallest(
                count, found, key=lambda item: (-item[1], abs(item[2] - number), item[2])
            )
        yield from ((key, other, similarity) for other, similarity, _ in found)


def _all_pairs(
    left: _Lines, right: _Lines, minimum: float, limits: _Limits
) -> dict[tuple[int, int], float] | None:
    """Return all pairs of similar or equal lines with their similarity, but not too many."""
    lines = positions(left), positions(right)
    if not limits.allow(*lines):
        return None
    similar = []
    number = 0
    for own, other, similarity in _similar(lines[0], list(lines[1]), minimum):
        number += len(lines[0][own]) * len(lines[1][other])
        if number > limits.pairs:
            return None
        similar.append((own, other, similarity))
    limits.pairs -= number
    return {
        pair: similarity
        for own, other, similarity in similar
        for pair in itertools.product(lines[0][own], lines[1][other])
    }


def _places(lines: _Lines, partners: Mapping[int, int]) -> dict[int, int]:
    """Return for each line the partner of the last line up to it that has one, or 0."""
    places = {}
    place = 0
    for position in lines:
        place = partners.get(position, place)
        places[position] = place
    return places


def _near_pairs(
    left: _Lines, right: _Lines, equal: _Pairs, similar: Sequence[_Similar]
) -> dict[tuple[int, int], float]:
    """Return the pairs of similar or equal lines that are about at the same place."""
    # Every text joins the group of the text most similar to it. The texts of a group count as equal
    # here, which shows where the lines belong.
    groups: dict[str, str] = {}
    for own, other, _ in sorted(similar, key=lambda match: -match[2]):
        group = groups.get(own) or groups.get(other) or own
        groups.setdefault(own, group)
        groups.setdefault(other, group)
    order = list(left), list(right)
    common = sections(*([groups.get(key, key) for key in side.values()] for side in (left, right)))
    guess = {order[0][a]: order[1][b] for a, b in equal_pairs(common)}
    places = _places(left, guess), _places(right, {j: i for i, j in guess.items()})
    lines = positions(left), positions(right)
    result = dict.fromkeys(equal, 1.0)
    same = [(key, key, 1.0) for key in lines[0].keys() & lines[1].keys()]
    for own, other, similarity in [*same, *similar]:
        a, b = lines[0][own], lines[1][other]
        count = NEAR if own == other else SIMILAR
        if len(a) <= len(b):
            pairs = [(i, j) for i in a for j in nearest([b], places[0][i], count)]
        else:
            pairs = [(i, j) for j in b for i in nearest([a], places[1][j], count)]
        result.update(dict.fromkeys(pairs, similarity))
    return result


def _best_choice(
    left: _Lines, right: _Lines, pairs: Mapping[tuple[int, int], float], fixed: set[tuple[int, int]]
) -> _Pairs:
    """Return the equal lines of the best chain of pairs.

    First the number of equal lines counts, then how many of them occur once on both sides, which
    shows where they belong, then the number of similar ones, and then how similar these are. If
    that is the same, more pairs beside another pair or a fixed one are better.
    """
    longest = min(len(left), len(right))
    # One of each kind weighs more than a whole chain can have of the following kinds.
    one = longest * (SCALE + 1) + 2
    rare = one * (longest + 1)
    much = rare * (longest + 1)
    counts = Counter(left.values()), Counter(right.values())
    offers = []
    for (i, j), similarity in pairs.items():
        if left[i] == right[j]:
            points = much + rare * (counts[0][left[i]] == counts[1][right[j]] == 1)
        else:
            points = one + round(similarity * SCALE)
        beside = ((i - 1, j - 1) in fixed) + ((i + 1, j + 1) in fixed)
        offers.append(Pair(i, j, points + beside))
    chain = heaviest_chain(offers, beside=1)
    return [(pair.left, pair.right) for pair in chain if left[pair.left] == right[pair.right]]


def well_placed(
    left: _Lines, right: _Lines, equal: _Pairs, known: Sequence[tuple[int, int]], minimum: float
) -> tuple[_Pairs, set[int]]:
    """Exchange pairs of equal lines for others so that more similar lines stand side by side.

    The pairs are a longest common subsequence and stay one. Lines that occur once in each file keep
    their partner, and no pair crosses the known pairs of other lines, which are not returned. Also
    return the left lines for which not everything was tried because of the limits.
    """
    counts = Counter(left.values()), Counter(right.values())
    result = [(i, j) for i, j in equal if counts[0][left[i]] == counts[1][right[j]] == 1]
    certain = {i for i, _ in result}, {j for _, j in result}
    fixed = {*known, *result}
    partners = dict(equal)
    # A complete search in vain leaves enough for the limited one.
    complete, near = _Limits(), _Limits()
    limited: set[int] = set()
    for some_left, some_right in gaps(
        {i: key for i, key in left.items() if i not in certain[0]},
        {j: key for j, key in right.items() if j not in certain[1]},
        sorted(fixed),
    ):
        some = [(i, partners[i]) for i in some_left if i in partners]
        taken = {j for _, j in some}
        free = {i: key for i, key in some_left.items() if i not in partners}
        free_right = {j: key for j, key in some_right.items() if j not in taken}
        if some and (free or free_right):
            pairs = _all_pairs(some_left, some_right, minimum, complete)
            if pairs is None and free and free_right:
                limited.update(free)
                texts = list(dict.fromkeys(free.values())), list(dict.fromkeys(free_right.values()))
                if near.allow(*texts):
                    back = _similar(texts[1], texts[0], minimum, SIMILAR)
                    similar = [
                        *_similar(*texts, minimum, SIMILAR),
                        *((own, other, similarity) for other, own, similarity in back),
                    ]
                    pairs = _near_pairs(some_left, some_right, some, similar)
            if pairs is not None:
                some = _best_choice(some_left, some_right, pairs, fixed)
        result += some
    return sorted(result), limited
