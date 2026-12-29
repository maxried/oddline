"""Build the config triples from Debian packages, or verify them offline.

Each directory below corpus/public/configs holds an origin.toml that names both package
versions and lists every edit an admin could have made to the old file:

  base    file as shipped in the old package
  target  base plus the edits listed in origin.toml
  source  file as shipped in the new package

Usage: python -m corpus.tools.configs fetch | verify
"""

import hashlib
import sys
import tomllib
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from corpus.tools.deb import read_file

ROOT = Path(__file__).resolve().parents[1] / "public" / "configs"
SNAPSHOT = "https://snapshot.debian.org/file/"


@dataclass(frozen=True)
class Edit:
    """Replace a block of whole lines that occurs exactly once."""

    reason: str
    old: str
    new: str


@dataclass(frozen=True)
class Origin:
    path: str
    old_sha1: str
    old_copyright: str
    new_sha1: str
    new_copyright: str
    edits: tuple[Edit, ...]


def _table(value: object, name: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise TypeError(f"{name} must be a table")
    return {str(key): item for key, item in value.items()}


def _text(table: dict[str, object], name: str) -> str:
    value = table[name]
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string")
    return value


def load_origin(directory: Path) -> Origin:
    data = _table(tomllib.loads((directory / "origin.toml").read_text("utf-8")), "origin.toml")
    raw_edits = data["edit"]
    if not isinstance(raw_edits, list):
        raise TypeError("edit must be an array of tables")
    edits = [_table(edit, "edit") for edit in raw_edits]
    old, new = _table(data["old"], "old"), _table(data["new"], "new")
    return Origin(
        path=_text(data, "path"),
        old_sha1=_text(old, "sha1"),
        old_copyright=_text(old, "copyright_url"),
        new_sha1=_text(new, "sha1"),
        new_copyright=_text(new, "copyright_url"),
        edits=tuple(Edit(_text(e, "reason"), _text(e, "old"), _text(e, "new")) for e in edits),
    )


def apply_edits(content: bytes, edits: tuple[Edit, ...]) -> bytes:
    # The leading newline lets a block match at the very start of the file as well.
    result = b"\n" + content
    for edit in edits:
        old = b"\n" + edit.old.encode()
        first = result.find(old)
        # str.count would miss a second block that shares a newline with the first one.
        if not edit.old.endswith("\n") or first < 0 or result.find(old, first + 1) >= 0:
            raise ValueError(f"edit does not match exactly one block of lines: {edit.reason}")
        result = result.replace(old, b"\n" + edit.new.encode(), 1)
    return result[1:]


def _download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as response:
        content: bytes = response.read()
    return content


def _package(sha1: str) -> bytes:
    content = _download(SNAPSHOT + sha1)
    if hashlib.sha1(content, usedforsecurity=False).hexdigest() != sha1:
        raise ValueError(f"checksum mismatch for {sha1}")
    return content


def fetch(directory: Path) -> None:
    origin = load_origin(directory)
    base = read_file(_package(origin.old_sha1), origin.path)
    files = {
        "base": base,
        "target": apply_edits(base, origin.edits),
        "source": read_file(_package(origin.new_sha1), origin.path),
        "copyright.base": _download(origin.old_copyright),
        "copyright.source": _download(origin.new_copyright),
    }
    for name, content in files.items():
        (directory / name).write_bytes(content)
    sums = "".join(f"{hashlib.sha256(files[name]).hexdigest()}  {name}\n" for name in files)
    (directory / "SHA256SUMS").write_text(sums, "utf-8")


def verify(directory: Path) -> None:
    """Check checksums and that the documented edits alone turn base into target."""
    for line in (directory / "SHA256SUMS").read_text("utf-8").splitlines():
        digest, name = line.split("  ")
        if hashlib.sha256((directory / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"{directory.name}/{name} was changed")
    edited = apply_edits((directory / "base").read_bytes(), load_origin(directory).edits)
    if edited != (directory / "target").read_bytes():
        raise ValueError(f"{directory.name}: target is not base plus the documented edits")


def triples() -> list[Path]:
    return sorted(path.parent for path in ROOT.glob("*/origin.toml"))


def main() -> None:
    actions = {"fetch": fetch, "verify": verify}
    if len(sys.argv) != 2 or sys.argv[1] not in actions:
        sys.exit(__doc__)
    for directory in triples():
        actions[sys.argv[1]](directory)
        print(f"{sys.argv[1]} {directory.name}: ok")


if __name__ == "__main__":
    main()
