"""Look on this computer for the version of a config file that both sides started from.

Nothing is downloaded, and a candidate is only ever proposed: a wrong base hides changes.
"""

import hashlib
import io
import tarfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

from oddline.engine.read import is_special

UCF_CACHE = "var/lib/ucf/cache"
APT_CACHE = "var/cache/apt/archives"
DPKG_STATUS = "var/lib/dpkg/status"

LARGEST = 64 << 20
"""Bytes of the largest file in a package that is read. A damaged header can name any size."""
LARGEST_SOURCE = 1 << 30
"""The same for a package, the status of dpkg and a file in the cache of ucf."""


@dataclass(frozen=True, slots=True)
class Candidate:
    origin: str
    """Where it was found and which version it is, for the user."""
    content: bytes
    is_verified: bool
    """Whether dpkg recorded exactly this content for the installed version."""


@dataclass(frozen=True, slots=True)
class Search:
    candidates: tuple[Candidate, ...]
    problems: tuple[str, ...]
    """What could not be looked at, and why."""


@dataclass(frozen=True, slots=True)
class _Owner:
    package: str
    version: str
    md5: str


@contextmanager
def _named(file: Path, problems: list[str]) -> Iterator[None]:
    """Name every error with this file and go on, so that no source can end the whole search.

    Nobody knows all that tarfile raises for damaged data, also MemoryError and RecursionError.
    Packages with zstd can be read from Python 3.14 on.
    """
    try:
        yield
    except Exception as error:
        if isinstance(error, FileNotFoundError) and not file.is_symlink():
            return  # Not every system has all sources.
        reason = isinstance(error, OSError) and error.strerror
        problems.append(f"{file}: {reason or str(error) or type(error).__name__}")


def _read(file: Path) -> bytes:
    if is_special(str(file)):
        raise ValueError("is a pipe or a device")  # Reading it could wait forever.
    if file.stat().st_size > LARGEST_SOURCE:
        raise ValueError("is too large")
    return file.read_bytes()


def _owner(paragraph: str, path: str) -> _Owner | None:
    """Return the package that this entry of the dpkg status describes, if it has the file."""
    fields: dict[str, str] = {}
    name = ""
    sums: list[str] | None = None
    for line in paragraph.split("\n"):
        if not line.startswith(" "):
            name, _, value = line.partition(":")
            fields[name] = value.strip()
        elif name == "Conffiles" and f"{line} ".startswith(f" {path} "):
            # " PATH MD5", then maybe flags. The path can contain spaces.
            words = line[len(path) + 1 :].split()
            rest = [word for word in words if word not in {"obsolete", "remove-on-upgrade"}]
            if len(rest) < 2:  # otherwise a file whose name only starts like this one
                sums = rest
    if sums is None:
        return None
    if not sums or not fields.keys() >= {"Package", "Version"}:
        raise ValueError("an entry is damaged")
    return _Owner(fields["Package"], fields["Version"], sums[0])


def _members(package: bytes) -> Iterator[tuple[str, bytes]]:
    """Yield the parts of a .deb file, which is an ar archive."""
    if not package.startswith(b"!<arch>\n"):
        raise ValueError("not a Debian package")
    at = 8
    while at < len(package):
        header = package[at : at + 60]
        digits = header[48:58].rstrip()
        if len(header) < 60 or not digits.isdigit():
            raise ValueError("a header in the package is damaged")
        size = int(digits)
        data = package[at + 60 : at + 60 + size]
        if len(data) < size:
            raise ValueError("the package is incomplete")
        yield header[:16].decode("ascii").strip().rstrip("/"), data
        at += 60 + size + size % 2


def _file_in_archive(archive: tarfile.TarFile, path: str) -> bytes | None:
    """Return the content of a file, None if the archive is complete and does not have it."""
    content = None
    end = 0
    for member in archive:
        if member.size < 0 or archive.offset <= end:
            raise ValueError("a size in the package is negative")  # This could go on forever.
        end = archive.offset
        name_in_root = "/" + member.name.removeprefix(".").lstrip("/")
        if member.isreg() and name_in_root == path:
            if member.size > LARGEST:
                raise ValueError("the file in the package is too large")
            file = archive.extractfile(member)
            content = file.read() if file else None
    # A damaged header ends the loop like the zeros at the end of the archive. Reading them also
    # checks the sum of the compressed data.
    assert archive.fileobj
    archive.fileobj.seek(end)
    size = 0
    while block := archive.fileobj.read(1 << 20):
        size += len(block)
        if block.strip(b"\0"):
            size = 0
            break
    if size < tarfile.BLOCKSIZE:
        raise ValueError("the archive in the package is damaged")
    return content


def _file_in_package(package: bytes, path: str) -> bytes | None:
    """Return the content of a file in a .deb file, None if the package does not have it."""
    for name, data in _members(package):
        if name.startswith("data.tar"):
            with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                return _file_in_archive(archive, path)
    raise ValueError("the package has no part with files")


def find_candidates(path: str, root: Path = Path("/")) -> Search:
    """Search for earlier versions of the config file with this absolute path."""
    candidates: list[Candidate] = []
    problems: list[str] = []
    owners: list[_Owner] = []
    status, apt = root / DPKG_STATUS, root / APT_CACHE
    cached = root / UCF_CACHE / path.replace("/", ":")
    with _named(status, problems):
        content = _read(status)
        if b"\0" in content:
            raise ValueError("is damaged")  # A crash can leave a file full of zeros.
        for paragraph in content.decode("utf-8", "surrogateescape").split("\n\n"):
            with _named(status, problems):
                if owner := _owner(paragraph, path):
                    owners.append(owner)

    def add(origin: str, content: bytes) -> None:
        # The recorded sum is a fingerprint of the delivered file, not a protection.
        md5 = hashlib.md5(content, usedforsecurity=False).hexdigest()
        is_verified = any(md5 == owner.md5 for owner in owners)
        candidates.append(Candidate(origin, content, is_verified))

    with _named(cached, problems):
        add(f"{cached}, the version that ucf registered last", _read(cached))
    packages: list[Path] = []
    with _named(apt, problems):
        packages = sorted(apt.iterdir())
    for package in sorted({owner.package for owner in owners}):
        for file in packages:
            if file.name.startswith(f"{package}_") and file.suffix == ".deb":
                with _named(file, problems):
                    version = unquote(file.name.split("_")[1])
                    found = _file_in_package(_read(file), path)
                    if found is not None:
                        add(f"{file}, package {package} version {version}", found)
    # The installed version first; its name says nothing about the order of the others.
    candidates.sort(key=lambda candidate: not candidate.is_verified)
    return Search(tuple(candidates), tuple(problems))
