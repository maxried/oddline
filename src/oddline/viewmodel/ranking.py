"""What to tell about the best alignments."""

import itertools
from collections import defaultdict
from collections.abc import Iterator, Sequence

from oddline.engine.model import Comparison
from oddline.engine.optimal import ABSENT, Column, Match, Ranking


def _matches(column: Column) -> Iterator[Match]:
    lines = [(file, line) for file, line in enumerate(column) if line != ABSENT]
    for (file, line), (other, other_line) in itertools.combinations(lines, 2):
        yield file, line, other, other_line


def uncertain_matches(comparison: Comparison) -> tuple[tuple[Match, ...], ...]:
    """Return per entry the uncertain pairs of lines of which at least one line is in the entry.

    A pair is uncertain if it is in this alignment or in one of best value, but not in all of best
    value.
    """
    entries, ranking = comparison.entries, comparison.ranking
    if ranking is None or ranking.ambiguous is None:
        return ((),) * len(entries)
    best = {match for column in ranking.alignments[0].columns for match in _matches(column)}
    shown = ranking.alignments[comparison.rank].columns
    here = {match for column in shown for match in _matches(column)}
    pairs_of: defaultdict[tuple[int, int], set[Match]] = defaultdict(set)
    for match in ranking.ambiguous | (here - best):
        pairs_of[match[:2]].add(match)
        pairs_of[match[2:]].add(match)
    result = []
    for entry in entries:
        lines = [(file, slot.number - 1) for file, slot in enumerate(entry.slots) if slot]
        found = set().union(*(pairs_of[line] for line in lines if line in pairs_of))
        result.append(tuple(sorted(found)))
    return tuple(result)


def short_notes(comparison: Comparison) -> Sequence[str]:
    """Return the quality for the status bar after a search, the longest text first."""
    ranking, quality = comparison.ranking, comparison.quality
    if ranking is None or quality is None:
        return []
    if ranking.ambiguous is None:
        doubt, brief_doubt = ", ambiguity NOT CHECKED", ", ambiguity ?"
    elif count := len(ranking.ambiguous):
        doubt = brief_doubt = f", {count} ambiguous"
    else:
        doubt = brief_doubt = ""
    number, last = comparison.rank + 1, len(ranking.alignments)
    is_proven = quality.value == quality.bound
    brief = f"{number}/{last} " + (
        "optimal" if is_proven else f"\N{GREATER-THAN OR EQUAL TO}{quality.percent()} %"
    )
    return [
        f"rank {number} of {last}: {quality.describe()}{doubt}",
        f"{brief}{doubt}",
        f"{brief}{brief_doubt}",
    ]


def better(old: Ranking | None, new: Ranking) -> Ranking:
    """Return which result of two searches in the same files says more."""
    if old is None:
        return new
    return max(
        old,
        new,
        key=lambda r: (
            r.is_complete,
            r.alignments[0].value,
            -r.bound,
            r.ambiguous is not None,
            len(r.alignments),
        ),
    )


def end_of_ranking(ranking: Ranking, step: int) -> str:
    """Say why there is no alignment in front of the first or behind the last one."""
    if step < 0:
        return "this is the best one" + ("" if ranking.is_complete else " that was found")
    if not ranking.is_complete:
        return "the search was stopped before it found more"
    if len(ranking.alignments) < ranking.count:
        return "there are no more alignments"
    return "no more were searched for, --rank K sets the number"


def quality_report(comparison: Comparison) -> Sequence[str]:
    """Describe the quality of the alignment and the ranking in full."""
    quality, ranking = comparison.quality, comparison.ranking
    if quality is None:
        return ["Alignment: quality not calculated. Without a search only small files get one."]
    result = [
        f"Alignment: {quality.describe()}.",
        f"Its value is {quality.value}, and none can have more than {quality.bound}.",
        "Moved lines do not count for this value.",
    ]
    if ranking is None:
        return result
    best = ranking.alignments[0].value
    result += [""]
    result += [
        f"{'>' if number == comparison.rank else ' '} rank {number + 1}: value {alignment.value}, "
        f"{best - alignment.value} below the best, blocks: {alignment.blocks}"
        for number, alignment in enumerate(ranking.alignments)
    ]
    if not ranking.is_complete:
        result.append("The search was stopped, so there can be better or more alignments.")
    if ranking.ambiguous is None:
        result.append("It was NOT CHECKED which lines could belong to others just as well.")
    else:
        result.append(
            f"{len(ranking.ambiguous)} pairs of lines are not in all alignments of best value; "
            "their rows are marked with ?."
        )
    return result
