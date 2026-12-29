"""What the JSON output promises, checked without any code of the program."""

import base64
import hashlib
import itertools
import json
from collections.abc import Mapping, Sequence
from typing import NotRequired, TypedDict


class JsonLine(TypedDict):
    number: int
    in_order: bool
    text: NotRequired[str]
    base64: NotRequired[str]


class JsonEntry(TypedDict):
    status: list[str | None]
    lines: list[JsonLine | None]


def split(content: bytes) -> list[bytes]:
    lines = [part + b"\n" for part in content.split(b"\n")]
    lines[-1] = lines[-1][:-1]
    return lines if lines[-1] else lines[:-1]


def raw(line: JsonLine) -> bytes:
    return line["text"].encode() if "text" in line else base64.b64decode(line["base64"])


def assert_blocks_are_right(
    blocks: Sequence[Sequence[Mapping[str, int]]], left: list[bytes], right: list[bytes]
) -> None:
    """Taking all blocks turns left into right, and neighbors are separated by an equal line."""
    result = list(left)
    for old, new in reversed(blocks):
        assert old["count"] or new["count"]
        taken = right[new["start"] - 1 : new["start"] - 1 + new["count"]]
        assert len(taken) == new["count"]
        result[old["start"] - 1 : old["start"] - 1 + old["count"]] = taken
    assert result == right
    for before, after in itertools.pairwise(blocks):
        gaps = {after[f]["start"] - before[f]["start"] - before[f]["count"] for f in range(2)}
        assert len(gaps) == 1
        assert min(gaps) >= 1


def assert_entries_are_right(
    entries: Sequence[JsonEntry], left: list[bytes], right: list[bytes]
) -> list[str]:
    """Check that every line is there once, in order and with its status; return the statuses."""
    for file, content in enumerate((left, right)):
        lines = [line for entry in entries if (line := entry["lines"][file])]
        by_number = {line["number"]: raw(line) for line in lines}
        assert len(by_number) == len(lines)
        assert [by_number[number] for number in sorted(by_number)] == content
        assert sorted(by_number) == list(range(1, len(content) + 1))
        # Moved lines of the right file are listed at the place of the left one.
        ascending = [line["number"] for line in lines if line["in_order"] or file == 0]
        assert ascending == sorted(ascending)
    statuses: list[str] = []
    for entry in entries:
        old, new = entry["lines"]
        reference, status = entry["status"]
        assert reference is None
        assert status is not None
        if old and new:
            assert old["in_order"] is new["in_order"]
            # Which of two statuses is right depends on the key, that is on the profile.
            match raw(old) == raw(new), old["in_order"]:
                case True, True:
                    assert status == "equal"
                case True, False:
                    assert status == "moved"
                case False, True:
                    assert status in {"masked", "changed"}
                case _:
                    assert status in {"moved", "moved_changed"}
        else:
            line = old or new
            assert line
            assert line["in_order"] is True
            assert status == ("removed" if old else "added")
        statuses.append(status)
    return statuses


def assert_document_is_right(text: str, left: bytes, right: bytes, version: str) -> None:
    assert text.isascii()
    assert not any(character < " " and character != "\n" for character in text)
    document = json.loads(text)
    assert document["tool"] == {"name": "oddline", "version": version}
    assert document["reference"] == 0
    for described, content in zip(document["files"], (left, right), strict=True):
        assert described["size"] == len(content)
        assert described["sha256"] == hashlib.sha256(content).hexdigest()
    lines = split(left), split(right)
    assert_blocks_are_right(document["merge_blocks"], *lines)
    statuses = assert_entries_are_right(document["entries"], *lines)
    assert document["different"] is any(s not in {"equal", "masked"} for s in statuses)
    if "masked" in statuses:
        assert document["profile"]["rules"]
        return
    assert document["different"] is (left != right)
    # Without masks the equal lines are those that lie between the merge blocks.
    in_blocks = sum(part["count"] for block in document["merge_blocks"] for part in block)
    assert in_blocks == len(lines[0]) + len(lines[1]) - 2 * statuses.count("equal")
    if not document["profile"]["rules"]:
        for file in range(2):
            changed = {
                block[file]["start"] + n
                for block in document["merge_blocks"]
                for n in range(block[file]["count"])
            }
            equal = {
                e["lines"][file]["number"] for e in document["entries"] if "equal" in e["status"]
            }
            assert equal == set(range(1, len(lines[file]) + 1)) - changed
