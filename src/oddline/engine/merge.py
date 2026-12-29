"""What can happen to a block of a merge, and the result of all decisions."""

from collections.abc import Sequence
from enum import Enum

from oddline.engine.model import Block


class Choice(Enum):
    """What happens to a block of the target."""

    TAKE = "taken"
    """Use the lines of the source."""
    KEEP = "kept"
    """Use the lines of the target."""
    UNDECIDED = "undecided"
    """Use the lines of the target, but say that nobody has decided this yet."""


class Origin(Enum):
    """Who has changed the base in a block of a three-way merge."""

    SOURCE = "source changed"
    TARGET = "target changed"
    BOTH = "both changed alike"
    CONFLICT = "CONFLICT"
    """Both have changed the same place in different ways."""


PRESETS = {
    Origin.SOURCE: Choice.TAKE,
    Origin.TARGET: Choice.KEEP,
    Origin.BOTH: Choice.KEEP,
    Origin.CONFLICT: Choice.UNDECIDED,
}


def origin_of(base: Sequence[bytes], target: Sequence[bytes], source: Sequence[bytes]) -> Origin:
    """Tell who changed the lines of a block, which are not the same in all three files."""
    if source == base:
        return Origin.TARGET
    if target == base:
        return Origin.SOURCE
    return Origin.BOTH if target == source else Origin.CONFLICT


def merged(
    target: Sequence[bytes],
    source: Sequence[bytes],
    blocks: Sequence[Block],
    choices: Sequence[Choice],
) -> bytes:
    """Return the target with the blocks of the source that are taken.

    Target and source are the last two files of each block.
    """
    result: list[bytes] = []
    done = 0
    for block, choice in zip(blocks, choices, strict=True):
        old, new = block.ranges[-2:]
        if choice is Choice.TAKE:
            result += target[done : old.start]
            result += source[new.start : new.stop]
            done = old.stop
    return b"".join([*result, *target[done:]])
