"""Saving keeps the old file or gives the new one, whatever happens.

The container runs these tests as root of a user namespace, so owners and capabilities are real.
"""

import errno
import itertools
import mmap
import os
import random
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Protocol, cast

import pytest

from oddline.engine import save
from oddline.engine.errors import InputError
from oddline.engine.save import SaveError, Target, create, read_target, replace

IDS = 0, 65534
OLD, NEW = b"old content\n" * 100, b"the new content\n" * 100


def run(*command: str | Path) -> str:
    return subprocess.run(command, capture_output=True, check=True, text=True).stdout


def properties(path: Path) -> tuple[str, str, str]:
    """Ask other programs for owner, group, mode, access control list and all attributes."""
    attributes = run("getfattr", "--absolute-names", "-d", "-m", "-", "-e", "hex", path)
    return run("stat", "-c", "%u %g %a %F", path), run("getfacl", "-pn", path), attributes


@pytest.fixture
def target(tmp_path: Path) -> Path:
    path = tmp_path / "target"
    path.write_bytes(OLD)
    return path


def names(directory: Path) -> set[str]:
    return {path.name for path in directory.iterdir()}


# --- What is preserved ----------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["644", "600", "400", "4755", "2710", "1666", "000"])
def test_mode_is_kept(mode: str, target: Path) -> None:
    run("chmod", mode, target)
    before = properties(target)
    assert replace(read_target(str(target)), NEW)
    assert target.read_bytes() == NEW
    assert properties(target) == before
    assert names(target.parent) == {"target"}


def test_owner_lists_and_attributes_are_kept(target: Path) -> None:
    # Set-user-ID and the capability are what the system clears if the owner is set too late.
    run("chown", "1234:2345", target)
    run("chmod", "4750", target)
    run("setfacl", "-m", "u:1111:rw,g:2222:r,m::rw", target)
    run("setfattr", "-n", "user.note", "-v", "text", target)
    run("setfattr", "-n", "user.binary", "-v", "0x00ff0a", target)
    run("setcap", "cap_net_raw+ep", target)
    before = properties(target)
    assert before[0].startswith("1234 2345 ")
    assert "user:1111:rw-" in before[1]
    for name in ("user.note", "user.binary", "security.capability", "posix_acl_access"):
        assert name in before[2]
    assert replace(read_target(str(target)), NEW)
    assert target.read_bytes() == NEW
    assert properties(target) == before


def test_only_the_group_differs(target: Path) -> None:
    """Also in a directory that gives its own group to new files."""
    run("chown", ":2345", target)
    for mode in ("755", "2755"):
        run("chmod", mode, target.parent)
        before = properties(target)
        assert replace(read_target(str(target)), NEW)
        assert properties(target) == before


def test_own_list_replaces_the_one_from_the_directory(target: Path) -> None:
    run("setfacl", "-d", "-m", "u:1111:rw", target.parent)
    run("setfacl", "-m", "u:2222:r", target)
    before = properties(target)
    assert replace(read_target(str(target)), NEW)
    assert properties(target) == before


def test_default_list_of_the_directory_is_not_added(target: Path) -> None:
    run("setfacl", "-d", "-m", "u:1111:rw", target.parent)
    before = properties(target)
    assert "1111" not in before[1]
    assert replace(read_target(str(target)), NEW)
    assert properties(target) == before


UNPRIVILEGED = """
import sys
from pathlib import Path
from oddline.engine.save import SaveError, create, read_target, replace
target = read_target(sys.argv[1])
try:
    replace(target, b"new")
except SaveError as error:
    print("refused:", error)
create(Path(sys.argv[2]), b"new")
"""


def test_without_the_right_to_keep_the_owner_nothing_is_changed() -> None:
    """A user may write to the directory, but only root can give the new file its old owner."""
    # Unlike tmp_path, this directory can be reached by every user.
    with tempfile.TemporaryDirectory() as name:
        directory = Path(name)
        target, other = directory / "target", directory / "other"
        target.write_bytes(OLD)
        run("chown", "1234:1234", target)
        run("chmod", "777", directory)
        before = properties(target), target.stat().st_mtime_ns
        user = ["setpriv", "--reuid", "1000", "--regid", "1000", "--clear-groups"]
        output = run(*user, sys.executable, "-c", UNPRIVILEGED, target, other)
        reason = "owner, mode or attributes could not be preserved: Operation not permitted"
        assert output == f"refused: {reason}\n"
        assert (properties(target), target.stat().st_mtime_ns) == before
        assert target.read_bytes() == OLD
        assert names(directory) == {"target", "other"}
        assert other.read_bytes() == b"new"


REPLACE = """
import sys
from oddline.engine.save import SaveError, read_target, replace
for name in sys.argv[1:]:
    target = read_target(name)
    try:
        print(replace(target, b"new"))
    except SaveError as error:
        print("refused:", error)
"""


def test_owner_that_the_container_does_not_know(tmp_path: Path) -> None:
    """The system shows 1234 as 65534 there, which is the number of another user."""
    owners = {"known": "0:0", "user": "1234:0", "group": "0:1234", "list": "0:0", "nobody": "65534"}
    paths = {name: tmp_path / name for name in owners}
    for name, path in paths.items():
        path.write_bytes(OLD)
        run("chown", owners[name], path)
    run("setfacl", "-m", "u:1234:r", paths["list"])
    before = [properties(path) for path in paths.values()]
    maps = [f"--map-{kind}={number}:{number}:1" for kind in ("users", "groups") for number in IDS]
    command = ["unshare", "--user", *maps, "--setuid", "0", "--setgid", "0"]
    results = run(*command, sys.executable, "-c", REPLACE, *paths.values()).splitlines()
    unseen = "refused: owner or group of the file cannot be seen in this container"
    assert results[:3] == ["True", unseen, unseen]
    assert results[3].startswith("refused: owner, mode or attributes could not be preserved")
    assert results[4] == unseen
    assert [properties(path) for path in paths.values()] == before
    contents = [path.read_bytes() for path in paths.values()]
    assert contents == [b"new", OLD, OLD, OLD, OLD]


@pytest.mark.parametrize(
    ("ranges", "is_unknown"),
    [
        ("0 0 4294967295\n", False),
        ("0 100000 65536\n", True),
        ("0 1000 1\n1 100000 65536\n", True),
        ("0 0 65534\n65534 65534 4294901761\n", False),
    ],
)
def test_nobody_is_known_if_all_users_are(
    ranges: str, is_unknown: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {"/proc/sys/kernel/overflowuid": "65534\n", "/proc/self/uid_map": ranges}
    monkeypatch.setattr(Path, "read_text", lambda path, _: files[str(path)])
    assert save._can_be_unknown(65534, "uid") is is_unknown
    assert not save._can_be_unknown(0, "uid")


@pytest.mark.parametrize("name", ["security.ima", "security.evm"])
def test_signed_file_is_refused(name: str, target: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    signed = {name: b"signature of the old content"}
    monkeypatch.setattr(save, "_attributes", lambda _: signed)
    with pytest.raises(SaveError, match="signed"):
        replace(read_target(str(target)), NEW)
    assert target.read_bytes() == OLD


@pytest.mark.parametrize("name", ["fchown", "fchmod", "setxattr", "removexattr"])
def test_a_property_that_the_system_silently_ignores_is_noticed(
    name: str, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Some file systems accept such a call without doing anything."""
    run("chown", "1234:2345", target)
    run("setfattr", "-n", "user.note", "-v", "text", target)
    run("setfacl", "-d", "-m", "u:1111:rw", target.parent)
    before = properties(target)
    loaded = read_target(str(target))
    monkeypatch.setattr(os, name, lambda *_: None)
    with pytest.raises(SaveError, match="could not be preserved"):
        replace(loaded, NEW)
    monkeypatch.undo()
    assert (target.read_bytes(), properties(target)) == (OLD, before)
    assert names(target.parent) == {"target"}


def test_file_system_without_attributes(target: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_: int) -> list[str]:
        raise OSError(errno.ENOTSUP, "not supported")

    monkeypatch.setattr(os, "listxattr", fail)
    assert replace(read_target(str(target)), NEW)
    assert target.read_bytes() == NEW


@pytest.mark.parametrize("number", [errno.EPERM, errno.EACCES, errno.EIO, errno.E2BIG])
def test_attributes_that_cannot_be_listed(
    number: int, rich_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """They must not count as missing, because saving would lose them."""

    def fail(_: int) -> list[str]:
        raise OSError(number, os.strerror(number))

    loaded, before = read_target(str(rich_target)), properties(rich_target)
    monkeypatch.setattr(os, "listxattr", fail)
    with pytest.raises(InputError):
        read_target(str(rich_target))
    with pytest.raises(SaveError):
        replace(loaded, NEW)
    assert (rich_target.read_bytes(), properties(rich_target)) == (OLD, before)


@pytest.mark.parametrize("is_reversed", [False, True])
def test_a_user_keeps_attributes_of_a_read_only_file(
    is_reversed: bool, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The access control list would forbid the owner to set the other attributes after it."""
    run("setfacl", "-m", "u:7:r", target)
    run("setfattr", "-n", "user.note", "-v", "text", target)
    target.chmod(0o444)
    before = properties(target)
    listed, was_set = os.listxattr, []

    def set_one(descriptor: int, name: str, value: bytes) -> None:
        was_set.append(name)
        original(descriptor, name, value)

    original = os.setxattr
    # The order in which they are listed depends on the file system.
    monkeypatch.setattr(os, "listxattr", lambda file: sorted(listed(file), reverse=is_reversed))
    monkeypatch.setattr(os, "setxattr", set_one)
    assert replace(read_target(str(target)), NEW)
    kinds = [name for name in was_set if name.startswith(("user.", "system."))]
    assert kinds == ["user.note", "system.posix_acl_access"]
    assert properties(target) == before


@pytest.mark.parametrize("default", ["", "u::r"], ids=["no default list", "default list"])
def test_a_user_saves_an_own_read_only_file(default: str) -> None:
    """The system checks the right to set attributes only for users, not for root."""
    with tempfile.TemporaryDirectory(dir="/dev/shm") as name:
        target = Path(name) / "target"
        target.write_bytes(OLD)
        run("setfacl", "-m", "u:7:r", target)
        run("setfattr", "-n", "user.note", "-v", "text", target)
        run("chown", "-R", "1000:1000", name)
        target.chmod(0o444)
        if default:
            run("setfacl", "-d", "-m", default, name)
        before = properties(target)
        user = ["setpriv", "--reuid", "1000", "--regid", "1000", "--clear-groups"]
        assert run(*user, sys.executable, "-c", REPLACE, target) == "True\n"
        assert (target.read_bytes(), properties(target)) == (b"new", before)


# --- Links ----------------------------------------------------------------------------------------


def test_the_file_behind_a_symbolic_link_is_written(
    target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = target.parent / "links"
    directory.mkdir()
    second, first = directory / "second", directory / "first"
    second.symlink_to("../target")
    first.symlink_to(second)
    loaded = read_target(str(first))
    assert (loaded.name, loaded.path, loaded.is_link) == (str(first), target, True)
    assert not read_target(f"{directory}/../target").is_link
    assert not read_target(f"/{target}").is_link
    (target.parent / "linked").symlink_to(target.parent)
    assert read_target(f"{target.parent}/linked/target").is_link
    renamed = []
    rename = os.replace

    def noted(old: Path, new: Path) -> None:
        renamed.append((old.parent, new))
        rename(old, new)

    # The directory of the link can belong to another file system, where a rename would fail.
    monkeypatch.setattr(os, "replace", noted)
    assert replace(loaded, NEW)
    assert renamed == [(target.parent, target)]
    assert (first.readlink(), second.readlink()) == (second, Path("../target"))
    assert target.read_bytes() == NEW
    assert not target.is_symlink()
    assert names(directory) == {"first", "second"}


def test_hard_links_are_counted_and_keep_the_old_content(target: Path) -> None:
    assert read_target(str(target)).links == 1
    other = target.parent / "other"
    other.hardlink_to(target)
    loaded = read_target(str(target))
    assert loaded.links == 2
    assert replace(loaded, NEW)
    assert (target.read_bytes(), other.read_bytes()) == (NEW, OLD)


# --- Changes by somebody else ---------------------------------------------------------------------


def change_content(path: Path) -> None:
    """Keep the size and set the old time again, as if to hide the change."""
    status = path.stat()
    path.write_bytes(OLD.replace(b"old", b"OLD"))
    os.utime(path, ns=(status.st_atime_ns, status.st_mtime_ns))


def exchange(path: Path) -> None:
    other = path.with_name("exchanged")
    shutil.copy2(path, other)
    other.replace(path)


def turn_into_a_link(path: Path) -> None:
    elsewhere = path.rename(path.with_name("elsewhere"))
    path.symlink_to(elsewhere)


def turn_into_a_pipe(path: Path) -> None:
    path.unlink()
    os.mkfifo(path)


@pytest.mark.parametrize(
    "change",
    [
        change_content,
        exchange,
        turn_into_a_link,
        turn_into_a_pipe,
        Path.unlink,
        Path.touch,
        lambda path: path.chmod(0o600),
        lambda path: run("setfattr", "-n", "user.note", "-v", "text", path),
    ],
    ids=["content", "exchanged", "link", "pipe", "removed", "time", "mode", "attribute"],
)
def test_a_change_since_loading_is_never_overwritten(
    change: Callable[[Path], object], target: Path
) -> None:
    loaded = read_target(str(target))
    change(target)
    found = names(target.parent)
    before = target.read_bytes() if target.is_file() else None
    with pytest.raises(SaveError):
        replace(loaded, NEW)
    assert (target.read_bytes() if target.is_file() else None) == before
    assert names(target.parent) == found


@pytest.mark.parametrize(
    "change",
    [
        lambda path: path.chmod(0o600),
        lambda path: run("setfattr", "-n", "user.note", "-v", "text", path),
        lambda path: path.write_bytes(OLD.swapcase()),
        lambda path: run("chgrp", "7", path),
        lambda path: run("chown", "7", path),
        lambda path: run("setfacl", "-m", "u:7:r", path),
    ],
    ids=["mode", "attribute", "content", "group", "owner", "access control list"],
)
def test_a_change_within_the_same_clock_tick_is_not_overwritten(
    change: Callable[[Path], object], target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two changes can have the same time, because the clock for it only counts milliseconds."""
    monkeypatch.setattr(save, "_state", lambda _: ())
    loaded = read_target(str(target))
    change(target)
    before = properties(target), target.read_bytes()
    with pytest.raises(SaveError, match="changed by somebody else"):
        replace(loaded, NEW)
    assert (properties(target), target.read_bytes()) == before


def test_an_error_of_the_random_numbers_is_reported(
    target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_: int) -> str:
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(secrets, "token_hex", fail)
    with pytest.raises(SaveError):
        replace(read_target(str(target)), NEW)
    assert target.read_bytes() == OLD


def test_a_change_that_the_system_does_not_record_is_not_overwritten() -> None:
    """Writing to a page in memory that has been written to before does not set any time."""
    # On this file system the page is never written to a disk in the meantime.
    with tempfile.TemporaryDirectory(dir="/dev/shm") as name:
        path = Path(name) / "target"
        path.write_bytes(OLD)
        with path.open("r+b") as file, mmap.mmap(file.fileno(), 0) as memory:
            memory[:3] = b"old"
            loaded = read_target(str(path))
            memory[:3] = b"OLD"
            now = read_target(str(path))
            assert (now.state, now.content[:3], loaded.content[:3]) == (
                loaded.state,
                b"OLD",
                b"old",
            )
            with pytest.raises(SaveError, match="changed by somebody else"):
                replace(loaded, NEW)
        assert path.read_bytes() == b"OLD" + OLD[3:]
        assert names(path.parent) == {"target"}


def test_working_directory_that_is_gone(target: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = target.parent / "gone"
    directory.mkdir()
    monkeypatch.chdir(directory)
    loaded = read_target("../target")
    directory.rmdir()
    with pytest.raises(SaveError, match="No such file or directory"):
        replace(loaded, NEW)
    with pytest.raises(SaveError, match="cannot write to the directory"):
        create(Path("new"), NEW)
    assert (target.read_bytes(), names(target.parent)) == (OLD, {"target"})
    assert create(target.parent / "new", NEW)
    assert (target.parent / "new").read_bytes() == NEW


def test_name_that_cannot_be_written(tmp_path: Path) -> None:
    """In other encodings than UTF-8 that can be any letter."""
    with pytest.raises(SaveError, match="characters that the system cannot write"):
        create(tmp_path / "\ud800", NEW)
    assert names(tmp_path) == set()


def test_a_change_during_saving_is_not_overwritten(
    rich_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The last look at the target comes directly before the replacement."""
    before = properties(rich_target)
    loaded = read_target(str(rich_target))
    calls = calls_of(lambda: replace(loaded, NEW), monkeypatch)
    last_look = max(n for n, name in enumerate(calls[: calls.index("replace")]) if name == "open")
    assert calls.index("fsync") < last_look
    for number in range(1, last_look + 2):
        loaded = restore(rich_target, before)
        with monkeypatch.context() as patch:
            change = Faulty(number, lambda *_: change_content(rich_target))
            patch.setattr(save, "os", change)
            with pytest.raises(SaveError, match="changed by somebody else"):
                replace(loaded, NEW)
        assert rich_target.read_bytes() == OLD.replace(b"old", b"OLD")
        assert names(rich_target.parent) == {"target"}


def test_a_link_that_leads_elsewhere_since_loading(target: Path) -> None:
    link, other = target.parent / "link", target.parent / "other"
    other.write_bytes(b"other\n")
    link.symlink_to(target)
    loaded = read_target(str(link))
    link.unlink()
    link.symlink_to(other)
    with pytest.raises(SaveError, match="changed by somebody else"):
        replace(loaded, NEW)
    assert (target.read_bytes(), other.read_bytes()) == (OLD, b"other\n")


def test_a_link_that_is_changed_while_saving(
    rich_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At any time before the last look at the properties."""
    before = properties(rich_target)
    link, other = rich_target.with_name("link"), rich_target.with_name("other")
    other.write_bytes(b"other\n")

    def lead_to(path: Path) -> None:
        link.unlink(missing_ok=True)
        link.symlink_to(path)

    lead_to(rich_target)
    calls = calls_of(lambda: replace(read_target(str(link)), OLD), monkeypatch)
    loading = len(calls_of(lambda: read_target(str(link)), monkeypatch))
    looks = [place for place, name in enumerate(calls[: calls.index("replace")]) if name == "fstat"]
    for number in range(1, looks[-1] - loading + 1):
        restore(rich_target, before)
        lead_to(rich_target)
        loaded = read_target(str(link))
        with monkeypatch.context() as patch:
            patch.setattr(save, "os", Faulty(number, lambda *_: lead_to(other)))
            with pytest.raises(SaveError):
                replace(loaded, NEW)
        assert (rich_target.read_bytes(), other.read_bytes()) == (OLD, b"other\n")
        assert names(rich_target.parent) == {"target", "link", "other"}


@pytest.mark.parametrize(
    "change",
    [lambda path: path.chmod(0o600), lambda path: os.setxattr(path, "user.note", b"text")],
    ids=["mode", "attribute"],
)
def test_a_change_while_the_content_is_read_for_the_last_time(
    change: Callable[[Path], None], target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also in the clock tick of the change before."""
    monkeypatch.setattr(save, "_state", lambda _: ())
    loaded, read = read_target(str(target)), os.read

    def read_and_change(descriptor: int, size: int) -> bytes:
        change(target)
        return read(descriptor, size)

    monkeypatch.setattr(os, "read", read_and_change)
    with pytest.raises(SaveError, match="changed by somebody else"):
        replace(loaded, NEW)
    assert target.read_bytes() == OLD


def test_change_while_reading(target: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    read = os.read

    def read_and_change(descriptor: int, size: int) -> bytes:
        part = read(descriptor, size)
        if part:
            target.write_bytes(NEW)
        return part

    monkeypatch.setattr(os, "read", read_and_change)
    with pytest.raises(InputError, match="changed while it was read"):
        read_target(str(target))


@pytest.mark.parametrize("kind", ["missing", "directory", "fifo", "loop", "device"])
def test_what_cannot_be_a_target(kind: str, tmp_path: Path) -> None:
    path = tmp_path / "x"
    if kind == "directory":
        path.mkdir()
    elif kind == "fifo":
        os.mkfifo(path)
    elif kind == "loop":
        path.symlink_to(path)
    with pytest.raises(InputError):
        read_target("/dev/null" if kind == "device" else str(path))


# --- Interruptions --------------------------------------------------------------------------------


class Call(Protocol):
    def __call__(self, *arguments: object, **options: object) -> object: ...


class Faulty:
    """Behaves like the module os, but something happens at the call with a certain number."""

    def __init__(self, number: int, event: Callable[[str, tuple[object, ...]], None]) -> None:
        self.number = number
        self.event = event
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> object:
        original: object = getattr(os, name)
        if not callable(original) or name in {"PathLike", "stat_result"}:
            return original
        call = cast(Call, original)

        def counted(*arguments: object, **options: object) -> object:
            self.calls.append(name)
            if len(self.calls) == self.number:
                self.event(name, arguments)
            return call(*arguments, **options)

        return counted


def fail(_: str, __: tuple[object, ...]) -> None:
    raise OSError(errno.EIO, "simulated error")


def fail_after_a_part(name: str, arguments: tuple[object, ...]) -> None:
    if name == "write":
        descriptor, data = arguments
        assert isinstance(descriptor, int)
        assert isinstance(data, memoryview)
        os.write(descriptor, data[: len(data) // 2])
    raise OSError(errno.ENOSPC, "simulated full disk")


def kill(name: str, arguments: tuple[object, ...]) -> None:
    with pytest.raises(OSError, match="simulated"):
        fail_after_a_part(name, arguments)
    os.kill(os.getpid(), signal.SIGKILL)


@pytest.fixture
def rich_target(target: Path) -> Path:
    """Its replacement needs every kind of call."""
    run("chown", "1234:2345", target)
    run("setfattr", "-n", "user.note", "-v", "text", target)
    run("setfacl", "-d", "-m", "u:1111:rw", target.parent)
    return target


def calls_of(function: Callable[[], object], monkeypatch: pytest.MonkeyPatch) -> list[str]:
    counter = Faulty(0, fail)
    with monkeypatch.context() as patch:
        patch.setattr(save, "os", counter)
        function()
    return counter.calls


def restore(path: Path, before: tuple[str, str, str]) -> Target:
    """Make a new file with the old content and properties."""
    path.unlink()
    path.write_bytes(OLD)
    run("setfacl", "-b", path)
    run("chown", "1234:2345", path)
    run("chmod", "644", path)
    run("setfattr", "-n", "user.note", "-v", "text", path)
    assert properties(path) == before
    return read_target(str(path))


def test_a_directory_that_is_exchanged_for_a_moment(
    rich_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The new file must not get the properties of a file that only had the path in between."""
    directory = rich_target.parent
    aside, other = directory.with_name("aside"), directory.with_name("other")
    other.mkdir()
    (other / "target").write_bytes(OLD)
    is_exchanged = False

    def exchange_directories(*_: object) -> None:
        nonlocal is_exchanged
        directory.rename(aside)
        other.rename(directory)
        aside.rename(other)
        is_exchanged = not is_exchanged
        faulty.number = numbers[1]

    loaded = read_target(str(rich_target))
    count = len(calls_of(lambda: replace(loaded, OLD), monkeypatch))
    outcomes = set()
    for numbers in itertools.combinations(range(1, count + 1), 2):
        loaded = read_target(str(rich_target))
        faulty = Faulty(numbers[0], exchange_directories)
        with monkeypatch.context() as patch:
            patch.setattr(save, "os", faulty)
            try:
                replace(loaded, NEW)
            except SaveError:
                outcomes.add("refused")
            else:
                outcomes.add("saved")
        if is_exchanged:
            exchange_directories()
        assert read_target(str(rich_target)).properties == loaded.properties
        assert (other / "target").read_bytes() == OLD
    assert outcomes == {"refused", "saved"}


@pytest.mark.parametrize("event", [fail, fail_after_a_part], ids=["error", "full-disk"])
def test_an_error_at_every_call_leaves_the_old_or_the_new_file(
    event: Callable[[str, tuple[object, ...]], None],
    rich_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = properties(rich_target)
    loaded = read_target(str(rich_target))
    calls = calls_of(lambda: replace(loaded, NEW), monkeypatch)
    assert {"write", "fchown", "setxattr", "removexattr", "fchmod", "fsync", "replace"} <= {*calls}
    outcomes = []
    for number in range(1, len(calls) + 1):
        loaded = restore(rich_target, before)
        with monkeypatch.context() as patch:
            patch.setattr(save, "os", Faulty(number, event))
            try:
                outcome = "confirmed" if replace(loaded, NEW) else "not confirmed"
            except SaveError:
                outcome = "refused"
        outcomes.append(outcome)
        assert rich_target.read_bytes() == (OLD if outcome == "refused" else NEW)
        assert properties(rich_target) == before
        assert names(rich_target.parent) == {"target"}
    # Up to the replacement an error prevents it. Afterwards it is done, maybe unconfirmed.
    done = calls.index("replace") + 1
    assert outcomes[:done] == ["refused"] * done
    assert "refused" not in outcomes[done:]
    assert "not confirmed" in outcomes[done:]


@pytest.mark.parametrize("error", [MemoryError, KeyboardInterrupt])
def test_any_other_exception_leaves_the_old_or_the_new_file(
    error: type[BaseException], rich_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupt(_: str, __: tuple[object, ...]) -> None:
        raise error

    before = properties(rich_target)
    loaded = read_target(str(rich_target))
    calls = calls_of(lambda: replace(loaded, NEW), monkeypatch)
    for number in range(1, len(calls) + 1):
        loaded = restore(rich_target, before)
        with monkeypatch.context() as patch:
            patch.setattr(save, "os", Faulty(number, interrupt))
            with pytest.raises(error):
                replace(loaded, NEW)
        is_done = number > calls.index("replace") + 1
        assert rich_target.read_bytes() == (NEW if is_done else OLD)
        assert properties(rich_target) == before
        assert names(rich_target.parent) == {"target"}


def test_a_file_that_is_left_over_does_not_prevent_the_next_attempt(
    target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded = read_target(str(target))
    number = calls_of(lambda: replace(loaded, OLD), monkeypatch).index("replace") + 1
    loaded = read_target(str(target))
    process = os.fork()
    if process == 0:
        monkeypatch.setattr(save, "os", Faulty(number, kill))
        replace(loaded, NEW)
        os._exit(0)
    os.waitpid(process, 0)
    assert len(names(target.parent)) == 2
    assert replace(loaded, NEW)
    assert target.read_bytes() == NEW


def test_large_files_are_read_and_written_completely(target: Path) -> None:
    """The system reads and writes a file in several parts."""
    rng = random.Random(1)
    old, new = rng.randbytes((5 << 19) + 3), rng.randbytes((7 << 19) + 5)
    target.write_bytes(old)
    loaded = read_target(str(target))
    assert loaded.content == old
    assert replace(loaded, new)
    assert target.read_bytes() == new
    assert create(target.with_name("new"), new)
    assert target.with_name("new").read_bytes() == new


def test_a_sudden_end_at_every_call_leaves_the_old_or_the_new_file(
    rich_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = properties(rich_target)
    loaded = read_target(str(rich_target))
    calls = calls_of(lambda: replace(loaded, NEW), monkeypatch)
    for number in range(1, len(calls) + 1):
        loaded = restore(rich_target, before)
        process = os.fork()
        if process == 0:
            monkeypatch.setattr(save, "os", Faulty(number, kill))
            replace(loaded, NEW)
            os._exit(0)
        assert os.waitstatus_to_exitcode(os.waitpid(process, 0)[1]) == -signal.SIGKILL
        is_done = number > calls.index("replace") + 1
        assert rich_target.read_bytes() == (NEW if is_done else OLD)
        assert properties(rich_target) == before
        # What is left over cannot be mistaken for the file and is not readable for others.
        for name in names(rich_target.parent) - {"target"}:
            assert name.startswith(".oddline-")
            left = rich_target.with_name(name).stat()
            assert left.st_mode & 0o777 & ~0o644 == 0
            assert left.st_mode & 0o777 == 0o600 or number > calls.index("fchmod") + 1
            rich_target.with_name(name).unlink()


CHANGING = {"write", "fchown", "setxattr", "removexattr", "fchmod"}


def test_attribute_that_cannot_be_read(target: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The others must not get lost because of it."""
    run("setfattr", "-n", "user.note", "-v", "text", target)
    loaded = read_target(str(target))

    def fail(*_: object) -> bytes:
        raise OSError(errno.ENOTSUP, "not supported")

    monkeypatch.setattr(os, "getxattr", fail)
    with pytest.raises(SaveError):
        replace(loaded, NEW)
    assert target.read_bytes() == OLD


class Synced:
    """Behaves like the module os and remembers what was synced, and what it was like then."""

    def __init__(self) -> None:
        self.states: list[tuple[int, int, int, bytes]] = []

    def __getattr__(self, name: str) -> object:
        return self.sync if name == "fsync" else getattr(os, name)

    def sync(self, descriptor: int) -> None:
        status = os.fstat(descriptor)
        # The descriptor of a new file cannot be read, but its name in /proc can.
        path = Path(f"/proc/self/fd/{descriptor}")
        content = path.read_bytes() if path.is_file() else b""
        self.states.append((status.st_ino, status.st_uid, status.st_mode, content))
        os.fsync(descriptor)


def state(path: Path) -> tuple[int, int, int, bytes]:
    status = path.stat()
    content = path.read_bytes() if path.is_file() else b""
    return status.st_ino, status.st_uid, status.st_mode, content


@pytest.mark.parametrize("way", ["target", "link", "new file"])
def test_the_complete_file_and_then_its_directory_are_synced(
    way: str,
    rich_target: Path,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Otherwise a power failure could leave an empty file although it counts as saved."""
    run("chmod", "640", rich_target)
    link = tmp_path_factory.mktemp("elsewhere") / "link"
    link.symlink_to(rich_target)
    new = rich_target.with_name("new")
    loaded = read_target(str(link if way == "link" else rich_target))
    synced = Synced()
    with monkeypatch.context() as patch:
        patch.setattr(save, "os", synced)
        assert create(new, NEW) if way == "new file" else replace(loaded, NEW)
    file = new if way == "new file" else rich_target
    assert file.read_bytes() == NEW
    assert synced.states == [state(file), state(file.parent)]


@pytest.mark.parametrize("kind", ["file", "link"])
def test_an_existing_file_with_the_temporary_name_is_not_touched(
    kind: str, target: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(secrets, "token_hex", lambda _: "taken")
    other, taken = tmp_path / "other", tmp_path / ".oddline-taken"
    other.write_bytes(b"other\n")
    if kind == "file":
        taken.write_bytes(b"other\n")
    else:
        taken.symlink_to(other)
    attempts: tuple[Callable[[], bool], ...] = (
        lambda: replace(read_target(str(target)), NEW),
        lambda: create(tmp_path / "new", NEW),
    )
    for attempt in attempts:
        with pytest.raises(SaveError):
            attempt()
        assert taken.is_symlink() == (kind == "link")
        assert (taken.read_bytes(), other.read_bytes()) == (b"other\n", b"other\n")
        assert target.read_bytes() == OLD
        assert not (tmp_path / "new").exists()


def test_content_is_written_completely_and_synced_before_the_replacement(
    rich_target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target, write = rich_target, os.write
    calls = calls_of(lambda: replace(read_target(str(target)), OLD), monkeypatch)
    assert {*calls} >= CHANGING
    assert calls.index("write") < calls.index("fsync") < calls.index("replace")
    # Content and properties
    last = max(place for place, name in enumerate(calls) if name in CHANGING)
    assert last < calls.index("fsync")
    assert "fsync" in calls[calls.index("replace") :]
    monkeypatch.setattr(os, "write", lambda descriptor, data: write(descriptor, data[:7]))
    assert replace(read_target(str(target)), NEW)
    assert target.read_bytes() == NEW


# --- Another place --------------------------------------------------------------------------------


def test_create_makes_a_private_new_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "new"
    # The content and then the directory
    assert calls_of(lambda: create(path, NEW), monkeypatch).count("fsync") == 2
    path.unlink()
    assert create(path, NEW)
    assert path.read_bytes() == NEW
    assert run("stat", "-c", "%a", path) == "600\n"


@pytest.fixture
def occupied(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "occupied"
    path.symlink_to(tmp_path / "missing")
    yield path
    assert not (tmp_path / "missing").exists()


def test_create_never_overwrites(target: Path, occupied: Path) -> None:
    for path in (target, occupied, target.parent, target / "x", target.parent / "missing" / "x"):
        with pytest.raises(SaveError):
            create(path, NEW)
    assert target.read_bytes() == OLD


def test_an_error_at_every_call_of_create_leaves_nothing_or_the_complete_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "new"
    calls = calls_of(lambda: create(path, NEW), monkeypatch)
    outcomes = []
    for number in range(1, len(calls) + 1):
        path.unlink(missing_ok=True)
        with monkeypatch.context() as patch:
            patch.setattr(save, "os", Faulty(number, fail_after_a_part))
            try:
                outcome = "confirmed" if create(path, NEW) else "not confirmed"
            except SaveError:
                outcome = "refused"
                assert not path.exists()
            else:
                assert path.read_bytes() == NEW
        outcomes.append(outcome)
        for name in names(tmp_path) - {"new"}:
            # Only if removing it was the call that failed
            assert calls[number - 1] == "unlink"
            (tmp_path / name).unlink()
    done = calls.index("link") + 1
    assert outcomes[:done] == ["refused"] * done
    # An error while removing the temporary name does no harm.
    assert outcomes[done:] == [
        "confirmed" if name == "unlink" else "not confirmed" for name in calls[done:]
    ]


def test_a_sudden_end_at_every_call_of_create_leaves_nothing_or_the_complete_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "new"
    calls = calls_of(lambda: create(path, NEW), monkeypatch)
    for number in range(1, len(calls) + 1):
        path.unlink(missing_ok=True)
        process = os.fork()
        if process == 0:
            monkeypatch.setattr(save, "os", Faulty(number, kill))
            create(path, NEW)
            os._exit(0)
        assert os.waitstatus_to_exitcode(os.waitpid(process, 0)[1]) == -signal.SIGKILL
        assert path.exists() == (number > calls.index("link") + 1)
        assert not path.exists() or path.read_bytes() == NEW
        for name in names(tmp_path) - {"new"}:
            assert name.startswith(".oddline-")
            assert (tmp_path / name).stat().st_mode & 0o777 == 0o600
            (tmp_path / name).unlink()
