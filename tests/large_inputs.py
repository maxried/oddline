"""Large synthetic inputs for time and memory measurements."""

import random

WORDS = [
    f"{start}{end}"
    for start in ("net", "disk", "cpu", "mem", "usb", "pci", "acpi", "irq", "timer", "audit")
    for end in ("", "core", "init", "probe", "reset", "link", "state", "alloc", "queue", "event")
]


def log_lines(rng: random.Random, count: int) -> list[bytes]:
    """Return different lines that share a small vocabulary, like the lines of a real log."""
    return [
        f"{rng.choice(WORDS)}: {' '.join(rng.choices(WORDS, k=6))} {rng.randrange(10**6)}\n".encode(
            "ascii"
        )
        for _ in range(count)
    ]


def edited(rng: random.Random, lines: list[bytes]) -> list[bytes]:
    """Move 5 %, change 5 % and add 2 % of the lines."""
    result = list(lines)
    count = len(lines)
    for _ in range(count // 20):
        result.insert(rng.randrange(count), result.pop(rng.randrange(count)))
    for index in rng.sample(range(count), count // 20):
        words = result[index].split(b" ")
        words[rng.randrange(1, 6)] = b"changed"
        result[index] = b" ".join(words)
    for line in log_lines(rng, count // 50):
        result.insert(rng.randrange(len(result)), line)
    return result


def unrelated_lines(rng: random.Random, count: int) -> list[bytes]:
    """Return lines without any word in common."""
    letters = "abcdefghijklmnopqrstuvwxyz0123456789"
    return ["".join(rng.choices(letters + "   ", k=60)).encode() + b"\n" for _ in range(count)]
