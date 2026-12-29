"""Run in a terminal: ask it how wide it draws every character that oddline draws as it is."""

import os
import re
import sys
import termios
import tty
from pathlib import Path

from rich.cells import cell_len

from oddline.viewmodel.text import safe


def differing_widths(chars: list[str]) -> list[str]:
    """Return the characters for which the cursor does not move as many columns as expected."""
    os.write(1, "".join(f"\ra{char}\x1b[6n" for char in chars).encode())
    answer = b""
    while answer.count(b"R") < len(chars):
        answer += os.read(0, 1 << 16)
    places = re.findall(rb"\x1b\[\d+;(\d+)R", answer)
    return [
        char for char, place in zip(chars, places, strict=True) if int(place) - 2 != cell_len(char)
    ]


def main() -> None:
    # Behind a letter, because an accent alone is spelled out. This one has no precomposed forms.
    chars = [char for char in map(chr, range(0xA0, 0x110000)) if safe(f"q{char}") == f"q{char}"]
    before = termios.tcgetattr(0)
    tty.setraw(0)
    try:
        wrong = [
            char
            for start in range(0, len(chars), 200)
            for char in differing_widths(chars[start : start + 200])
        ]
    finally:
        termios.tcsetattr(0, termios.TCSANOW, before)
    result = Path(sys.argv[1])
    part = result.with_suffix(".part")
    part.write_text(f"{len(chars)} {[hex(ord(char)) for char in wrong]}", "utf-8")
    part.rename(result)


if __name__ == "__main__":
    main()
