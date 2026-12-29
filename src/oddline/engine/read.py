"""Read text files as bytes, split only at line feeds."""

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from oddline.engine.errors import InputError

STDIN = "-"


@dataclass(frozen=True, slots=True)
class Source:
    """A file as read, before a profile decides what is compared."""

    name: str
    lines: tuple[bytes, ...]


def split_lines(content: bytes) -> tuple[bytes, ...]:
    """Split after each line feed. bytes.splitlines would also split at a carriage return."""
    lines = [part + b"\n" for part in content.split(b"\n")]
    last = lines.pop()[:-1]
    return (*lines, last) if last else tuple(lines)


def decode(raw: bytes) -> str:
    """Decode for comparison and display. Different bytes always give different text."""
    return raw.decode("utf-8", "surrogateescape")


def source(name: str, content: bytes) -> Source:
    if b"\0" in content:
        raise InputError(f"{name}: binary file (contains a NUL byte), only text can be compared")
    return Source(name, split_lines(content))


def _read_stdin() -> bytes:
    # Python has no stream object if the standard input is closed.
    if sys.stdin is None:
        raise InputError("standard input is closed")
    # Unlike the stream object, os.read reports it as an error if a non-blocking input has not
    # delivered everything yet. The stream would silently end there.
    parts = []
    while part := os.read(sys.stdin.fileno(), 1 << 20):
        parts.append(part)
    return b"".join(parts)


def is_special(name: str) -> bool:
    """Return whether this is a pipe or a device, whose content cannot be read a second time."""
    path = Path(name)
    return path.exists() and not path.is_file() and not path.is_dir()


def read_file(name: str) -> Source:
    if not name:
        raise InputError("a file name is empty")
    try:
        content = _read_stdin() if name == STDIN else Path(name).read_bytes()
    except OSError as error:
        raise InputError(f"{name}: {error.strerror or error}") from error
    return source(name, content)
