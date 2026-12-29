"""JSON output and the command line."""

import base64
import itertools
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from oddline import __version__, cli
from oddline.cli import main
from oddline.engine import diff
from oddline.engine.diff import compare
from oddline.engine.model import Comparison, Entry, Line, Slot, Status, TextFile
from oddline.engine.profiles import NONE, select
from oddline.engine.read import source
from oddline.engine.report import to_json
from tests.contract import assert_document_is_right
from tests.corpus_files import all_pairs, real_pairs


def report(left: bytes, right: bytes) -> str:
    return to_json(compare([source("left", left), source("right", right)], NONE))


def assert_report_is_right(left: bytes, right: bytes) -> None:
    assert_document_is_right(report(left, right), left, right, __version__)


@pytest.mark.parametrize("name", all_pairs())
def test_report_of_corpus_files(name: str) -> None:
    left, right = all_pairs()[name]
    assert_report_is_right(left, right)
    assert_report_is_right(left, left)


@given(st.binary().map(lambda b: b.replace(b"\0", b"\n")), st.text("ab\n\r\x85é").map(str.encode))
def test_report_of_any_text(left: bytes, right: bytes) -> None:
    assert_report_is_right(left, right)
    assert_report_is_right(left, left)


@pytest.mark.parametrize("name", [name for name in real_pairs() if name.startswith("log-")])
def test_report_with_a_profile(name: str) -> None:
    left, right = real_pairs()[name]
    sources = [source("left", left), source("right", right)]
    document = to_json(compare(sources, select("dmesg", sources)))
    assert_document_is_right(document, left, right, __version__)
    statuses = [entry["status"][1] for entry in json.loads(document)["entries"]]
    assert statuses.count("masked") > 200


few_lines = st.lists(st.sampled_from([b"a\n", b"b\n", b"c\n"]), max_size=30).map(b"".join)


@given(few_lines, few_lines)
def test_report_of_similar_files(left: bytes, right: bytes) -> None:
    assert_report_is_right(left, right)


def test_report_of_all_short_files() -> None:
    files = [
        b"".join(c)
        for n in range(5)
        for c in itertools.product((b"a\n", b"b\n", b"c\r\n"), repeat=n)
    ]
    for left, right in itertools.product(files, repeat=2):
        assert_report_is_right(left, right)


def test_status_for_every_combination() -> None:
    """The reference is the second file."""
    lines = [[Line(1, b"A 1\n", "A\n")], [Line(1, b"A 2\n", "A\n")], [Line(1, b"B\n", "B\n")]]
    files = tuple(TextFile(str(n), tuple(file)) for n, file in enumerate(lines))
    here, moved = Slot(1, in_order=True), Slot(1, in_order=False)
    for slots, expected in [
        ((here, here, here), (Status.MASKED, Status.EQUAL, Status.CHANGED)),
        ((moved, moved, moved), (Status.MOVED, Status.MOVED, Status.MOVED_CHANGED)),
        ((here, here, moved), (Status.MASKED, Status.EQUAL, Status.MOVED_CHANGED)),
        ((None, here, None), (Status.REMOVED, Status.EQUAL, Status.REMOVED)),
        ((here, None, None), (Status.ADDED, None, None)),
    ]:
        comparison = Comparison(files, NONE, reference=1, entries=(Entry(slots),))
        assert (
            tuple(comparison.status(comparison.entries[0], file) for file in range(3)) == expected
        )


def test_json_says_what_the_comparison_says() -> None:
    """The entry is made by hand, with a reference that is not the first file."""
    files = (
        TextFile("left", (Line(1, b"a\n", "a\n"),)),
        TextFile("right", (Line(1, b"a\n", "a\n"),)),
    )
    slots = Slot(1, in_order=True), Slot(1, in_order=False)
    document = json.loads(to_json(Comparison(files, NONE, 1, (Entry(slots),))))
    assert document["reference"] == 1
    (entry,) = document["entries"]
    assert entry["status"] == ["moved", None]
    assert [line["in_order"] for line in entry["lines"]] == [True, False]


def test_merge_blocks_in_json() -> None:
    document = json.loads(report(b"a\nb\nc\n", b"a\nx\ny\nc\nd\n"))
    assert document["merge_blocks"] == [
        [{"start": 2, "count": 1}, {"start": 2, "count": 2}],
        [{"start": 4, "count": 0}, {"start": 5, "count": 1}],
    ]


def oddline(*arguments: str, stdin: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    command = [sys.executable, "-m", "oddline", *arguments]
    return subprocess.run(command, input=stdin, capture_output=True, check=False)


BOM = "\ufeff".encode()
LONG = b"".join(b"line number %d\n" % number for number in range(100_000))
"""More than a megabyte."""


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (b"a\r\nb\n", b"a\nb\n"),
        (b"a\n", b"a"),
        (b"caf\xe9\n", b"caf\xc3\xa9\n"),
        (BOM + b"a\n" + BOM + b"b\n", b"a\n" + BOM + b"b\n"),
        ("one\u2028two\x85three\x0c\n".encode(), b"\x1b[2J\n"),
        (LONG, LONG[:-2] + b"X\n"),
    ],
    ids=["line endings", "final newline", "invalid", "byte order mark", "separators", "end"],
)
def test_program_reports_exactly_what_is_in_the_files(
    left: bytes, right: bytes, tmp_path: Path
) -> None:
    paths = [tmp_path / "left", tmp_path / "right"]
    for path, content in zip(paths, (left, right), strict=True):
        path.write_bytes(content)
    from_files = oddline("diff", "--json", *map(str, paths))
    from_stdin = oddline("diff", "--json", "-", str(paths[1]), stdin=left)
    for result in (from_files, from_stdin):
        assert result.returncode == 1
        assert_document_is_right(result.stdout.decode("ascii"), left, right, __version__)
    assert oddline("diff", "--json", "-", str(paths[0]), stdin=left).returncode == 0


def test_exit_status_and_repeatable_output(tmp_path: Path) -> None:
    one, two = tmp_path / "one", tmp_path / "two"
    one.write_bytes(b"a\n")
    two.write_bytes(b"b\n")
    assert oddline("diff", "--json", str(one), str(one)).returncode == 0
    first, second = (oddline("diff", "--json", str(one), str(two)) for _ in range(2))
    assert first.returncode == 1
    assert first.stdout == second.stdout
    assert json.loads(first.stdout)["different"] is True


def test_standard_input(tmp_path: Path) -> None:
    path = tmp_path / "file"
    path.write_bytes(b"a\r\n\xff")
    assert oddline("diff", "--json", "-", str(path), stdin=b"a\r\n\xff").returncode == 0
    twice = oddline("diff", "--json", "-", "-")
    assert (twice.returncode, twice.stdout) == (2, b"")
    assert b"standard input" in twice.stderr


def test_standard_input_that_is_not_complete_yet(tmp_path: Path) -> None:
    """Without blocking, the program could take the first part for the whole input."""
    path = tmp_path / "file"
    path.write_bytes(b"a\n")
    reader, writer = os.pipe()
    os.set_blocking(reader, False)
    os.write(writer, b"a\n")
    command = [sys.executable, "-m", "oddline", "diff", "--json", str(path), "-"]
    result = subprocess.run(command, stdin=reader, capture_output=True, check=False)
    os.close(reader)
    os.close(writer)
    assert (result.returncode, result.stdout) == (2, b"")
    assert result.stderr == b"oddline: -: Resource temporarily unavailable\n"


def test_interrupted_while_waiting_for_input(tmp_path: Path) -> None:
    path = tmp_path / "file"
    path.write_bytes(b"a\n")
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    command = [sys.executable, "-m", "oddline", "diff", "--json", str(path), str(fifo)]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        # Opening it waits until the program reads from it.
        with fifo.open("wb"):
            # Python can miss a signal in the moment between opening and reading.
            waits_in = Path(f"/proc/{process.pid}/wchan")
            end = time.monotonic() + 20
            while "pipe_read" not in waits_in.read_text("ascii"):
                assert time.monotonic() < end
                time.sleep(0.01)
            process.send_signal(signal.SIGINT)
            assert process.communicate(timeout=20) == (b"", b"")
        assert process.returncode == 2


def test_output_does_not_depend_on_the_environment(tmp_path: Path) -> None:
    path = tmp_path / "file"
    path.write_bytes("é\n".encode())
    command = [sys.executable, "-m", "oddline", "diff", "--json", str(path), str(path)]
    usual, other = (
        subprocess.run(command, env=environment, capture_output=True, check=True).stdout
        for environment in ({}, {"PYTHONIOENCODING": "utf-16", "PYTHONHASHSEED": "7"})
    )
    assert usual == other


def test_unusable_files_are_reported(tmp_path: Path) -> None:
    good, binary = tmp_path / "good", tmp_path / "binary"
    good.write_bytes(b"a\n")
    binary.write_bytes(LONG + b"\0")
    for bad, reason in [
        (binary, b"binary file"),
        (tmp_path, b"Is a directory"),
        (tmp_path / "missing", b"No such file"),
    ]:
        result = oddline("diff", "--json", str(good), str(bad))
        assert (result.returncode, result.stdout) == (2, b"")
        assert reason in result.stderr
        assert str(bad).encode() in result.stderr
        assert b"Traceback" not in result.stderr
    assert oddline("diff", "--json", str(good), "").stderr == b"oddline: a file name is empty\n"
    assert oddline("diff", "--json", str(good)).returncode == 2
    assert oddline("diff", str(good), str(good)).returncode == 2


def test_file_names_that_are_not_unicode(tmp_path: Path) -> None:
    """The two names must stay distinguishable, and neither may control the terminal."""
    paths = [tmp_path / "caf\udce9", tmp_path / "caf\\udce9"]
    for path in paths:
        path.write_bytes(b"a\n")
    result = oddline("diff", "--json", *map(str, paths))
    assert result.returncode == 0
    first, second = json.loads(result.stdout)["files"]
    assert base64.b64decode(first["name_base64"]) == os.fsencode(paths[0])
    assert second["name"] == str(paths[1])
    hostile = "\x1b[31m\u202e\udcff\n"
    missing = oddline("diff", "--json", str(paths[0]), str(tmp_path / hostile))
    assert missing.stderr.endswith("␛[31m<U+202E><FF>␊: No such file or directory\n".encode())
    # With oddline diff * a name can also end up in the place of an option.
    option = oddline("diff", "--json", str(paths[0]), str(paths[1]), "--" + hostile)
    assert option.returncode == 2
    assert option.stderr.decode() == (
        "oddline: unrecognized arguments: --␛[31m<U+202E><FF>␊; see 'oddline diff --help'\n"
    )


@pytest.fixture(params=[1, 50_000], ids=["small", "large"])
def same_twice(request: pytest.FixtureRequest, tmp_path: Path) -> list[str]:
    """Return a command that compares a file with itself; success would be exit status 0."""
    path = tmp_path / "file"
    path.write_bytes(b"line\n" * int(request.param))
    return [sys.executable, "-m", "oddline", "diff", "--json", str(path), str(path)]


# Exit status 1 would tell a script that the identical files differ.


def test_full_disk(same_twice: list[str]) -> None:
    with Path("/dev/full").open("wb") as full:
        result = subprocess.run(same_twice, stdout=full, stderr=subprocess.PIPE, check=False)
    assert result.returncode == 2
    assert result.stderr == b"oddline: cannot write the result: No space left on device\n"


@pytest.mark.parametrize("environment", [{}, {"PYTHONUNBUFFERED": "1"}], ids=["", "unbuffered"])
def test_output_that_is_cut_off(environment: dict[str, str], tmp_path: Path) -> None:
    """The first part can still be written, unlike with a disk that is already full."""
    path = tmp_path / "file"
    path.write_bytes(LONG)
    command = shlex.join([sys.executable, "-m", "oddline", "diff", "--json", str(path), str(path)])
    for limited, reason in (
        (f"ulimit -f 100; {command} > {tmp_path}/result", b"File too large"),
        (f"{command} | head -c 1 > {tmp_path}/result", b""),
    ):
        # The exit status of the program and not the one of head
        script = f"set -o pipefail; {limited}"
        result = subprocess.run(
            ["bash", "-c", script], env=os.environ | environment, capture_output=True, check=False
        )
        assert result.returncode == 2
        assert reason in result.stderr
        assert bool(result.stderr) == bool(reason)


def test_reader_is_gone(same_twice: list[str]) -> None:
    """This is normal, for example with head, and needs no message."""
    reader, writer = os.pipe()
    os.close(reader)
    result = subprocess.run(same_twice, stdout=writer, stderr=subprocess.PIPE, check=False)
    os.close(writer)
    assert (result.returncode, result.stderr) == (2, b"")


def test_closed_standard_streams(same_twice: list[str]) -> None:
    for command, reason in (
        (shlex.join(same_twice) + " >&-", b"oddline: standard output is closed\n"),
        (shlex.join([*same_twice[:-1], "-"]) + " <&-", b"oddline: standard input is closed\n"),
    ):
        result = subprocess.run(["sh", "-c", command], capture_output=True, check=False)
        assert (result.returncode, result.stdout, result.stderr) == (2, b"", reason)


@pytest.mark.parametrize("arguments", [["diff", "--json", "missing", "-"], ["diff", "x"], ["-x"]])
def test_error_message_that_cannot_be_written(arguments: list[str]) -> None:
    command = shlex.join([sys.executable, "-m", "oddline", *arguments])
    for redirection in ("2>/dev/full", ">/dev/full 2>/dev/full", "2>&-", ">&- 2>&-"):
        result = subprocess.run(
            ["sh", "-c", f"{command} {redirection}"], capture_output=True, check=False
        )
        assert (result.returncode, result.stdout, result.stderr) == (2, b"", b"")


def test_output_that_is_written_in_small_parts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfdbinary: pytest.CaptureFixture[bytes]
) -> None:
    """That happens for example if the program is stopped and continued while it writes."""
    path = tmp_path / "file"
    path.write_bytes(b"one\ntwo\n")
    arguments = ["diff", "--json", str(path), str(path)]
    assert main(arguments) == 0
    expected = capfdbinary.readouterr().out
    write = os.write
    monkeypatch.setattr(os, "write", lambda file, data: write(file, data[:7]))
    assert main(arguments) == 0
    assert capfdbinary.readouterr().out == expected


@pytest.mark.parametrize("environment", [{}, {"PYTHONUNBUFFERED": "1"}], ids=["", "unbuffered"])
@pytest.mark.parametrize("option", ["--help", "--version"])
def test_help_and_version(option: str, environment: dict[str, str]) -> None:
    result = oddline(option)
    assert (result.returncode, result.stderr) == (0, b"")
    assert (b"diff" in result.stdout) if option == "--help" else (b"oddline 0" in result.stdout)
    with Path("/dev/full").open("wb") as full:
        command = [sys.executable, "-m", "oddline", option]
        failed = subprocess.run(
            command, env=os.environ | environment, stdout=full, stderr=subprocess.PIPE, check=False
        )
    assert failed.returncode == 2
    assert b"No space left on device" in failed.stderr


def test_not_enough_memory(
    same_twice: list[str], monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    def fail(*_: object) -> None:
        raise MemoryError

    monkeypatch.setattr("oddline.engine.load.compare", fail)
    assert main(same_twice[3:]) == 2
    assert capfd.readouterr() == ("", "oddline: not enough memory\n")


def test_main_can_be_called_directly(
    tmp_path: Path, capfdbinary: pytest.CaptureFixture[bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "file"
    path.write_bytes(b"a\n")
    with path.open() as stream:
        monkeypatch.setattr(sys, "stdin", stream)
        assert main(["diff", "--json", str(path), "-"]) == 0
    assert json.loads(capfdbinary.readouterr().out)["files"][1]["name"] == "-"


def test_reference_and_number_of_files_on_the_command_line(tmp_path: Path) -> None:
    names = [str(tmp_path / str(number)) for number in range(10)]
    for name in names:
        Path(name).write_text("same\n")
    Path(names[2]).write_text("other\n")
    result = oddline("diff", "--json", "--reference", names[2], *names[:3])
    document = json.loads(result.stdout)
    assert (result.returncode, document["reference"]) == (1, 2)
    assert oddline("diff", "--json", *names[3:6]).returncode == 0
    for arguments, message in [
        (names, "2 to 9 files can be compared, not 10"),
        (names[:1], "2 to 9 files can be compared, not 1"),
        (["--reference", names[3], *names[:2]], "has to be one of the files"),
    ]:
        result = oddline("diff", "--json", *arguments)
        assert (result.returncode, result.stdout) == (2, b"")
        assert message in result.stderr.decode()


def test_quality_is_not_calculated_before_a_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """It takes up to two seconds, for which no limit applies."""
    path = tmp_path / "a"
    path.write_bytes(b"one\n")

    def fail(*_: object) -> None:
        raise AssertionError

    monkeypatch.setattr(diff, "value_and_bound", fail)
    assert cli.main(["diff", "--json", "--optimal", str(path), str(path)]) == 0
    assert "proven optimal" in capfd.readouterr().out
    with pytest.raises(AssertionError):
        cli.main(["diff", "--json", str(path), str(path)])


def test_best_alignments_on_the_command_line(tmp_path: Path) -> None:
    contents = [b"first\nsame\nlast\n", b"first\nsame\nsame\nlast\n"]
    paths = [tmp_path / name for name in ("a", "b")]
    for path, content in zip(paths, contents, strict=True):
        path.write_bytes(content)
    normal = json.loads(oddline("diff", "--json", *map(str, paths)).stdout)["alignment"]
    assert normal == {
        "value": 3000,
        "upper_bound": 3000,
        "quality": "proven optimal",
        "moved_lines_count": False,
    }
    document = json.loads(oddline("diff", "--json", "--optimal", *map(str, paths)).stdout)
    best = document["alignment"]
    limits = {"rank": 1, "time_limit": 60, "memory_limit": 1000}
    assert document["search_for_best_alignment"] == limits
    columns = [[[1, 1], [2, 2], [3, 4]], [[1, 1], [2, 3], [3, 4]], [[1, 1], [2, 2]]]
    assert best == {
        **normal,
        "ranking_is_complete": True,
        "ranking": [{"value": 3000, "below_best": 0, "blocks": 2, "lines": columns[0]}],
        "ambiguous": [{"files": [0, 1], "lines": [2, line]} for line in (2, 3)],
    }
    more = json.loads(oddline("diff", "--json", "--rank", "3", *map(str, paths)).stdout)[
        "alignment"
    ]
    assert [item["lines"] for item in more["ranking"]] == columns
    assert [item["below_best"] for item in more["ranking"]] == [0, 0, 1000]
    for wrong, most in [
        (["--rank", "0"], 1000),
        (["--rank", "1001"], 1000),
        (["--time-limit", "x"], 1_000_000),
        (["--time-limit", "1" + 400 * "0"], 1_000_000),
        (["--memory-limit=-1"], 1_000_000),
    ]:
        result = oddline("diff", "--json", *wrong, *map(str, paths))
        assert (result.returncode, result.stdout) == (2, b"")
        assert f"is not a whole number from 1 to {most}" in result.stderr.decode()
    assert b"Moved lines do not count" in b" ".join(oddline("--help").stdout.split())


def test_the_window_stays_if_nohup_wants_that(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the views in the terminal end with it in any case."""
    seen = []

    def start(*_: object) -> int:
        seen.append(signal.getsignal(signal.SIGHUP))
        return 0

    monkeypatch.setattr(cli, "_gui", start)
    monkeypatch.setattr(cli, "_view", start)
    before = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        assert [main(words) for words in (["gui", "a", "b"], ["a", "b"])] == [0, 0]
    finally:
        signal.signal(signal.SIGHUP, before)
    assert seen == [signal.SIG_IGN, signal.SIG_DFL]
