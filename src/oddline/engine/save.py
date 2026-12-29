"""Replace a file so that it is either the old one or the new one at any time, never a part of it.

The new content goes to a temporary file in the same directory, which gets all properties of the old
file and then takes its name. If anything fails before that, the old file has not been touched.
"""

import errno
import os
import secrets
import stat
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from oddline.engine.errors import InputError

BOUND_TO_CONTENT = frozenset({"security.ima", "security.evm"})
"""Signatures of the old content. A copy would be wrong, and a new one needs a key."""

ALL_NUMBERS = 2**32 - 1
"""Number of users or groups outside of every container."""


_Properties = tuple[int, int, int, Mapping[str, bytes]]
"""Owner, group, mode and extended attributes, such as access control lists and SELinux labels."""


class SaveError(Exception):
    """Nothing was saved and nothing was changed. The message is meant for the user."""


@dataclass(frozen=True, slots=True)
class Target:
    """A file as it was when it was read, to notice later whether somebody else changed it."""

    name: str
    path: Path
    """Where the content really is, after following symbolic links."""
    is_link: bool
    """Whether the name leads to the path only through a symbolic link."""
    content: bytes
    links: int
    properties: _Properties
    state: tuple[int, ...]
    """Device, inode, size, and times.

    The times alone are not enough: two changes in the same clock tick have the same one, and the
    system does not record some writes to a file that is mapped into memory.
    """


def _state(status: os.stat_result) -> tuple[int, ...]:
    return (
        status.st_dev,
        status.st_ino,
        status.st_size,
        status.st_mtime_ns,
        status.st_ctime_ns,
    )


def _read_all(descriptor: int) -> bytes:
    parts = []
    while part := os.read(descriptor, 1 << 20):
        parts.append(part)
    return b"".join(parts)


def _attributes(descriptor: int) -> Mapping[str, bytes]:
    try:
        names = os.listxattr(descriptor)
    except OSError as error:
        if error.errno == errno.ENOTSUP:
            return {}
        raise
    return {name: os.getxattr(descriptor, name) for name in names}


def _properties(status: os.stat_result, attributes: Mapping[str, bytes]) -> _Properties:
    return status.st_uid, status.st_gid, stat.S_IMODE(status.st_mode), attributes


def read_target(name: str) -> Target:
    try:
        path = Path(os.path.realpath(name, strict=True))
        # Unlike resolve(), this removes ".." without following a link. It keeps two slashes at the
        # start.
        is_link = str(path) != "/" + os.path.abspath(name).lstrip("/")
        # Opening a named pipe would otherwise wait for a writer.
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode):
                raise InputError(f"{name}: only a regular file can be the target of a merge")
            content = _read_all(descriptor)
            attributes = _attributes(descriptor)
            if os.path.realpath(name) != str(path):
                raise InputError(f"{name}: leads to another file since it was opened")
            after = os.fstat(descriptor)
        finally:
            os.close(descriptor)
    except OSError as error:
        raise InputError(f"{name}: {error.strerror}") from error
    if _state(before) != _state(after):
        raise InputError(f"{name}: changed while it was read")
    properties = _properties(after, attributes)
    return Target(name, path, is_link, content, after.st_nlink, properties, _state(after))


def _can_be_unknown(number: int, kind: Literal["uid", "gid"]) -> bool:
    """Say whether an owner or group can be one that this user namespace has no number for.

    In a container the system shows all of these with the same number, which can also be a real one.
    """
    if number != int(Path(f"/proc/sys/kernel/overflow{kind}").read_text("ascii")):
        return False
    ranges = Path(f"/proc/self/{kind}_map").read_text("ascii").splitlines()
    return sum(int(line.split()[2]) for line in ranges) < ALL_NUMBERS


def _set_properties(new: int, wanted: _Properties) -> None:
    owner, group, mode, attributes = wanted
    if _can_be_unknown(owner, "uid") or _can_be_unknown(group, "gid"):
        raise SaveError("owner or group of the file cannot be seen in this container")
    if BOUND_TO_CONTENT & attributes.keys():
        raise SaveError("the file is signed (IMA/EVM), and the signature would become invalid")
    # The order matters: a new owner clears set-user-ID and file capabilities, and an access control
    # list (system.*) changes the mode, which can forbid the owner to set attributes (user.*).
    status = os.fstat(new)
    if (status.st_uid, status.st_gid) != (owner, group):
        os.fchown(new, owner, group)
    os.fchmod(new, 0o600)  # A default list of the directory can have taken the right to write.
    present = _attributes(new)
    for name in present.keys() - attributes.keys():
        os.removexattr(new, name)
    for name in sorted(attributes, reverse=True):
        if present.get(name) != attributes[name]:
            os.setxattr(new, name, attributes[name])
    os.fchmod(new, mode)
    if _properties(os.fstat(new), _attributes(new)) != wanted:
        raise SaveError("owner, mode or attributes of the file could not be preserved")


def _write_all(descriptor: int, content: bytes) -> None:
    rest = memoryview(content)
    while rest:
        rest = rest[os.write(descriptor, rest) :]


def obstacle(target: Target) -> str | None:
    """Say before any work is done why the target could not be replaced later.

    This is only a forecast; `replace` decides, and it changes nothing if something is not possible.
    """
    directory = target.path.parent
    if not os.access(directory, os.W_OK | os.X_OK):
        return f"you may not write to {directory}"
    try:
        owner = os.stat(target.path).st_uid
    except OSError as error:
        return _reason(error)
    if os.geteuid() not in {0, owner}:
        return f"{target.path} belongs to another user, and its owner could not be preserved"
    return None


def _sync_directory(directory: Path) -> bool:
    """Make the new name survive a power failure; return whether the system confirmed it."""
    try:
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except OSError:
        return False
    return True


def _reason(error: OSError) -> str:
    return error.strerror or str(error)


@contextmanager
def _complete_file(
    directory: Path, content: bytes, properties: _Properties | None
) -> Iterator[Path]:
    """Write a new file to the disk, and remove it unless the body gives it another name.

    Without properties only its owner can read it.
    """
    try:
        temporary = directory / f".oddline-{secrets.token_hex(8)}"
        new = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as error:
        raise SaveError(f"cannot write to the directory {directory}: {_reason(error)}") from error
    try:
        try:
            _write_all(new, content)
            if properties:
                try:
                    _set_properties(new, properties)
                except OSError as error:
                    raise SaveError(
                        f"owner, mode or attributes could not be preserved: {_reason(error)}"
                    ) from error
            os.fsync(new)
        finally:
            os.close(new)
        yield temporary
    except InputError as error:
        raise SaveError(str(error)) from error
    except OSError as error:
        raise SaveError(_reason(error)) from error
    finally:
        # After a successful replacement it does not exist any more.
        with suppress(OSError):
            os.unlink(temporary)


def replace(target: Target, content: bytes) -> bool:
    """Give the target new content and keep all its properties.

    Return whether the system confirmed that the change survives a power failure.
    """
    with _complete_file(target.path.parent, content, target.properties) as temporary:
        # As late as possible. What remains is the moment between this check and the next line.
        if read_target(target.name) != target:
            raise SaveError("the file has been changed by somebody else since it was loaded")
        os.replace(temporary, target.path)
    return _sync_directory(target.path.parent)


def create(path: Path, content: bytes) -> bool:
    """Write to a file that does not exist yet and that only its owner can read.

    Return whether the system confirmed that the file survives a power failure.
    """
    try:
        with _complete_file(path.parent, content, None) as temporary:
            # Unlike a rename this never replaces a file.
            os.link(temporary, path)
    except UnicodeEncodeError as error:
        raise SaveError("this name has characters that the system cannot write") from error
    return _sync_directory(path.parent)
