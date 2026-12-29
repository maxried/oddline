"""Time limits of the brief, measured for the whole program from start to finished JSON."""

import itertools
import json
import os
import random
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import pytest

from tests.large_inputs import WORDS, edited, log_lines, unrelated_lines
from tests.raw_terminal import RawTerminal

pytestmark = pytest.mark.timing
COUNT = 50_000


def measured(directory: Path, left: list[bytes], right: list[bytes]) -> tuple[float, Counter[str]]:
    paths = [directory / name for name in ("left", "right")]
    for path, lines in zip(paths, (left, right), strict=True):
        path.write_bytes(b"".join(lines))
    command = [sys.executable, "-m", "oddline", "diff", "--json", *map(str, paths)]
    start = time.perf_counter()
    output = subprocess.run(command, capture_output=True, check=False).stdout
    seconds = time.perf_counter() - start
    print(f"{seconds:.2f} s")
    return seconds, Counter(entry["status"][1] for entry in json.loads(output)["entries"])


def test_typical_change_of_a_large_log(tmp_path: Path) -> None:
    rng = random.Random(1)
    lines = log_lines(rng, COUNT)
    seconds, found = measured(tmp_path, lines, edited(rng, lines))
    assert found["moved"] + found["moved_changed"] > COUNT // 25
    assert found["changed"] > COUNT // 25
    assert seconds < 5


def test_large_files_without_anything_in_common(tmp_path: Path) -> None:
    rng = random.Random(2)
    seconds, _ = measured(tmp_path, unrelated_lines(rng, COUNT), unrelated_lines(rng, COUNT))
    assert seconds < 30


def test_large_files_with_common_words_only(tmp_path: Path) -> None:
    """Harder than the one before, because every line has many candidates."""
    rng = random.Random(3)
    seconds, _ = measured(tmp_path, log_lines(rng, COUNT), log_lines(rng, COUNT))
    assert seconds < 30


def test_large_files_with_a_few_common_lines(tmp_path: Path) -> None:
    """The common lines divide the files into gaps, which must not each get the full search."""
    rng = random.Random(4)
    sides = [unrelated_lines(rng, COUNT) for _ in range(2)]
    for lines in sides:
        for number in range(1, 10):
            lines.insert(number * COUNT // 10, b"-------- this line is in both files --------\n")
    seconds, _ = measured(tmp_path, *sides)
    assert seconds < 30


KEYS = [
    # Key, its bytes, what appears when it has worked
    ("down", b"\x1b[B", b" row 2 of "),
    ("next difference", b"n", b" row "),
    ("end", b"\x1b[F", b" row "),
    ("previous difference", b"p", b" row "),
    ("home", b"\x1b[H", b" row 1 of "),
    ("page down", b"\x1b[6~", b" row "),
    ("hide unchanged", b"U", b" row "),
    ("hide moved", b"V", b" row "),
    ("next difference, filtered", b"n", b" row "),
    ("show unchanged", b"U", b" row "),
    ("show moved", b"V", b" row "),
    ("scroll sideways", b"\x1b[C", b" row "),
    ("choose file", b"\t", b" row "),
    ("open search", b"/", b"earch text"),
    ("search", b"disklink\r", b"match 1 of"),
    ("next match", b"f", b"match 2 of"),
    ("next match again", b"f", b"match 3 of"),
    ("previous match", b"F", b"match 2 of"),
    ("next moved line", b"v", b" row "),
    ("other place", b"m", b"other place"),
    ("short", b"I", b" row "),
    ("hide masked", b"M", b" row "),
    ("complete lines", b"\r", b"line "),
    ("close", b"q", b" row "),
    ("help", b"?", b"Symbols"),
    ("close again", b"q", b" row "),
    ("details", b"i", b"Profile: "),
]


KEYS_IN_THE_HELP = [
    # What stands only at its end or only at its beginning, and the border of any line
    ("end of a text", b"\x1b[F", b"invisible character"),
    ("page up in a text", b"\x1b[5~", "│".encode()),
    ("page down in a text", b"\x1b[6~", "│".encode()),
    ("beginning of a text", b"\x1b[H", b"go to the next / previous"),
]


@pytest.mark.parametrize(("width", "height"), [(80, 24), (200, 50)])
@pytest.mark.parametrize("profile", ["none", "dmesg"])
def test_every_key_works_at_once_in_a_large_log(
    profile: str, width: int, height: int, tmp_path: Path
) -> None:
    rng = random.Random(1)
    lines = log_lines(rng, COUNT)
    paths = [tmp_path / name for name in ("left", "right")]
    for path, content in zip(paths, (lines, edited(rng, lines)), strict=True):
        times = itertools.accumulate(rng.random() / 100 for _ in content)
        stamps = [b"[%12.6f] " % time if profile == "dmesg" else b"" for time in times]
        path.write_bytes(b"".join(map(b"".join, zip(stamps, content, strict=True))))
    command = [sys.executable, "-m", "oddline", *map(str, paths)]
    at = [name for name, _, _ in KEYS].index("help") + 1
    # In the large window nothing is left to scroll.
    every_key = [*KEYS[:at], *(KEYS_IN_THE_HELP if height == 24 else []), *KEYS[at:]]
    seconds: dict[str, float] = {}
    with RawTerminal(command, width, height) as terminal:
        terminal.read_until(b" row 1 of ")
        for name, key, answer in every_key:
            # The best of three would hide a slow first time, so each key counts only once.
            seconds[name] = terminal.press(key, answer)
    print(profile, width, {name: f"{1000 * time:.0f} ms" for name, time in seconds.items()})
    assert max(seconds.values()) < 0.1, max(seconds, key=lambda name: seconds[name])


def test_keys_after_comparing_again_and_in_a_shuffled_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Many more objects than usual, which the garbage collector must not look at now."""
    monkeypatch.setenv("EDITOR", "true")
    rng = random.Random(1)
    lines = log_lines(rng, COUNT)
    paths = [tmp_path / name for name in ("left", "right")]
    for path, content in zip(paths, (lines, rng.sample(lines, COUNT)), strict=True):
        path.write_bytes(b"".join(content))
    command = [sys.executable, "-m", "oddline", *map(str, paths)]
    keys = [(b"U", b" row "), (b"?", b"Symbols"), (b"q", b" row "), (b"U", b" row ")]
    keys += [(b"n", b" row "), (b"?", b"Symbols"), (b"q", b" row "), (b"i", b"Profile: ")]
    keys += [(b"q", b" row "), (b"\x1b[F", b" row ")]
    with RawTerminal(command, 200, 50) as terminal:
        terminal.read_until(b" row 1 of ")
        seconds = [terminal.press(key, answer) for key, answer in keys]
        os.write(terminal.descriptor, b"e")
        terminal.read_until(b"compared again")
        seconds += [terminal.press(key, answer) for key, answer in keys]
    print([f"{1000 * time:.0f} ms" for time in seconds])
    assert max(seconds) < 0.1


@pytest.mark.parametrize("kind", ["equal", "changed"])
def test_page_down_onto_long_lines_with_special_characters(kind: str, tmp_path: Path) -> None:
    """Also the first time, when nothing about these lines is known yet."""
    rng = random.Random(6)
    lines = log_lines(rng, COUNT)
    size = 2600 if kind == "equal" else 1000
    for number in range(60, 260):
        words = " ".join(rng.choices(WORDS, k=size // 6))
        lines[number] = f"é {words} value {number}\n".encode()
    others = [
        line.replace(b" value ", b" other ") if kind == "changed" and line[:1] == b"\xc3" else line
        for line in lines
    ]
    paths = [tmp_path / name for name in ("left", "right")]
    for path, content in zip(paths, (lines, others), strict=True):
        path.write_bytes(b"".join(content))
    with RawTerminal([sys.executable, "-m", "oddline", *map(str, paths)], 200, 50) as terminal:
        terminal.read_until(b" row 1 of ")
        rows = [43 * page + 1 for page in range(1, 6)]
        seconds = [terminal.press(b"\x1b[6~", b" row %d of " % row) for row in rows]
    print(kind, [f"{1000 * time:.0f} ms" for time in seconds])
    assert max(seconds) < 0.1


def test_filters_with_nine_large_files(tmp_path: Path) -> None:
    rng = random.Random(5)
    first = log_lines(rng, COUNT)
    paths = [tmp_path / str(number) for number in range(1, 10)]
    for path in paths:
        path.write_bytes(b"".join(first if path is paths[0] else edited(rng, first)))
    command = [sys.executable, "-m", "oddline", *map(str, paths)]
    with RawTerminal(command, 120, 40) as terminal:
        terminal.read_until(b" row 1 of ", 90)
        seconds = {
            f"{number}. {key.decode()}": terminal.press(key, b" row ")
            for number, key in enumerate(
                (b"U", b"4", b"V", b"U", b"O", b"5", b"D", b"n", b"v", b"D")
            )
        }
    print({name: f"{1000 * time:.0f} ms" for name, time in seconds.items()})
    assert max(seconds.values()) < 0.1


@pytest.mark.parametrize("kind", ["in a large log", "very long", "accents"])
def test_keys_in_long_lines(kind: str, tmp_path: Path) -> None:
    """The first time that a line appears it has to be prepared, so only later keys count."""
    rng = random.Random(2)
    count, size = (20, 3400) if kind == "in a large log" else (3, 1_000_000)
    long = [" ".join(rng.choices(WORDS, k=size // 6))[:size].encode() + b"\n" for _ in range(count)]
    # One with characters of every width and a change near the end
    special = (
        "e" + "\u0301" * (size // 2) if kind == "accents" else "日本 e\u0301 \t x " * (size // 20)
    )
    long[1] = special.encode() + b"value 1\n"
    others = [*long[:1], long[1].replace(b"value 1", b"value 2"), *long[2:]]
    rest = log_lines(rng, COUNT if kind == "in a large log" else 100)
    paths = [tmp_path / name for name in ("left", "right")]
    for path, lines in zip(paths, (long, others), strict=True):
        path.write_bytes(b"".join([*lines, *rest]))
    command = [sys.executable, "-m", "oddline", *map(str, paths)]
    with RawTerminal(command, 80, 24) as terminal:
        terminal.read_until(b" row 1 of ")
        for key, row in ((b"\x1b[B", b" row 2 of "), (b"\x1b[A", b" row 1 of ")):
            terminal.press(key, row)
        keys = [(b"\x1b[B", b" row 2 of "), (b"\x1b[C", b" row 2 of "), (b"\x1b[A", b" row 1 of ")]
        seconds = [terminal.press(key, row) for key, row in keys * 2]
        # The complete lines are prepared after that.
        seconds.append(terminal.press(b"\r", b"one moment"))
    print(kind, [f"{1000 * time:.0f} ms" for time in seconds])
    assert max(seconds) < 0.1


def test_keys_of_a_merge_in_large_files(tmp_path: Path) -> None:
    """P and saving compare the files again, so only the other keys have to be fast."""
    rng = random.Random(3)
    lines = log_lines(rng, COUNT)
    others = [b"new " + line if rng.random() < 0.1 else line for line in lines]
    paths = [tmp_path / name for name in ("target", "source")]
    for path, content in zip(paths, (lines, others), strict=True):
        path.write_bytes(b"".join(content))
    keys = [(b"n", b" row "), (b"t", b" 1 taken"), (b"u", b" row "), (b"k", b" 1 kept")]
    keys += [(b"z", b" 0 kept"), (b"y", b" 1 kept"), (b"T", b" 0 undecided"), (b"w", b"back")]
    # A terminal sends the same byte for Escape and at the start of other keys, so Textual waits
    # 100 ms for the rest. See docs/decisions.md.
    keys += [(b"q", b" row "), (b"z", b" 1 taken"), (b"U", b" row ")]
    with RawTerminal(
        [sys.executable, "-m", "oddline", "merge", *map(str, paths)], 200, 50
    ) as terminal:
        terminal.read_until(b" row 1 of ")
        seconds = [terminal.press(key, answer) for key, answer in keys]
        again = terminal.press(b"P", b"PREVIEW")
    print([f"{1000 * time:.0f} ms" for time in seconds], f"preview {again:.1f} s")
    assert max(seconds) < 0.1
    assert again < 5
