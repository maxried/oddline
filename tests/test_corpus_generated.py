"""The generator is deterministic and its answers are right.

The checksums only prove that nothing changed. So every kind of answer is recomputed here from the
files alone, with the patterns and thresholds of the brief written down a second time.
"""

import itertools
import json
import re
import subprocess
import tempfile
from collections import Counter
from collections.abc import Callable, Iterator
from functools import cache
from pathlib import Path
from typing import get_args

import pytest
from rapidfuzz.distance import Indel

from corpus.tools import generate
from corpus.tools.generate import CompareCase, MergeCase, TruthEntry

PATTERNS = {
    "kernel-timestamp": r"^(?:<\d+>)?\[\s*\d+\.\d+\](?:\[\s*[TC]\d+\])?\s?",
    "syslog-timestamp": r"^Dec 23 \d\d:\d\d:\d\d ",
    "cpu-mhz": r"\d+\.\d+(?= MHz)",
}


def compare_cases() -> list[CompareCase]:
    return cases_of(generate.DEFAULT_SEED)


@cache
def retimed_cases() -> list[CompareCase]:
    return generate.retimed_cases(generate.DEFAULT_SEED)


@cache
def merge_cases() -> list[MergeCase]:
    return generate.merge_cases(generate.DEFAULT_SEED)


@cache
def cases_of(seed: int) -> list[CompareCase]:
    return generate.compare_cases(seed)


SEVERAL_SEEDS = pytest.mark.parametrize("seed", [generate.DEFAULT_SEED, 1, 2, 3, 4, 5])


def lines_of(case: CompareCase) -> list[list[str]]:
    """Return the lines including their endings, which are part of what is compared."""
    return [re.findall(r"[^\n]*\n|[^\n]+", content.decode()) for content in case.files]


def key(line: str) -> str:
    for rule, pattern in PATTERNS.items():
        line = re.sub(pattern, "<N>" if rule == "cpu-mhz" else "", line)
    return line


def is_short(text: str) -> bool:
    return sum(not character.isspace() for character in text) < 4


def pairs(case: CompareCase) -> Iterator[tuple[int, int, TruthEntry, str | None, str | None]]:
    """Yield every entry once per pair of files with the two keys, None where there is no line."""
    keys = [[key(line) for line in lines] for lines in lines_of(case)]
    for f, g in itertools.combinations(range(len(case.files)), 2):
        for entry in case.truth:
            a, b = entry.lines[f], entry.lines[g]
            yield f, g, entry, keys[f][a - 1] if a else None, keys[g][b - 1] if b else None


def test_same_seed_gives_the_recorded_bytes() -> None:
    recorded = (generate.GENERATED / "MANIFEST").read_text("utf-8")
    assert generate.manifest(generate.case_files(generate.DEFAULT_SEED)) == recorded


def test_files_are_written_completely(tmp_path: Path) -> None:
    files = {"a/0": b"one\n", "a/truth.json": b"[]\n", "special/0": b""}
    generate.write(files, tmp_path)
    found = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert {str(path.relative_to(tmp_path)): path.read_bytes() for path in found} == files


def test_files_say_the_same_as_the_cases() -> None:
    """All other tests look at the cases in memory."""
    files = generate.case_files(generate.DEFAULT_SEED)
    for case in [*compare_cases(), *retimed_cases()]:
        for number, content in enumerate(case.files):
            assert files.pop(f"{case.name}/{number}") == content
        truth = json.loads(files.pop(f"{case.name}/truth.json"))
        assert [tuple(entry["lines"]) for entry in truth] == [e.lines for e in case.truth]
        assert [tuple(entry["edits"]) for entry in truth] == [e.edits for e in case.truth]
        rule_text = [{r: tuple(t) for r, t in entry["rule_text"].items()} for entry in truth]
        assert rule_text == [entry.rule_text for entry in case.truth]
    for merge in merge_cases():
        for part, content in (
            ("base", merge.base),
            ("target", merge.target),
            ("source", merge.source),
            ("merged", merge.merged),
        ):
            assert files.pop(f"{merge.name}/{part}") == content
        conflicts = json.loads(files.pop(f"{merge.name}/conflicts.json"))
        assert tuple(map(tuple, conflicts)) == merge.conflicts
    for name, contents in generate.special_files().items():
        for number, content in enumerate(contents):
            assert files.pop(f"special-{name}/{number}") == content
    assert not files


def test_other_seed_gives_other_cases() -> None:
    for make in (generate.compare_cases, generate.retimed_cases, generate.merge_cases):
        assert not any(one == two for one, two in zip(make(1), make(2), strict=True))


def test_number_of_cases() -> None:
    sizes = Counter(len(case.files) for case in compare_cases())
    assert sizes[2] == 100
    assert sizes[3] + sizes[4] + sizes[5] == 100
    assert min(sizes[3], sizes[4], sizes[5]) >= 30
    assert len(merge_cases()) == 100


def test_every_line_has_exactly_one_place_in_the_truth() -> None:
    for case in [*compare_cases(), *retimed_cases()]:
        for number, lines in enumerate(lines_of(case)):
            places = sorted(entry.lines[number] or 0 for entry in case.truth)
            assert [place for place in places if place] == list(range(1, len(lines) + 1))


@SEVERAL_SEEDS
def test_edits_describe_the_lines(seed: int) -> None:
    for case in cases_of(seed):
        for entry in case.truth:
            assert [edit == "absent" for edit in entry.edits] == [n is None for n in entry.lines]
            # The first of two files is the original, which cannot differ from itself.
            assert len(case.files) > 2 or entry.edits[0] in {"same", "absent"}
        for f, g, entry, left, right in pairs(case):
            if left is None or right is None:
                continue
            if {entry.edits[f], entry.edits[g]} & {"changed", "moved_changed"}:
                assert left != right
                assert Indel.normalized_similarity(left, right) >= 0.80
            else:
                assert left == right


@SEVERAL_SEEDS
def test_every_edit_occurs_often(seed: int) -> None:
    for is_pair, minimum in ((True, 20), (False, 50)):
        cases = [case for case in cases_of(seed) if (len(case.files) == 2) == is_pair]
        seen = Counter(edit for case in cases for entry in case.truth for edit in entry.edits)
        # A line can also be absent because another version has it in addition.
        seen["absent"] = sum(
            "absent" in entry.edits and not {"inserted", "duplicate"} & set(entry.edits)
            for case in cases
            for entry in case.truth
        )
        assert set(seen) == set(get_args(generate.Edit))
        assert min(seen.values()) >= minimum, seen


def test_lines_with_values_that_a_profile_ignores_are_not_edited() -> None:
    """Otherwise a line that counts as changed could look equal to a program with a profile."""
    ignored = re.compile(r"\d MHz|using sched offset of \d|Marking stable \(|audit\(\d")
    seen = 0
    for case in compare_cases():
        for file, lines in enumerate(lines_of(case)):
            for entry in case.truth:
                if entry.lines[file] and ignored.search(lines[(entry.lines[file] or 0) - 1]):
                    assert entry.edits[file] in {"same", "moved", "duplicate"}
                    seen += 1
    assert seen >= 100


def similarity(left: str, right: str) -> float:
    return Indel.normalized_similarity(left, right)


@SEVERAL_SEEDS
def test_every_line_has_one_certain_partner(seed: int) -> None:
    """Whatever a program does first, no two lines may look like a pair that is not recorded.

    Lines with an equal counterpart are out of the question. Two others may only be similar if both
    have a clearly more similar partner at the corresponding place.
    """
    for case in cases_of(seed):
        for (f, g), members in itertools.groupby(pairs(case), key=lambda item: item[:2]):
            lefts: list[tuple[int, str, float]] = []
            rights: list[tuple[int, str, float]] = []
            for number, (_, _, entry, left, right) in enumerate(members):
                if left == right:
                    continue
                own = similarity(left, right) if left is not None and right is not None else 0
                if {entry.edits[f], entry.edits[g]} & {"moved", "moved_changed"}:
                    own = 0
                if left is not None:
                    lefts.append((number, left, own))
                if right is not None:
                    rights.append((number, right, own))
            for (n, left, own), (m, right, other) in itertools.product(lefts, rights):
                assert n == m or similarity(left, right) < max(0.80, min(own, other) - 0.01)


@SEVERAL_SEEDS
def test_inserted_lines_resemble_no_line_of_another_file(seed: int) -> None:
    for case in cases_of(seed):
        keys = [[key(line) for line in lines] for lines in lines_of(case)]
        for f, g in itertools.permutations(range(len(case.files)), 2):
            for entry in case.truth:
                if entry.edits[f] == "inserted" and entry.edits[g] == "absent":
                    text = keys[f][(entry.lines[f] or 0) - 1]
                    assert all(similarity(text, other) < 0.80 for other in keys[g])


@SEVERAL_SEEDS
def test_only_lines_marked_as_moved_have_moved(seed: int) -> None:
    """Compare the order in each file with the base text, whose order the truth has.

    A moved line crosses more unchanged lines than there are moved ones, so the label is certain.
    """
    up = down = 0
    for case in cases_of(seed):
        for file, lines in enumerate(lines_of(case)):
            order = [(rank, e.lines[file] or 0, e.edits[file]) for rank, e in enumerate(case.truth)]
            kept = [number for _, number, edit in order if edit in {"same", "changed"}]
            assert kept == sorted(kept)
            same = [(rank, number) for rank, number, edit in order if edit == "same"]
            moved = [(r, n) for r, n, edit in order if edit in {"moved", "moved_changed"}]
            for rank, number in moved:
                assert not is_short(key(lines[number - 1]))
                assert sum((r < rank) != (n < number) for r, n in same) > len(moved)
                before = sum(r < rank for r, _ in same)
                up += sum(n < number for _, n in same) < before
                down += sum(n < number for _, n in same) > before
    assert min(up, down) >= 200


@SEVERAL_SEEDS
def test_identical_lines_keep_their_order(seed: int) -> None:
    """Equal lines are paired one after the other, so recorded pairs of them must not cross."""
    for case in cases_of(seed):
        texts: dict[tuple[int, int, str], list[tuple[int, int]]] = {}
        for f, g, entry, left, right in pairs(case):
            if left is not None and left == right:
                numbers = (entry.lines[f] or 0, entry.lines[g] or 0)
                texts.setdefault((f, g, left), []).append(numbers)
        for same in texts.values():
            assert [right for _, right in sorted(same)] == sorted(right for _, right in same)


def test_duplicates_follow_their_original_and_inserted_lines_are_new() -> None:
    for case in compare_cases():
        for file, lines in enumerate(lines_of(case)):
            keys = [key(line) for line in lines]
            for entry in case.truth:
                number = entry.lines[file] or 0
                if entry.edits[file] == "duplicate":
                    assert keys[number - 1] in keys[: number - 1]
                if entry.edits[file] == "inserted":
                    assert keys.count(keys[number - 1]) == 1


def test_all_kinds_of_cases_occur() -> None:
    cases = compare_cases()
    for is_pair in (True, False):
        members = [case for case in cases if (len(case.files) == 2) == is_pair]
        assert sum(not case.files[0].endswith(b"\n") for case in members) >= 5
    for family in get_args(generate.Family):
        for is_pair in (True, False):
            members = [c for c in cases if c.family == family and (len(c.files) == 2) == is_pair]
            assert len(members) >= 20
            edits = Counter(edit for c in members for entry in c.truth for edit in entry.edits)
            assert min(edits["moved"], edits["changed"]) >= 50
    # Lines that only one of many files has, and lines that some have in common
    in_one = in_some = 0
    for case in cases:
        if len(case.files) > 2:
            for entry in case.truth:
                in_one += entry.edits.count("inserted") == 1
                in_some += 1 < entry.edits.count("inserted") < len(case.files)
    assert in_one >= 200
    assert in_some >= 50


def test_templated_cases_have_many_similar_lines() -> None:
    for case in compare_cases():
        if case.family == "templated":
            lines = lines_of(case)[0]
            alike = sum(
                any(n != m and similarity(line, other) >= 0.80 for m, other in enumerate(lines))
                for n, line in enumerate(lines)
            )
            assert alike >= len(lines) / 2


def assert_only_ignored_text_differs(case: CompareCase) -> None:
    first, second = lines_of(case)
    assert [key(line) for line in first] == [key(line) for line in second]
    assert [entry.lines for entry in case.truth] == [(n, n) for n in range(1, len(first) + 1)]
    assert {edit for entry in case.truth for edit in entry.edits} == {"same"}


def different_texts(case: CompareCase) -> Counter[str]:
    """Count per rule the entries in which the text that it matches differs."""
    return Counter(
        rule
        for entry in case.truth
        for rule, texts in entry.rule_text.items()
        if len({text for text in texts if text is not None}) > 1
    )


def test_retimed_cases_differ_only_in_what_the_rules_match() -> None:
    assert len(retimed_cases()) == 20
    for case in retimed_cases():
        assert_only_ignored_text_differs(case)
        found = different_texts(case)
        assert found["kernel-timestamp"] + found["syslog-timestamp"] > len(case.truth) / 4
        assert found["cpu-mhz"] > 0


def test_ignored_text_differs_in_kernel_cases() -> None:
    """Not in every line, because a journal only shows whole seconds."""
    for case in compare_cases():
        found = different_texts(case)
        if case.family == "kernel":
            assert found["kernel-timestamp"] + found["syslog-timestamp"] > len(case.truth) / 4
            assert found["cpu-mhz"] > 0
        else:
            assert not found


def test_rule_text_is_what_the_rules_match() -> None:
    seen: Counter[str] = Counter()
    for case in [*compare_cases(), *retimed_cases()]:
        lines = lines_of(case)
        assert all(entry.rule_text.keys() <= PATTERNS.keys() for entry in case.truth)
        for entry, (rule, pattern) in itertools.product(case.truth, PATTERNS.items()):
            expected = []
            for file, number in enumerate(entry.lines):
                match = re.search(pattern, lines[file][number - 1]) if number else None
                expected.append(match.group() if match else None)
            assert list(entry.rule_text.get(rule, [None] * len(lines))) == expected
            seen[rule] += any(expected)
    assert min(seen[rule] for rule in PATTERNS) >= 20


def test_all_log_styles_occur() -> None:
    for cases in (compare_cases(), retimed_cases()):
        for start in (b"[  ", b"<6>[  ", b"Dec 23 "):
            assert sum(case.files[0].startswith(start) for case in cases) >= 5


def merge_file(case: MergeCase, option: str) -> bytes:
    with tempfile.TemporaryDirectory() as directory:
        contents = {"target": case.target, "base": case.base, "source": case.source}
        for name, content in contents.items():
            Path(directory, name).write_bytes(content)
        # The working directory keeps Git from looking for a repository.
        return subprocess.run(
            ["git", "merge-file", "-p", "--diff3", option, *contents],
            cwd=directory,
            capture_output=True,
            check=False,
        ).stdout


@pytest.mark.parametrize("case", merge_cases(), ids=lambda case: case.name)
def test_merge_answers_agree_with_git(case: MergeCase) -> None:
    """Preferring our side gives the expected result, and the conflicts have the same base lines."""
    assert merge_file(case, "--ours") == case.merged
    conflict = re.compile(rb"^\|{7} base\n(.*?)^={7}\n", re.MULTILINE | re.DOTALL)
    lines = case.base.splitlines(keepends=True)
    assert conflict.findall(merge_file(case, "-q")) == [
        b"".join(lines[start:end]) for start, end in case.conflicts
    ]
    assert all(0 < start <= end < len(lines) for start, end in case.conflicts)


def between_common_lines(case: MergeCase) -> Iterator[tuple[int, list[tuple[bytes, ...]]]]:
    """Yield base, target, source and merged text between lines that all of them contain.

    The number says after how many lines of the base the text starts. All lines are unique.
    """
    contents = (case.base, case.target, case.source, case.merged)
    files = [content.splitlines() for content in contents]
    common = set[bytes](files[0]).intersection(*files)
    starts = [0] * len(files)
    for anchor in [line for line in files[0] if line in common]:
        ends = [lines.index(anchor) for lines in files]
        texts = [tuple(lines[a:b]) for lines, a, b in zip(files, starts, ends, strict=True)]
        yield starts[0], texts
        starts = [end + 1 for end in ends]
    assert starts == [len(lines) for lines in files]


def test_changes_on_one_side_occur_and_are_merged() -> None:
    """The two basic rules: keep what only the target changed, take what only the source changed."""
    seen: Counter[tuple[str, str]] = Counter()
    for case in merge_cases():
        for _, (base, target, source, merged) in between_common_lines(case):
            if (target == base) == (source == base):
                continue
            side, new = ("source", source) if target == base else ("target", target)
            assert merged == new
            seen[side, "inserted" if not base else "replaced" if new else "deleted"] += 1
    assert len(seen) == 6
    assert min(seen.values()) >= 5, seen


@SEVERAL_SEEDS
def test_conflicts_are_where_both_sides_differ(seed: int) -> None:
    """Git only says which lines are in conflict, which does not place a conflict of insertions."""
    for case in generate.merge_cases(seed):
        assert list(case.conflicts) == [
            (start, start + len(base))
            for start, (base, target, source, _) in between_common_lines(case)
            if base != target != source != base
        ]


def test_adjacent_changes_occur_in_both_directions() -> None:
    """Either side can change the first part; what follows directly belongs to the other side."""
    target_first = source_first = 0
    for case in merge_cases():
        base, target, source = (
            content.splitlines() for content in (case.base, case.target, case.source)
        )
        for start, end in case.conflicts:
            old = base[start:end]
            if len(old) > 1:
                target_first += old[-1] in target and old[0] in source and old[0] not in target
                source_first += old[-1] in source and old[0] in target and old[0] not in source
    assert min(target_first, source_first) >= 10


def test_conflicts_about_the_same_lines_occur() -> None:
    replaced = inserted = 0
    for case in merge_cases():
        base, target, source = (
            content.splitlines() for content in (case.base, case.target, case.source)
        )
        for start, end in case.conflicts:
            is_gone = not {*base[start:end]} & {*target, *source}
            replaced += start < end and is_gone
            inserted += start == end
    assert min(replaced, inserted) >= 10


def test_same_change_on_both_sides_occurs_and_is_no_conflict() -> None:
    found = 0
    for case in merge_cases():
        base, target, source = (
            content.splitlines() for content in (case.base, case.target, case.source)
        )
        both = [line for line in target if line in source and line not in base]
        found += bool(both)
        assert set(both) <= set(case.merged.splitlines())
    assert found >= 20


def is_utf_8(content: bytes) -> bool:
    try:
        content.decode()
    except UnicodeDecodeError:
        return False
    return True


def has_long_line(content: bytes) -> bool:
    return max(map(len, content.split(b"\n"))) > 100_000


Check = Callable[[bytes], bool]

SPECIAL: dict[str, tuple[Check, Check]] = {
    "empty-both": (lambda c: c == b"", lambda c: c == b""),
    "empty-one": (lambda c: c == b"", lambda c: c != b""),
    "single-newline": (lambda c: c == b"\n", lambda c: c == b"\n\n"),
    "crlf-versus-lf": (
        lambda c: b"\r" not in c,
        lambda c: c.count(b"\n") == c.count(b"\r\n") > 0,
    ),
    "mixed-line-endings": (
        lambda c: c.count(b"\n") > c.count(b"\r\n") > 0,
        lambda c: c.count(b"\r") > c.count(b"\r\n") and b"\n" in c,
    ),
    "missing-final-newline": (lambda c: c.endswith(b"\n"), lambda c: not c.endswith(b"\n")),
    "missing-final-newline-both": (lambda c: not c.endswith(b"\n"),) * 2,
    "invalid-utf-8": (lambda c: not is_utf_8(c),) * 2,
    "long-lines": (has_long_line, has_long_line),
    "many-duplicates": (lambda c: c.count(b"same\n") >= 200 and c.count(b"\n\n") >= 100,) * 2,
    "control-characters": (lambda c: set(range(1, 32)) <= set(c),) * 2,
    "escape-sequences": (lambda c: b"\x1b[3" in c and b"\x1b]0;" in c,) * 2,
    "unicode-separators": (lambda c: "\x85" in c.decode() and "\u2028" in c.decode(),) * 2,
    "wide-and-invisible": (
        lambda c: all(character in c.decode() for character in "日\u202e\u200b\u200d\u0301"),
        lambda c: "日" in c.decode(),
    ),
    "tabs": (lambda c: b"\t" in c,) * 2,
}


def test_special_inputs_have_the_property_in_their_name() -> None:
    files = generate.special_files()
    assert set(files) == set(SPECIAL)
    for name, checks in SPECIAL.items():
        for content, check in zip(files[name], checks, strict=True):
            assert check(content), name
        assert (files[name][0] == files[name][1]) == (name == "empty-both")
