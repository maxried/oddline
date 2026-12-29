"""The search for a base version, in an invented root directory of a Debian system."""

import bz2
import gzip
import hashlib
import io
import lzma
import os
import re
import tarfile
import zlib
from collections.abc import Callable
from pathlib import Path
from random import Random

import pytest

from oddline.engine import base
from oddline.engine.base import APT_CACHE, DPKG_STATUS, UCF_CACHE, Search, find_candidates

PATH = "/etc/my app/app.conf"
CACHED = ":etc:my app:app.conf"
OLD, NEW = b"version 1\n", b"version 2\n"


def parts_as_package(*parts: tuple[str, bytes]) -> bytes:
    """Build an ar archive."""
    result = b"!<arch>\n"
    for title, body in parts:
        header = f"{title:<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(body):<10}`\n"
        result += header.encode() + body + b"\n" * (len(body) % 2)
    return result


def files_as_tar(content: bytes, name: str) -> bytes:
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        directory = tarfile.TarInfo("./etc")
        directory.type = tarfile.DIRTYPE
        archive.addfile(directory)
        member = tarfile.TarInfo(name)
        member.size = len(content)
        archive.addfile(member, io.BytesIO(content))
    return data.getvalue()


def package(content: bytes, name: str = f".{PATH}") -> bytes:
    """Build a .deb file: an ar archive with a tar archive in it."""
    return parts_as_package(
        ("debian-binary", b"2.0\n"),
        ("control.tar.xz", b"odd"),
        ("data.tar.xz", lzma.compress(files_as_tar(content, name))),
    )


@pytest.fixture
def root(tmp_path: Path) -> Path:
    status = tmp_path / DPKG_STATUS
    status.parent.mkdir(parents=True)
    status.write_text(
        "Package: other\nStatus: install ok installed\nVersion: 9\n"
        "Conffiles:\n /etc/other 0123 obsolete\n\n"
        "Package: app\nStatus: install ok installed\nVersion: 1:1.0-1\nDescription: text\n"
        f" Conffiles: this is not the field\nConffiles:\n /etc/x 00\n"
        f" {PATH} {hashlib.md5(OLD).hexdigest()} obsolete remove-on-upgrade\nHomepage: x\n\n",
        "utf-8",
    )
    (tmp_path / APT_CACHE).mkdir(parents=True)
    (tmp_path / UCF_CACHE).mkdir(parents=True)
    return tmp_path


def test_packages_and_ucf(root: Path) -> None:
    apt = root / APT_CACHE
    (apt / "app_1%3a0.9-1_amd64.deb").write_bytes(package(NEW))
    (apt / "app_1%3a1.0-1_amd64.deb").write_bytes(package(OLD))
    (apt / "app-extra_5_amd64.deb").write_bytes(package(b"unrelated\n"))
    (apt / "app_7_amd64.deb").write_bytes(package(OLD, "./etc/another"))
    (root / UCF_CACHE / ":etc:my app:app.conf").write_bytes(NEW)
    search = find_candidates(PATH, root)
    assert search.problems == ()
    found = [(c.content, c.is_verified) for c in search.candidates]
    assert found == [(OLD, True), (NEW, False), (NEW, False)]
    origins = [c.origin for c in search.candidates]
    assert origins[0].endswith("app_1%3a1.0-1_amd64.deb, package app version 1:1.0-1")
    assert "ucf" in origins[1]
    assert origins[2].endswith("version 1:0.9-1")


def test_what_cannot_be_read_is_named(root: Path) -> None:
    apt = root / APT_CACHE
    good = package(OLD)
    (apt / "app_1_amd64.deb").write_bytes(b"no package")
    (apt / "app_2_amd64.deb").write_bytes(good[:-60])
    (apt / "app_3_amd64.deb").write_bytes(good.replace(b"\xfd7zXZ", b"\x28\xb5\x2f\xfd\0"))
    (apt / "app_4_amd64.deb").write_bytes(good)
    (root / UCF_CACHE / ":etc:my app:app.conf").mkdir()
    search = find_candidates(PATH, root)
    assert [c.content for c in search.candidates] == [OLD]
    assert len(search.problems) == 4
    for name in ("app_1_", "app_2_", "app_3_", ":etc:"):
        assert any(name in problem for problem in search.problems)


@pytest.mark.parametrize("compress", [lzma.compress, gzip.compress, bz2.compress])
@pytest.mark.parametrize("damage", ["cut", "changed"])
def test_damaged_packages_are_named(
    compress: Callable[[bytes], bytes], damage: str, root: Path
) -> None:
    """The package is complete, but what is compressed in it is not."""
    data = compress(files_as_tar(Random(1).randbytes(200_000) + OLD, f".{PATH}"))
    middle = len(data) // 2
    broken = data[:middle] if damage == "cut" else data[:middle] + bytes(99) + data[middle + 99 :]
    file = root / APT_CACHE / "app_1_amd64.deb"
    file.write_bytes(parts_as_package(("data.tar", broken)))
    search = find_candidates(PATH, root)
    # Zeros in data that cannot be compressed can give other data; that is not a verified base.
    assert not any(candidate.is_verified for candidate in search.candidates)
    assert len(search.problems) + len(search.candidates) == 1
    assert damage == "changed" or search.candidates == ()


@pytest.mark.parametrize(
    "content",
    [
        b"!<arch>\n"
        + parts_as_package(("data.tar.xz", b""))[8:].replace(b"0         `", b"-60       `"),
        b"!<arch>\n"
        + parts_as_package(("data.tar.xz", b""))[8:].replace(b"0         `", b"          `"),
        b"!<arch>\n" + bytes(30),
        b"!<arch>\n",
        parts_as_package(("debian-binary", b"2.0\n")),
        parts_as_package(("data.tar.xz", b"")),
    ],
    ids=["negative size", "no size", "cut header", "empty", "no data", "empty data"],
)
def test_impossible_packages_are_named(content: bytes, root: Path) -> None:
    (root / APT_CACHE / "app_1_amd64.deb").write_bytes(content)
    search = find_candidates(PATH, root)
    assert search.candidates == ()
    (problem,) = search.problems
    assert "app_1_amd64.deb: " in problem


def tar_header(kind: bytes, size: int, real_size: int = 0) -> bytes:
    """Build a header with a right sum. Sizes that do not fit are stored in base 256."""
    member = tarfile.TarInfo(f".{PATH}")
    member.type, member.size = kind, size
    header = bytearray(member.tobuf(tarfile.GNU_FORMAT))
    if real_size:
        header[483:495] = b"\x80" + real_size.to_bytes(11, "big")
        header[148:156] = b" " * 8
        header[148:156] = b"%06o\0 " % sum(header)
    return bytes(header)


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (tar_header(tarfile.REGTYPE, 2**80), "too large"),
        (tar_header(tarfile.REGTYPE, base.LARGEST + 1), "too large"),
        (tar_header(tarfile.GNUTYPE_SPARSE, 10, 2**50) + bytes(512), "too large"),
        (tar_header(tarfile.GNUTYPE_LONGNAME, 2**80), ""),
        ((tar_header(tarfile.GNUTYPE_LONGNAME, 1) + b"x" + bytes(511)) * 5000, ""),
    ],
    ids=["huge", "too large", "sparse", "huge name", "many names"],
)
def test_hostile_archives_do_not_end_the_search(data: bytes, reason: str, root: Path) -> None:
    (root / APT_CACHE / "app_1_amd64.deb").write_bytes(
        parts_as_package(("data.tar", data + bytes(1024)))
    )
    (root / APT_CACHE / "app_2_amd64.deb").write_bytes(package(OLD))
    search = find_candidates(PATH, root)
    assert [candidate.content for candidate in search.candidates] == [OLD]
    (problem,) = search.problems
    assert re.search(rf"app_1_amd64.deb: \S.*{reason}$", problem)


def test_every_kind_of_error_of_a_package_is_named(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (root / APT_CACHE / "app_1_amd64.deb").write_bytes(package(OLD))
    for error in (MemoryError(), zlib.error("text"), OverflowError("text"), RecursionError("text")):

        def fail(*_: object, error: Exception = error, **__: object) -> None:
            raise error

        with monkeypatch.context() as patch:
            patch.setattr(tarfile, "open", fail)
            (problem,) = find_candidates(PATH, root).problems
        assert problem.endswith("app_1_amd64.deb: " + (str(error) or "MemoryError"))


@pytest.mark.parametrize(
    "place", [f"{APT_CACHE}/app_1_amd64.deb", f"{UCF_CACHE}/{CACHED}", DPKG_STATUS]
)
def test_pipes_are_named_and_not_read(place: str, root: Path) -> None:
    """Reading one would wait for a writer forever."""
    (root / place).unlink(missing_ok=True)
    os.mkfifo(root / place)
    (problem,) = find_candidates(PATH, root).problems
    assert problem.startswith(f"{root / place}: ")
    assert problem.endswith("is a pipe or a device")


@pytest.mark.parametrize(
    ("text", "damaged"),
    [
        ("Package: app\n", ""),
        ("Version: 1:1.0-1\n", ""),
        (hashlib.md5(OLD).hexdigest() + " ", ""),
        (hashlib.md5(OLD).hexdigest() + " obsolete remove-on-upgrade", ""),
    ],
)
def test_damaged_status_is_named(text: str, damaged: str, root: Path) -> None:
    status = root / DPKG_STATUS
    content = status.read_text("utf-8")
    assert text in content
    status.write_text(content.replace(text, damaged), "utf-8")
    (root / UCF_CACHE / CACHED).write_bytes(OLD)
    search = find_candidates(PATH, root)
    assert search.problems == (f"{status}: an entry is damaged",)
    assert [candidate.content for candidate in search.candidates] == [OLD]


@pytest.mark.parametrize(
    "damaged",
    [
        "Package: before\nVersion: 1\nConffiles:\n obsolete\n\n",
        f"Package: before\nConffiles:\n {PATH} 0123\n\n",
        f"Package: before\nVersion: 1\nConffiles:\n {PATH}\n\n",
        "Package: before\nDescription: \udcff\n\n",
    ],
)
def test_the_entry_of_another_package_does_not_matter(damaged: str, root: Path) -> None:
    status = root / DPKG_STATUS
    status.write_bytes(damaged.encode("utf-8", "surrogateescape") + status.read_bytes())
    (root / APT_CACHE / "app_1_amd64.deb").write_bytes(package(OLD))
    search = find_candidates(PATH, root)
    assert [(c.content, c.is_verified) for c in search.candidates] == [(OLD, True)]
    assert search.problems == ((f"{status}: an entry is damaged",) if PATH in damaged else ())


def test_files_whose_names_start_alike(root: Path) -> None:
    """The names are not quoted, so the end of one looks like the sum of another."""
    contents = {"/etc/my": OLD, PATH: NEW}
    lines = [f" {p} {hashlib.md5(c).hexdigest()} obsolete\n" for p, c in contents.items()]
    text = "Package: app\nVersion: 1\nConffiles:\n"
    for order in (lines, lines[::-1]):
        (root / DPKG_STATUS).write_text(text + "".join(order), "ascii")
        for path, content in (*contents.items(), ("/etc", OLD)):
            (root / UCF_CACHE / path.replace("/", ":")).write_bytes(content)
            search = find_candidates(path, root)
            assert [c.is_verified for c in search.candidates] == [path in contents]
            assert search.problems == ()


def test_status_after_a_crash_is_named(root: Path) -> None:
    status = root / DPKG_STATUS
    status.write_bytes(bytes(status.stat().st_size))
    assert find_candidates(PATH, root) == Search((), (f"{status}: is damaged",))


@pytest.mark.parametrize("place", [f"{UCF_CACHE}/{CACHED}", DPKG_STATUS, f"{APT_CACHE}/app_0_.deb"])
@pytest.mark.parametrize("size", [base.LARGEST_SOURCE + 1, 1 << 42])
def test_a_source_of_impossible_size_is_named(place: str, size: int, root: Path) -> None:
    """Only the size is set, so the file needs no space."""
    others = [f"{UCF_CACHE}/{CACHED}", f"{APT_CACHE}/app_1_amd64.deb"]
    (root / others[0]).write_bytes(OLD)
    (root / others[1]).write_bytes(package(OLD))
    with (root / place).open("ab") as file:
        file.truncate(size)
    search = find_candidates(PATH, root)
    assert search.problems == (f"{root / place}: is too large",)
    # Without the status nobody knows which package has the file.
    assert len(search.candidates) == (2 if "app_0_" in place else 1)


@pytest.mark.parametrize("place", [f"{UCF_CACHE}/{CACHED}", DPKG_STATUS, f"{APT_CACHE}/app_1_.deb"])
def test_a_link_to_nothing_is_named(place: str, root: Path) -> None:
    (root / place).unlink(missing_ok=True)
    (root / place).symlink_to("missing")
    assert find_candidates(PATH, root).problems == (f"{root / place}: No such file or directory",)


@pytest.mark.parametrize("compress", [bytes, lzma.compress, gzip.compress, bz2.compress])
def test_no_damage_is_passed_over(compress: Callable[[bytes], bytes], root: Path) -> None:
    """Whichever bit changes, there is a candidate or a problem, never silence."""
    rng = Random(1)
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        for name, content in (("./usr/x", OLD), (f".{PATH}", OLD), ("./usr/empty", b"")):
            member = tarfile.TarInfo(name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    file = root / APT_CACHE / "app_1_amd64.deb"
    for damaged_first in (True, False):
        for _ in range(150):
            changed = bytearray(data.getvalue() if damaged_first else compress(data.getvalue()))
            # Behind the last file there are only zeros up to the end.
            end = 5 * tarfile.BLOCKSIZE if damaged_first or compress is bytes else len(changed)
            changed[rng.randrange(end)] ^= 1 << rng.randrange(8)
            body = compress(bytes(changed)) if damaged_first else bytes(changed)
            file.write_bytes(parts_as_package(("data.tar", body)))
            search = find_candidates(PATH, root)
            assert search.problems or search.candidates


def test_damage_at_the_very_end_is_named(root: Path) -> None:
    """Behind the last header there are only zeros if the last file is empty."""
    data = bytearray(files_as_tar(b"", f".{PATH}"))
    data[tarfile.BLOCKSIZE] ^= 1
    (root / APT_CACHE / "app_1_amd64.deb").write_bytes(parts_as_package(("data.tar", bytes(data))))
    (problem,) = find_candidates(PATH, root).problems
    assert problem.endswith("the archive in the package is damaged")


@pytest.mark.parametrize("title", ["data.tar", "data.tar.gz", "data.tar.xz", "data.tar.bz2"])
def test_large_files_in_every_kind_of_package(title: str, root: Path) -> None:
    content = Random(1).randbytes(1 << 20)
    data = files_as_tar(content, f".{PATH}")
    if title.endswith("gz"):
        data = gzip.compress(data)
    elif title.endswith("xz"):
        data = lzma.compress(data)
    elif title.endswith("bz2"):
        data = bz2.compress(data)
    (root / APT_CACHE / "app_1_amd64.deb").write_bytes(parts_as_package((title, data)))
    search = find_candidates(PATH, root)
    assert [candidate.content for candidate in search.candidates] == [content]
    assert search.problems == ()


def test_a_link_in_a_package_is_no_base(root: Path) -> None:
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        archive.addfile(tarfile.TarInfo("./etc/y"), io.BytesIO())
        link = tarfile.TarInfo(f".{PATH}")
        link.type, link.linkname = tarfile.LNKTYPE, "./etc/y"
        archive.addfile(link)
    (root / APT_CACHE / "app_1_amd64.deb").write_bytes(
        parts_as_package(("data.tar", data.getvalue()))
    )
    assert find_candidates(PATH, root) == Search((), ())


def test_every_package_that_has_the_file_counts(root: Path) -> None:
    """A file can have moved from one package to another."""
    status = root / DPKG_STATUS
    md5 = hashlib.md5(NEW).hexdigest()
    text = f"Package: before\nVersion: 3\nConffiles:\n {PATH} {md5} obsolete\n\n"
    for content in (status.read_text("utf-8") + text, text + status.read_text("utf-8")):
        status.write_text(content, "utf-8")
        (root / APT_CACHE / "app_1_amd64.deb").write_bytes(package(OLD))
        (root / APT_CACHE / "before_3_amd64.deb").write_bytes(package(NEW))
        found = {(c.content, c.is_verified) for c in find_candidates(PATH, root).candidates}
        assert found == {(OLD, True), (NEW, True)}


@pytest.mark.parametrize("name", [PATH, PATH[1:], f".{PATH}"])
def test_names_in_a_package_can_start_in_three_ways(name: str, root: Path) -> None:
    (root / APT_CACHE / "app_1_amd64.deb").write_bytes(package(OLD, name))
    assert [c.content for c in find_candidates(PATH, root).candidates] == [OLD]


def test_directory_that_cannot_be_read_is_named(root: Path) -> None:
    (root / APT_CACHE).rmdir()
    (root / APT_CACHE).write_bytes(b"")
    (problem,) = find_candidates(PATH, root).problems
    assert problem == f"{root / APT_CACHE}: Not a directory"


def without_check_of_sizes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Older versions of tarfile go back for a negative size, again and again."""
    monkeypatch.setattr(tarfile.TarInfo, "_block", lambda _, count: -(-count // 512) * 512)


@pytest.mark.parametrize("size", [-512, -1536, -(10**6)])
@pytest.mark.parametrize("has_check", [True, False])
def test_a_negative_size_is_named_and_the_search_ends(
    size: int, has_check: bool, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not has_check:
        without_check_of_sizes(monkeypatch)
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        archive.addfile(tarfile.TarInfo("./etc"))
    record = f" size={size}\n"
    record = f"{len(record) + 2}{record}"
    damaged = data.getvalue()[:512]
    damaged += tar_header(tarfile.XHDTYPE, len(record)) + record.encode().ljust(512, b"\0")
    damaged += tar_header(tarfile.REGTYPE, len(OLD)) + OLD.ljust(512, b"\0") + bytes(1024)
    (root / APT_CACHE / "app_1_.deb").write_bytes(parts_as_package(("data.tar", damaged)))
    search = find_candidates(PATH, root)
    assert search.candidates == ()
    assert len(search.problems) == 1


def test_a_sparse_file_of_negative_size_does_not_go_on_forever(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Here tarfile gives the real size, which is not negative."""
    without_check_of_sizes(monkeypatch)
    data = tar_header(tarfile.DIRTYPE, 0) + tar_header(tarfile.GNUTYPE_SPARSE, -512, 10)
    data += bytes(1024)
    (root / APT_CACHE / "app_1_.deb").write_bytes(parts_as_package(("data.tar", data)))
    (problem,) = find_candidates(PATH, root).problems
    assert "negative" in problem


@pytest.mark.parametrize("name", ["/etc/a\u2028b", "/etc/a\fb", "/etc/a\x85b", "/etc/\udcff"])
def test_names_with_strange_characters(name: str, root: Path) -> None:
    status = root / DPKG_STATUS
    status.write_text(
        f"Package: app\nVersion: 1\nConffiles:\n {name} {hashlib.md5(NEW).hexdigest()}\n"
        f" {PATH} {hashlib.md5(OLD).hexdigest()}\n",
        "utf-8",
        "surrogateescape",
    )
    file = root / APT_CACHE / "app_1_.deb"
    for path, content in ((name, NEW), (PATH, OLD)):
        file.write_bytes(parts_as_package(("data.tar", files_as_tar(content, path))))
        (candidate,) = find_candidates(path, root).candidates
        assert (candidate.content, candidate.is_verified) == (content, True)


def test_a_package_for_two_architectures_is_searched_once(root: Path) -> None:
    status = root / DPKG_STATUS
    entry = f"Package: app\nVersion: 1\nConffiles:\n {PATH} {hashlib.md5(OLD).hexdigest()}\n"
    status.write_text(f"{entry}Architecture: amd64\n\n{entry}Architecture: i386\n", "utf-8")
    (root / APT_CACHE / "app_1_.deb").write_bytes(package(OLD))
    assert len(find_candidates(PATH, root).candidates) == 1


def test_other_files_beside_the_packages_do_not_matter(root: Path) -> None:
    (root / APT_CACHE / "app_1_.deb.old").write_bytes(b"no package")
    assert find_candidates(PATH, root) == Search((), ())


def test_a_cut_sum_verifies_nothing(root: Path) -> None:
    status = root / DPKG_STATUS
    sum_ = hashlib.md5(OLD).hexdigest()
    status.write_text(status.read_text("utf-8").replace(sum_, sum_[:9]), "utf-8")
    (root / APT_CACHE / "app_1_.deb").write_bytes(package(OLD))
    (candidate,) = find_candidates(PATH, root).candidates
    assert not candidate.is_verified


def test_the_last_of_two_members_with_one_name_counts(root: Path) -> None:
    """Unpacking overwrites the first one."""
    both = files_as_tar(NEW, PATH)[:1536] + files_as_tar(OLD, PATH)
    (root / APT_CACHE / "app_1_.deb").write_bytes(parts_as_package(("data.tar", both)))
    (candidate,) = find_candidates(PATH, root).candidates
    assert candidate.content == OLD


def test_nothing_to_find(root: Path, tmp_path: Path) -> None:
    assert find_candidates("/etc/unknown", root) == find_candidates(PATH, tmp_path / "empty")
    assert find_candidates("/etc/unknown", root).candidates == ()


@pytest.mark.parametrize("sum_", ["newconffile", "-"])
def test_unknown_sum_verifies_nothing(sum_: str, root: Path) -> None:
    status = root / DPKG_STATUS
    status.write_text(status.read_text().replace(hashlib.md5(OLD).hexdigest(), sum_))
    (root / APT_CACHE / "app_1_amd64.deb").write_bytes(package(OLD))
    assert [c.is_verified for c in find_candidates(PATH, root).candidates] == [False]
