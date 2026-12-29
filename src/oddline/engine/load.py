"""Read files and compare them, as often as wanted."""

import os
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from oddline.engine.base import Candidate, find_candidates
from oddline.engine.diff import compare, with_quality
from oddline.engine.errors import InputError
from oddline.engine.model import MAX_FILES, Comparison
from oddline.engine.profiles import FOR_MERGE, select
from oddline.engine.read import STDIN, Source, is_special, read_file, source
from oddline.engine.save import Target, read_target


def is_piped(name: str) -> bool:
    """Tell whether the content of a file is gone after it was read once."""
    return name == STDIN or is_special(name)


def _read_again(name: str) -> Source:
    """Read a file that was no pipe at the start, because opening one could wait for ever."""
    if is_special(name):
        raise InputError(f"{name}: is a pipe or a device now")
    return read_file(name)


def reading(names: Sequence[str], piped: dict[str, Source]) -> Callable[[], list[Source]]:
    """Return a function that reads the files, piped ones only once.

    Their content is taken from piped if it is there, and otherwise added to it. If a file with the
    same name takes the place of a pipe, the file counts.
    """
    if names.count(STDIN) > 1:
        raise InputError("only one file can be read from standard input")
    kept: dict[str, Source] = {}
    for name in names:
        if is_piped(name):
            piped[name] = kept[name] = piped.get(name) or read_file(name)

    def read(name: str) -> Source:
        if name in kept and (is_piped(name) or not Path(name).exists()):
            return kept[name]
        # Another pipe with this name has other content.
        kept.pop(name, None)
        piped.pop(name, None)
        return _read_again(name)

    return lambda: [read(name) for name in names]


def comparing(
    names: Sequence[str], profile: str, piped: dict[str, Source], *, is_search: bool
) -> Callable[[int], Comparison]:
    """Return a function that reads and compares the files with one of them as the reference.

    If a search for the best alignment follows, the quality is left out: the search finds out more,
    and within its limits.
    """
    if not 2 <= len(names) <= MAX_FILES:
        raise InputError(f"2 to {MAX_FILES} files can be compared, not {len(names)}")
    read = reading(names, piped)

    def load(reference: int) -> Comparison:
        sources = read()
        comparison = compare(sources, select(profile, sources), reference)
        return comparison if is_search else with_quality(comparison)

    return load


def merging(
    target: str, source_name: str, base_name: str | None, piped: dict[str, Source]
) -> Callable[[Source | None], tuple[Target, Comparison]]:
    """Return a function that reads and compares the files of a merge.

    Without the name of a base it can be given a version that was found on this computer.
    """
    names = [source_name] if base_name is None else [base_name, source_name]
    path = read_target(target).path
    for name in names:
        if not is_piped(name) and str(path) == os.path.realpath(name):
            raise InputError(f"{name}: this is the target itself, which is going to be changed")
    read = reading(names, piped)

    def load(found: Source | None) -> tuple[Target, Comparison]:
        loaded = read_target(target)
        *bases, other = read()
        if found:
            bases = [found]
        return loaded, compare([*bases, source(target, loaded.content), other], FOR_MERGE)

    return load


def places_of(target: str) -> tuple[str, ...]:
    """Return the absolute path of a file, and a second one if it is reached through a link."""
    path = str(read_target(target).path)
    return tuple(dict.fromkeys((os.path.abspath(target), path)))  # noqa: PTH100  # keeps links


def new_versions(places: Iterable[str]) -> list[str]:
    """Return the new versions that a package has put next to a config file."""
    endings = ".dpkg-dist", ".ucf-dist"
    names = [place + ending for place in places for ending in endings]
    return [name for name in names if Path(name).is_file()]


def bases_for(places: Iterable[str]) -> tuple[list[tuple[Candidate, Source]], list[str]]:
    """Return the earlier versions found on this computer, and what could not be searched."""
    searches = [find_candidates(place) for place in places]
    problems = [problem for search in searches for problem in search.problems]
    bases = []
    for candidate in (c for search in searches for c in search.candidates):
        try:
            bases.append((candidate, source(candidate.origin, candidate.content)))
        except InputError as error:
            problems.append(str(error))
    return bases, problems


def about_base(candidate: Candidate, base: Source, other: bytes) -> str:
    """Say how far a proposed base can be trusted."""
    if candidate.is_verified:
        trust = "It is exactly the file that dpkg recorded for the installed version."
    else:
        trust = "NOT VERIFIED: nothing proves that your file was made from it."
    same = "\nIt is identical to the source, so nothing would be taken over."
    return trust + (same if b"".join(base.lines) == other else "")
