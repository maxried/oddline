"""Dialogs: longer texts, the keys, and what is merged into what."""

import itertools
import threading
from collections.abc import Callable, Iterable, Sequence

from gi.repository import Adw, GLib, Gtk, Pango

from oddline.engine.base import Candidate
from oddline.engine.errors import InputError
from oddline.engine.load import about_base, bases_for, new_versions, places_of, reading
from oddline.engine.read import Source
from oddline.gui.rows import STAND_IN, exact, is_dark
from oddline.viewmodel.describe import counted
from oddline.viewmodel.text import Mark, Piece, safe
from oddline.viewmodel.view import View

PALE = {False: "#606060", True: "#b0b0b0"}
Styled = tuple[str, tuple[str, ...]]
"""A piece of text and the names of its styles."""


def _styles_of(piece: Piece) -> tuple[str, ...]:
    style = {Mark.CHANGED: "changed", Mark.IGNORED: "ignored"}.get(piece.mark)
    return tuple(filter(None, [style, "stand-in" if piece.stand_in else None]))


def in_markup(text: str) -> str:
    """Return a text for places that take markup, without hyphens that are not in it."""
    return f'<span insert_hyphens="false">{GLib.markup_escape_text(text)}</span>'


def complete_lines(view: View, index: int) -> list[Styled]:
    """Return all lines that belong together in full length, including the ones of other rows."""
    result: list[Styled] = []
    entry = view.table.rows[index].entry
    for file, slot in enumerate(entry.slots):
        place = f"line {slot.number}" if slot else "no such line"
        result.append((f"{safe(view.comparison.files[file].name)}, {place}\n", ("title",)))
        if line := view.line(entry, file):
            # GTK is slow with many small pieces.
            for styles, pieces in itertools.groupby(line.pieces(), _styles_of):
                result.append(("".join(piece.text for piece in pieces), styles))
            result.append(("\n", ()))
        result.append(("\n", ()))
    if uncertain := view.table.uncertain[index]:
        result.append(("Not in all alignments of best value are these together:\n", ("title",)))
        for match in uncertain:
            places = [
                f"line {line + 1} of {safe(view.comparison.files[file].name)}"
                for file, line in (match[:2], match[2:])
            ]
            result.append((" and ".join(places) + "\n", ()))
    return result


def _dialog(title: str, content: Gtk.Widget, width: int, height: int) -> Adw.Dialog:
    view = Adw.ToolbarView(content=content)
    view.add_top_bar(Adw.HeaderBar())
    return Adw.Dialog(title=title, child=view, content_width=width, content_height=height)


class FileName(Gtk.Box):
    """The name of a file with its role or number, which is never cut.

    The name is cut at the start if it has no room, because many only differ at the end.
    """

    def __init__(self) -> None:
        super().__init__(spacing=6, hexpand=True)
        self.role = Gtk.Label()
        self.label = Gtk.Label(
            xalign=0,
            hexpand=True,
            ellipsize=Pango.EllipsizeMode.START,
            width_chars=8,
            max_width_chars=80,
        )
        self.append(self.role)
        self.append(self.label)

    def show_name(self, name: str, role: str) -> None:
        self.role.set_text(role)
        self.role.set_visible(bool(role))
        self.label.set_text(name)
        self.set_tooltip_text(f"{role} {name}".strip())


def name_factory(roles: Sequence[str] = ()) -> Gtk.SignalListItemFactory:
    """Show names of files in a list, with a role for each if there are any."""

    def setup(_: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        item.set_child(FileName())

    def bind(_: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        child, name = item.get_child(), item.get_item()
        if isinstance(child, FileName) and isinstance(name, Gtk.StringObject):
            child.show_name(name.get_string(), roles[item.get_position()] if roles else "")

    factory = Gtk.SignalListItemFactory()
    factory.connect("setup", setup)
    factory.connect("bind", bind)
    return factory


def TextDialog(title: str, pieces: Iterable[Styled]) -> Adw.Dialog:
    """Show text that can be selected and scrolled."""
    buffer = Gtk.TextBuffer()
    buffer.create_tag("exact", insert_hyphens=False)
    buffer.create_tag("title", weight=700)
    buffer.create_tag("changed", weight=700, background="#e08a0066")
    ignored = buffer.create_tag("ignored")
    stand_in = buffer.create_tag(
        "stand-in", style=Pango.Style.ITALIC, underline=Pango.Underline.DOUBLE
    )

    def use_colors(*_: object) -> None:
        ignored.set_property("foreground", PALE[is_dark()])
        stand_in.set_property("foreground", STAND_IN[is_dark()])

    use_colors()
    for text, styles in pieces:
        buffer.insert_with_tags_by_name(buffer.get_end_iter(), text, *styles)
    buffer.apply_tag_by_name("exact", *buffer.get_bounds())
    view = Gtk.TextView(
        buffer=buffer,
        editable=False,
        cursor_visible=False,
        monospace=True,
        wrap_mode=Gtk.WrapMode.WORD_CHAR,
        left_margin=18,
        right_margin=18,
        top_margin=12,
        bottom_margin=18,
    )
    result = _dialog(title, Gtk.ScrolledWindow(child=view, vexpand=True), 800, 500)
    style = Adw.StyleManager.get_default()
    handler = style.connect("notify::dark", use_colors)
    result.connect("closed", lambda _: style.disconnect(handler))
    return result


def ShortcutDialog(entries: Iterable[tuple[str, str, str]]) -> Adw.Dialog:
    """Show the keys; each entry has a group, a title and the keys."""
    page = Adw.PreferencesPage()
    groups: dict[str, Adw.PreferencesGroup] = {}
    for title, text, keys in entries:
        if title not in groups:
            groups[title] = Adw.PreferencesGroup(title=title)
            page.add(groups[title])
        names = []
        for key in keys.split("|"):
            trigger = Gtk.ShortcutTrigger.parse_string(key)
            names.append(trigger.to_label(page.get_display()) if trigger else key)
        row = Adw.ActionRow(title=GLib.markup_escape_text(text))
        row.add_suffix(Gtk.Label(label=" or ".join(names)))
        groups[title].add(row)
    return _dialog("Keyboard Shortcuts", page, 560, 640)


NO_BASE = "None"


def _listed(names: Iterable[str]) -> Gtk.StringList:
    return Gtk.StringList.new([safe(name) for name in names])


class MergeDialog(Adw.Dialog):
    """Asks which file is changed, where the differences come from, and for a base."""

    def __init__(
        self,
        names: Sequence[str],
        piped: dict[str, Source],
        finish: Callable[[str, str, str | None, Source | None], None],
    ) -> None:
        super().__init__(title="Merge", content_width=640)
        self.names = list(names)
        self.piped = piped
        self.finish = finish
        self.sources = self.names
        """Also the new versions that a package has put next to the target."""
        self.found: list[tuple[Candidate, Source]] = []
        self.notes: list[str] = []
        """What the search for other versions says."""
        self.target = Adw.ComboRow(
            title="Target",
            subtitle="The only file that is changed",
            model=_listed(self.names),
            factory=name_factory(),
        )
        self.source = Adw.ComboRow(
            title="Source",
            subtitle="Where the differences come from",
            model=_listed(self.sources),
            factory=name_factory(),
        )
        self.base = Adw.ComboRow(
            title="Base", model=_listed([NO_BASE]), factory=name_factory(), use_markup=True
        )
        self.source.set_selected(len(names[:2]) - 1)
        self.button = Gtk.Button(
            label="Start Merging", halign=Gtk.Align.CENTER, css_classes=["pill", "suggested-action"]
        )
        self.button.connect("clicked", lambda _: self._start())
        self.problem = Gtk.Label(wrap=True, xalign=0, css_classes=["warning-text"], visible=False)
        self.problem.set_attributes(exact())
        group = Adw.PreferencesGroup()
        for row in (self.target, self.source, self.base):
            group.add(row)
        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=18,
            margin_top=12,
            margin_bottom=24,
            margin_start=18,
            margin_end=18,
        )
        for widget in (group, self.problem, self.button):
            box.append(widget)
        view = Adw.ToolbarView(content=box)
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        self.target.connect("notify::selected", lambda *_: self._look_around())
        self.source.connect("notify::selected", lambda *_: self._describe())
        self.base.connect("notify::selected", lambda *_: self._describe())
        self._look_around()

    def _look_around(self) -> None:
        """Search for other versions of the target. No base is ever chosen by itself."""
        target = self.names[self.target.get_selected()]
        self._show_found([], [], [])

        def work() -> None:
            try:
                places = places_of(target)
                versions, (found, problems) = new_versions(places), bases_for(places)
            except InputError as error:
                versions, found, problems = [], [], [str(error)]
            GLib.idle_add(show, versions, found, problems)

        def show(
            versions: list[str], found: list[tuple[Candidate, Source]], problems: list[str]
        ) -> None:
            if target == self.names[self.target.get_selected()]:
                self._show_found(versions, found, problems)

        threading.Thread(target=work, daemon=True).start()

    def _show_found(
        self, versions: list[str], found: list[tuple[Candidate, Source]], problems: list[str]
    ) -> None:
        chosen = self.sources[self.source.get_selected()]
        # What the user has chosen while the search was running stays.
        name, _ = self._chosen_base()
        # Each change below describes the choice again, which has to be possible in between.
        self.base.set_model(_listed([NO_BASE]))
        self.sources = list(dict.fromkeys([*self.names, *versions]))
        self.source.set_model(_listed(self.sources))
        if chosen not in self.sources or len(self.names) == 1:
            # A single file is the target.
            target = self.names[self.target.get_selected()]
            chosen = next((name for name in self.sources if name != target), target)
        self.source.set_selected(self.sources.index(chosen))
        self.found = found
        self.base.set_model(
            _listed(
                [NO_BASE, *self.sources, *(f"Found: {candidate.origin}" for candidate, _ in found)]
            )
        )
        self.base.set_selected(self.sources.index(name) + 1 if name in self.sources else 0)
        self.notes = [f"Not searched for a base: {problem}" for problem in problems]
        if len(self.sources) == 1:
            self.notes.append(
                "There is no .dpkg-dist or .ucf-dist next to the target. Open the source."
            )
        self._describe()

    def _describe(self) -> None:
        """Explain the chosen base and only allow different files."""
        target = self.names[self.target.get_selected()]
        source = self.sources[self.source.get_selected()]
        name, found = self._chosen_base()
        text = "The version both files come from. With it, changes of only one side are preset."
        if self.found and not found and name is None:
            bases = counted(len(self.found), "possible base")
            text = f"{bases} found on this computer. " + text
        warnings = self.notes
        if found:
            candidate, base = found
            try:
                other = b"".join(reading([source], self.piped)()[0].lines)
            except InputError:
                other = b""  # Starting the merge reports it.
            trust, *useless = about_base(candidate, base, other).split("\n")
            text = f"{candidate.origin}. {trust if candidate.is_verified else ''}".strip()
            warnings = [*warnings, *([] if candidate.is_verified else [trust]), *useless]
        self.base.set_subtitle(in_markup(safe(text)))
        self.problem.set_text("\n".join(map(safe, warnings)))
        self.problem.set_visible(bool(warnings))
        self.button.set_sensitive(target not in {source, name} and source != name)

    def _chosen_base(self) -> tuple[str | None, tuple[Candidate, Source] | None]:
        """Return the name of a chosen file or what was found on this computer."""
        chosen = self.base.get_selected() - 1
        if chosen >= len(self.sources):
            return None, self.found[chosen - len(self.sources)]
        return (self.sources[chosen] if chosen >= 0 else None), None

    def _start(self) -> None:
        name, found = self._chosen_base()
        target = self.names[self.target.get_selected()]
        source = self.sources[self.source.get_selected()]
        self.close()
        self.finish(target, source, name, found[1] if found else None)
