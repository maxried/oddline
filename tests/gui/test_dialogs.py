"""Choosing files for a merge, text in full length, and the ways into the window."""

import itertools
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

import pytest
from gi.repository import Adw, Gdk, Gio, Gtk, Pango

from oddline import cli
from oddline.engine.base import Candidate
from oddline.engine.load import comparing
from oddline.engine.optimal import Limits
from oddline.engine.profiles import AUTO
from oddline.engine.read import Source, source
from oddline.gui import app, dialogs
from oddline.gui.app import APPLICATION_ID
from oddline.gui.dialogs import FileName, MergeDialog
from oddline.gui.rows import STAND_IN
from oddline.gui.window import Options, Window
from oddline.viewmodel.session import CompareSession, MergeSession, Session
from oddline.viewmodel.table import Table
from oddline.viewmodel.view import View
from tests.corpus_files import all_pairs
from tests.gui.driver import (
    answer,
    body,
    close,
    compare,
    dialog,
    do,
    new_window,
    settle,
    shows,
    texts,
    wait_for,
    widgets,
)

BASE, TARGET, SOURCE = "a = 1\nsame\nb = 1\n", "a = 2\nsame\nb = 1\n", "a = 1\nsame\nb = 2\n"


@pytest.fixture
def window() -> Iterator[Window]:
    result = new_window()
    yield result
    close(result)


@pytest.fixture
def target(tmp_path: Path) -> Path:
    path = tmp_path / "app.conf"
    path.write_text(TARGET)
    return path


def asking(window: Window) -> MergeDialog:
    found = dialog(window)
    assert isinstance(found, MergeDialog)
    settle(window)
    return found


def chosen_text(row: Adw.ComboRow) -> str:
    item = row.get_selected_item()
    assert isinstance(item, Gtk.StringObject)
    return item.get_string()


def session_of(window: Window) -> MergeSession:
    wait_for(lambda: isinstance(window.session, MergeSession))
    assert isinstance(window.session, MergeSession)
    return window.session


# --- Merging --------------------------------------------------------------------------------------


def test_new_version_of_a_package_is_proposed(window: Window, target: Path) -> None:
    new = target.with_name("app.conf.dpkg-dist")
    new.write_text(SOURCE)
    window.start_merge([str(target)])
    found = asking(window)
    wait_for(lambda: len(found.sources) == 2)
    assert chosen_text(found.source) == str(new)
    assert chosen_text(found.base).startswith("None")
    found.button.emit("clicked")
    session = session_of(window)
    assert [file.name for file in session.view.comparison.files] == [str(target), str(new)]


def test_target_without_a_new_version(window: Window, target: Path) -> None:
    window.start_merge([str(target)])
    found = asking(window)
    wait_for(found.problem.get_visible)
    assert "no .dpkg-dist or .ucf-dist" in found.problem.get_text()
    assert not found.button.get_sensitive()


@pytest.mark.parametrize("place", [2, 3])
def test_chosen_base_is_used(
    place: int, window: Window, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file and a version found on this computer are both used as the base when chosen."""
    base, new = target.with_name("base"), target.with_name("new")
    base.write_text(BASE)
    new.write_text(SOURCE)
    candidate = Candidate("the package <app> & 1.0", BASE.encode(), is_verified=True)
    found: list[tuple[Candidate, Source]] = [(candidate, source("found", candidate.content))]
    may_go_on = threading.Event()

    def search(_: object) -> tuple[list[tuple[Candidate, Source]], list[str]]:
        may_go_on.wait(20)
        return found, []

    monkeypatch.setattr(dialogs, "bases_for", search)
    names = [target, new, base] if place == 3 else [target, new]
    window.names = [str(name) for name in names]
    if place == 3:
        compare(window, *names)
        do(window, "merge")
    else:
        window.start_merge(window.names)
    ask = asking(window)
    # A choice made while the search is still running stays.
    ask.base.set_selected(2)
    may_go_on.set()
    wait_for(lambda: len(ask.found) == 1)
    assert chosen_text(ask.base) == str(new)
    ask.base.set_selected(0)
    assert any(t.startswith("1 possible base found on this computer.") for t in texts(ask.base))
    assert not any("span" in text for text in texts(ask))
    # The third entry is the file or, with only two files, what was found.
    ask.base.set_selected(3)
    assert ask.button.get_sensitive()
    if place == 2:
        # The text as it is drawn, not as markup
        assert "the package <app> & 1.0. It is exactly the file that dpkg recorded" in "\n".join(
            texts(ask.base)
        )
    ask.button.emit("clicked")
    session = session_of(window)
    assert [file.name for file in session.view.comparison.files] == [
        str(base) if place == 3 else "found",
        str(target),
        str(new),
    ]
    assert "1 taken (1 preset)   1 kept (1 preset)" in window.decisions.get_text()


def test_names_can_be_told_apart(window: Window, tmp_path: Path) -> None:
    directory = tmp_path / ("directory-with-a-long-name-" * 6)
    directory.mkdir()
    paths = [directory / name for name in ("one", "two")]
    for path in paths:
        path.write_text(path.name)
    window.start_merge([str(path) for path in paths])
    found = asking(window)
    for row, path in ((found.target, paths[0]), (found.source, paths[1])):
        name = next(w for w in widgets(row) if isinstance(w, FileName))
        assert name.label.get_text() == name.get_tooltip_text() == str(path)
        assert name.label.get_ellipsize() is Pango.EllipsizeMode.START
        assert name.label.get_layout().is_ellipsized()


def test_merging_asks_before_it_drops_decisions(window: Window, target: Path) -> None:
    new = target.with_name("new")
    new.write_text(SOURCE)
    window.open_merge(str(target), str(new), None, None)
    session = session_of(window)
    do(window, "take-all", "merge")
    alert = dialog(window)
    assert isinstance(alert, Adw.AlertDialog)
    answer(window, "cancel")
    assert window.session is session
    do(window, "merge")
    answer(window, "discard")
    assert isinstance(dialog(window), MergeDialog)


def test_command_for_the_terminal_can_be_pasted(
    window: Window, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It names the program with its path, because sudo does not look into ~/.local/bin."""
    monkeypatch.setattr(sys, "argv", ["bin/oddline", "gui"])
    source_, base = tmp_path / "it's; new", tmp_path / "the base"
    source_.write_text("x\n")
    base.write_text("x\n")
    window.open_merge("/etc/passwd", str(source_), str(base), None)
    session_of(window)
    alert = dialog(window)
    assert isinstance(alert, Adw.AlertDialog)
    command = alert.get_extra_child()
    assert isinstance(command, Gtk.Label)
    assert shlex.split(command.get_text()) == [
        *("sudo", str(Path.cwd() / "bin/oddline"), "merge", "--base"),
        *(str(base), "/etc/passwd", str(source_)),
    ]
    assert command.get_selectable()
    attributes = command.get_attributes()
    assert attributes
    assert "insert-hyphens false" in attributes.to_string()
    paragraphs = body(window).split("\n\n")
    assert paragraphs[0] == "The base is identical to the source."
    assert paragraphs[1].startswith("So every difference")
    assert paragraphs[-1] == "Use the terminal instead:"
    # Each paragraph is broken where the dialog ends.
    assert not any("\n" in paragraph for paragraph in paragraphs)


@pytest.mark.parametrize("name", ["tab\there", "u\u0308", "bad\udcff"])
def test_no_command_that_would_name_another_file(name: str, window: Window, tmp_path: Path) -> None:
    new = tmp_path / name
    new.write_text("x\n")
    window.open_merge("/etc/passwd", str(new), None, None)
    session_of(window)
    assert "characters that cannot be shown" in body(window)
    alert = dialog(window)
    assert isinstance(alert, Adw.AlertDialog)
    assert alert.get_extra_child() is None


def test_names_in_messages_are_exact(window: Window, tmp_path: Path) -> None:
    """No hyphen is added, and nothing in a name is taken for markup."""
    target = tmp_path / f"{'name' * 30}<b>&amp;"
    new = tmp_path / "new"
    target.write_text(TARGET)
    new.write_text(SOURCE)

    def check(markup: str, text: str) -> None:
        assert str(target) in text
        assert "insert_hyphens=" in markup

    window.choose([str(target)])
    markup = window.start_page.get_description() or ""
    check(markup, Pango.parse_markup(markup, -1, "\0")[2])
    window.open_merge(str(target), str(new), None, None)
    session_of(window)
    do(window, "take-all", "save")
    for _ in range(2):
        alert = dialog(window)
        assert isinstance(alert, Adw.AlertDialog)
        check(alert.get_body(), body(window))
        answer(window, "cancel")
        window.close()
    answer(window, "cancel")
    window.show_problem(str(target))
    alert = dialog(window)
    assert isinstance(alert, Adw.AlertDialog)
    check(alert.get_body(), body(window))
    for label in (window.message, window.decisions, window.counters):
        attributes = label.get_attributes()
        assert attributes
        assert "insert-hyphens false" in attributes.to_string()


def three_files(directory: Path) -> list[str]:
    paths = [directory / name for name in ("one", "two", "three")]
    for path in paths:
        path.write_text(f"{path.name}\n")
    return [str(path) for path in paths]


@pytest.mark.parametrize("is_target_first", [True, False])
@pytest.mark.parametrize("is_early", [True, False])
def test_a_chosen_source_stays(
    is_early: bool,
    is_target_first: bool,
    window: Window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Neither the search for other versions nor another target replaces it."""
    names = three_files(tmp_path)
    may_go_on, version = threading.Event(), str(tmp_path / "three.dpkg-dist")

    def search(_: object) -> list[str]:
        may_go_on.wait(20)
        return [version]

    monkeypatch.setattr(dialogs, "new_versions", search)
    if not is_early:
        may_go_on.set()
    chosen: list[tuple[str, str]] = []
    ask = MergeDialog(names, {}, lambda t, s, *_: chosen.append((t, s)))
    ask.present(window)
    if not is_early:
        wait_for(lambda: len(ask.sources) == 4)
    if is_target_first:
        ask.target.set_selected(2)
        ask.source.set_selected(0)
    else:
        ask.source.set_selected(0)
        ask.target.set_selected(2)
    may_go_on.set()
    wait_for(lambda: len(ask.sources) == 4)
    assert chosen_text(ask.source) == names[0]
    # One that belongs to the target before is no choice any more.
    ask.source.set_selected(3)
    monkeypatch.setattr(dialogs, "new_versions", lambda _: [])
    ask.target.set_selected(1)
    assert chosen_text(ask.source) == names[0]
    ask.button.emit("clicked")
    assert chosen == [(names[1], names[0])]


def test_the_target_as_the_source_stays_too(
    window: Window, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Somebody who chooses the source first is going to change the target next."""
    names = three_files(tmp_path)
    may_go_on = threading.Event()

    def search(_: object) -> list[str]:
        may_go_on.wait(20)
        return ["new"]

    monkeypatch.setattr(dialogs, "new_versions", search)
    ask = MergeDialog(names, {}, lambda *_: None)
    ask.present(window)
    ask.source.set_selected(0)
    may_go_on.set()
    wait_for(lambda: len(ask.sources) == 4)
    assert chosen_text(ask.source) == names[0]
    assert not ask.button.get_sensitive()


def test_only_what_belongs_to_the_target_is_offered(
    window: Window, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A search for a target that was chosen before can end later."""
    names = three_files(tmp_path)
    may_go_on, late = threading.Event(), threading.Event()

    def versions(places: Iterable[str]) -> list[str]:
        if names[0] in places:
            may_go_on.wait(20)
            late.set()
            return ["version of one"]
        return ["version of two"]

    monkeypatch.setattr(dialogs, "new_versions", versions)
    ask = MergeDialog(names, {}, lambda *_: None)
    ask.present(window)
    ask.target.set_selected(1)
    wait_for(lambda: len(ask.sources) == 4)
    may_go_on.set()
    wait_for(late.is_set)
    for _ in range(5):
        time.sleep(0.02)
        settle(window)
    assert ask.sources == [*names, "version of two"]


def test_problems_of_the_search_are_shown(
    window: Window, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dialogs, "bases_for", lambda _: ([], ["app.deb: is broken"]))
    ask = MergeDialog(three_files(tmp_path), {}, lambda *_: None)
    ask.present(window)
    wait_for(ask.problem.get_visible)
    assert ask.problem.get_text() == "Not searched for a base: app.deb: is broken"


def test_the_next_merge_has_the_same_target(window: Window, target: Path) -> None:
    new = target.with_name("new")
    new.write_text(SOURCE)
    window.open_merge(str(target), str(new), None, None)
    session_of(window)
    do(window, "merge")
    ask = asking(window)
    assert (chosen_text(ask.target), chosen_text(ask.source)) == (str(target), str(new))


@pytest.mark.parametrize("is_closing", [True, False])
def test_saving_before_leaving(is_closing: bool, window: Window, target: Path) -> None:
    """The answer "Save…" to the question about unsaved decisions never drops them."""
    new = target.with_name("new")
    new.write_text(SOURCE)
    window.open_merge(str(target), str(new), None, None)
    session = session_of(window)
    do(window, "take-all")
    if is_closing:
        window.close()
    else:
        window.add_files([Gio.File.new_for_path(str(path)) for path in (new, new)])
    assert "has not been saved" in body(window)
    alert = dialog(window)
    assert isinstance(alert, Adw.AlertDialog)
    alert.emit("response", "save")
    alert.force_close()
    settle(window)
    assert body(window).startswith("Save the result as")
    assert window.session is session
    assert target.read_text() == TARGET
    answer(window, "save")
    assert target.read_text() == SOURCE
    assert window.get_mapped()


def test_a_file_has_only_one_role(window: Window, tmp_path: Path) -> None:
    ask = MergeDialog(three_files(tmp_path), {}, lambda *_: None)
    ask.present(window)
    for target, source_, base in itertools.product(range(3), range(3), range(4)):
        ask.target.set_selected(target)
        ask.source.set_selected(source_)
        ask.base.set_selected(base)  # The first one is none.
        assert ask.button.get_sensitive() == (len({target, source_, base - 1}) == 3)


def test_a_useless_base_is_named_before_the_merge(
    window: Window, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    new = target.with_name("new")
    new.write_text(SOURCE)
    candidates = [Candidate(text, text.encode(), is_verified=False) for text in (BASE, SOURCE)]
    found = [(candidate, source("found", candidate.content)) for candidate in candidates]
    monkeypatch.setattr(dialogs, "bases_for", lambda _: (found, []))
    ask = MergeDialog([str(target), str(new)], {}, lambda *_: None)
    ask.present(window)
    wait_for(lambda: len(ask.found) == 2)
    for place, is_useless in ((3, False), (4, True)):
        ask.base.set_selected(place)
        assert ask.problem.get_visible()
        assert "NOT VERIFIED" in ask.problem.get_text()
        assert ("identical to the source" in ask.problem.get_text()) == is_useless
    ask.base.set_selected(0)
    assert not ask.problem.get_visible()


# --- Pipes ----------------------------------------------------------------------------------------


def piped(content: str) -> str:
    """Return the name of a pipe as <(command) in a shell gives it; it can be read only once."""
    reading_end, writing_end = os.pipe()
    os.write(writing_end, content.encode())
    os.close(writing_end)
    return f"/dev/fd/{reading_end}"


def lines_in(window: Window) -> list[int]:
    assert window.session
    return [len(file.lines) for file in window.session.view.comparison.files]


def test_merging_from_a_pipe(window: Window, target: Path) -> None:
    window.start_merge([str(target), piped(SOURCE)])
    asking(window).button.emit("clicked")
    session_of(window)
    do(window, "take-all", "save")
    answer(window, "save")
    assert target.read_text() == SOURCE


def test_a_pipe_is_compared_with_a_base(
    window: Window, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    candidate = Candidate("app 1.0", BASE.encode(), is_verified=True)
    found = [(candidate, source("found", candidate.content))]
    monkeypatch.setattr(dialogs, "bases_for", lambda _: (found, []))
    window.start_merge([str(target), piped(BASE)])
    ask = asking(window)
    wait_for(lambda: len(ask.found) == 1)
    ask.base.set_selected(3)
    assert "identical to the source" in ask.problem.get_text()
    ask.button.emit("clicked")
    session_of(window)
    assert lines_in(window) == [3, 3, 3]


def test_reading_a_piped_base_again(window: Window, target: Path) -> None:
    new = target.with_name("new")
    new.write_text(SOURCE)
    window.open_merge(str(target), str(new), piped(BASE), None)
    session_of(window)
    # The window shows only the files of the merge.
    assert window.names == [str(target), str(new)]
    new.write_text(f"{SOURCE}more\n")
    do(window, "again")
    assert "NOT UP TO DATE" not in window.message.get_text()
    assert lines_in(window) == [3, 3, 4]


def test_a_pipe_has_no_command_for_the_terminal(window: Window) -> None:
    window.open_merge("/etc/passwd", piped("x\n"), None, None)
    session_of(window)
    assert "Save what comes from the pipe to a file" in body(window)
    alert = dialog(window)
    assert isinstance(alert, Adw.AlertDialog)
    assert alert.get_extra_child() is None


def test_a_file_in_the_place_of_a_pipe(window: Window, target: Path) -> None:
    pipe = target.with_name("pipe")
    os.mkfifo(pipe)
    writer = threading.Thread(target=pipe.write_text, args=("old\n",), daemon=True)
    writer.start()
    window.open_files([str(pipe), str(target)])
    wait_for(shows(window, "comparison"))
    writer.join(10)
    assert lines_in(window) == [1, 3]
    pipe.unlink()
    do(window, "again")
    assert lines_in(window) == [1, 3]
    pipe.write_text("new\nnew\n")
    do(window, "again")
    assert lines_in(window) == [2, 3]
    # Another pipe with the same name is read when somebody opens it.
    pipe.unlink()
    os.mkfifo(pipe)
    writer = threading.Thread(target=pipe.write_text, args=("1\n2\n3\n4\n",), daemon=True)
    writer.start()
    window.open_files([str(pipe), str(target)])
    wait_for(shows(window, "comparison"))
    writer.join(10)
    assert lines_in(window) == [4, 3]


def test_files_are_added_to_pipes(window: Window, target: Path) -> None:
    window.open_files([piped(SOURCE)])
    window.add_files([Gio.File.new_for_path(str(target))])
    wait_for(shows(window, "comparison"))
    assert lines_in(window) == [3, 3]
    window.open_files([piped("1\n2\n"), piped("1\n")])
    wait_for(lambda: len(window.names) == 2 and window.names[1] != str(target))
    window.add_files([Gio.File.new_for_path(str(target))])
    wait_for(lambda: len(window.names) == 3)
    assert lines_in(window) == [2, 1, 3]
    assert len(window.piped) == 2


def test_reading_again_with_a_pipe(window: Window, target: Path) -> None:
    window.open_files([piped(TARGET), str(target)])
    wait_for(shows(window, "comparison"))
    target.write_text(SOURCE)
    do(window, "again")
    assert window.session
    assert window.session.view.comparison.files[1].content == SOURCE.encode()
    assert lines_in(window) == [3, 3]
    assert "2 changed" in window.counters.get_text()


# --- Opening --------------------------------------------------------------------------------------


def test_only_the_last_request_counts(window: Window, tmp_path: Path) -> None:
    """Files that take longer to read never replace the ones that were opened after them."""
    for name in "abc":
        (tmp_path / name).write_text(name)
    late, may_go_on = threading.Event(), threading.Event()

    def slow(names: list[str], fails: bool) -> None:
        def work() -> Session:
            may_go_on.wait(20)
            late.set()
            load = comparing(names, AUTO, {}, is_search=False)
            return CompareSession(View(Table.of(load(0))), load, 0, Limits(60, 1000))

        window._open(work, [*names, "missing"] if fails else names)

    slow([str(tmp_path / "a"), str(tmp_path / "b")], fails=False)
    names = [str(tmp_path / "b"), str(tmp_path / "c")]
    window.open_files(names, 0)
    wait_for(shows(window, "comparison"))
    session = window.session
    may_go_on.set()
    wait_for(late.is_set)
    for _ in range(5):
        time.sleep(0.02)
        settle(window)
    assert window.session is session
    assert window.names == names


def test_a_single_file_is_not_replaced_by_ones_before(window: Window, tmp_path: Path) -> None:
    names = three_files(tmp_path)
    may_go_on, late = threading.Event(), threading.Event()

    def work() -> Session:
        may_go_on.wait(20)
        late.set()
        load = comparing(names[:2], AUTO, {}, is_search=False)
        return CompareSession(View(Table.of(load(0))), load, 0, Limits(60, 1000))

    window._open(work, names[:2])
    window.add_files([Gio.File.new_for_path(names[2])])
    may_go_on.set()
    wait_for(late.is_set)
    for _ in range(5):
        time.sleep(0.02)
        settle(window)
    assert window.stack.get_visible_child_name() == "start"
    assert window.names == names[2:]
    window.choose([*names, str(tmp_path / "missing")])
    assert window.names == names[2:]


def test_lines_that_could_belong_elsewhere_are_named(window: Window, tmp_path: Path) -> None:
    paths = [tmp_path / "a", tmp_path / "b"]
    paths[0].write_text("other\nthe line\n")
    paths[1].write_text("the line\nthe line\n")
    compare(window, *paths)
    do(window, "best")
    session = window.session
    wait_for(lambda: bool(session and any(session.view.table.uncertain)))
    assert session
    index = next(i for i, found in enumerate(session.view.table.uncertain) if found)
    text = "".join(part for part, _ in dialogs.complete_lines(session.view, index))
    assert "Not in all alignments of best value are these together:" in text
    assert re.search(r"line 2 of \S+/a and line [12] of \S+/b", text)
    # The search for these files ends when others are shown.
    do(window, "again", "best")
    assert isinstance(session, CompareSession)
    is_running = session.worker is not None
    compare(window, *paths)
    assert is_running
    assert session.worker is None


def test_very_long_lines_open_quickly(window: Window, tmp_path: Path) -> None:
    paths = [tmp_path / "a", tmp_path / "b"]
    for path, content in zip(paths, all_pairs()["special-long-lines"], strict=True):
        path.write_bytes(content)
    compare(window, *paths)
    do(window, "next-difference")
    settle(window)
    start = time.monotonic()
    do(window, "complete")
    settle(window)
    # It took 90 seconds when every character was a piece of its own.
    assert time.monotonic() - start < 10
    view = next(w for w in widgets(dialog(window)) if isinstance(w, Gtk.TextView))
    text = view.get_buffer().get_property("text")
    assert text.count("word19999") == 2
    assert text.count("changed") == 1


def test_a_stand_in_never_looks_like_text(window: Window, tmp_path: Path) -> None:
    """Also if it is changed. Somebody can write into a log what a stand-in looks like."""
    paths = [tmp_path / "a", tmp_path / "b"]
    paths[0].write_bytes(b"hello world bad \xfe end\n")
    paths[1].write_bytes(b"hello world bad <FE> end\n")
    compare(window, *paths)
    do(window, "complete")
    view = next(w for w in widgets(dialog(window)) if isinstance(w, Gtk.TextView))
    buffer = view.get_buffer()
    names = {tag: buffer.get_tag_table().lookup(tag) for tag in ("changed", "stand-in")}
    styles, place = [], buffer.get_start_iter()
    while found := place.forward_search("<FE>", Gtk.TextSearchFlags.TEXT_ONLY, None):
        start, place = found
        styles.append({name for name, tag in names.items() if tag and start.has_tag(tag)})
    assert styles == [{"changed", "stand-in"}, {"changed"}]


# --- Command line ---------------------------------------------------------------------------------


class Started:
    """Stands for the application, which does not start."""

    def run(self, _: list[str]) -> int:
        return 0


def test_ways_to_start(window: Window, target: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    starts: list[Callable[[Window], None]] = []

    def create(_: Options, start: Callable[[Window], None]) -> Started:
        starts.append(start)
        return Started()

    monkeypatch.setattr(app, "create", create)
    new = target.with_name("new")
    new.write_text(SOURCE)
    names = [str(target), str(new)]
    for words in (
        ["gui", "--reference", names[1], *names],
        ["--gui", "--reference", names[1], *names],
    ):
        assert cli.main(words) == 0
        starts.pop()(window)
        wait_for(shows(window, "comparison"))
        assert window.session
        assert window.session.view.comparison.reference == 1
        window.show_start()
    assert cli.main(["gui", "--merge", str(target)]) == 0
    starts.pop()(window)
    assert isinstance(dialog(window), MergeDialog)
    dialog(window).force_close()
    assert cli.main(["gui", "--merge", "--base", str(target), names[1]]) == 2
    assert cli.main(["gui", "--merge"]) == 2
    assert not starts


def test_colors_follow_the_style(window: Window, tmp_path: Path) -> None:
    paths = [tmp_path / "a", tmp_path / "b"]
    paths[0].write_bytes(b"1 \xfe\n")
    paths[1].write_bytes(b"2 \xfe\n")
    compare(window, *paths)
    do(window, "complete")
    view = next(w for w in widgets(dialog(window)) if isinstance(w, Gtk.TextView))
    tag = view.get_buffer().get_tag_table().lookup("stand-in")
    assert tag
    manager = Adw.StyleManager.get_default()
    try:
        for scheme in (Adw.ColorScheme.FORCE_DARK, Adw.ColorScheme.FORCE_LIGHT):
            manager.set_color_scheme(scheme)
            expected = Gdk.RGBA()
            expected.parse(STAND_IN[manager.get_dark()])
            assert tag.get_property("foreground-rgba").equal(expected)
    finally:
        manager.set_color_scheme(Adw.ColorScheme.DEFAULT)


def test_without_a_graphical_session(target: Path, tmp_path: Path) -> None:
    environment = {k: v for k, v in os.environ.items() if "DISPLAY" not in k}
    result = subprocess.run(
        [Path(sys.executable).with_name("oddline"), "gui", target, target],
        env={**environment, "XDG_RUNTIME_DIR": str(tmp_path)},
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert "the window needs a graphical session" in result.stderr
    assert "Traceback" not in result.stderr


def test_open_with(tmp_path: Path) -> None:
    """After the installation the desktop offers the program for text files."""
    environment = {**os.environ, "XDG_DATA_HOME": str(tmp_path)}
    # The desktop only offers programs that it can find.
    program = Path(sys.executable).with_name("oddline")
    command = [str(program), "gui", "--install"]
    subprocess.run(command, env=environment, check=True, capture_output=True)
    code = (
        "from gi.repository import Gio;"
        "print(*[a.get_id() for a in Gio.AppInfo.get_all_for_type('text/plain')])"
    )
    found = subprocess.run(
        [sys.executable, "-c", code], env=environment, check=True, capture_output=True, text=True
    )
    assert f"{APPLICATION_ID}.desktop" in found.stdout.split()
    failed = subprocess.run(
        command,
        env={**environment, "PATH": str(tmp_path)},
        check=False,
        capture_output=True,
        text=True,
    )
    assert failed.returncode == 2
    assert "'Open With' will not offer oddline" in failed.stderr
