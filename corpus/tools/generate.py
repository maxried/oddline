"""Generate test cases with a known correct answer.

The same seed always gives the same bytes. Usage: python -m corpus.tools.generate [SEED]
writes every case to corpus/generated; the default seed is the one listed in MANIFEST.

How a case is made: every line of a base text gets an identity. A version of the text is derived by
moving, changing, inserting, deleting and duplicating lines while the identities are kept. Lines of
two versions belong together exactly if they have the same identity.

The answer is unambiguous for a comparison that pairs lines from a similarity of SIMILAR:
- All versions of a changed line are similar to each other (CHANGED_MIN).
- A line that a version can lack, or that moves and changes, resembles none of the other lines that
  differ between the versions ("lone").
- Lines that only change at their place can resemble each other, but each is clearly closest to its
  own versions ("in place").
- A line that counts as moved is not part of any longest common subsequence of the version and the
  base text. Between two derived versions there can be a second subsequence of the same length, so
  another line can count as the moved one. The pairs stay the same, except for lines shorter than
  MIN_CHARS, which have no partner if they are not part of the subsequence.
"""

import hashlib
import itertools
import json
import random
import re
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, assert_never, get_args

from rapidfuzz.distance import Indel

CORPUS = Path(__file__).resolve().parents[1]
GENERATED = CORPUS / "generated"
DEFAULT_SEED = 20261223

SIMILAR = 0.80
CHANGED_MIN = 0.82
INSERTED_MAX = 0.70
MARGIN = 0.02
CONSTANT = 0.2
"""Share of the lines that can be moved or duplicated, but whose text never changes."""
MIN_CHARS = 4

MHZ = re.compile(r"\d+\.\d+(?= MHz)")
MEASURED = re.compile(r" MHz|sched offset of|sched_clock: Marking|audit\(")
"""Lines with a value that a shipped profile ignores. An edit there could remain without effect."""
WORDS = (
    "anchor basket candle dragon engine fabric garden hammer island jacket kettle ladder magnet "
    "needle orange pencil quartz rocket saddle tunnel umbrella velvet window yellow zipper"
).split()

Family = Literal["kernel", "config", "templated"]
"""Kernel: real log lines. Config: real config lines. Templated: many near-identical lines."""

Edit = Literal["same", "moved", "changed", "moved_changed", "inserted", "duplicate", "absent"]
"""What happened to a line in one version of the file."""

Region = Literal["target", "source", "both-same", "conflict", "adjacent"]
"""Which side of a three-way case changed a region."""


Style = Literal["console", "serial", "journal"]
"""How log lines start: "[    1.234567] ", "<6>[    1.234567][    T1] " or "Dec 23 17:00:01 "."""

STYLES: tuple[Style, ...] = get_args(Style)
STAMP = re.compile(r"^(?:(?:<\d>)?\[ *\d+\.\d+\](?:\[ +T\d+\])? |Dec 23 \d\d:\d\d:\d\d )")


@dataclass(frozen=True)
class TruthEntry:
    """Where one line identity ended up: one 1-based line number, or None, per file."""

    lines: tuple[int | None, ...]
    edits: tuple[Edit, ...]
    """Per file, relative to the base text. Only with two files the base is one of the files."""
    rule_text: dict[str, tuple[str | None, ...]]
    """Per profile rule the text that it matches in each file."""


@dataclass(frozen=True)
class CompareCase:
    name: str
    family: Family
    files: tuple[bytes, ...]
    truth: tuple[TruthEntry, ...]
    """In the order of the base text, followed by inserted and duplicated lines."""


@dataclass(frozen=True)
class MergeCase:
    name: str
    base: bytes
    target: bytes
    source: bytes
    merged: bytes
    """Expected result with the preset decisions; open conflicts stay as in the target."""
    conflicts: tuple[tuple[int, int], ...]
    """Conflicts as half-open ranges of 0-based base lines."""


@dataclass(frozen=True)
class _Line:
    identity: int
    text: str
    edit: Edit


def _similarity(left: str, right: str) -> float:
    """Compare two lines like the program does, which includes the line ending."""
    return Indel.normalized_similarity(left + "\n", right + "\n")


# --- Raw material -------------------------------------------------------------------------------


def _kernel_lines() -> list[str]:
    text = (CORPUS / "public/logs/baseline-1.log").read_text("utf-8")
    return [STAMP.sub("", line) for line in text.splitlines()]


def _config_lines() -> list[str]:
    names = ("openssh", "nginx", "unattended-upgrades", "dovecot", "rsyslog")
    return [
        line
        for name in names
        for line in (CORPUS / "public/configs" / name / "base").read_text("utf-8").splitlines()
    ]


def _templated_lines(rng: random.Random, count: int) -> list[str]:
    templates = (
        "pci 0000:00:{a:02x}.{b}: BAR 0 [mem 0x{c:08x}-0x{d:08x}]",
        "usb {a}-{b}: new high-speed USB device number {c} using xhci_hcd",
        "EXT4-fs (sd{e}{b}): mounted filesystem {c:08x} r/w with ordered data mode",
        "audit: type=1400 apparmor=STATUS operation=profile_load name=svc-{c} pid={d}",
        "systemd[1]: Started session-{a}.scope - Session {a} of User operator{b}.",
    )
    return [
        rng.choice(templates).format(
            a=rng.randrange(64),
            b=rng.randrange(8),
            c=rng.randrange(1 << 20),
            d=rng.randrange(1 << 20),
            e=rng.choice("abcdef"),
        )
        for _ in range(count)
    ]


def _excerpt(rng: random.Random, lines: list[str], count: int) -> list[str]:
    start = rng.randrange(len(lines) - count + 1)
    return lines[start : start + count]


def _base_lines(rng: random.Random, family: Family, lead: str) -> list[str]:
    count = rng.randrange(40, 201)
    match family:
        case "templated":
            return _templated_lines(rng, count)
        case "config":
            return _excerpt(rng, _config_lines(), count)
        case "kernel":
            lines = _excerpt(rng, _kernel_lines(), count)
            for cpu in range(rng.randrange(1, 9)):
                line = f"cpufreq: CPU{cpu} runs at {rng.uniform(800, 5000):.3f} MHz"
                lines.insert(rng.randrange(len(lines) + 1), line)
            return [lead + line for line in lines]
        case _:
            assert_never(family)


def _changed_word(rng: random.Random, text: str, versions: Sequence[str]) -> str | None:
    """Change one word the way versions differ; None if a version would not be recognized."""
    if MEASURED.search(text):
        return None
    words = list(re.finditer(r"\w+", text))
    rng.shuffle(words)
    for word in words:
        old = word.group()
        if old.isdigit():
            new = str(int(old) + rng.randrange(1, 100))
        else:
            new = rng.choice((old + "s", rng.choice(WORDS), old[::-1]))
        result = text[: word.start()] + new + text[word.end() :]
        if all(result != v and _similarity(result, v) >= CHANGED_MIN for v in versions):
            return result
    return None


# --- Deriving versions --------------------------------------------------------------------------


@dataclass(frozen=True)
class _Rates:
    moved: float
    changed: float
    moved_changed: float
    inserted: float
    deleted: float
    duplicated: float


class _Deriver:
    """Derives versions of one base and remembers all texts so that they stay distinguishable."""

    def __init__(self, rng: random.Random, base: list[str], rates: _Rates, lead: str) -> None:
        self.rng = rng
        self.base = base
        self.rates = rates
        self.lead = lead
        self.texts = set(base)
        self.lone: dict[int, list[str]] = {}
        """All texts so far of the lines that a version can lack, move or have in another form."""
        self.in_place: dict[int, list[str]] = {}
        """The same for lines that can only change at their place."""
        self.next_identity = len(base)
        for index, text in enumerate(base):
            if base.count(text) == 1:
                rivals = {number: [other] for number, other in enumerate(base)}
                lines = self.lone if self._is_unlike(text, rivals, index) else self.in_place
                lines[index] = [text]
        # The copy of a line would resemble a changed version of it. All versions share one copy.
        self.copies: dict[int, int] = {}
        self.constant = {index for index in range(len(base)) if rng.random() < CONSTANT}

    def _is_unlike(self, text: str, lines: dict[int, list[str]], identity: int) -> bool:
        """Return whether the text resembles no version of these lines except the one given."""
        return all(
            _similarity(text, version) < SIMILAR
            for other, versions in lines.items()
            if other != identity
            for version in versions
        )

    def _is_certain_in_place(self, index: int, text: str) -> bool:
        """Return whether all versions of the line are closer to each other than to other lines."""
        mine = [*self.in_place[index], text]
        for other, versions in self.in_place.items():
            # A line with only one version is equal everywhere and needs no similar partner.
            if other != index and len(versions) > 1:
                own = [*itertools.combinations(mine, 2), *itertools.combinations(versions, 2)]
                closest = max(_similarity(a, b) for a, b in itertools.product(mine, versions))
                if closest > min(_similarity(a, b) for a, b in own) - MARGIN:
                    return False
        return True

    def _new_identity(self) -> int:
        self.next_identity += 1
        return self.next_identity - 1

    def inserted(self) -> _Line:
        """Return a new line that resembles none of the existing ones."""
        rng = self.rng
        while True:
            words = [rng.choice(WORDS) for _ in range(rng.randrange(4, 8))]
            text = f"{self.lead}{words[0]}{rng.randrange(1000)}: {' '.join(words[1:])}"
            if all(_similarity(text, other) <= INSERTED_MAX for other in self.texts):
                identity = self._new_identity()
                self.texts.add(text)
                self.lone[identity] = [text]
                return _Line(identity, text, "inserted")

    def _changed(self, index: int, text: str) -> str | None:
        """Return another version of the line, None if the answer would not be certain."""
        versions = self.lone.get(index) or self.in_place[index]
        changed = _changed_word(self.rng, text, versions)
        if changed is None or changed in self.texts:
            return None
        rivals = self.lone | self.in_place if index in self.lone else self.lone
        if not self._is_unlike(changed, rivals, index):
            return None
        if index in self.in_place and not self._is_certain_in_place(index, changed):
            return None
        self.texts.add(changed)
        versions.append(changed)
        return changed

    def _edited(self, index: int) -> _Line | None:
        """Return the base line as it appears in this version, None if it is deleted."""
        rng, rates = self.rng, self.rates
        text = MHZ.sub(lambda _: f"{rng.uniform(800, 5000):.3f}", self.base[index])
        same = _Line(index, text, "same")
        is_short = sum(not character.isspace() for character in text) < MIN_CHARS
        if is_short or not (index in self.lone or index in self.in_place):
            return same
        roll = rng.random()
        if index in self.constant:
            return _Line(index, text, "moved") if roll < rates.moved / CONSTANT else same
        if index in self.lone and roll < rates.deleted:
            return None
        roll -= rates.deleted
        edit: Edit = "changed" if roll < rates.changed else "moved_changed"
        if roll < rates.changed or (
            index in self.lone and roll < rates.changed + rates.moved_changed
        ):
            changed = self._changed(index, text)
            if changed:
                return _Line(index, changed, edit)
        return same

    def derive(self, shared: Sequence[tuple[int, _Line]] = ()) -> list[_Line]:
        """Return one version. Shared lines come with the base position to insert them at."""
        rng, rates = self.rng, self.rates
        result: list[_Line] = []
        relocated: list[tuple[int, _Line]] = []
        for index in range(len(self.base)):
            result += [line for position, line in shared if position == index]
            if rng.random() < rates.inserted:
                result.append(self.inserted())
            line = self._edited(index)
            if line is None:
                continue
            if line.edit in {"moved", "moved_changed"}:
                relocated.append((len(result), line))
                continue
            result.append(line)
            is_copied = rng.random() < rates.duplicated / CONSTANT
            if index in self.lone and index in self.constant and is_copied:
                if index not in self.copies:
                    self.copies[index] = self._new_identity()
                result.append(_Line(self.copies[index], line.text, "duplicate"))
        return _relocate(rng, result, relocated)


def _relocate(
    rng: random.Random, kept: list[_Line], relocated: list[tuple[int, _Line]]
) -> list[_Line]:
    """Insert each line far from its old position in the list of kept lines.

    Each one crosses more unchanged lines than there are relocated lines. So the unchanged lines are
    the only longest common subsequence, and it is certain which lines have moved.
    """
    unchanged_before = [0]
    for line in kept:
        unchanged_before.append(unchanged_before[-1] + (line.edit == "same"))
    at: dict[int, list[_Line]] = {}
    for old, line in relocated:
        far = [
            new
            for new, count in enumerate(unchanged_before)
            if abs(count - unchanged_before[old]) > len(relocated)
        ]
        at.setdefault(rng.choice(far), []).append(line)
    result: list[_Line] = []
    for position in range(len(kept) + 1):
        result += at.get(position, [])
        result += kept[position : position + 1]
    return result


def _stamp(style: Style, now: float) -> str:
    match style:
        case "console":
            return f"[{now:12.6f}] "
        case "serial":
            return f"<6>[{now:12.6f}][{'T' + str(int(now * 10)):>6}] "
        case "journal":
            return f"Dec 23 17:{int(now) // 60:02}:{int(now) % 60:02} "
        case _:
            assert_never(style)


def _stamped(rng: random.Random, lines: list[_Line], style: Style) -> list[str]:
    # Every file starts at another time, because the journal only shows whole seconds.
    now = rng.uniform(0, 30)
    result = []
    for line in lines:
        now += rng.random() * 0.05
        result.append(_stamp(style, now) + line.text)
    return result


def _lead(style: Style) -> str:
    """Return what follows the timestamp in every line."""
    return "guest kernel: " if style == "journal" else ""


def _truth(
    versions: list[list[_Line]], texts: list[list[str]], style: Style
) -> tuple[TruthEntry, ...]:
    stamp_rule = "syslog-timestamp" if style == "journal" else "kernel-timestamp"
    places: dict[int, dict[int, int]] = {}
    for file, lines in enumerate(versions):
        for number, line in enumerate(lines):
            places.setdefault(line.identity, {})[file] = number
    entries = []
    for identity in sorted(places):
        where = places[identity]
        files = range(len(versions))
        rule_text: dict[str, tuple[str | None, ...]] = {}
        for rule, pattern in ((stamp_rule, STAMP), ("cpu-mhz", MHZ)):
            hits = [pattern.search(texts[f][where[f]]) if f in where else None for f in files]
            if any(hits):
                rule_text[rule] = tuple(hit.group() if hit else None for hit in hits)
        entries.append(
            TruthEntry(
                lines=tuple(where[f] + 1 if f in where else None for f in files),
                edits=tuple(versions[f][where[f]].edit if f in where else "absent" for f in files),
                rule_text=rule_text,
            )
        )
    return tuple(entries)


def _versions(rng: random.Random, base: list[str], file_count: int, lead: str) -> list[list[_Line]]:
    rates = _Rates(
        moved=rng.uniform(0, 0.08),
        changed=rng.uniform(0.02, 0.12),
        moved_changed=rng.uniform(0, 0.02),
        inserted=rng.uniform(0, 0.05),
        deleted=rng.uniform(0, 0.05),
        duplicated=rng.uniform(0, 0.02),
    )
    deriver = _Deriver(rng, base, rates, lead)
    if file_count == 2:
        return [[_Line(i, text, "same") for i, text in enumerate(base)], deriver.derive()]
    # Lines that some versions share although the others lack them.
    shared = [(rng.randrange(len(base)), deriver.inserted()) for _ in range(3)]
    return [
        deriver.derive([insertion for insertion in shared if rng.random() < 0.5])
        for _ in range(file_count)
    ]


def compare_case(seed: int, index: int, file_count: int, family: Family) -> CompareCase:
    """Return a comparison case. With two files the first one is the unchanged base."""
    name = f"compare-{file_count}-{family}-{index:03d}"
    rng = random.Random(f"{seed}/{name}")
    style = rng.choice(STYLES)
    lead = _lead(style) if family == "kernel" else ""
    base = _base_lines(rng, family, lead)
    versions = _versions(rng, base, file_count, lead)
    if family == "kernel":
        texts = [_stamped(rng, version, style) for version in versions]
    else:
        texts = [[line.text for line in version] for version in versions]
    # Without its ending the last line differs from the same text elsewhere. So it has to be the
    # last line of every file. If it is empty as well, it would not exist at all.
    unterminated = (
        rng.random() < 0.2
        and len({lines[-1].identity for lines in versions}) == 1
        and all(lines[-1] for lines in texts)
    )
    end = "" if unterminated else "\n"
    return CompareCase(
        name=name,
        family=family,
        files=tuple(("\n".join(lines) + end).encode() for lines in texts),
        truth=_truth(versions, texts, style),
    )


def retimed_case(seed: int, index: int) -> CompareCase:
    """Return two logs that differ only in timestamps and measured frequencies."""
    name = f"retimed-{index:03d}"
    rng = random.Random(f"{seed}/{name}")
    style = STYLES[index % len(STYLES)]
    base = _base_lines(rng, "kernel", _lead(style))
    second = _Deriver(rng, base, _Rates(0, 0, 0, 0, 0, 0), "").derive()
    versions = [[_Line(i, text, "same") for i, text in enumerate(base)], second]
    texts = [_stamped(rng, version, style) for version in versions]
    files = tuple(("\n".join(lines) + "\n").encode() for lines in texts)
    return CompareCase(name, "kernel", files, _truth(versions, texts, style))


# --- Three-way merges ---------------------------------------------------------------------------


def _replacement(rng: random.Random, serial: Iterator[int], old: list[str]) -> list[str]:
    """Return a different block: replaced, extended or deleted lines, all of them unique."""
    count = rng.randrange(0 if old else 1, 4)
    return [f"option_{next(serial)} = {rng.choice(WORDS)}\n" for _ in range(count)]


def merge_case(seed: int, index: int) -> MergeCase:
    """Return a three-way case whose regions are separated by at least one common line.

    All lines are unique, therefore the differences between the files have one possible reading.
    """
    name = f"merge-{index:03d}"
    rng = random.Random(f"{seed}/{name}")
    serial = itertools.count(1)

    def lines(low: int, high: int) -> list[str]:
        block = next(serial)
        return [f"line_{block}_{n} = {n}\n" for n in range(rng.randrange(low, high))]

    base: list[str] = []
    target: list[str] = []
    source: list[str] = []
    merged: list[str] = []
    conflicts: list[tuple[int, int]] = []
    regions: tuple[Region, ...] = get_args(Region)
    for _ in range(rng.randrange(1, 9)):
        common = lines(1, 6)
        for side in (base, target, source, merged):
            side.extend(common)
        region = rng.choice(regions)
        old = lines(0, 4)
        ours = _replacement(rng, serial, old)
        theirs = _replacement(rng, serial, old)
        is_conflict = False
        match region:
            case "target":
                mine, yours = ours, old
            case "source":
                mine, yours = old, theirs
            case "both-same":
                mine, yours = ours, ours
            case "conflict":
                mine, yours = ours, theirs
                # Two identical results, that is both sides deleting, are no conflict.
                is_conflict = ours != theirs
            case "adjacent":
                # One side changes the first part, the other side the part that directly follows.
                # An empty part means that this side only inserts lines.
                second = lines(0, 3)
                theirs = _replacement(rng, serial, second)
                mine, yours = ours + second, old + theirs
                if rng.random() < 0.5:
                    mine, yours = yours, mine
                old += second
                is_conflict = True
            case _:
                assert_never(region)
        if is_conflict:
            conflicts.append((len(base), len(base) + len(old)))
        base += old
        target += mine
        source += yours
        merged += yours if region == "source" else mine
    for side in (base, target, source, merged):
        side.append("end\n")
    return MergeCase(
        name=name,
        base="".join(base).encode(),
        target="".join(target).encode(),
        source="".join(source).encode(),
        merged="".join(merged).encode(),
        conflicts=tuple(conflicts),
    )


# --- Special inputs -----------------------------------------------------------------------------


def special_files() -> dict[str, tuple[bytes, ...]]:
    """Return inputs without a known answer that tools commonly get wrong."""
    text = b"alpha one\nbeta two\ngamma three\ndelta four\n"
    controls = b"".join(b"code %02x: <%c>\n" % (code, code) for code in range(1, 32) if code != 10)
    long_line = b" ".join(b"word%d" % n for n in range(20_000))
    return {
        "empty-both": (b"", b""),
        "empty-one": (b"", text),
        "single-newline": (b"\n", b"\n\n"),
        "crlf-versus-lf": (text, text.replace(b"\n", b"\r\n")),
        "mixed-line-endings": (text.replace(b"\n", b"\r\n", 2), text.replace(b"\n", b"\r", 1)),
        "missing-final-newline": (text, text[:-1]),
        "missing-final-newline-both": (text[:-1], text[:-1] + b"x"),
        "invalid-utf-8": (
            b"caf\xe9 latin-1\nvalid\n\xff\xfe\nend\n",
            b"caf\xc3\xa9 utf-8\nvalid\n\xff\xfd\nend\n",
        ),
        "long-lines": (
            b"first\n" + long_line + b"\nlast\n",
            b"first\n" + long_line.replace(b"word777 ", b"changed ") + b"\nlast\n",
        ),
        "many-duplicates": (b"same\n" * 300 + b"a\n" + b"\n" * 200, b"\n" * 250 + b"same\n" * 280),
        "control-characters": (controls, controls.replace(b"code", b"byte")),
        "escape-sequences": (
            b"\x1b[31mred\x1b[0m\n\x1b]0;title\x07\nplain\n\x1b[2J\x1b[H\n",
            b"\x1b[32mred\x1b[0m\n\x1b]0;other\x07\nplain\n\x9b31m\n",
        ),
        "unicode-separators": (
            "one\x0btwo\x0cthree\x1cfour\x85five\u2028six\u2029seven\n".encode(),
            "one\x0btwo\x0cthree\x1cfour\x85five\u2028six\u2029eight\n".encode(),
        ),
        "wide-and-invisible": (
            "日本語\tタブ\n\u202eabc\u202c\nzero\u200bwidth\ne\u0301 combining\n"
            "\U0001f469\u200d\U0001f467 family\n".encode(),
            "日本\tタブ\nabc\nzerowidth\n\u00e9 combining\n\U0001f469 family\n".encode(),
        ),
        "tabs": (b"a\tb\n\tindented\n12345678\tx\n", b"a       b\n\tindented\n1234567\tx\n"),
    }


# --- Output -------------------------------------------------------------------------------------


# Two of five cases are kernel logs, two are configs and one is templated.
MIX: tuple[Family, ...] = ("kernel", "config", "kernel", "config", "templated")


def two_file_cases(seed: int) -> list[CompareCase]:
    return [compare_case(seed, i, 2, MIX[i % 5]) for i in range(100)]


def compare_cases(seed: int) -> list[CompareCase]:
    """Return 100 cases with two files and 100 cases with three to five files."""
    many = [compare_case(seed, i, 3 + i % 3, MIX[i % 5]) for i in range(100)]
    return two_file_cases(seed) + many


def merge_cases(seed: int) -> list[MergeCase]:
    return [merge_case(seed, i) for i in range(100)]


def retimed_cases(seed: int) -> list[CompareCase]:
    return [retimed_case(seed, i) for i in range(20)]


def case_files(seed: int) -> dict[str, bytes]:
    """Return the content of every generated file by relative path."""
    result: dict[str, bytes] = {}
    for case in compare_cases(seed) + retimed_cases(seed):
        for number, content in enumerate(case.files):
            result[f"{case.name}/{number}"] = content
        truth = [
            {"lines": entry.lines, "edits": entry.edits, "rule_text": entry.rule_text}
            for entry in case.truth
        ]
        result[f"{case.name}/truth.json"] = (json.dumps(truth, indent=1) + "\n").encode()
    for merge in merge_cases(seed):
        result[f"{merge.name}/base"] = merge.base
        result[f"{merge.name}/target"] = merge.target
        result[f"{merge.name}/source"] = merge.source
        result[f"{merge.name}/merged"] = merge.merged
        result[f"{merge.name}/conflicts.json"] = (json.dumps(merge.conflicts) + "\n").encode()
    for name, files in special_files().items():
        for number, content in enumerate(files):
            result[f"special-{name}/{number}"] = content
    return result


def manifest(files: dict[str, bytes]) -> str:
    return "".join(f"{hashlib.sha256(files[name]).hexdigest()}  {name}\n" for name in sorted(files))


def write(files: Mapping[str, bytes], directory: Path) -> None:
    for name, content in files.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


def main() -> None:
    seed = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_SEED
    files = case_files(seed)
    write(files, GENERATED)
    if seed == DEFAULT_SEED:
        (GENERATED / "MANIFEST").write_text(manifest(files), "utf-8")
    print(f"seed {seed}: {len(files)} files in {GENERATED}")


if __name__ == "__main__":
    main()
