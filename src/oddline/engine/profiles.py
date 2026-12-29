"""Profiles decide which part of a line is compared. The original line is never changed."""

import itertools
import os
import re
import sys
import tomllib
import warnings
from bisect import bisect_right
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from importlib import resources
from pathlib import Path
from typing import TypeGuard, assert_never

from oddline.engine.errors import InputError
from oddline.engine.read import Source, decode

AUTO = "auto"
HIDE = "hide"
BUILT_IN = ("none", "dmesg", "journal")
AUTO_SHARE = 0.9
"""Share of the lines of every file that a prefix has to match for the automatic choice."""


class RuleKind(Enum):
    PREFIX = "prefix"
    """Removed from the start of the line."""
    MASK = "mask"
    """Replaced by a placeholder wherever it occurs. If the pattern has a group named "hide", only
    this group is replaced, so that a pattern can also look at the text in front of it."""


@dataclass(frozen=True, slots=True)
class Rule:
    id: str
    kind: RuleKind
    pattern: re.Pattern[str]
    replace: str


@dataclass(frozen=True, slots=True)
class Profile:
    name: str
    rules: tuple[Rule, ...] = ()
    """Prefixes first, then masks, each in the order of the profile file."""
    similarity: float = 0.80
    """Lines with at least this similarity can belong together."""
    min_chars: int = 4
    """Lines with fewer visible characters never count as moved."""


NONE = Profile("none")
FOR_MERGE = replace(NONE, min_chars=sys.maxsize)
"""Nothing is ignored and no line counts as moved, because each group of lines is decided alone."""


# --- Applying a profile --------------------------------------------------------------------------


def _split_ending(text: str) -> tuple[str, str]:
    """Separate the line ending, which no rule may swallow."""
    body = text.removesuffix("\n")
    if body != text:
        body = body.removesuffix("\r")
    return body, text[len(body) :]


def _spans(rule: Rule, body: str) -> list[tuple[int, int]]:
    """Return which parts of the text the rule hides, without empty ones."""
    match rule.kind:
        case RuleKind.PREFIX:
            start = rule.pattern.match(body)
            spans = [start.span()] if start else []
        case RuleKind.MASK:
            group = HIDE if HIDE in rule.pattern.groupindex else 0
            spans = [match.span(group) for match in rule.pattern.finditer(body)]
        case _:
            assert_never(rule.kind)
    # A group that is optional and did not take part in a match has the span (-1, -1).
    return [(start, end) for start, end in spans if start < end]


def _replaced(body: str, spans: Iterable[tuple[int, int]], replacement: str) -> str:
    result, position = "", 0
    for start, end in spans:
        result += body[position:start] + replacement
        position = end
    return result + body[position:]


def comparison_key(profile: Profile, raw: bytes) -> str:
    body, ending = _split_ending(decode(raw))
    for rule in profile.rules:
        body = _replaced(body, _spans(rule, body), rule.replace)
    return body + ending


def differing_rules(profile: Profile, before: bytes, after: bytes) -> list[int]:
    """Return the positions of the rules that hide different texts in the two lines."""
    bodies = [_split_ending(decode(raw))[0] for raw in (before, after)]
    result = []
    for number, rule in enumerate(profile.rules):
        if bodies[0] == bodies[1]:
            break  # From here on every rule finds the same in both.
        spans = [_spans(rule, body) for body in bodies]
        texts = [
            [body[start:end] for start, end in found]
            for body, found in zip(bodies, spans, strict=True)
        ]
        if texts[0] != texts[1]:
            result.append(number)
        bodies = [
            _replaced(body, found, rule.replace) for body, found in zip(bodies, spans, strict=True)
        ]
    return result


@dataclass(frozen=True, slots=True)
class Part:
    """A part of the comparison key and the part of the line that it stands for."""

    key: range
    line: range
    is_placeholder: bool
    """The text in the key is not from the line. Otherwise both ranges have the same length."""


def parts_between(parts: Sequence[Part], start: int, stop: int) -> Iterator[Part]:
    """Yield what lies between two positions of the key. Placeholders stand for all their text."""
    at = bisect_right(parts, start, key=lambda part: part.key.stop)
    while at < len(parts) and parts[at].key.start < stop:
        part = parts[at]
        inside = range(max(start, part.key.start), min(stop, part.key.stop))
        line = part.line
        if not part.is_placeholder:
            offset = line.start - part.key.start
            line = range(inside.start + offset, inside.stop + offset)
        yield Part(inside, line, part.is_placeholder)
        at += 1


def key_parts(profile: Profile, raw: bytes) -> list[Part]:
    """Return the parts of the comparison key, in order and without gaps between them in the key.

    What the profile ignores in the line belongs to a placeholder or to no part.
    """
    body, ending = _split_ending(decode(raw))
    size = len(body) + len(ending)
    parts = [Part(range(size), range(size), False)] if size else []
    for rule in profile.rules:
        spans = _spans(rule, body)
        found: list[Part] = []
        position = 0
        for start, stop in spans:
            found += parts_between(parts, position, start)
            hidden = list(parts_between(parts, start, stop))
            line = range(hidden[0].line.start, hidden[-1].line.stop)
            found.append(Part(range(len(rule.replace)), line, True))
            position = stop
        found += parts_between(parts, position, size)
        ends = itertools.accumulate((len(part.key) for part in found), initial=0)
        parts = [
            Part(range(start, start + len(part.key)), part.line, part.is_placeholder)
            for start, part in zip(ends, found, strict=False)
            if part.key
        ]
        body = _replaced(body, spans, rule.replace)
        size = len(body) + len(ending)
    return parts


def _prefix_share(profile: Profile, source: Source) -> float:
    """Return the share of lines that start with one of the prefixes; 1 for an empty file."""
    prefixes = [rule.pattern for rule in profile.rules if rule.kind is RuleKind.PREFIX]
    matching = sum(any(p.match(text) for p in prefixes) for text in map(decode, source.lines))
    return matching / len(source.lines) if source.lines else 1.0


def choose(profiles: Iterable[Profile], sources: Sequence[Source]) -> Profile:
    """Return the profile whose prefix fits all files best, or the profile "none"."""
    best, best_share = NONE, 0.0
    if any(source.lines for source in sources):
        for profile in profiles:
            share = min(_prefix_share(profile, source) for source in sources)
            if share >= AUTO_SHARE and share > best_share:
                best, best_share = profile, share
    return best


# --- Loading profiles ----------------------------------------------------------------------------


def _is_number(value: object) -> TypeGuard[float]:
    # bool is a subclass of int, but true is no sensible similarity.
    return isinstance(value, int | float) and not isinstance(value, bool)


def _table(value: object, where: str, allowed: set[str]) -> dict[str, object]:
    if not isinstance(value, dict):
        raise InputError(f"{where}: must be a table")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise InputError(f"{where}: unknown setting {unknown[0]!r}")
    return value


def _string(table: dict[str, object], name: str, where: str) -> str:
    value = table.get(name)
    if not isinstance(value, str):
        raise InputError(f"{where}: {name!r} must be given as a string")
    return value


def _rule(value: object, kind: RuleKind, position: int, where: str) -> Rule:
    where = f"{where}: {kind.value} rule {position}"
    settings = {"id", "pattern"} | ({"replace"} if kind is RuleKind.MASK else set())
    table = _table(value, where, settings)
    rule_id = _string(table, "id", where)
    where = f"{where} ({rule_id!r})"
    text = _string(table, "pattern", where)
    try:
        with warnings.catch_warnings():
            # Python warns about patterns such as [[:digit:]], which it does not know. The filter
            # also applies to other threads, so it must not catch any other kind of warning.
            warnings.simplefilter("error", FutureWarning)
            pattern = re.compile(text)
    except (re.error, ValueError, OverflowError, RecursionError, FutureWarning) as error:
        raise InputError(f"{where}: invalid pattern: {error}") from error
    if pattern.search("") is not None:
        raise InputError(f"{where}: the pattern also matches nothing at all")
    if kind is RuleKind.PREFIX and HIDE in pattern.groupindex:
        raise InputError(f"{where}: only a mask can have a group named {HIDE!r}")
    replace = _string(table, "replace", where) if kind is RuleKind.MASK else ""
    return Rule(rule_id, kind, pattern, replace)


def _rules(document: dict[str, object], kind: RuleKind, where: str) -> list[Rule]:
    values = document.get(kind.value, [])
    if not isinstance(values, list):
        raise InputError(f"{where}: write each {kind.value} rule as [[{kind.value}]]")
    return [_rule(value, kind, position, where) for position, value in enumerate(values, start=1)]


def parse_profile(text: str, file: str) -> Profile:
    where = f"profile {file}"
    try:
        document: dict[str, object] = tomllib.loads(text)
    except (ValueError, RecursionError) as error:
        # Not only TOMLDecodeError: numbers with thousands of digits give a plain ValueError.
        raise InputError(f"{where}: {error}") from error
    _table(document, where, {"name", "prefix", "mask", "match"})
    rules = _rules(document, RuleKind.PREFIX, where) + _rules(document, RuleKind.MASK, where)
    ids = [rule.id for rule in rules]
    for rule_id in ids:
        if ids.count(rule_id) > 1:
            raise InputError(f"{where}: the rule id {rule_id!r} is used more than once")
    match = _table(document.get("match", {}), f"{where}: match", {"similarity", "min_chars"})
    similarity = match.get("similarity", NONE.similarity)
    if not _is_number(similarity) or not 0 < similarity <= 1:
        raise InputError(f"{where}: match: 'similarity' must be a number above 0 and at most 1")
    min_chars = match.get("min_chars", NONE.min_chars)
    if not isinstance(min_chars, int) or isinstance(min_chars, bool) or not 1 <= min_chars <= 1000:
        raise InputError(f"{where}: match: 'min_chars' must be a whole number from 1 to 1000")
    return Profile(_string(document, "name", where), tuple(rules), float(similarity), min_chars)


def _built_in(name: str) -> Profile:
    file = resources.files("oddline") / "profiles" / f"{name}.toml"
    return parse_profile(file.read_text("utf-8"), f"{name} (built in)")


def _user_profiles() -> list[Profile]:
    try:
        config = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
        paths = sorted(Path(config, "oddline", "profiles").iterdir())
    except (FileNotFoundError, RuntimeError):
        return []  # There is no such directory, or not even a home directory.
    except OSError as error:
        raise InputError(f"cannot list the profiles: {error}") from error
    result: list[Profile] = []
    for path in paths:
        if path.suffix != ".toml":
            continue
        try:
            text = path.read_text("utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise InputError(f"profile {path}: {error}") from error
        profile = parse_profile(text, str(path))
        if profile.name in {AUTO, *BUILT_IN, *(other.name for other in result)}:
            raise InputError(f"profile {path}: the name {profile.name!r} is already taken")
        result.append(profile)
    return result


def select(name: str, sources: Sequence[Source]) -> Profile:
    """Return the profile with this name; "auto" picks one that fits the files."""
    # Built-in profiles stay usable when one of the user's own files is broken.
    if name in BUILT_IN:
        return _built_in(name)
    own = _user_profiles()
    if name == AUTO:
        # The user's own profiles come first, so they win when both fit equally well.
        return choose([*own, *map(_built_in, BUILT_IN)], sources)
    for profile in own:
        if profile.name == name:
            return profile
    known = ", ".join([AUTO, *BUILT_IN, *(profile.name for profile in own)])
    raise InputError(f"unknown profile {name!r}; available: {known}")
