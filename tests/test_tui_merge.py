"""Merging as the user does it: keys in a real terminal, then a look at the files."""

import hashlib
import itertools
import subprocess
import sys
import time
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest

from oddline.engine import read
from oddline.engine.diff import compare
from oddline.engine.merge import Choice
from oddline.engine.profiles import FOR_MERGE
from oddline.engine.save import Target
from oddline.viewmodel.describe import summary
from oddline.viewmodel.merge import Merge
from oddline.viewmodel.session import saved
from oddline.viewmodel.table import Table
from tests.raw_terminal import RawTerminal
from tests.terminal import Terminal, oddline
from tests.test_base import package

TARGET = b"start\nport 22\nmiddle\nlocal only\nnear end\npermit root login no\nend\n"
SOURCE = b"start\nport 2222\nmiddle\nnear end\npermit root login yes\nend\n"
READY = "row 1 of"


@pytest.fixture
def files(tmp_path: Path) -> tuple[Path, Path]:
    target, source = tmp_path / "app.conf", tmp_path / "app.conf.dpkg-dist"
    target.write_bytes(TARGET)
    source.write_bytes(SOURCE)
    return target, source


def merging(*paths: Path | str) -> Terminal:
    return Terminal(oddline("merge", *map(str, paths)), 160, 30)


def line_with(text: str, screen: Sequence[str]) -> str:
    found = [line for line in screen if text in line]
    assert len(found) == 1, "\n".join(screen)
    return found[0]


def signs(screen: Sequence[str]) -> list[str]:
    """Return the decision signs of the changed rows from top to bottom."""
    bar = screen[0].index("│")
    return [line[bar] for line in screen[1:12] if len(line) > bar and line[bar] in "tk?"]


def test_decide_preview_and_save(files: tuple[Path, Path]) -> None:
    target, source = files
    command = f"EDITOR='sed -i s/start/START/' {oddline('merge', str(target), str(source))}"
    with Terminal(command, 160, 30) as terminal:
        screen = terminal.wait_for_text(READY)
        assert signs(screen) == ["?", "?", "?"]
        line_with("groups: 0 taken   0 kept   3 undecided", screen)
        terminal.keys("n", "t")
        assert signs(terminal.wait_for_text("1 taken   0 kept   2 undecided")) == ["t", "?", "?"]
        terminal.keys("u", "k")
        assert signs(terminal.wait_for_text("1 taken   1 kept   1 undecided")) == ["t", "k", "?"]
        terminal.keys("P")
        screen = terminal.wait_for_text("PREVIEW")
        assert "result, not saved yet" in screen[0]
        assert "P: back   w: save" in screen[-1]
        assert "take" not in screen[-1]
        assert signs(screen) == []
        row = line_with("port 2222", screen[:10])
        assert "port 22 " in row
        assert "≠ 1 changed" in "\n".join(screen)
        terminal.keys("t")
        terminal.wait_for_text("not in the preview")
        terminal.keys("P")
        terminal.wait_for(lambda now: signs(now) == ["t", "k", "?"])
        terminal.keys("w")
        screen = terminal.wait_for_text("q        back")
        for text in (
            f"Save the result as {target}?",
            "1 group taken from the source",
            "1 group kept as in the target",
            "1 group UNDECIDED, also left",
        ):
            line_with(text, screen)
        assert target.read_bytes() == TARGET
        terminal.keys("Enter")
        screen = terminal.wait_for_text(f"saved {target}")
        line_with("groups: 0 taken   1 kept   1 undecided", screen)
        assert signs(screen) == ["k", "?"]
        # Nothing is left to be lost, and the editor changes another place.
        terminal.keys("e")
        assert signs(terminal.wait_for_text("compared again")) == ["?", "?", "k", "?"]
        terminal.keys("q")
        terminal.wait_for(lambda now: not any("groups:" in line for line in now))
    result = TARGET.replace(b"port 22\n", b"port 2222\n").replace(b"start", b"START")
    assert target.read_bytes() == result
    assert source.read_bytes() == SOURCE


def test_moved_line_is_not_called_moved(tmp_path: Path) -> None:
    """Otherwise taking one of its two groups would look harmless and lose the line."""
    target, source = tmp_path / "target", tmp_path / "source"
    target.write_bytes(b"PermitRootLogin no\none\ntwo\nthree\n")
    source.write_bytes(b"one\ntwo\nthree\nPermitRootLogin no\n")
    with merging(target, source) as terminal:
        screen = terminal.wait_for_text(READY)
        assert "0 moved" in "".join(screen)
        rows = [line for line in screen[1:12] if "PermitRootLogin" in line]
        assert [row[screen[0].index("│") + 1] for row in rows] == ["-", "+"]


def test_saving_does_not_need_the_source_any_more(files: tuple[Path, Path]) -> None:
    target, source = files
    command = f"EDITOR=true {oddline('merge', str(target), str(source))}"
    with Terminal(command, 160, 30) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("n", "t")
        terminal.wait_for_text("1 taken")
        source.unlink()
        terminal.keys("w")
        terminal.wait_for_text("q        back")
        terminal.keys("Enter")
        screen = terminal.wait_for_text(f"saved {target}")
        line_with("groups: 0 taken   0 kept   2 undecided", screen)
        # The next change is saved as well, so the program knows its own version.
        terminal.keys("u", "t", "w")
        terminal.wait_for_text("q        back")
        terminal.keys("Enter")
        terminal.wait_for_text(f"saved {target}")
        terminal.keys("e")
        terminal.wait_for_text("NOT UP TO DATE")
        terminal.keys("q")
        terminal.wait_for(lambda now: not any("groups:" in line for line in now))


def test_warning_is_not_hidden_by_the_dialog(files: tuple[Path, Path]) -> None:
    with merging(*files) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("T", "w")
        terminal.wait_for_text("q        back")
        terminal.keys("C-q")
        terminal.wait_for_text("not saved yet!")
        terminal.keys("C-q")
        terminal.wait_for(lambda now: not any("groups:" in line for line in now))
    assert files[0].read_bytes() == TARGET


def test_warning_from_before_does_not_count_behind_a_dialog(files: tuple[Path, Path]) -> None:
    with merging(*files) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("T", "q")
        terminal.wait_for_text("not saved yet!")
        terminal.keys("w")
        terminal.wait_for_text("q        back")
        terminal.keys("C-q")
        terminal.wait_for(lambda now: not any("q        back" in line for line in now))
        assert any("not saved yet!" in line for line in terminal.screen())


def test_source_cannot_be_edited(files: tuple[Path, Path]) -> None:
    command = f"EDITOR='sed -i s/port/PORT/' {oddline('merge', *map(str, files))}"
    with Terminal(command, 160, 30) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("Tab", "e")
        terminal.wait_for_text("only the target can be edited")
        terminal.keys("Tab", "e")
        terminal.wait_for_text("compared again")
    assert files[1].read_bytes() == SOURCE
    assert files[0].read_bytes() == TARGET.replace(b"port", b"PORT")


def test_name_with_dots_is_no_link(files: tuple[Path, Path]) -> None:
    target, source = files
    (target.parent / "sub").mkdir()
    with merging(f"{target.parent}/sub/../{target.name}", source) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("T", "w")
        screen = terminal.wait_for_text("q        back")
        assert not any("This is where the link" in line for line in screen)


def test_search_goes_on_in_the_preview(files: tuple[Path, Path]) -> None:
    with merging(*files) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("T", "/", "2", "2", "2", "2", "Enter")
        terminal.wait_for_text("match 1 of 1")
        terminal.keys("P")
        terminal.wait_for_text("PREVIEW")
        terminal.keys("f")
        assert "port 2222" in line_with("▶", terminal.wait_for_text("match 1 of 1"))


def test_matches_in_the_preview_are_those_of_the_preview(tmp_path: Path) -> None:
    target, other = tmp_path / "target", tmp_path / "source"
    target.write_bytes(b"a\nb\n")
    other.write_bytes(b"x\ny\nport\na\nc\n")
    with merging(target, other) as terminal:
        terminal.wait_for_text("2 undecided")
        terminal.keys("/", "a", "Enter")
        terminal.wait_for_text("match 1 of 1")
        terminal.keys("P")
        terminal.wait_for_text("PREVIEW")
        terminal.keys("f")
        assert "1 a " in line_with("▶", terminal.wait_for_text("match 1 of 1"))


def test_keys_that_are_typed_quickly_decide_at_the_right_place(files: tuple[Path, Path]) -> None:
    target, source = files
    with merging(target, source) as terminal:
        terminal.wait_for_text(READY)
        # Take the first group, search the last one and keep it, then save under a new name.
        terminal.keys("n", "t", "/", "root", "Enter", "k", "w", "a", f"{target}.new", "Enter")
        screen = terminal.wait_for_text(f"saved {target}.new")
        assert signs(screen) == ["t", "?", "k"]
    assert target.read_bytes() == TARGET
    result = Path(f"{target}.new").read_bytes()
    assert result == TARGET.replace(b"port 22\n", b"port 2222\n")


def test_saving_from_the_preview(files: tuple[Path, Path]) -> None:
    target, source = files
    with merging(target, source) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("n", "t", "P")
        terminal.wait_for_text("PREVIEW")
        for key in ("T", "K", "z", "k", "u", "e"):
            terminal.keys("Down")
            terminal.wait_for(lambda now: not any("not in the preview" in line for line in now))
            terminal.keys(key)
            terminal.wait_for_text("not in the preview")
        line_with("groups: 1 taken   0 kept   2 undecided", terminal.screen())
        terminal.keys("Escape")
        terminal.wait_for(lambda now: signs(now) == ["t", "?", "?"])
        terminal.keys("P", "w")
        terminal.wait_for_text("1 group taken")
        terminal.keys("Enter")
        screen = terminal.wait_for_text(f"saved {target}")
        assert source.name in screen[0]
        assert signs(screen) == ["?", "?"]
    assert target.read_bytes() == TARGET.replace(b"port 22\n", b"port 2222\n")


def test_every_different_byte_needs_a_decision(tmp_path: Path) -> None:
    """A profile for kernel logs would ignore the timestamps and call these files the same."""
    paths = tmp_path / "old.log", tmp_path / "new.log"
    for number, path in enumerate(paths):
        path.write_text(f"[    0.00000{number}] Linux version 6\n[    1.00000{number}] ready\n")
    with merging(*paths) as terminal:
        screen = terminal.wait_for_text(READY)
        line_with("profile none", screen)
        line_with("groups: 0 taken   0 kept   1 undecided", screen)


def test_doubt_about_the_disk_is_told_after_saving(files: tuple[Path, Path]) -> None:
    """The result comes from the function that saves, and here it is always false."""
    code = (
        "import sys; from oddline import cli; from oddline.engine import save; "
        "save._sync_directory = lambda _: False; sys.argv[0] = 'oddline'; sys.exit(cli.main())"
    )
    command = f'{sys.executable} -c "{code}" merge {files[0]} {files[1]}'
    with Terminal(command, 80, 24) as terminal:
        terminal.wait_for_text("3 undecided")
        terminal.keys("T", "w")
        terminal.wait_for_text("q        back")
        terminal.keys("Enter")
        terminal.wait_for_text("saved, but it may not survive a power failure:")
    files[0].write_bytes(TARGET)
    with Terminal(command, 80, 24) as terminal:
        terminal.wait_for_text("3 undecided")
        terminal.keys("T", "w")
        terminal.wait_for_text("q        back")
        terminal.keys("a")
        terminal.wait_for_text("Name of the new file")
        terminal.tmux("send-keys", "-l", str(files[0].parent / "new"))
        terminal.keys("Enter")
        terminal.wait_for_text("saved, but it may not survive a power failure:")
    assert (files[0].read_bytes(), (files[0].parent / "new").read_bytes()) == (TARGET, SOURCE)


def test_the_dialog_names_its_keys_in_a_small_window(files: tuple[Path, Path]) -> None:
    with Terminal(oddline("merge", *map(str, files)), 60, 8) as terminal:
        terminal.wait_for_text("3 undecided")
        terminal.keys("T", "w")
        screen = terminal.wait_for_text("Save the")
        line_with("Enter: save   a: save as   q: back", screen)


def test_working_directory_that_is_gone(files: tuple[Path, Path]) -> None:
    """The decisions are not lost, and the result can be saved in another place."""
    directory = files[0].parent / "gone"
    directory.mkdir()
    command = oddline("merge", f"../{files[0].name}", f"../{files[1].name}")
    with Terminal(f"cd {directory} && {command}", 100, 30) as terminal:
        terminal.wait_for_text("3 undecided")
        directory.rmdir()
        terminal.keys("T", "w")
        terminal.wait_for_text("q        back")
        terminal.keys("Enter")
        terminal.wait_for_text(f"NOT SAVED: ../{files[0].name}: No such file or directory")
        terminal.keys("a")
        terminal.wait_for_text("Name of the new file")
        terminal.keys("new", "Enter")
        terminal.wait_for_text("NOT SAVED: cannot write to the directory")
        # The field still contains the last name.
        terminal.keys("a", "C-u")
        terminal.wait_for_text("Name of the new file")
        new = files[0].parent / "new"
        terminal.tmux("send-keys", "-l", str(new))
        terminal.keys("Enter")
        terminal.wait_for(lambda now: "saved" in now[-1])
    assert (files[0].read_bytes(), new.read_bytes()) == (TARGET, SOURCE)


def test_change_directly_after_saving_is_not_overwritten_by_the_next_time(
    files: tuple[Path, Path], tmp_path: Path
) -> None:
    """Somebody makes the target unreadable for a comparison before it is compared again."""
    script = tmp_path / "script.py"
    script.write_text(f"""
import sys
from pathlib import Path
from oddline import cli
from oddline.engine import save
def change(_):
    with Path({str(files[0])!r}).open("ab") as file:
        file.write(b"somebody else\\0")
    return True
save._sync_directory = change
sys.exit(cli.main())
""")
    with Terminal(f"{sys.executable} {script} merge {files[0]} {files[1]}", 200, 30) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("T", "w")
        terminal.wait_for_text("q        back")
        terminal.keys("Enter")
        terminal.wait_for_text("NOT UP TO DATE")
        screen = "\n".join(terminal.screen())
        assert f"saved, but {files[0]}: binary file" in screen
        changed = files[0].read_bytes()
        assert changed.endswith(b"somebody else\0")
        terminal.keys("w")
        terminal.wait_for_text("q        back")
        terminal.keys("Enter")
        terminal.wait_for_text("changed by somebody else")
    assert files[0].read_bytes() == changed


def test_written_line_is_not_offered_as_taken_after_a_change_by_somebody_else(
    tmp_path: Path,
) -> None:
    """Then the files are compared from scratch, and the added line looks as if it were missing."""
    base, target, other = tmp_path / "base", tmp_path / "target", tmp_path / "source"
    base.write_bytes(b"alpha one\n")
    target.write_bytes(b"alpha two\nalpha one\n")
    other.write_bytes(b"alpha one\nalpha one\n")
    script = tmp_path / "script.py"
    script.write_text(f"""
import sys
from pathlib import Path
from oddline import cli
from oddline.engine import save
def change(_):
    path = Path({str(target)!r})
    path.write_bytes(b"new\\n" + path.read_bytes())
    return True
save._sync_directory = change
sys.exit(cli.main())
""")
    command = f"{sys.executable} {script} merge --base {base} {target} {other}"
    with Terminal(command, 200, 30) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("w")
        terminal.wait_for_text("q        back")
        terminal.keys("Enter")
        terminal.wait_for(lambda now: "saved" in now[-1])
        assert target.read_bytes() == b"new\nalpha two\nalpha one\nalpha one\n"
        terminal.keys("w")
        terminal.wait_for_text("nothing to save")


def test_text_changed_directly_after_saving_is_shown_and_kept(
    files: tuple[Path, Path], tmp_path: Path
) -> None:
    """The change has the same length as the text before."""
    script = tmp_path / "script.py"
    script.write_text(f"""
import sys
from pathlib import Path
from oddline import cli
from oddline.engine import save
target = Path({str(files[0])!r})
def change(_):
    target.write_bytes(target.read_bytes().replace(b"start", b"START"))
    return True
save._sync_directory = change
sys.exit(cli.main())
""")
    with Terminal(f"{sys.executable} {script} merge {files[0]} {files[1]}", 160, 30) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("n", "t", "u", "k", "w")
        terminal.wait_for_text("q        back")
        terminal.keys("Enter")
        screen = terminal.wait_for(lambda now: "saved" in now[-1])
        # The new difference, the group that was kept, and the undecided one
        line_with("groups: 0 taken   1 kept   2 undecided", screen)
        assert signs(screen) == ["?", "?", "k", "?"]
        assert "1 START" in screen[1]
        assert "1 start" in screen[2]
        terminal.keys("/", "root", "Enter", "t", "w")
        terminal.wait_for_text("q        back")
        terminal.keys("Enter")
        screen = terminal.wait_for_text("0 taken   1 kept   1 undecided")
        assert signs(screen) == ["?", "?", "k"]
    result = TARGET.replace(b"port 22\n", b"port 2222\n").replace(b"login no", b"login yes")
    assert files[0].read_bytes() == result.replace(b"start", b"START")


def test_warning_before_quitting_after_saving_has_failed(files: tuple[Path, Path]) -> None:
    changed = TARGET + b"somebody else\n"
    with merging(*files) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("T", "w")
        terminal.wait_for_text("q        back")
        terminal.keys("a")
        terminal.wait_for_text("Name of the new file")
        terminal.tmux("send-keys", "-l", str(files[1]))
        terminal.keys("Enter")
        terminal.wait_for_text("NOT SAVED: File exists")
        terminal.keys("q")
        terminal.wait_for_text("3 taken")
        terminal.keys("q")
        terminal.wait_for_text("not saved yet!")
        files[0].write_bytes(changed)
        # The next key removes the warning.
        terminal.keys("Down")
        terminal.wait_for(lambda now: "not saved yet!" not in now[-1])
        terminal.keys("w")
        terminal.wait_for_text("q        back")
        terminal.keys("Enter")
        terminal.wait_for_text("NOT SAVED: the file has been changed by somebody else")
        terminal.keys("q")
        terminal.wait_for_text("3 taken")
        terminal.keys("q")
        terminal.wait_for_text("not saved yet!")
    assert (files[0].read_bytes(), files[1].read_bytes()) == (changed, SOURCE)


def test_warning_before_quitting_with_other_decisions_than_those_saved(
    files: tuple[Path, Path],
) -> None:
    """The number of groups that are taken is the same as before."""
    new = files[0].with_name("new")
    with merging(*files) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("n", "t", "w")
        terminal.wait_for_text("q        back")
        terminal.keys("a")
        terminal.wait_for_text("Name of the new file")
        terminal.tmux("send-keys", "-l", str(new))
        terminal.keys("Escape")
        terminal.wait_for(lambda now: not any(str(new) in line for line in now))
        assert not new.exists()
        time.sleep(0.2)  # Otherwise Escape and the next key are Alt and this key.
        terminal.keys("a")
        terminal.wait_for_text(str(new))
        terminal.keys("Enter")
        terminal.wait_for_text(f"saved {new}")
        terminal.keys("o", "u", "u", "t")
        terminal.wait_for(lambda now: signs(now) == ["?", "?", "t"])
        terminal.keys("q")
        terminal.wait_for_text("not saved yet!")


def test_doubt_about_the_disk_is_told() -> None:
    doubt = "saved, but it may not survive a power failure"
    assert saved(Path("/x"), is_durable=True) == "saved /x"
    assert saved(Path("/x"), is_durable=False) == f"{doubt}: /x"
    # The program shows why the target could not be compared again.
    assert saved(Path("/x"), is_durable=True, problem="/x: missing") == "saved, but /x: missing"
    assert saved(Path("/x"), is_durable=False, problem="/x: missing") == f"{doubt}: /x: missing"


def test_doubt_is_visible_although_the_target_cannot_be_read_again(
    files: tuple[Path, Path], tmp_path: Path
) -> None:
    """A failing disk can cause both. The result counts as saved nevertheless."""
    script = tmp_path / "script.py"
    script.write_text(f"""
import sys
from pathlib import Path
from oddline import cli
from oddline.engine import save
def vanish(_):
    Path({str(files[0])!r}).unlink()
    return False
save._sync_directory = vanish
sys.exit(cli.main())
""")
    with Terminal(f"{sys.executable} {script} merge {files[0]} {files[1]}", 80, 24) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("T", "w")
        terminal.wait_for_text("q        back")
        terminal.keys("Enter")
        terminal.wait_for_text("NOT UP TO DATE   saved, but it may not survive a power failure: ")
        terminal.keys("q")
        terminal.wait_for(lambda now: not any("groups:" in line for line in now))


def test_summary_counts_every_kind_of_decision() -> None:
    lines = [b"%d\n" % n for n in range(12)]
    other = [b"new\n" if n % 2 else line for n, line in enumerate(lines)]
    files = read.source("target", b"".join(lines)), read.source("source", b"".join(other))
    target = Target("/x", Path("/x"), False, b"".join(lines), 1, (0, 0, 0, {}), ())
    for taken, kept in itertools.product(range(4), repeat=2):
        merge = Merge.of(Table.of(compare(files, FOR_MERGE)))
        for block in range(taken + kept):
            merge = merge.decided(block, Choice.TAKE if block < taken else Choice.KEEP)
        text = summary(merge, target, "")
        for number, words in (
            (taken, "taken from the source"),
            (kept, "kept as in the target"),
            (6 - taken - kept, "UNDECIDED"),
        ):
            assert f"\n{number} group{'' if number == 1 else 's'} {words}" in text


def test_all_taken_gives_the_source(files: tuple[Path, Path]) -> None:
    target, source = files
    before = source.stat()
    with merging(target, source) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("T", "w")
        terminal.wait_for_text("3 groups taken")
        terminal.keys("Enter")
        terminal.wait_for_text("groups: 0 taken   0 kept   0 undecided")
    assert target.read_bytes() == source.read_bytes() == SOURCE
    assert source.stat().st_mtime_ns == before.st_mtime_ns


def test_nothing_taken_writes_nothing(files: tuple[Path, Path]) -> None:
    target, source = files
    before = target.stat()
    with merging(target, source) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("K")
        terminal.wait_for_text("0 taken   3 kept   0 undecided")
        terminal.keys("w")
        terminal.wait_for_text("there is nothing to save")
        # Nothing would be lost, so nobody is asked.
        terminal.keys("q")
        terminal.wait_for(lambda now: not any("groups:" in line for line in now))
    after = target.stat()
    assert target.read_bytes() == TARGET
    assert (after.st_ino, after.st_mtime_ns, after.st_ctime_ns) == (
        before.st_ino,
        before.st_mtime_ns,
        before.st_ctime_ns,
    )


def test_editing_starts_with_fresh_groups(files: tuple[Path, Path]) -> None:
    target, _ = files
    editor = target.parent / "editor"
    editor.write_text('#!/bin/sh\necho "added at the end" >> "$1"\n')
    editor.chmod(0o755)
    with Terminal(f"EDITOR={editor} {oddline('merge', *map(str, files))}", 160, 30) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("K", "e")
        terminal.wait_for_text("save first, or undo")
        terminal.keys("z", "e")
        assert signs(terminal.wait_for_text("compared again")) == ["?", "?", "?", "?"]
        terminal.keys("End", "t", "w")
        terminal.wait_for_text("1 group taken")
        terminal.keys("Escape")
        terminal.wait_for(lambda now: "Save the result" not in "".join(now))
        terminal.keys("p", "p", "p", "t", "w")
        terminal.wait_for_text("2 groups taken")
        terminal.keys("Enter")
        terminal.wait_for_text(f"saved {target}")
    assert target.read_bytes() == TARGET.replace(b"port 22\n", b"port 2222\n")


def test_next_undecided_group_begins_at_the_cursor(files: tuple[Path, Path]) -> None:
    with merging(*files) as terminal:
        terminal.wait_for_text(READY)
        for row in (2, 4, 6, 2):
            terminal.keys("u")
            terminal.wait_for_text(f"row {row} of")
        terminal.keys("k", "u", "k", "u", "k", "u")
        terminal.wait_for_text("everything is decided")


def test_place_and_search_after_the_preview_and_after_saving(files: tuple[Path, Path]) -> None:
    with merging(*files) as terminal:
        terminal.wait_for_text(READY)
        # The search finds the last line, which has another row number in the preview.
        terminal.keys("/", "e", "n", "d", "Enter")
        terminal.wait_for_text("row 5 of 7   match 1 of 2")
        terminal.keys("u", "u", "u", "u", "t", "u", "t", "P")
        terminal.wait_for_text("PREVIEW")
        terminal.keys("End", "P")
        terminal.wait_for_text("row 2 of 7")
        terminal.keys("f", "f")
        assert "end" in line_with("▶", terminal.wait_for_text("row 7 of 7   match 2 of 2"))
        terminal.keys("Up", "Up", "w")
        terminal.wait_for_text("q        back")
        terminal.keys("Enter")
        screen = terminal.wait_for_text(f"saved {files[0]}")
        assert "near end" in line_with("▶", screen)


def test_filters_that_do_not_exist_in_a_merge(files: tuple[Path, Path]) -> None:
    with merging(*files) as terminal:
        terminal.wait_for_text(READY)
        for key in ("V", "M"):
            terminal.keys("Down", key)
            terminal.wait_for_text("no line counts as moved")
        terminal.keys("U")
        assert signs(terminal.wait_for_text("hidden")) == ["?", "?", "?"]


def test_decisions_belong_to_the_group_at_the_cursor_while_equal_lines_are_hidden(
    tmp_path: Path,
) -> None:
    """The place on the screen, taken for a row, would lie in another group."""
    lines = [*"abcdefghijkl", "login no", "m", "port 22", "n", "colors 256", "o"]
    changes = {"login no": "login yes", "port 22": "listen 2222 xx", "colors 256": "colors 16"}
    target, source = tmp_path / "target", tmp_path / "source"
    target.write_text("".join(f"{line}\n" for line in lines))
    source.write_text("".join(f"{changes.get(line, line)}\n" for line in lines))
    with merging(target, source) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("U", "n", "n", "t")
        assert signs(terminal.wait_for_text("1 taken   0 kept   2 undecided")) == list("??tt?")
        terminal.keys("u", "k")
        assert signs(terminal.wait_for_text("1 taken   1 kept   1 undecided")) == list("??ttk")
        terminal.keys("w")
        terminal.wait_for_text("Save the result")
        terminal.keys("Enter")
        screen = terminal.wait_for(lambda now: "saved" in now[-1])
        assert "colors 256" in next(line for line in screen if line.startswith("▶"))
        lines[14] = "listen 2222 xx"
        assert target.read_text() == "".join(f"{line}\n" for line in lines)


@pytest.mark.parametrize(("key", "expected"), [("t", "new 2"), ("k", "local 57"), ("k", "new 2")])
def test_cursor_stays_in_its_place_when_saving(key: str, expected: str, tmp_path: Path) -> None:
    same = "".join(f"same {n}\n" for n in range(5))
    local = "".join(f"local {n}\n" for n in range(60)) if key == "t" or "local" in expected else ""
    target, source = tmp_path / "target", tmp_path / "source"
    target.write_text(f"{same}{local}end\nx\n")
    new = "" if "local" in expected else "new 1\nnew 2\n"
    source.write_text(f"{same}{new}end\ny\n")
    with merging(target, source) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("End", "t", "/")
        terminal.wait_for_text("Search text")
        terminal.keys(expected, "Enter")
        terminal.wait_for_text("match 1 of 1")
        terminal.keys(key, "w")
        terminal.wait_for_text("Save the result")
        terminal.keys("Enter")
        screen = terminal.wait_for(lambda now: "saved" in now[-1])
        assert expected in next(line for line in screen if line.startswith("▶"))


def test_narrow_window_shows_all_numbers(tmp_path: Path) -> None:
    lines = [b"%d\nsame %d\n" % (n, n) for n in range(123)]
    paths = tmp_path / "target", tmp_path / "source"
    paths[0].write_bytes(b"".join(lines))
    paths[1].write_bytes(b"".join(line.replace(b"\nsame", b"x\nsame") for line in lines))
    with Terminal(oddline("merge", *map(str, paths)), 30, 14) as terminal:
        terminal.wait_for_text("t 0  k 0  ? 123")
        terminal.keys("T", "P")
        terminal.wait_for_text("PREVIEW t 123  k 0  ? 0")
        paths[0].write_bytes(b"new")
        terminal.keys("w")
        terminal.wait_for_text("Save the result")
        terminal.keys("End", "Enter")
        assert "NOT SAVED" in terminal.wait_for_text("NOT SAVED")[1]


def test_reason_for_a_failure_is_shown_although_the_summary_was_scrolled(tmp_path: Path) -> None:
    files = tmp_path / "target", tmp_path / "source"
    files[0].write_bytes(TARGET)
    files[1].write_bytes(SOURCE)
    with Terminal(oddline("merge", *map(str, files)), 30, 10) as terminal:
        terminal.wait_for_text("? 3")
        terminal.keys("T", "w")
        terminal.wait_for_text("Save the result")
        terminal.keys("End")
        terminal.wait_for(lambda now: not any("Save the result" in line for line in now))
        files[0].write_bytes(b"new")
        terminal.keys("Enter")
        terminal.wait_for_text("NOT SAVED")


@pytest.mark.parametrize("height", [6, 7, 9, 10])
def test_warning_before_quitting_is_visible_in_a_low_window(
    height: int, files: tuple[Path, Path]
) -> None:
    with Terminal(oddline("merge", *map(str, files)), 60, height) as terminal:
        terminal.wait_for_text("3 undecided")
        terminal.keys("T", "q")
        screen = terminal.wait_for_text("not saved yet!")
        assert any("▶" in line for line in screen)


def test_rest_of_a_long_group_is_named_after_every_key(tmp_path: Path) -> None:
    """Whoever decides after u has to know that not all of the group is on the screen."""
    same = [b"same %d\n" % n for n in range(5)]
    own = [b"line of the target %d\n" % n for n in range(60)]
    target, other = tmp_path / "target", tmp_path / "source"
    target.write_bytes(b"".join([*same, *own, b"end\n"]))
    other.write_bytes(b"".join([*same, b"xx\n", b"end\n", b"qq\n"]))
    with Terminal(oddline("merge", str(target), str(other)), 80, 24) as terminal:
        terminal.wait_for_text("2 undecided")
        for key, message in (("u", "undecided"), ("t", "taken"), ("o", "undecided")):
            terminal.keys(key)
            rest = "more rows of this group: 44 below (n)"
            terminal.wait_for_text(f"row 6 of 68   {message}   {rest}")
        # A search can lead to the end of the group, which has 61 rows with the one of "xx".
        terminal.keys("/", "target 59", "Enter")
        terminal.wait_for_text("match 1 of 1   more rows of this group: ")
        terminal.keys("t")
        screen = terminal.wait_for_text("taken   more rows of this group: ")
        shown = sum("line of the target" in line for line in screen[1:19])
        assert f"taken   more rows of this group: {61 - shown} above (p)" in screen[-1]


def test_kept_groups_stay_kept_after_saving(tmp_path: Path) -> None:
    """A new comparison would place the first empty line of the source differently."""
    target, other = tmp_path / "target", tmp_path / "source"
    target.write_bytes(b"a\na\n")
    other.write_bytes(b"\na\na\n\na\n")
    with merging(target, other) as terminal:
        terminal.wait_for_text("2 undecided")
        terminal.keys("t", "u", "k", "w")
        terminal.wait_for_text("q        back")
        terminal.keys("Enter")
        terminal.wait_for_text("groups: 0 taken   1 kept   0 undecided")
    assert target.read_bytes() == b"\na\na\n"


def test_undo_and_redo(files: tuple[Path, Path]) -> None:
    with merging(*files) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("n", "t", "K")
        for key, count, message in [
            ("T", "3 taken   0 kept   0 undecided", "all taken"),
            ("z", "1 taken   2 kept   0 undecided", "undone"),
            ("z", "1 taken   0 kept   2 undecided", "undone"),
            ("z", "0 taken   0 kept   3 undecided", "undone"),
            ("z", "0 taken   0 kept   3 undecided", "nothing to change"),
            ("y", "1 taken   0 kept   2 undecided", "done again"),
            ("o", "0 taken   0 kept   3 undecided", "undecided"),
            ("y", "0 taken   0 kept   3 undecided", "nothing to change"),
        ]:
            terminal.keys(key)
            terminal.wait_for_text(count)
            terminal.wait_for_text(message)


def test_unsaved_decisions_are_not_lost_by_one_key(files: tuple[Path, Path]) -> None:
    with merging(*files) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("T", "e")
        terminal.wait_for_text("save first, or undo")
        terminal.keys("q")
        terminal.wait_for_text("not saved yet!")
        terminal.keys("Down", "q")
        terminal.wait_for_text("not saved yet!")
        terminal.keys("q")
        terminal.wait_for(lambda now: not any("groups:" in line for line in now))
    assert files[0].read_bytes() == TARGET


def test_one_taken_group_is_enough_for_the_question(files: tuple[Path, Path]) -> None:
    with merging(*files) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("n", "t", "n", "k", "q")
        terminal.wait_for_text("not saved yet!")
        line_with("1 taken   1 kept   1 undecided", terminal.screen())


def test_change_by_somebody_else_and_another_place(files: tuple[Path, Path]) -> None:
    target, source = files
    other = target.parent / "other.conf"
    with merging(target, source) as terminal:
        terminal.wait_for_text(READY)
        target.write_bytes(TARGET + b"more\n")
        terminal.keys("T", "w")
        terminal.wait_for_text("q        back")
        terminal.keys("Enter")
        screen = terminal.wait_for_text("NOT SAVED")
        assert "changed" in line_with("NOT SAVED", screen)
        line_with("oddline has not written to the target.", screen)
        # An existing file is refused as well.
        terminal.keys("a")
        terminal.wait_for_text("Name of the new file")
        terminal.tmux("send-keys", "-l", str(source))
        terminal.keys("Enter")
        terminal.wait_for_text("File exists")
        # The name is still there, to be corrected.
        terminal.keys("a", "C-u")
        terminal.wait_for_text("Name of the new file")
        # Everything at once, as when it is pasted.
        terminal.tmux("send-keys", "-l", str(other))
        terminal.keys("Enter")
        terminal.wait_for_text(f"saved {other}")
        # The decisions still wait for the target.
        terminal.keys("e")
        terminal.wait_for_text("save first, or undo")
        line_with("3 taken   0 kept   0 undecided", terminal.screen())
        terminal.keys("q")
        terminal.wait_for(lambda now: not any("groups:" in line for line in now))
    assert target.read_bytes() == TARGET + b"more\n"
    assert other.read_bytes() == source.read_bytes() == SOURCE


def test_links_are_explained(files: tuple[Path, Path]) -> None:
    target, source = files
    link, second = target.parent / "link", target.parent / "second"
    link.symlink_to(target)
    second.hardlink_to(target)
    with merging(link, source) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("T", "w")
        screen = terminal.wait_for_text("q        back")
        line_with(f"Save the result as {target}?", screen)
        line_with(f"the link {link} leads", screen)
        line_with("WARNING: the file has 1 other name (hard links)", screen)
        assert "the old content stays under the other names." in " ".join(
            line.strip("│ ") for line in screen
        )
        terminal.keys("Enter")
        terminal.wait_for_text(f"saved {target}")
    assert link.readlink() == target
    assert (target.read_bytes(), second.read_bytes()) == (SOURCE, TARGET)


def test_warning_about_hard_links_is_visible_in_a_low_window(files: tuple[Path, Path]) -> None:
    target, source = files
    directory = target.parent / "a/long/directory/name/of/a/config/file"
    directory.mkdir(parents=True)
    link = directory / "postgresql.conf"
    link.symlink_to(target)
    (directory / "second").hardlink_to(target)
    with Terminal(oddline("merge", str(link), str(source)), 60, 8) as terminal:
        terminal.wait_for_text("3 undecided")
        terminal.keys("T", "w")
        line_with("WARNING: the file has 1 other name", terminal.wait_for_text("Save"))


def test_new_version_of_the_package_is_proposed(files: tuple[Path, Path]) -> None:
    target, first = files
    second = target.parent / "app.conf.ucf-dist"
    second.write_bytes(b"other\n")
    link = target.parent / "link"
    link.symlink_to(target)
    with merging(link) as terminal:
        terminal.wait_for_text(f"Use {first} as the source? [Y/n]")
        terminal.keys("n", "Enter")
        terminal.wait_for_text(f"Use {second} as the source? [Y/n]")
        terminal.keys("Enter")
        assert second.name in terminal.wait_for_text(READY)[0]
    with merging(link) as terminal:
        for _ in range(2):
            terminal.wait_for_text("[Y/n]")
            terminal.keys("n", "Enter")
        terminal.wait_for_text("oddline: no source chosen")
    with merging(link) as terminal:
        terminal.wait_for_text("[Y/n]")
        terminal.keys("C-d")
        terminal.wait_for_text("[Y/n] Use")
        terminal.keys("C-d")
        terminal.wait_for_text("oddline: no source chosen")
    # A question that nobody sees must not wait for an answer.
    with Terminal(f"{oddline('merge', str(link))} | cat", 160, 30) as terminal:
        terminal.wait_for_text("needs a terminal")


def failure(*arguments: Path | str, stdin: bytes = b"") -> str:
    command = [sys.executable, "-m", "oddline", "merge", *map(str, arguments)]
    result = subprocess.run(command, input=stdin, capture_output=True, check=False)
    assert (result.returncode, result.stdout) == (2, b"")
    message = result.stderr.decode()
    assert message.startswith("oddline: ")
    assert "\x1b" not in message
    return message


def test_unusable_arguments(files: tuple[Path, Path], tmp_path: Path) -> None:
    target, source = files
    assert "needs a terminal" in failure(target)
    assert "there is no .dpkg-dist" in failure(source)
    assert "needs a terminal" in failure(target, source)


@pytest.mark.parametrize("kind", ["same", "link", "missing", "loop", "stdin", "binary"])
def test_unusable_files(kind: str, files: tuple[Path, Path]) -> None:
    target, source = files
    link, binary = target.parent / "link", target.parent / "binary"
    link.symlink_to(target)
    loop = target.parent / "loop"
    loop.symlink_to(loop)
    binary.write_bytes(b"a\0b\n")
    arguments: dict[str, tuple[Path | str, Path | str, str]] = {
        "same": (target, target, "this is the target itself"),
        "link": (target, link, "this is the target itself"),
        "missing": (target.parent / "missing", source, "No such file"),
        "loop": (target, loop, "Too many levels of symbolic links"),
        "stdin": ("-", source, "oddline: -: "),
        "binary": (binary, source, "binary"),
    }
    first, second, message = arguments[kind]
    with merging(first, second) as terminal:
        terminal.wait_for_text(message)


def test_source_from_standard_input(files: tuple[Path, Path]) -> None:
    target, source = files
    command = f"{oddline('merge', str(target), '-')} < {source}"
    with Terminal(command, 100, 30) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("T", "w")
        terminal.wait_for_text("q        back")
        terminal.keys("Enter")
        terminal.wait_for_text("groups: 0 taken   0 kept   0 undecided")
    assert target.read_bytes() == SOURCE


def test_names_cannot_send_escape_sequences(tmp_path: Path) -> None:
    """The names appear in the question, the dialog, the message and the error."""
    evil = "\x1b]0;evil\x07x"
    target = tmp_path / evil
    target.write_bytes(TARGET)
    (tmp_path / f"{evil}.dpkg-dist").write_bytes(SOURCE)
    command = [sys.executable, "-m", "oddline", "merge", str(target)]
    with RawTerminal(command, 100, 30) as terminal:
        terminal.read_until(b"[Y/n]")
        for keys, answer in [(b"\n", b"undecided"), (b"Tw", b"back"), (b"\r", b"saved")]:
            terminal.press(keys, answer)
        assert b"\x1b]0;evil" not in terminal.output
    assert target.read_bytes() == SOURCE


# --- With a base ----------------------------------------------------------------------------------

BASE3 = b"start 1 of 2\n\nlimit = 1\n\nroot login = 1\n\nend\n"
TARGET3 = b"start 1 of 2\n\nlimit = 2\n\nroot login = 2\n\nend\n"
SOURCE3 = b"start 1 of 3\n\nlimit = 1\n\nroot login = 3\n\nend\nadded\n"
MERGED3 = b"start 1 of 3\n\nlimit = 2\n\nroot login = 2\n\nend\nadded\n"


@pytest.fixture
def triple(tmp_path: Path) -> tuple[Path, Path, Path]:
    paths = tmp_path / "base", tmp_path / "target", tmp_path / "source"
    for path, content in zip(paths, (BASE3, TARGET3, SOURCE3), strict=True):
        path.write_bytes(content)
    return paths


def test_presets_of_a_three_way_merge(triple: tuple[Path, Path, Path]) -> None:
    base, target, source = triple
    with merging("--base", base, target, source) as terminal:
        screen = terminal.wait_for_text("row 1 of")
        assert "T: " in screen[0]
        assert " BTS│" in screen[0]
        # Each side is counted on its own, as in a comparison with the base alone.
        line_with("T: = 5 ≠ 2   S: = 5 ≠ 2 + 1", screen)
        assert "S: " in screen[0]
        line_with("groups: 2 taken (2 preset)   1 kept (1 preset)   1 undecided", screen)
        line_with("source changed   groups:", screen)
        terminal.keys("n")
        terminal.wait_for_text("target changed   groups:")
        terminal.keys("n")
        terminal.wait_for_text("CONFLICT   groups:")
        screen = terminal.screen()
        assert [line_with(f"{file} 5 ", screen).split(maxsplit=2)[2] for file in "BTS"] == [
            "root login = 1",
            "root login = 2",
            "root login = 3",
        ]
        # A preset can be confirmed, changed and brought back.
        terminal.keys("p", "t")
        terminal.wait_for_text("3 taken (2 preset)   0 kept   1 undecided")
        terminal.keys("k")
        terminal.wait_for_text("2 taken (2 preset)   1 kept   1 undecided")
        terminal.keys("z", "z")
        terminal.wait_for_text("2 taken (2 preset)   1 kept (1 preset)   1 undecided")
        # No digit and no exchange can hide the target.
        terminal.keys("1")
        terminal.wait_for_text("always shows the target")
        terminal.keys("r")
        terminal.wait_for_text("cannot be exchanged")
        # The preview has one line less for the current row.
        terminal.keys("P")
        screen = terminal.wait_for_text("PREVIEW")
        assert "result, not saved yet" in screen[0]
        terminal.keys("w")
        screen = terminal.wait_for_text("q        back")
        line_with("2 groups taken from the source, 2 of them preset", screen)
        line_with("1 group kept as in the target, 1 of them preset", screen)
        line_with("1 group UNDECIDED, also left as in the target:", screen)
        line_with("at line 5 of the target", screen)
        terminal.keys("Enter")
        screen = terminal.wait_for_text(f"saved {target}")
        # What has been taken is now the same on both sides, the conflict is still there.
        line_with("0 taken   3 kept (3 preset)   1 undecided", screen)
        terminal.keys("w")
        terminal.wait_for_text("there is nothing to save")
    assert target.read_bytes() == MERGED3
    assert (base.read_bytes(), source.read_bytes()) == (BASE3, SOURCE3)


def test_rejected_change_is_not_offered_again(triple: tuple[Path, Path, Path]) -> None:
    """Otherwise the next save would write what somebody has refused."""
    base, target, source = triple
    editor = target.parent / "editor"
    editor.write_text('#!/bin/sh\necho "end of the file" >> "$1"\n')
    editor.chmod(0o755)
    names = map(str, (base, target, source))
    with Terminal(f"EDITOR={editor} {oddline('merge', '--base', *names)}", 160, 30) as terminal:
        terminal.wait_for_text(READY)
        # Reject the first change of the source and leave the last one open.
        terminal.keys("k", "End", "o", "u", "t", "w")
        terminal.wait_for_text("1 group taken")
        terminal.keys("Enter")
        terminal.wait_for_text(f"saved {target}")
        first = target.read_bytes()
        screen = terminal.wait_for_text("0 taken   3 kept (2 preset)   1 undecided")
        assert signs(screen)[0] == "k"
        terminal.keys("e")
        terminal.wait_for_text("compared again")
        assert signs(terminal.screen())[0] == "k"
        assert not any("t*" in line for line in terminal.screen())
    assert b"root login = 3" in first
    assert first.startswith(b"start 1 of 2\n")
    assert target.read_bytes() == first + b"end of the file\n"


def test_narrow_window_names_the_conflict_first(triple: tuple[Path, Path, Path]) -> None:
    base, target, source = triple
    names = [str(path) for path in (target, source)]
    with Terminal(oddline("merge", "--base", str(base), *names), 40, 20) as terminal:
        terminal.wait_for_text("source changed t 2  k 1  ? 1")
        terminal.keys("u")
        terminal.wait_for_text(" CONFLICT t 2  k 1  ? 1")
        terminal.keys("O")
        terminal.wait_for_text("a merge shows all")
    with Terminal(oddline("merge", "--base", str(source), *names), 80, 24) as terminal:
        terminal.wait_for_text("The base is identical")
        terminal.keys("Escape")
        terminal.wait_for_text(" !! BASE = SOURCE ")


def test_presets_alone_do_not_ask_before_quitting(triple: tuple[Path, Path, Path]) -> None:
    base, target, source = triple
    with merging("--base", base, target, source) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("q")
        terminal.wait_for(lambda now: not any("groups:" in line for line in now))
    assert target.read_bytes() == TARGET3


def test_base_like_the_source_is_a_warning(triple: tuple[Path, Path, Path]) -> None:
    _, target, source = triple
    copy = target.parent / "copy"
    copy.write_bytes(SOURCE3)
    with merging("--base", copy, target, source) as terminal:
        terminal.wait_for_text("The base is identical to the source.")
        terminal.keys("Escape")
        terminal.wait_for_text("!! BASE = SOURCE")
    # One group is enough for the warning, and the same size is no reason for it.
    copy.write_bytes(b"start\nnew\n")
    source.write_bytes(b"start\nnew\n")
    target.write_bytes(b"start\nold\n")
    with merging("--base", copy, target, source) as terminal:
        terminal.wait_for_text("The base is identical to the source.")
    copy.write_bytes(b"start\nBIG\n")
    with merging("--base", copy, target, source) as terminal:
        screen = terminal.wait_for_text(READY)
        assert not any("identical" in line or "BASE = SOURCE" in line for line in screen)


def test_base_can_be_piped_but_not_be_the_target(triple: tuple[Path, Path, Path]) -> None:
    base, target, source = triple
    command = f"cat {base} | {oddline('merge', '--base', '-', str(target), str(source))}"
    with Terminal(command, 160, 30) as terminal:
        terminal.wait_for_text("2 taken (2 preset)   1 kept (1 preset)   1 undecided")
    with merging("--base", target, target, source) as terminal:
        terminal.wait_for_text("this is the target itself")
    assert "only one file can be read" in failure("--base", "-", target, "-")


@pytest.fixture
def cached(triple: tuple[Path, Path, Path]) -> Iterator[Path]:
    """Put the base where ucf would have it; the tests run in a container of their own."""
    path = Path("/var/lib/ucf/cache") / str(triple[1]).replace("/", ":")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(BASE3)
    yield path
    path.unlink()


def test_base_from_this_computer_is_only_proposed(
    triple: tuple[Path, Path, Path], cached: Path
) -> None:
    _, target, source = triple
    with merging(target, source) as terminal:
        screen = terminal.wait_for_text("[y/N]")
        assert str(cached) in "".join(screen)
        line_with("NOT VERIFIED", screen)
        # Enter alone never chooses a base.
        terminal.keys("Enter")
        line_with("0 taken   0 kept   4 undecided", terminal.wait_for_text(READY))
    with merging(target, source) as terminal:
        terminal.wait_for_text("[y/N]")
        terminal.keys("y", "Enter")
        terminal.wait_for_text("2 taken (2 preset)   1 kept (1 preset)   1 undecided")
    # The package system knows the file by its real name.
    link = target.parent / "link"
    link.symlink_to(target)
    with merging(link, source) as terminal:
        assert str(cached) in "".join(terminal.wait_for_text("[y/N]"))
    cached.write_bytes(SOURCE3)
    with merging(target, source) as terminal:
        terminal.wait_for_text("It is identical to the source")
    # A version that is no text cannot be compared, but this says nothing about the target.
    cached.write_bytes(b"a\0b\n")
    with merging(target, source) as terminal:
        screen = terminal.wait_for_text("Continue without a base? [Y/n]")
        assert "binary file" in "".join(screen)
        terminal.keys("Enter")
        terminal.wait_for_text(READY)


def test_every_base_is_proposed_until_one_is_chosen(
    triple: tuple[Path, Path, Path], cached: Path
) -> None:
    _, target, source = triple
    status, apt = Path("/var/lib/dpkg/status"), Path("/var/cache/apt/archives")
    md5 = hashlib.md5(BASE3).hexdigest()
    escape = "\x1b[31m"
    good, bad = apt / f"app_1{escape}_amd64.deb", apt / f"app_0{escape}_amd64.deb"
    for directory in (status.parent, apt):
        directory.mkdir(parents=True, exist_ok=True)
    try:
        status.write_text(f"Package: app\nVersion: 1\nConffiles:\n {target} {md5}\n", "ascii")
        good.write_bytes(package(BASE3, str(target)))
        bad.write_bytes(b"")
        cached.write_bytes(SOURCE3)
        with merging(target, source) as terminal:
            first = "".join(terminal.wait_for_text("[y/N]"))
            # Without the byte in front nothing is an escape sequence.
            assert "app_0" in first.partition("[31m")[0]
            assert first.count("[31m") == 2 + first.count("version 1")
            assert "exactly the file that dpkg recorded" in first
            assert "NOT VERIFIED" not in first
            terminal.keys("n", "Enter")
            terminal.wait_for(lambda screen: "".join(screen).count("[y/N]") == 2)
            assert "NOT VERIFIED" in "".join(terminal.screen())
            terminal.keys("yx", "Enter")  # is not yes
            terminal.wait_for_text("Continue without a base? [Y/n]")
            terminal.keys("n", "Enter")
            terminal.wait_for_text("no base chosen")
        with merging(target, source) as terminal:
            terminal.wait_for_text("[y/N]")
            terminal.keys("n", "Enter")
            terminal.wait_for(lambda screen: "".join(screen).count("[y/N]") == 2)
            terminal.keys("y", "Enter")
            terminal.wait_for_text("The base is identical to the source.")
    finally:
        for file in (status, good, bad):
            file.unlink(missing_ok=True)


def test_places_for_the_name_of_a_link(triple: tuple[Path, Path, Path], cached: Path) -> None:
    """The package system can also know a file by the name of the link."""
    _, target, source = triple
    link = target.parent / "link"
    link.symlink_to(target)
    other = cached.with_name(str(link).replace("/", ":"))
    other.mkdir()
    try:
        with merging(link, source) as terminal:
            # A problem is named although there is a candidate, and this one is not the source.
            screen = "".join(terminal.wait_for_text("[y/N]"))
            assert "Not searched for a base: " in screen
            assert str(other) in screen
            assert "identical" not in screen
    finally:
        other.rmdir()
    cached.rename(other)
    # As many lines as the source, but not the same
    other.write_bytes(SOURCE3.upper())
    try:
        with merging(link, source) as terminal:
            screen = "".join(terminal.wait_for_text("[y/N]"))
            assert str(other) in screen
            assert "identical" not in screen
    finally:
        other.rename(cached)


def test_a_changed_base_is_read_again(triple: tuple[Path, Path, Path]) -> None:
    base, target, source = triple
    editor = target.parent / "editor"
    editor.write_text(f"#!/bin/sh\ncp {source} {base}\n")
    editor.chmod(0o755)
    names = map(str, (base, target, source))
    with Terminal(f"EDITOR={editor} {oddline('merge', '--base', *names)}", 160, 30) as terminal:
        terminal.wait_for_text(READY)
        terminal.keys("e")
        terminal.wait_for_text("BASE = SOURCE")


def test_place_that_cannot_be_searched_is_named(
    triple: tuple[Path, Path, Path], cached: Path
) -> None:
    _, target, source = triple
    cached.unlink()
    cached.mkdir()
    try:
        with merging(target, source) as terminal:
            screen = terminal.wait_for_text("Continue without a base? [Y/n]")
            line_with("Not searched for a base: ", screen)
            terminal.keys("n", "Enter")
            terminal.wait_for_text("oddline: no base chosen")
    finally:
        cached.rmdir()
        cached.touch()
