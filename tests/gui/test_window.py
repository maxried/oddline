"""Merging, dialogs and everything around the rows."""

import random
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from gi.repository import Adw, Gdk, Gio, GioUnix, Gtk

from oddline.engine.merge import Choice
from oddline.engine.optimal import Limits
from oddline.gui.app import APPLICATION_ID, install
from oddline.gui.dialogs import MergeDialog
from oddline.gui.window import Options, Window
from oddline.viewmodel.merge import Merge
from oddline.viewmodel.session import MergeSession
from tests.corpus_files import all_pairs, config_triples
from tests.gui.driver import (
    answer,
    body,
    close,
    compare,
    dialog,
    do,
    merge,
    new_window,
    screenshot,
    settle,
    shows,
    texts,
    wait_for,
    widgets,
)
from tests.test_merge import merge_of, reference

BASE = b"start 1\n2\nlimit = 1\n4\nlogin = 1\n6\nend\n"
TARGET = b"start 1\n2\nlimit = 2\n4\nlogin = 2\n6\nend\n"
SOURCE = b"start 2\n2\nlimit = 1\n4\nlogin = 3\n6\nend\nmore\n"


@pytest.fixture
def window() -> Iterator[Window]:
    result = new_window()
    yield result
    close(result)


@pytest.fixture
def triple(tmp_path: Path) -> tuple[Path, Path, Path]:
    paths = tmp_path / "base", tmp_path / "target", tmp_path / "source"
    for path, content in zip(paths, (BASE, TARGET, SOURCE), strict=True):
        path.write_bytes(content)
    return paths


def merge_in(window: Window) -> Merge:
    assert isinstance(window.session, MergeSession)
    return window.session.merge


def all_texts(window: Window) -> str:
    return "\n".join(texts(window))


# --- Merging --------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", all_pairs())
def test_decisions_in_the_corpus(name: str, tmp_path: Path) -> None:
    """Random decisions with the actions of the window give the result of the reference."""
    contents = [content for content in all_pairs()[name] if b"\0" not in content]
    if len(contents) != 2 or not merge_of(*contents).blocks:
        return
    paths = tmp_path / "target", tmp_path / "source"
    for path, content in zip(paths, contents, strict=True):
        path.write_bytes(content)
    window = new_window()
    merge(window, *paths)
    start = merge_in(window)
    # The same groups as in the terminal, which uses this model
    assert start.blocks == merge_of(*contents).blocks
    rng = random.Random(name)
    choices = [Choice.UNDECIDED] * len(start.blocks)
    names = {Choice.TAKE: "take", Choice.KEEP: "keep", Choice.UNDECIDED: "undecide"}
    for _ in range(min(12, 2 * len(choices))):
        block, choice = rng.randrange(len(choices)), rng.choice(list(Choice))
        window.selection.set_selected(start.block_of_row.index(block))
        do(window, names[choice])
        choices[block] = choice
    assert merge_in(window).choices == tuple(choices)
    result = reference(contents[0], contents[1], start.blocks, choices)
    assert merge_in(window).result() == result
    while window.actions["undo"].get_enabled():
        do(window, "undo")
    assert merge_in(window).choices == start.choices
    while window.actions["redo"].get_enabled():
        do(window, "redo")
    if result != contents[0]:
        do(window, "save")
        answer(window, "save")
    assert paths[0].read_bytes() == result
    assert paths[1].read_bytes() == contents[1]
    close(window)


@pytest.mark.parametrize("name", config_triples())
def test_three_way_merges_of_real_files(name: str, tmp_path: Path) -> None:
    contents = config_triples()[name]
    paths = [tmp_path / part for part in ("base", "target", "source")]
    for path, content in zip(paths, contents, strict=True):
        path.write_bytes(content)
    window = new_window()
    merge(window, *paths)
    found, expected = merge_in(window), merge_of(*contents)
    assert (found.blocks, found.origins, found.decisions) == (
        expected.blocks,
        expected.origins,
        expected.decisions,
    )
    do(window, "take-all")
    assert merge_in(window).result() == contents[2]
    close(window)


def test_presets_preview_and_saving(window: Window, triple: tuple[Path, Path, Path]) -> None:
    _, target, source = triple
    merge(window, *triple)
    assert "source changed   groups: 2 taken (2 preset)   1 kept (1 preset)   1 undecided" in (
        all_texts(window)
    )
    do(window, "preview")
    assert "PREVIEW" in window.decisions.get_text()
    assert not window.actions["take"].get_enabled()
    do(window, "preview", "next-undecided", "take", "save")
    assert "3 groups taken from the source, 2 of them preset" in body(window)
    answer(window, "cancel")
    assert target.read_bytes() == TARGET
    do(window, "save")
    answer(window, "save")
    assert target.read_bytes() == b"start 2\n2\nlimit = 2\n4\nlogin = 3\n6\nend\nmore\n"
    assert source.read_bytes() == SOURCE
    assert f"saved {target}" in window.message.get_text()
    do(window, "save")
    assert "nothing to save" in window.message.get_text()


def test_change_by_somebody_else_is_not_overwritten(
    window: Window, triple: tuple[Path, Path, Path]
) -> None:
    _, target, _ = triple
    merge(window, *triple)
    target.write_bytes(b"somebody else\n")
    do(window, "save")
    answer(window, "save")
    assert "changed by somebody else" in body(window)
    failed = dialog(window)
    assert isinstance(failed, Adw.AlertDialog)
    # Enter must not try it again without a thought.
    assert failed.get_default_response() == "cancel"
    answer(window, "cancel")
    assert target.read_bytes() == b"somebody else\n"
    # The work is not lost, but no existing file is replaced.
    window.save_as(target)
    answer(window, "cancel")
    window.save_as(target.parent / "new")
    assert (target.parent / "new").read_bytes() == merge_in(window).result()


def test_unsaved_decisions_are_not_lost_by_closing(
    window: Window, triple: tuple[Path, Path, Path]
) -> None:
    merge(window, *triple)
    do(window, "take-all")
    window.close()
    answer(window, "cancel")
    assert window.get_mapped()
    # Other files would drop the decisions, too.
    compare_files = [Gio.File.new_for_path(str(path)) for path in triple]
    window.add_files(compare_files)
    answer(window, "cancel")
    assert window.merge_session
    window.close()
    answer(window, "discard")
    wait_for(lambda: not window.get_mapped())
    assert triple[1].read_bytes() == TARGET


def test_missing_rights_are_named_before_the_first_decision(window: Window, tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.write_text("root:x:0:0::/root:/bin/sh\n")
    merge(window, Path("/etc/passwd"), source)
    assert "you may not write to /etc" in body(window)
    assert "Use the terminal instead:" in body(window)


def test_base_is_never_chosen_silently(window: Window, triple: tuple[Path, Path, Path]) -> None:
    chosen: list[tuple[str, str, str | None]] = []
    names = [str(path) for path in triple]
    asking = MergeDialog(names, {}, lambda t, s, b, _: chosen.append((t, s, b)))
    asking.present(window)
    settle(window)
    assert "None" in str(asking.base.get_selected_item().get_string())  # type: ignore[union-attr]  # it is a StringObject
    asking.target.set_selected(1)
    asking.source.set_selected(1)
    assert not asking.button.get_sensitive()
    asking.source.set_selected(2)
    asking.button.emit("clicked")
    assert chosen == [(names[1], names[2], None)]
    copy = triple[0].parent / "copy"
    copy.write_bytes(SOURCE)
    merge(window, copy, *triple[1:])
    assert "The base is identical to the source." in body(window)


# --- Comparing ------------------------------------------------------------------------------------


def test_many_files_and_ranking(tmp_path: Path) -> None:
    paths = [tmp_path / str(number) for number in range(1, 5)]
    for number, path in enumerate(paths):
        path.write_text("".join(f"line {n} of {number if n == 5 else 0}\n" for n in range(9)))
    window = new_window(Options(count=3, limits=Limits(60, 1000)))
    compare(window, *paths)
    wait_for(lambda: "rank 1 of 3: proven optimal" in window.counters.get_text())
    do(window, "next-rank")
    assert "rank 2 of 3" in window.counters.get_text()
    do(window, "last-rank")
    do(window, "file-4")
    assert window.session
    assert window.session.view.columns == (0, 3)
    choice = next(w for w in widgets(window.file_bar) if isinstance(w, Gtk.DropDown))
    choice.set_selected(1)
    assert window.session.view.columns == (0, 2)
    do(window, "exchange")
    assert window.session.view.columns == (2, 0)
    assert window.session.view.comparison.reference == 2
    close(window)


def test_search_and_groups(window: Window, tmp_path: Path) -> None:
    paths = tmp_path / "a", tmp_path / "b"
    lines = [f"number {n}\n" for n in range(500)]
    paths[0].write_text("".join(lines))
    lines[100:180] = [f"other {n}\n" for n in range(80)]
    lines[400] = "Needle\n"
    paths[1].write_text("".join(lines))
    compare(window, *paths)
    do(window, "find")
    window.entry.set_text("needle")
    window.entry.emit("activate")
    assert "match 1 of 1" in window.message.get_text()
    # Enter goes on from match to match.
    window.entry.set_text("other")
    window.entry.emit("activate")
    for signal, number in (("activate", 2), ("next-match", 3), ("previous-match", 2)):
        window.entry.emit(signal)
        assert f"match {number} of 80" in window.message.get_text()
    session = window.session
    assert session
    session.go_to(0)
    window.draw()
    settle(window)
    do(window, "next-difference")
    settle(window)
    first = session.position
    do(window, "next-difference")
    # The group is longer than the list, so the next step goes on inside it.
    settle(window)
    assert first < session.position < session.on_screen.stop < first + 160
    assert session.view.difference_at(first) == session.view.difference_at(session.position)
    # What cannot be seen of it is named, also after scrolling without a key.
    for _ in range(2):
        settle(window)
        above, below = session.rest_of_group()
        group = session.view.difference_at(session.position)
        assert above
        assert group
        assert len(above) + len(session.on_screen) + len(below) >= len(group)
        assert f"{len(above)} above (p)" in window.counters.get_text()
        window.scrolled.get_vadjustment().set_value(
            window.scrolled.get_vadjustment().get_value() + 50
        )


def test_choosing_files_one_by_one(window: Window, triple: tuple[Path, Path, Path]) -> None:
    base, target, source = (Gio.File.new_for_path(str(path)) for path in triple)
    window.add_files([base])
    assert "Chosen: " in (window.start_page.get_description() or "")
    window.add_files([target])
    wait_for(shows(window, "comparison"))
    window.add_files([source])
    wait_for(lambda: len(window.names) == 3)
    window.add_files([Gio.File.new_for_uri("https://example.org/file")])
    answer(window, "close")
    window.add_files([base, Gio.File.new_for_path("/missing")])
    wait_for(lambda: window.get_visible_dialog() is not None)
    assert len(window.names) == 3


# --- Commands -------------------------------------------------------------------------------------


def test_every_command_has_a_key_or_an_entry_of_the_menu(window: Window) -> None:
    menu = window._menu()
    listed = set()
    for number in range(menu.get_n_items()):
        section = menu.get_item_link(number, "section")
        assert section
        for item in range(section.get_n_items()):
            value = section.get_item_attribute_value(item, "action", None)
            assert value
            listed.add(value.get_string().removeprefix("win."))
    assert listed <= {command.name for command in window.commands}
    keys: list[str] = []
    for command in window.commands:
        assert command.keys or command.name in listed
        for key in filter(None, command.keys.split("|")):
            trigger = Gtk.ShortcutTrigger.parse_string(key)
            assert trigger, key
            keys.append(trigger.to_string())
    assert len(keys) == len(set(keys))


def test_all_dialogs(window: Window, triple: tuple[Path, Path, Path]) -> None:
    compare(window, *triple)
    for name in ("shortcuts", "symbols", "about", "details", "complete"):
        do(window, name)
        settle(window)
        dialog(window).force_close()
        wait_for(lambda: window.get_visible_dialog() is None)


def test_desktop_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "with space"))
    monkeypatch.setattr("sys.argv", ["/opt/a $b/100%/`oddline`"])
    paths = install()
    assert [path.name for path in paths] == [
        f"{APPLICATION_ID}.desktop",
        f"{APPLICATION_ID}.svg",
        f"{APPLICATION_ID}-symbolic.svg",
    ]
    share = Path(__file__).parents[2] / "src/oddline/gui/share"
    for file in (paths[0], share / f"{APPLICATION_ID}.desktop"):
        found = subprocess.run(
            ["desktop-file-validate", str(file)], capture_output=True, text=True, check=False
        )
        assert (found.returncode, found.stdout, found.stderr) == (0, "", "")
    # GLib has to start the program again, except that it cannot do so if there is a percent sign in
    # the path, even if that is doubled as the specification demands.
    program = tmp_path / "a $b" / '"`c`"' / "oddline"
    program.parent.mkdir(parents=True)
    program.write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$@" > {tmp_path}/part\nmv {tmp_path}/part {tmp_path}/got\n'
    )
    program.chmod(0o755)
    monkeypatch.setattr("sys.argv", [str(program)])
    information = GioUnix.DesktopAppInfo.new_from_filename(str(install()[0]))
    assert information
    names = ["/one file", "/two $HOME"]
    assert information.launch([Gio.File.new_for_path(name) for name in names], None)
    wait_for((tmp_path / "got").exists)
    assert (tmp_path / "got").read_text().splitlines() == ["gui", *names]


# --- Looks ----------------------------------------------------------------------------------------


def average(path: Path) -> float:
    texture = Gdk.Texture.new_from_filename(str(path))
    downloader = Gdk.TextureDownloader.new(texture)
    pixels = downloader.download_bytes()[0].get_data()
    assert pixels
    return sum(pixels) / len(pixels)


def test_light_and_dark(window: Window, triple: tuple[Path, Path, Path], tmp_path: Path) -> None:
    compare(window, *triple)
    manager = Adw.StyleManager.get_default()
    brightness = []
    for scheme in (Adw.ColorScheme.FORCE_LIGHT, Adw.ColorScheme.FORCE_DARK):
        manager.set_color_scheme(scheme)
        screenshot(window, tmp_path / "picture.png")
        brightness.append(average(tmp_path / "picture.png"))
    manager.set_color_scheme(Adw.ColorScheme.DEFAULT)
    assert brightness[0] > 200
    assert brightness[1] < 130
