"""The best alignments found by listing all of them, written without looking at the real search."""

import itertools
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from oddline.engine.optimal import ABSENT, Column, Match

Points = Callable[[str, str], int]
"""The value of two lines that stand together, 0 if they do not fit."""


@dataclass(frozen=True)
class Listed:
    value: int
    blocks: int
    columns: tuple[Column, ...]
    matches: frozenset[Match]


def is_connected(files: Sequence[Sequence[str]], column: Column, points: Points) -> bool:
    """Tell whether every line of a column is reached from the first one by lines that fit."""
    lines = {file: files[file][line] for file, line in enumerate(column) if line != ABSENT}
    reached = {min(lines)}
    while more := {
        f for f in lines.keys() - reached if any(points(lines[f], lines[g]) for g in reached)
    }:
        reached |= more
    return reached == lines.keys()


def all_columns(files: Sequence[Sequence[str]], points: Points) -> list[Column]:
    choices = [[*range(len(file)), ABSENT] for file in files]
    return [
        column
        for column in itertools.product(*choices)
        if column.count(ABSENT) < len(files) - 1 and is_connected(files, column, points)
    ]


def in_smallest_order(columns: frozenset[Column]) -> tuple[Column, ...]:
    """Repeatedly take the smallest column in front of which no other one has to stand."""
    left = set(columns)
    result = []
    while left:
        free = [
            column
            for column in left
            if not any(
                a < b != ABSENT for other in left for a, b in zip(other, column, strict=True)
            )
        ]
        result.append(min(free))
        left.remove(result[-1])
    return tuple(result)


def list_all(files: Sequence[Sequence[str]], points: Points) -> list[Listed]:
    """Return every alignment, the best one first."""
    columns = all_columns(files, points)
    known: dict[tuple[int, ...], frozenset[frozenset[Column]]] = {}

    def behind(start: tuple[int, ...]) -> frozenset[frozenset[Column]]:
        """Return all sets of columns that can follow when these many lines are used."""
        if start not in known:
            found = {frozenset[Column]()}
            for column in columns:
                if all(line >= used for line, used in zip(column, start, strict=True)):
                    after = tuple(
                        used if line == ABSENT else line + 1
                        for line, used in zip(column, start, strict=True)
                    )
                    found |= {rest | {column} for rest in behind(after)}
            known[start] = frozenset(found)
        return known[start]

    result = []
    for chosen in behind((0,) * len(files)):
        matches: dict[Match, int] = {}
        for column in chosen:
            for f, g in itertools.combinations(range(len(files)), 2):
                if ABSENT not in (column[f], column[g]):
                    value = points(files[f][column[f]], files[g][column[g]])
                    if value:
                        matches[f, column[f], g, column[g]] = value
        blocks = sum((f, i - 1, g, j - 1) not in matches for f, i, g, j in matches)
        ordered = in_smallest_order(chosen)
        result.append(Listed(sum(matches.values()), blocks, ordered, frozenset(matches)))
    return sorted(result, key=lambda item: (-item.value, item.blocks, item.columns))


def ambiguous(listed: Sequence[Listed]) -> frozenset[Match]:
    """Return the matches that some, but not all alignments with the best value have."""
    best = [item.matches for item in listed if item.value == listed[0].value]
    return frozenset().union(*best) - frozenset.intersection(*best)
