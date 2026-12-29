"""Three-way merges: the laws, the known cases, and the comparison with git."""

import itertools
import subprocess
from pathlib import Path
from typing import NamedTuple

import pytest
from hypothesis import given
from hypothesis import strategies as st

from corpus.tools import generate
from oddline.engine.diff import blocks, compare
from oddline.engine.merge import Origin
from oddline.engine.model import Block
from oddline.engine.profiles import FOR_MERGE
from oddline.engine.read import source as file_of
from oddline.engine.read import split_lines
from oddline.viewmodel.merge import Merge
from oddline.viewmodel.table import Table
from tests.corpus_files import config_triples, local_groups

CASES = {case.name: case for case in generate.merge_cases(generate.DEFAULT_SEED)}
PARTS = 16


class Found(NamedTuple):
    block: Block
    origin: Origin


def three_way(base: bytes, target: bytes, source: bytes) -> tuple[bytes, tuple[Found, ...]]:
    """Return the result of a merge without any decision, and its blocks."""
    files = [file_of(name, text) for name, text in zip("BTS", (base, target, source), strict=True)]
    merge = Merge.of(Table.of(compare(files, FOR_MERGE)))
    return merge.result(), tuple(map(Found, merge.blocks, merge.origins))


def assert_blocks_are_right(base: bytes, target: bytes, source: bytes) -> None:
    """Check the specification in docs/proofs/three-way.md without the way it is computed."""
    sides = [split_lines(content) for content in (base, target, source)]
    _, found = three_way(base, target, source)
    ends = [0, 0, 0]
    for block in found:
        ranges = block.block.ranges
        # Outside the blocks all three files are equal, and neighbors do not touch.
        between = [lines[end : r.start] for lines, end, r in zip(sides, ends, ranges, strict=True)]
        assert between[0] == between[1] == between[2]
        assert between[0] or ends == [0, 0, 0]
        ends = [r.stop for r in ranges]
        old, ours, theirs = (
            lines[r.start : r.stop] for lines, r in zip(sides, ranges, strict=True)
        )
        assert (ours != old) or (theirs != old)
        expected = {
            (True, False): Origin.TARGET,
            (False, True): Origin.SOURCE,
            (True, True): Origin.BOTH if ours == theirs else Origin.CONFLICT,
        }
        assert block.origin is expected[ours != old, theirs != old]
    rest = [lines[end:] for lines, end in zip(sides, ends, strict=True)]
    assert rest[0] == rest[1] == rest[2]
    # A block is a chain of changes that touch each other; so nothing was united without need.
    changes = [b.ranges[0] for lines in sides[1:] for b in blocks(sides[0], lines)]
    covered = [[c for c in changes if _touch(c, b.block.ranges[0])] for b in found]
    assert sum(map(len, covered)) == len(changes)
    for parts, block in zip(covered, found, strict=True):
        reach = min(parts, key=lambda r: (r.start, r.stop))
        for part in sorted(parts, key=lambda r: (r.start, r.stop)):
            assert _touch(part, reach)
            reach = range(reach.start, max(reach.stop, part.stop))
        assert reach == block.block.ranges[0]


def _touch(one: range, two: range) -> bool:
    return one.start <= two.stop and two.start <= one.stop


def assert_laws(one: bytes, two: bytes) -> None:
    """Merge(base, target, source): what only one side changed, or both alike, is in the result."""
    assert three_way(one, one, two)[0] == two
    assert three_way(one, two, one)[0] == two
    result, found = three_way(one, two, two)
    assert result == two
    assert {block.origin for block in found} <= {Origin.BOTH}


@pytest.mark.parametrize("name", config_triples())
def test_laws_in_the_corpus(name: str) -> None:
    triple = config_triples()[name]
    for one, two in itertools.permutations(triple, 2):
        assert_laws(one, two)
    assert_blocks_are_right(*triple)


@pytest.mark.parametrize("name", CASES)
def test_generated_cases(name: str) -> None:
    case = CASES[name]
    result, found = three_way(case.base, case.target, case.source)
    assert result == case.merged
    conflicts = [b.block.ranges[0] for b in found if b.origin is Origin.CONFLICT]
    assert tuple((lines.start, lines.stop) for lines in conflicts) == case.conflicts
    assert_blocks_are_right(case.base, case.target, case.source)
    for one, two in itertools.permutations((case.base, case.target, case.source), 2):
        assert_laws(one, two)


def short_texts(length: int) -> list[bytes]:
    texts = [
        b"".join(lines)
        for size in range(length + 1)
        for lines in itertools.product((b"a\n", b"b\n", b"c\n"), repeat=size)
    ]
    return [text[:-1] if text.endswith(b"c\n") else text for text in texts]


@pytest.mark.parametrize("part", range(PARTS))
def test_all_short_inputs(part: int) -> None:
    """All pairs up to length 5 and all triples up to length 3 over three lines."""
    pairs = itertools.product(short_texts(5), repeat=2)
    for one, two in itertools.islice(pairs, part, None, PARTS):
        assert_laws(one, two)
    triples = itertools.product(short_texts(3), repeat=3)
    for triple in itertools.islice(triples, part, None, PARTS):
        assert_blocks_are_right(*triple)


texts = st.lists(st.sampled_from([b"a\n", b"b\n", b"c\n", b"d\r\n", b"e"]), max_size=12).map(
    b"".join
)


@given(texts, texts, texts)
def test_random_inputs(base: bytes, target: bytes, source: bytes) -> None:
    assert_blocks_are_right(base, target, source)
    assert_laws(base, target)


def git_merge(directory: Path, *contents: bytes) -> tuple[bytes, int]:
    """Return what git makes of base, target and source, and the number of conflicts."""
    paths = [directory / name for name in ("base", "target", "source")]
    for path, content in zip(paths, contents, strict=True):
        path.write_bytes(content)
    base, target, source = paths
    command = ["git", "merge-file", "-p", "--diff3", "-L", "T", "-L", "B", "-L", "S"]
    # In a directory without a repository, whose settings could change the result.
    result = subprocess.run(
        [*command, target, base, source], cwd=directory, capture_output=True, check=False
    )
    assert result.returncode < 128, result.stderr
    return result.stdout, result.returncode


def as_git_writes_it(base: bytes, target: bytes, source: bytes) -> bytes:
    """Write the own result with conflict markers. Only this test does that."""
    sides = [split_lines(content) for content in (base, target, source)]
    result: list[bytes] = []
    done = 0
    for block in three_way(base, target, source)[1]:
        old, ours, theirs = (
            [line if line.endswith(b"\n") else line + b"\n" for line in lines[r.start : r.stop]]
            for lines, r in zip(sides, block.block.ranges, strict=True)
        )
        start, stop = block.block.ranges[1].start, block.block.ranges[1].stop
        result += sides[1][done:start]
        if block.origin is Origin.CONFLICT:
            result += [b"<<<<<<< T\n", *ours, b"||||||| B\n", *old, b"=======\n", *theirs]
            result += [b">>>>>>> S\n"]
        else:
            file = 2 if block.origin is Origin.SOURCE else 1
            lines = block.block.ranges[file]
            result += sides[file][lines.start : lines.stop]
        done = stop
    return b"".join([*result, *sides[1][done:]])


EXPLAINED = {
    # Between base and source there are two alignments of the same size. Git pairs blank lines and
    # comment signs, oddline the lines "kern.*", "mail.*" and "user.*". So oddline takes the new
    # lines in front of the conflict, while they are a part of it in git. The conflict is the same:
    # the target edits the line "mail.err", which the source removes.
    "rsyslog",
}


def test_same_result_as_git(tmp_path: Path) -> None:
    triples = config_triples() | {
        f"{seed}-{case.name}": (case.base, case.target, case.source)
        for seed in (generate.DEFAULT_SEED, 1, 2)
        for case in generate.merge_cases(seed)
    }
    different = {
        name
        for name, triple in triples.items()
        if git_merge(tmp_path, *triple)[0] != as_git_writes_it(*triple)
    }
    public = {name for name in different if name not in local_groups()}
    assert public == EXPLAINED


def test_the_explained_case_has_two_alignments_of_the_same_size(tmp_path: Path) -> None:
    base, target, source = config_triples()["rsyslog"]
    _, conflicts = git_merge(tmp_path, base, target, source)
    _, found = three_way(base, target, source)
    assert conflicts == sum(block.origin is Origin.CONFLICT for block in found) == 1
    sides = split_lines(base), split_lines(source)
    own = sum(len(lines) for block in blocks(*sides) for lines in block.ranges)
    command = ["git", "diff", "--no-index", "--numstat", "base", "source"]
    output = subprocess.run(command, cwd=tmp_path, capture_output=True, check=False).stdout
    assert own == sum(map(int, output.split()[:2]))
