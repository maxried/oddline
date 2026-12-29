"""Texts about a comparison that are the same in every user interface."""

from collections.abc import Iterable, Sequence

from oddline.engine.merge import Choice
from oddline.engine.model import Status
from oddline.engine.save import Target
from oddline.viewmodel.merge import Merge
from oddline.viewmodel.ranking import quality_report
from oddline.viewmodel.table import SYMBOLS
from oddline.viewmodel.text import safe
from oddline.viewmodel.view import HiddenRows, View

ONE_SIGN = {**SYMBOLS, Status.EQUAL: "=", Status.MOVED_CHANGED: "⇅"}
"""With more than two files there is one column for the status of each."""
CHOICE_SIGNS = {Choice.TAKE: "t", Choice.KEEP: "k", Choice.UNDECIDED: "?"}
PRESET = "*"
"""Follows the sign of a decision that nobody has confirmed yet."""
LISTED = 8
"""Places of undecided groups that the summary names."""
USELESS_BASE = """\
The base is identical to the source.

So every difference counts as your own change and will be kept: this merge
takes nothing over. If the source is really newer than your file, the base
is probably wrong. A base is the OLD version of the package, the one that
your file was made from.
"""


def counted(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def labels(view: View) -> str:
    """Return one character per file that stands for it on the screen."""
    files = len(view.comparison.files)
    left, right = view.columns
    if files == 2:
        return "LR" if left < right else "RL"
    return "BTS" if left != view.comparison.reference else "123456789"[:files]


def compared_files(view: View) -> list[int]:
    """Return the files in the two columns that have a status, all but the reference."""
    return [file for file in view.columns if file != view.comparison.reference]


def current_files(view: View) -> tuple[int, ...]:
    """Return the files whose lines are shown in the full width: both columns and the base."""
    base = view.comparison.reference
    return view.columns if base in view.columns else (base, *view.columns)


def color_status(view: View, index: int, file: int) -> Status | None:
    """Return the status that gives a line its color.

    The reference has none of its own and takes the one of the file next to it.
    """
    return view.table.status(index, file if file in compared_files(view) else view.columns[1])


def hidden_notes(view: View, item: HiddenRows, file: int) -> Sequence[str]:
    """Say how many lines a filter hides here. The longest text comes first, as in empty_notes."""
    hidden = view.lines_in(item)
    if not any(hidden[other] for other in view.columns):
        return "··· lines of other files hidden", "···"
    return f"··· {counted(hidden[file], 'line')} hidden", f"··· {hidden[file]}", "···"


def empty_notes(view: View, index: int, file: int) -> Sequence[str]:
    """Say in a row without a line of this file where its line or the one next to it belongs.

    The longest text comes first. None of them may be cut, since a part of a number is a wrong one.
    """
    there = view.table.elsewhere(index, file)
    numbers = view.table.rows[index].numbers
    if there:
        # The place in the file of this column, seen from the line in the other column
        way = "from" if file == view.comparison.reference else "to"
        arrow = "↓" if there[1] else "↑"
        return f"{arrow} moved {way} line {there[0]}", f"{arrow} {there[0]}", arrow
    if file == view.columns[1] and numbers[view.columns[0]] is None:
        # Also the files that have the line at another place
        slots = view.table.rows[index].entry.slots
        having = [label for label, slot in zip(labels(view), slots, strict=True) if slot]
        return (f"{'only ' if len(having) == 1 else ''}in {', '.join(having)}",)
    return ()


def longest(texts: Iterable[str], width: int) -> str:
    """Return the first text that fits, because a number that is cut off would be a wrong one."""
    return next((text for text in texts if len(text) <= width), "")


def signs(view: View, index: int, merge: Merge | None) -> str:
    """Return the decision and the status of each file, as they stand between the columns."""
    block = merge.block_of_row[index] if merge else None
    decision = merge.decisions[block] if merge and block is not None else None
    result = (
        CHOICE_SIGNS[decision.choice] if decision else "?" if view.table.uncertain[index] else ""
    )
    if len(view.comparison.files) == 2:
        status = view.table.status(index, compared_files(view)[0])
        return result + (SYMBOLS[status] if status else "")
    if merge:
        result = result.ljust(1) + (PRESET if decision and decision.is_preset else " ")
    for file, number in enumerate(view.table.rows[index].numbers):
        status = view.table.status(index, file)
        if file == view.comparison.reference:
            result += "R" if number else " "
        else:
            result += ONE_SIGN[status] if status else " "
    return result


def status_counts(view: View, *, with_names: bool) -> list[str]:
    """Return the number of lines per status, one text for each or one for each side."""
    if len(compared := compared_files(view)) == 1:
        counts = view.table.counts[compared[0]]
        names = {s: f" {s.value.replace('_', '+')}" if with_names else "" for s in Status}
        return [f"{SYMBOLS[s] or '='} {counts[s]}{names[s]}" for s in Status]
    # In a three-way merge both files are compared with the base.
    return [
        f"{labels(view)[file]}: "
        + " ".join(f"{SYMBOLS[s] or '='} {n}" for s in Status if (n := view.table.counts[file][s]))
        for file in compared
    ]


def missing_counts(view: View) -> list[str]:
    """Return how many lines are hidden and for how many the search was limited."""
    result = ["hidden lines: " + " | ".join(str(view.hidden_lines[f]) for f in view.columns)]
    if view.comparison.limited:
        result.append(f"!! {view.comparison.limited} lines with limited search")
    return result


def row_texts(view: View, position: int) -> Sequence[str]:
    """Say where the cursor is, the longest text first."""
    row, rows = position + 1, len(view.visible)
    return [f"row {row} of {rows}", f"{row}/{rows}"] if rows else ["no lines"]


def filter_text(view: View) -> str:
    return f"FILTER {view.only.value} {labels(view)[view.columns[1]]}" if view.only else ""


def details(view: View) -> str:
    """Describe what the profile ignores and how often, and where the search was limited."""
    comparison = view.comparison
    lines = [f"Profile: {safe(comparison.profile.name)}", ""]
    for file, source in enumerate(comparison.files):
        lines.append(f"{safe(source.name)}: {len(source.lines)} lines")
        if file != comparison.reference:
            counts = zip(comparison.profile.rules, view.table.rule_counts[file], strict=True)
            for rule, count in counts:
                lines.append(f"  {count:>7} lines with an ignored difference: {safe(rule.id)}")
                lines.append(f"          {safe(rule.pattern.pattern)}")
    lines += [
        "",
        "A line can count for several rules. Changed and moved lines count as well.",
        "",
        "The search for similar lines was "
        + (f"cut short for {comparison.limited} lines." if comparison.limited else "complete."),
        "",
        *quality_report(comparison),
    ]
    return "\n".join(lines)


def decision_texts(merge: Merge, block: int | None, *, is_preview: bool) -> Sequence[str]:
    """Return the current group and the number of decisions, the longest text first."""
    count, presets = merge.count(), merge.count(presets=True)
    # What must not be missed comes first, because a narrow window cuts the end.
    here = " !! BASE = SOURCE " if merge.is_base_useless else " "
    if is_preview:
        here += "PREVIEW of the result   "
    elif block is not None and merge.origins:
        here += f"{merge.origins[block].value}   "
    names = [f"{count[choice]} {choice.value}" for choice in Choice]
    preset = [f" ({presets[choice]} preset)" if presets[choice] else "" for choice in Choice]
    short = [f"{CHOICE_SIGNS[choice]} {count[choice]}" for choice in Choice]
    return (
        f"{here}groups: " + "   ".join(map("".join, zip(names, preset, strict=True))),
        f"{here}groups: " + "   ".join(names),
        here.replace(" of the result", "").replace("   ", " ") + "  ".join(short),
    )


def summary(merge: Merge, target: Target, problem: str) -> str:
    """Return what the user has to know before the result is saved."""
    count, presets = merge.count(), merge.count(presets=True)
    # First what must not be missed in a small window
    lines = (
        [f"NOT SAVED: {safe(problem)}", "oddline has not written to the target.", ""]
        if problem
        else []
    )
    if target.links > 1:
        lines += [
            f"WARNING: the file has {counted(target.links - 1, 'other name')} (hard links).",
            "It is replaced by a new file, so the old content stays under the other names.",
            "",
        ]
    lines += [f"Save the result as {safe(str(target.path))}?", ""]
    if target.is_link:
        lines += [f"This is where the link {safe(target.name)} leads.", ""]
    lines += [
        f"{counted(count[Choice.TAKE], 'group')} taken from the source"
        + (f", {presets[Choice.TAKE]} of them preset" if presets[Choice.TAKE] else ""),
        f"{counted(count[Choice.KEEP], 'group')} kept as in the target"
        + (f", {presets[Choice.KEEP]} of them preset" if presets[Choice.KEEP] else ""),
        f"{counted(count[Choice.UNDECIDED], 'group')} UNDECIDED"
        + (", also left as in the target:" if count[Choice.UNDECIDED] else ""),
    ]
    if places := merge.undecided_lines():
        more = f" and {len(places) - LISTED} more" if len(places) > LISTED else ""
        lines.append(f"    at line {', '.join(map(str, places[:LISTED]))} of the target{more}")
    return "\n".join(lines)
