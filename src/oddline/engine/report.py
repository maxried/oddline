"""Comparison as JSON. The same input and options always give the same bytes."""

import base64
import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from typing import TypeAlias

from oddline import __version__
from oddline.engine.diff import blocks, rule_counts
from oddline.engine.model import Block, Comparison, Entry, TextFile
from oddline.engine.optimal import ABSENT

Json: TypeAlias = "str | int | float | bool | Sequence[Json] | Mapping[str, Json] | None"


def _text(raw: bytes, name: str, name_if_base64: str) -> dict[str, Json]:
    try:
        return {name: raw.decode("utf-8")}
    except UnicodeDecodeError:
        return {name_if_base64: base64.b64encode(raw).decode("ascii")}


def _file(file: TextFile) -> Json:
    content = file.content
    return {
        **_text(os.fsencode(file.name), "name", "name_base64"),
        "size": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
    }


def _entry(comparison: Comparison, entry: Entry) -> Json:
    lines: list[Json] = []
    for file, slot in enumerate(entry.slots):
        if slot is None:
            lines.append(None)
        else:
            content = _text(comparison.line(file, slot).raw, "text", "base64")
            lines.append({"number": slot.number, "in_order": slot.in_order, **content})
    statuses = [
        None if file == comparison.reference else comparison.status(entry, file)
        for file in range(len(entry.slots))
    ]
    return {"status": [status and status.value for status in statuses], "lines": lines}


def _profile(comparison: Comparison) -> Json:
    profile = comparison.profile
    counts = [
        None if file == comparison.reference else rule_counts(comparison, file)
        for file in range(len(comparison.files))
    ]
    return {
        "name": profile.name,
        "similarity": profile.similarity,
        "min_chars": profile.min_chars,
        "rules": [
            {
                "id": rule.id,
                "kind": rule.kind.value,
                "pattern": rule.pattern.pattern,
                "replace": rule.replace,
                "pairs_with_different_text": [count and count[number] for count in counts],
            }
            for number, rule in enumerate(profile.rules)
        ],
    }


def _alignment(comparison: Comparison) -> Json:
    quality = comparison.quality
    result: dict[str, Json] = {
        "value": None if quality is None else quality.value,
        "upper_bound": None if quality is None else quality.bound,
        "quality": None if quality is None else quality.describe(),
        "moved_lines_count": False,
    }
    ranking = comparison.ranking
    if ranking is None:
        return result
    best = ranking.alignments[0].value
    return {
        **result,
        "ranking_is_complete": ranking.is_complete,
        "ranking": [
            {
                "value": alignment.value,
                "below_best": best - alignment.value,
                "blocks": alignment.blocks,
                "lines": [
                    [None if line == ABSENT else line + 1 for line in column]
                    for column in alignment.columns
                ],
            }
            for alignment in ranking.alignments
        ],
        "ambiguous": None
        if ranking.ambiguous is None
        else [
            {"files": [file, other], "lines": [line + 1, other_line + 1]}
            for file, line, other, other_line in sorted(ranking.ambiguous)
        ],
    }


def _search(comparison: Comparison) -> Json:
    """Return what was asked for on the command line, without which nobody can repeat a search."""
    if (ranking := comparison.ranking) is None:
        return None
    limits = ranking.limits
    return {
        "rank": ranking.count,
        "time_limit": limits.seconds,
        "memory_limit": limits.megabytes,
    }


def _block(block: Block) -> Json:
    """For an empty range, "start" is the number of the line in front of which it lies."""
    return [{"start": lines.start + 1, "count": len(lines)} for lines in block.ranges]


def _dump(value: Json) -> str:
    # Escaping everything outside ASCII also keeps control characters away from a terminal.
    return json.dumps(value, ensure_ascii=True)


def to_json(comparison: Comparison) -> str:
    """Return the document with one entry per line, so that grep and diff work on it.

    Merge blocks only exist for two files.
    """
    document: dict[str, Json] = {
        "tool": {"name": "oddline", "version": __version__},
        "files": [_file(file) for file in comparison.files],
        "profile": _profile(comparison),
        "reference": comparison.reference,
        "different": comparison.is_different(),
        "lines_with_limited_search": comparison.limited,
        "search_for_best_alignment": _search(comparison),
        "alignment": _alignment(comparison),
        "entries": [_entry(comparison, entry) for entry in comparison.entries],
    }
    if len(comparison.files) == 2:
        left, right = ([line.raw for line in file.lines] for file in comparison.files)
        document["merge_blocks"] = [_block(block) for block in blocks(left, right)]
    members = []
    for name, value in document.items():
        if isinstance(value, list) and value:
            text = "[\n  " + ",\n  ".join(map(_dump, value)) + "\n ]"
        else:
            text = _dump(value)
        members.append(f" {_dump(name)}: {text}")
    return "{\n" + ",\n".join(members) + "\n}\n"
