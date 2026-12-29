"""The window: draws a session and turns keys, buttons and dialogs into calls of its methods."""

import os
import re
import shlex
import sys
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import partial
from math import ceil
from pathlib import Path

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from oddline import __version__
from oddline.engine import save
from oddline.engine.errors import InputError
from oddline.engine.load import comparing, is_piped, merging, reading
from oddline.engine.merge import Choice
from oddline.engine.model import MAX_FILES, Status
from oddline.engine.optimal import Limits
from oddline.engine.profiles import AUTO
from oddline.engine.read import Source
from oddline.engine.save import SaveError
from oddline.gui.dialogs import (
    FileName,
    MergeDialog,
    ShortcutDialog,
    TextDialog,
    complete_lines,
    in_markup,
    name_factory,
)
from oddline.gui.rows import DRAWN, RowItem, RowList, RowWidget, exact, row_content, styled
from oddline.viewmodel import describe
from oddline.viewmodel.ranking import short_notes
from oddline.viewmodel.session import CompareSession, MergeSession, Session
from oddline.viewmodel.table import Table
from oddline.viewmodel.text import first_line, safe
from oddline.viewmodel.view import Only, View

SHIFT = 16
"""Columns that one key press scrolls sideways."""
POLL = 100
"""Milliseconds between two looks for the result of a search."""
PANE_LIMIT = 5000
"""Characters of a line in the pane at the bottom; the dialog shows all of them."""
SYMBOLS_HELP = """\
Between the columns: how the right file compares with the left one

(none)  equal
~       masked: differs only in what the profile ignores
≠       changed, at the same place
↕       moved: the same line, but in another order
↕≠      moved and changed
+       added: only in the right file
-       removed: only in the left file
?       could belong to another line just as well

With more than two files there is one sign for each: R is the reference that \
all others are compared with, = equal, ⇅ moved and changed.

In a merge the sign in front is the decision: t taken, k kept, ? undecided. \
An asterisk marks what follows from the base alone.

In the lines, changed words are bold on orange, and ignored text is pale. \
Characters that cannot be seen are spelled out in italics with a double line below: \
→ is a tab, ␛ an escape character, ␍ a carriage return, <FF> a byte that is no text; \
␊ is an end of line that only one file has. « and » say that text is cut off \
there; they are orange if a change is in it."""
ALWAYS = {"open", "shortcuts", "symbols", "about", "close"}
"""Commands that need no files."""
SWITCHES: dict[str, Callable[[Session], bool]] = {
    "equal": lambda s: Status.EQUAL in s.view.hidden,
    "masked": lambda s: Status.MASKED in s.view.hidden,
    "moved": lambda s: Status.MOVED in s.view.hidden,
    "only-here": lambda s: s.view.only is Only.HERE,
    "only-odd": lambda s: s.view.only is Only.ODD,
    "short": lambda s: s.is_short,
}
"""Commands that the menu shows with a check mark, and when they are on."""


@dataclass(frozen=True, slots=True)
class Command:
    """Something the user can do, with a key, a button or an entry of the menu."""

    name: str
    title: str
    keys: str
    """For Gtk.ShortcutTrigger.parse_string; empty if there is no key."""
    run: Callable[[], None]
    group: str


@dataclass(frozen=True, slots=True)
class Options:
    """What the command line says about comparisons."""

    profile: str = AUTO
    count: int = 0
    limits: Limits = field(default_factory=lambda: Limits(60, 1000))


def _button(icon: str, action: str, tooltip: str) -> Gtk.Button:
    # The list keeps the focus, so that the arrow keys go on working after a click.
    return Gtk.Button(
        icon_name=icon, action_name=f"win.{action}", tooltip_text=tooltip, focus_on_click=False
    )


def in_terminal(target: str, source: str, base: str | None) -> tuple[str, str]:
    """Return what to do in a terminal instead of here, and the command for it if there is one."""
    names = [*filter(None, [base]), target, source]
    if any(map(is_piped, names)):
        text = "Save what comes from the pipe to a file, and use oddline merge in a terminal."
        return text, ""
    paths = [os.path.abspath(name) for name in names]  # noqa: PTH100  # keeps links
    command = shlex.join(["sudo", program(), "merge", *(["--base"] if base else []), *paths])
    if safe(command) != command:
        text = "a name has characters that cannot be shown, so there is no command to copy here"
        return f"Use oddline merge in a terminal instead ({text}).", ""
    return "Use the terminal instead:", command


def program() -> str:
    """Return the path of this program: often neither the desktop nor sudo looks there."""
    return str(Path(sys.argv[0]).absolute())


def _choose_file(number: int, session: Session) -> None:
    session.choose_file(number)


class Window(Adw.ApplicationWindow):
    def __init__(self, application: Adw.Application, options: Options) -> None:
        super().__init__(
            application=application, title="oddline", default_width=1200, default_height=800
        )
        self.set_size_request(360, 300)
        self.options = options
        self.names: list[str] = []
        """The files that were chosen."""
        self.piped: dict[str, Source] = {}
        """What was read from pipes among them, because that is possible only once."""
        self.session: Session | None = None
        self.shift = 0
        self.bound: dict[Gtk.ListItem, RowWidget] = {}
        """The rows on the screen and a few around them."""
        self.is_updating = False
        """Whether a change of the selection comes from the program."""
        self.is_following = False
        """Whether the counters will be drawn again because of scrolling."""
        self.is_polling = False
        """Whether somebody looks for the result of a search."""
        self.columns = DRAWN
        """How much of a line has room in the list."""
        self.request = 0
        """Files that were opened later replace the ones that are still being read."""
        self.commands = self._commands()
        self.actions: dict[str, Gio.SimpleAction] = {}
        self._add_actions()
        self._build()
        self.show_start()
        self.style = Adw.StyleManager.get_default()
        self.dark_handler = self.style.connect("notify::dark", lambda *_: self.draw())
        self.connect("destroy", lambda _: self.style.disconnect(self.dark_handler))

    # --- Commands ---------------------------------------------------------------------------------

    def _commands(self) -> list[Command]:  # noqa: PLR0915
        """Return everything that can be done; the keys are the same as in the terminal."""
        result: list[Command] = []

        def group(title: str) -> Callable[[str, str, str, Callable[[], None]], None]:
            def add(name: str, text: str, keys: str, run: Callable[[], None]) -> None:
                result.append(Command(name, text, keys, run, title))

            return add

        def on(action: Callable[[Session], None]) -> Callable[[], None]:
            return lambda: self._act(action)

        def merging_(action: Callable[[MergeSession], None]) -> Callable[[], None]:
            def run() -> None:
                if isinstance(self.session, MergeSession):
                    action(self.session)
                    self.draw()

            return run

        def searching(action: Callable[[CompareSession], None]) -> Callable[[], None]:
            def run() -> None:
                if isinstance(self.session, CompareSession):
                    action(self.session)
                    self.draw()

            return run

        go = group("Go")
        go("next-difference", "Next Difference", "n", on(lambda s: s.difference(forward=True)))
        go("last-difference", "Previous Difference", "p", on(lambda s: s.difference(forward=False)))
        go("next-moved", "Next Moved Line", "v", on(lambda s: s.next_moved()))
        go("counterpart", "Other Place of a Moved Line", "m", on(lambda s: s.counterpart()))
        go("find", "Find", "<Control>f|slash", self.start_find)
        go("next-match", "Next Match", "f|F3", on(lambda s: s.match(1)))
        go("last-match", "Previous Match", "<Shift>f|<Shift>F3", on(lambda s: s.match(-1)))
        go("left", "Scroll Text to the Left", "Left", lambda: self.scroll_text(-1))
        go("right", "Scroll Text to the Right", "Right", lambda: self.scroll_text(1))
        go("complete", "Complete Lines", "Return|KP_Enter", self.show_complete)

        show = group("View")
        show("equal", "Hide Unchanged Lines", "<Shift>u", on(lambda s: s.toggle(Status.EQUAL)))
        show("masked", "Hide Masked Lines", "<Shift>m", on(lambda s: s.toggle(Status.MASKED)))
        show(
            "moved", "Hide Lines That Only Moved", "<Shift>v", on(lambda s: s.toggle(Status.MOVED))
        )
        show(
            "only-here",
            "Only Lines That No Other File Has",
            "<Shift>o",
            on(lambda s: s.toggle_only(Only.HERE)),
        )
        show(
            "only-odd",
            "Only Places Where All Others Agree",
            "<Shift>d",
            on(lambda s: s.toggle_only(Only.ODD)),
        )
        show("short", "Hide Ignored Text at the Start", "<Shift>i", on(lambda s: s.toggle_short()))
        show("exchange", "Exchange Both Files", "r", on(lambda s: s.exchange()))
        for number in range(1, MAX_FILES + 1):
            show(
                f"file-{number}",
                f"Show File {number} on the Right",
                str(number),
                on(partial(_choose_file, number)),
            )
        show("details", "About This Comparison", "i", self.show_details)

        best = group("Best Alignment")
        best(
            "best",
            "Search the Best Alignment or Stop",
            "<Shift>b",
            searching(lambda s: s.search_best()),
        )
        best("next-rank", "Next Best Alignment", "plus|KP_Add", searching(lambda s: s.next_rank(1)))
        best(
            "last-rank",
            "Better Alignment",
            "minus|KP_Subtract",
            searching(lambda s: s.next_rank(-1)),
        )

        merge = group("Merge")
        merge("merge", "Merge…", "<Control>m", self.ask_for_merge)
        merge("take", "Take From the Source", "t", merging_(lambda s: s.decide(Choice.TAKE)))
        merge("keep", "Keep the Target", "k", merging_(lambda s: s.decide(Choice.KEEP)))
        merge("undecide", "Undecided Again", "o", merging_(lambda s: s.decide(Choice.UNDECIDED)))
        merge("next-undecided", "Next Undecided", "u", merging_(lambda s: s.next_undecided()))
        merge("take-all", "Take All", "<Shift>t", merging_(lambda s: s.take_all()))
        merge("keep-rest", "Keep All Undecided", "<Shift>k", merging_(lambda s: s.keep_undecided()))
        merge("undo", "Undo", "<Control>z|z", merging_(lambda s: s.undo()))
        merge("redo", "Redo", "<Control><Shift>z|y", merging_(lambda s: s.redo()))
        merge("preview", "Preview of the Result", "<Shift>p", self.toggle_preview)
        merge("save", "Save…", "<Control>s|w", self.ask_for_saving)

        files = group("Files")
        files("open", "Open Files…", "<Control>o", self.ask_for_files)
        files("edit-left", "Open Left File in the Text Editor", "<Shift>e", lambda: self.edit(0))
        files("edit-right", "Open Right File in the Text Editor", "e", lambda: self.edit(1))
        files("again", "Read Files Again and Compare", "<Control>r|F5", self.compare_again)

        rest = group("General")
        rest(
            "shortcuts", "Keyboard Shortcuts", "<Control>question|F1|question", self.show_shortcuts
        )
        rest("symbols", "Meaning of the Symbols", "", self.show_symbols)
        rest("about", "About oddline", "", self.show_about)
        rest("close", "Close", "<Control>w|<Control>q", self.close)
        return result

    def _add_actions(self) -> None:
        # Single letters must not work while text is typed, so they belong to the comparison alone.
        everywhere = Gtk.ShortcutController(scope=Gtk.ShortcutScope.GLOBAL)
        self.letters = Gtk.ShortcutController()
        # Text that can be selected would only move its cursor with Ctrl+F.
        early = Gtk.ShortcutController(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        # Text that can be selected would keep these. The list has its own ways for them, and a
        # button that has the focus is pressed.
        self.in_pane = Gtk.ShortcutController(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        # The list would keep these for itself.
        self.arrows = Gtk.ShortcutController(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        for command in self.commands:
            action = Gio.SimpleAction.new(command.name, None)
            if command.name in SWITCHES:
                off = GLib.Variant.new_boolean(False)
                action = Gio.SimpleAction.new_stateful(command.name, None, off)
            action.connect("activate", lambda *_, run=command.run: run())
            self.actions[command.name] = action
            self.add_action(action)
            for key in filter(None, command.keys.split("|")):
                shortcut = Gtk.Shortcut.new(
                    Gtk.ShortcutTrigger.parse_string(key),
                    Gtk.NamedAction.new(f"win.{command.name}"),
                )
                if key in {"Left", "Right"}:
                    self.arrows.add_shortcut(shortcut)
                elif command.name == "complete":
                    self.in_pane.add_shortcut(shortcut)
                elif key == "<Control>f":
                    early.add_shortcut(shortcut)
                elif "<Control>" in key or re.search(r"F\d+$", key):
                    everywhere.add_shortcut(shortcut)
                else:
                    self.letters.add_shortcut(shortcut)
        for key, step in (("Up", -1), ("Down", 1)):
            trigger = Gtk.ShortcutTrigger.parse_string(key)
            move = Gtk.CallbackAction.new(partial(self._step, step))
            self.in_pane.add_shortcut(Gtk.Shortcut.new(trigger, move))
        self.add_controller(everywhere)
        self.add_controller(early)

    # --- Building ---------------------------------------------------------------------------------

    def _build(self) -> None:
        self.heading = Adw.WindowTitle(title="oddline")
        header = Adw.HeaderBar(title_widget=self.heading)
        header.pack_start(_button("document-open-symbolic", "open", "Open Files"))
        self.navigation = Gtk.Box(css_classes=["linked"])
        self.navigation.append(_button("go-up-symbolic", "last-difference", "Previous Difference"))
        self.navigation.append(_button("go-down-symbolic", "next-difference", "Next Difference"))
        header.pack_start(self.navigation)
        menu = Gtk.MenuButton(
            icon_name="open-menu-symbolic", tooltip_text="Main Menu", primary=True
        )
        menu.set_menu_model(self._menu())
        self._return_focus(menu.get_popover())
        header.pack_end(menu)
        self.find_button = _button("edit-find-symbolic", "find", "Find")
        header.pack_end(self.find_button)
        self.save_button = Gtk.Button(
            label="Save…",
            action_name="win.save",
            css_classes=["suggested-action"],
            focus_on_click=False,
        )
        header.pack_end(self.save_button)

        self.entry = Gtk.SearchEntry(placeholder_text="Search all lines", hexpand=True)
        self.entry.connect("activate", lambda _: self.find())
        self.entry.connect("next-match", lambda _: self._act(lambda s: s.match(1)))
        self.entry.connect("previous-match", lambda _: self._act(lambda s: s.match(-1)))
        self.search_bar = Gtk.SearchBar(child=Adw.Clamp(child=self.entry, maximum_size=500))
        self.search_bar.connect_entry(self.entry)
        self.search_bar.connect("notify::search-mode-enabled", self._search_bar_changed)

        self.stack = Gtk.Stack()
        self.start_page = Adw.StatusPage(
            icon_name="io.github.oddline.Oddline-symbolic",
            title="Compare Text Files",
            child=Gtk.Button(
                label="Open Files…",
                action_name="win.open",
                halign=Gtk.Align.CENTER,
                css_classes=["pill", "suggested-action"],
            ),
        )
        self.stack.add_named(self.start_page, "start")
        self.stack.add_named(
            Adw.StatusPage(title="Comparing…", paintable=Adw.SpinnerPaintable.new()), "busy"
        )
        self.stack.add_named(self._build_comparison(), "comparison")

        view = Adw.ToolbarView(content=self.stack)
        view.add_top_bar(header)
        view.add_top_bar(self.search_bar)
        # Also if a button of the header has the focus. The search field keeps what it can use.
        view.add_controller(self.letters)
        self.set_content(view)
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect("drop", self._dropped)
        self.add_controller(drop)
        self.connect("close-request", self._close_requested)
        self.connect("realize", self._realized)

    def _build_comparison(self) -> Gtk.Widget:
        self.file_bar = Gtk.Box(spacing=6, homogeneous=True, css_classes=["names"])
        self.rows = RowList()
        self.selection = Gtk.SingleSelection(model=self.rows)
        self.selection.connect("notify::selected", self._selected)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", lambda _, item: item.set_child(RowWidget()))
        factory.connect("bind", self._bind)
        factory.connect("unbind", lambda _, item: self.bound.pop(item, None))
        self.list = Gtk.ListView(
            model=self.selection,
            factory=factory,
            css_classes=["rows"],
            vexpand=True,
            tab_behavior=Gtk.ListTabBehavior.ITEM,
        )
        self.list.update_property([Gtk.AccessibleProperty.LABEL], ["Compared lines"])
        self.list.add_controller(self.arrows)
        self.list.connect("activate", lambda *_: self.show_complete())
        self.scrolled = Gtk.ScrolledWindow(child=self.list, vexpand=True, has_frame=False)
        for signal in ("changed", "value-changed"):
            self.scrolled.get_vadjustment().connect(signal, self._follow_scrolling)

        self.lines = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, css_classes=["lines"])
        self.lines.add_controller(self.in_pane)
        panes = Gtk.Paned(
            orientation=Gtk.Orientation.VERTICAL,
            start_child=self.scrolled,
            end_child=Gtk.ScrolledWindow(child=self.lines, min_content_height=110),
            resize_end_child=False,
            shrink_end_child=False,
            shrink_start_child=False,
        )
        self.decision_bar = Adw.WrapBox(
            child_spacing=6, line_spacing=6, css_classes=["names"], halign=Gtk.Align.CENTER
        )
        for texts in (
            (("take", "Take"), ("keep", "Keep"), ("undecide", "Undecided")),
            (("next-undecided", "Next Undecided"),),
            (("take-all", "Take All"), ("keep-rest", "Keep All Undecided")),
            (("undo", "Undo"), ("redo", "Redo")),
            (("preview", "Preview"),),
        ):
            box = Gtk.Box(css_classes=["linked"])
            for name, text in texts:
                box.append(Gtk.Button(label=text, action_name=f"win.{name}", focus_on_click=False))
            self.decision_bar.append(box)
        self.decisions = Gtk.Label(xalign=0, wrap=True)
        self.counters = Gtk.Label(xalign=0, wrap=True)
        self.message = Gtk.Label(xalign=0, wrap=True, css_classes=["heading"])
        status = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, css_classes=["status"])
        for widget in (self.message, self.decisions, self.counters):
            widget.set_attributes(exact())
            status.append(widget)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for part in (
            self.file_bar,
            Gtk.Separator(),
            panes,
            Gtk.Separator(),
            self.decision_bar,
            status,
        ):
            box.append(part)
        return box

    def _menu(self) -> Gio.Menu:
        menu = Gio.Menu()
        for names in (
            ("equal", "masked", "moved", "short", "only-here", "only-odd"),
            ("exchange", "again", "edit-left", "edit-right"),
            ("best", "next-rank", "last-rank"),
            ("merge",),
            ("details", "symbols", "shortcuts", "about"),
        ):
            section = Gio.Menu()
            for command in self.commands:
                if command.name in names:
                    section.append(command.title, f"win.{command.name}")
            menu.append_section(None, section)
        return menu

    # --- Drawing ----------------------------------------------------------------------------------

    def _act(self, action: Callable[[Session], None]) -> None:
        if self.session and self.stack.get_visible_child_name() == "comparison":
            self.session.on_screen = self._rows_on_screen()
            action(self.session)
            self.draw()

    def _rows_on_screen(self) -> range:
        """Return the rows that are completely visible, estimated from the scroll bar."""
        adjustment = self.scrolled.get_vadjustment()
        if not self.rows.count or not adjustment.get_upper():
            return range(self.rows.count)
        height = adjustment.get_upper() / self.rows.count
        top = adjustment.get_value() / height
        return range(ceil(top - 0.01), int(top + adjustment.get_page_size() / height + 0.01))

    def _follow_scrolling(self, *_: object) -> None:
        """Name the rows of the group above and below the list, once it has its new size."""

        def update() -> None:
            self.is_following = False
            if self.session:
                self.session.on_screen = self._rows_on_screen()
                self._draw_counters(self.session)

        if not self.is_following:
            self.is_following = True
            GLib.idle_add(update)

    def _realized(self, _: Gtk.Widget) -> None:
        if clock := self.get_frame_clock():
            clock.connect("after-paint", self._use_width)

    def _use_width(self, _: Gdk.FrameClock) -> None:
        """Cut the lines where the columns end now, after everything has got its place."""
        # The list also keeps rows ready that have no place yet.
        shown = (widget.columns() for widget in self.bound.values() if widget.get_mapped())
        columns = next(shown, self.columns)
        if columns != self.columns:
            self.columns = columns
            for item, widget in self.bound.items():
                self._fill(item, widget)

    @property
    def merge_session(self) -> MergeSession | None:
        return self.session if isinstance(self.session, MergeSession) else None

    def draw(self) -> None:
        """Show what is in the session now."""
        session = self.session
        if session is None:
            return
        before = dict(self.bound)
        self.is_updating = True
        if self.rows.count != len(session.view.visible):
            self.rows.resize(len(session.view.visible))
        self.is_updating = False
        self._go_to(session)
        # Rows that became visible by that are filled already.
        for item, widget in before.items():
            if item in self.bound:
                self._fill(item, widget)
        self._draw_files(session)
        self._draw_status(session)
        self._draw_lines(session)
        if not self.get_focus():
            self.list.grab_focus()  # A button that had it, such as Undo, has nothing to do now.
        self._watch_search()

    def _go_to(self, session: Session) -> None:
        """Move the cursor of the list, and scroll so that much of the group is visible."""
        if not self.rows.count:
            return
        adjustment = self.scrolled.get_vadjustment()
        height = adjustment.get_upper() / self.rows.count
        top, bottom = session.position * height, session.in_sight.stop * height
        value, page = adjustment.get_value(), adjustment.get_page_size()
        # The start of the group is more important than its end.
        adjustment.set_value(min(top, max(value, bottom - page)))
        self.is_updating = True
        self.list.scroll_to(
            session.position, Gtk.ListScrollFlags.SELECT | Gtk.ListScrollFlags.FOCUS, None
        )
        self.is_updating = False

    def _bind(self, _: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        widget = item.get_child()
        if isinstance(widget, RowWidget):
            self.bound[item] = widget
            self._fill(item, widget)

    def _fill(self, item: Gtk.ListItem, widget: RowWidget) -> None:
        row = item.get_item()
        if self.session is None or not isinstance(row, RowItem):
            return
        view = self.session.view
        if row.position >= len(view.visible):
            return
        files = len(view.comparison.files)
        digits = len(str(max(len(file.lines) for file in view.comparison.files)))
        merge = self.session.shown_merge
        content = row_content(self.session, row.position, self.shift, merge, self.columns)
        widget.show_content(content, digits, files + (2 if merge else 1))
        item.set_accessible_label(content.spoken())

    def _clear(self, box: Gtk.Box) -> None:
        focus = self.get_focus()
        if focus and focus.is_ancestor(box):
            self.list.grab_focus()  # Without any focus no key would work.
        while child := box.get_first_child():
            box.remove(child)

    def _return_focus(self, popover: Gtk.Widget | None) -> None:
        """Let the keys move the cursor again when a menu or a list of files is closed."""

        def grab() -> None:
            self.list.grab_focus()

        if isinstance(popover, Gtk.Popover):
            # Later, because first GTK gives it to the button that belongs to the popover.
            popover.connect("closed", lambda _: GLib.idle_add(grab))

    def _draw_files(self, session: Session) -> None:
        """Show the names above their columns; of more than two files the right one can change."""
        self._clear(self.file_bar)
        view, files = session.view, session.view.comparison.files
        left, right = view.columns
        labels = describe.labels(view)
        merge = self.merge_session
        roles = ("Target:", "Source:") if merge and not merge.is_preview else ("", "")

        def name(file: int, role: str) -> FileName:
            result = FileName()
            result.add_css_class("heading")
            number = f"{labels[file]}:" if len(files) > 2 else ""
            result.show_name(safe(files[file].name), role or number)
            return result

        right_half = Gtk.Box(spacing=6)
        self.file_bar.append(name(left, roles[0]))
        self.file_bar.append(right_half)
        if merge:
            right_half.append(Gtk.Label(label="←"))
            right_half.append(name(right, roles[1]))
            return
        right_half.append(
            _button("object-flip-horizontal-symbolic", "exchange", "Exchange Both Files")
        )
        if len(files) == 2:
            right_half.append(name(right, ""))
            return
        others = [file for file in range(len(files)) if file != left]
        numbers = [f"{labels[file]}:" for file in others]
        choice = Gtk.DropDown(
            model=Gtk.StringList.new([safe(files[file].name) for file in others]),
            factory=name_factory(numbers),
            selected=others.index(right),
            hexpand=True,
        )

        choice.connect(
            "notify::selected",
            lambda *_: self._act(lambda s: s.choose_file(others[choice.get_selected()] + 1)),
        )
        self._return_focus(choice.get_last_child())
        right_half.append(choice)

    def _draw_status(self, session: Session) -> None:
        merge = self.merge_session
        self.heading.set_title("Merge" if merge else "Compare")
        self._draw_counters(session)
        is_searching = isinstance(session, CompareSession) and session.worker is not None
        progress = "Searching for the best alignment…   " if is_searching else ""
        self.message.set_text(session.note + progress + session.message)
        self.message.set_visible(bool(self.message.get_text()))
        self.decision_bar.set_visible(merge is not None)
        self.decisions.set_visible(merge is not None)
        self.save_button.set_visible(merge is not None)
        if merge:
            texts = describe.decision_texts(merge.merge, merge.block, is_preview=merge.is_preview)
            self.decisions.set_text(texts[0].strip())
        for name in ("take", "keep", "undecide", "next-undecided", "take-all", "keep-rest"):
            self.actions[name].set_enabled(merge is not None and not merge.is_preview)
        self.actions["undo"].set_enabled(bool(merge and merge.merge.past and not merge.is_preview))
        self.actions["redo"].set_enabled(
            bool(merge and merge.merge.future and not merge.is_preview)
        )
        for name in ("preview", "save"):
            self.actions[name].set_enabled(merge is not None)
        for name, is_on in SWITCHES.items():
            self.actions[name].set_state(GLib.Variant.new_boolean(is_on(session)))

    def _draw_counters(self, session: Session) -> None:
        texts = [
            f"profile {safe(session.view.comparison.profile.name)}",
            describe.row_texts(session.view, session.position)[0],
            *short_notes(session.view.comparison)[:1],
            describe.filter_text(session.view),
            session.rest_of_group_text(),
            *describe.status_counts(session.view, with_names=True),
            *describe.missing_counts(session.view),
        ]
        self.counters.set_text("   ".join(filter(None, texts)))

    def _draw_lines(self, session: Session) -> None:
        """Show the lines at the cursor in full below the list, where they can be selected."""
        self._clear(self.lines)
        if session.row is None:
            self.lines.append(Gtk.Label(label="No line is selected.", xalign=0))
            return
        view = session.view
        entry = view.table.rows[session.row].entry
        for file in describe.current_files(view):
            slot, line = entry.slots[file], view.line(entry, file)
            box = Gtk.Box(spacing=12)
            title = describe.labels(view)[file] + (f" {slot.number}" if slot else "")
            box.append(Gtk.Label(label=title, yalign=0, css_classes=["number"]))
            if line:
                text = styled(line, 0, PANE_LIMIT)
                label = Gtk.Label(
                    label=text.text, xalign=0, selectable=True, wrap=True, hexpand=True
                )
                label.set_wrap_mode(Pango.WrapMode.CHAR)
                label.set_attributes(text.attributes())
            else:
                label = Gtk.Label(label="no such line", xalign=0, css_classes=["note"])
            box.append(label)
            self.lines.append(box)

    def _selected(self, *_: object) -> None:
        """Follow the cursor when the user moves it with the mouse or the arrow keys."""
        position = self.selection.get_selected()
        if self.session and not self.is_updating and position != Gtk.INVALID_LIST_POSITION:
            self.session.go_to(position)
            self._draw_status(self.session)
            self._draw_lines(self.session)

    def _step(self, step: int, *_: object) -> bool:
        self._act(lambda s: s.go_to(s.position + step))
        return True

    def scroll_text(self, direction: int) -> None:
        self.shift = max(0, self.shift + direction * SHIFT)
        self.draw()

    # --- Search -----------------------------------------------------------------------------------

    def start_find(self) -> None:
        if self.session:
            self.search_bar.set_search_mode(True)
            self.entry.grab_focus()

    def find(self) -> None:
        text = first_line(self.entry.get_text())
        is_new = self.session is not None and text != self.session.searched
        self._act(lambda session: session.search(text) if is_new else session.match(1))
        self.entry.grab_focus()

    def _search_bar_changed(self, *_: object) -> None:
        if not self.search_bar.get_search_mode():
            self.list.grab_focus()

    # --- Choosing files ---------------------------------------------------------------------------

    def _show_page(self, name: str) -> None:
        """Show one of the pages and allow only what is possible there."""
        self.stack.set_visible_child_name(name)
        is_open = name == "comparison"
        for widget in (self.navigation, self.find_button, self.save_button):
            widget.set_visible(is_open)
        for command, action in self.actions.items():
            action.set_enabled(is_open or command in ALWAYS)
        self.actions["merge"].set_enabled(bool(self.names) and name != "busy")
        if is_open:
            self.draw()
        else:
            self.search_bar.set_search_mode(False)

    def show_start(self) -> None:
        text = (
            f"Chosen: {', '.join(map(safe, self.names))}. Open or drop another file to compare, or "
            "choose Merge… in the menu."
            if self.names
            else "Open two to nine files, or drop them here."
        )
        self.start_page.set_description(in_markup(text))
        self._show_page("start")

    def ask_for_files(self) -> None:
        dialog = Gtk.FileDialog(title="Open Files to Compare")

        def finish(_: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
            try:
                chosen = dialog.open_multiple_finish(result)
            except GLib.Error:
                return  # closed without a choice
            # The stubs describe the interface as a protocol that cannot be checked while running.
            self.add_files([file for file in chosen if isinstance(file, Gio.File)])  # type: ignore[misc]

        dialog.open_multiple(self, None, finish)

    def _dropped(self, _: Gtk.DropTarget, files: Gdk.FileList, _x: float, _y: float) -> bool:
        if self.get_visible_dialog():
            return False  # It asks about what is open now.
        self.add_files(files.get_files())
        return True

    def add_files(self, files: Sequence[Gio.File]) -> None:
        """Compare these files; a single one is added to those that are there already."""
        names = [path for file in files if (path := file.get_path())]
        if len(names) < len(files):
            self.show_problem("Only files on this computer can be compared.")
        elif names:
            chosen = names if len(names) > 1 else [*self.names, *names]
            self.guarded(lambda: self.open_files(chosen))

    def open_files(self, names: Sequence[str], reference: int = 0) -> None:
        if len(names) < 2:
            self.choose(names)
            return

        def work() -> Session:
            load = comparing(
                names, self.options.profile, self.piped, is_search=self.options.count > 0
            )
            view = View(Table.of(load(reference)), columns=(reference, int(reference == 0)))
            return CompareSession(view, load, self.options.count, self.options.limits)

        self._open(work, list(names))

    def choose(self, names: Sequence[str]) -> None:
        """Remember files that are not compared yet, if they can be read."""
        self.request += 1  # Others that are still being read must not replace them.
        try:
            reading(names, self.piped)()
        except InputError as error:
            self.show_problem(str(error))
        else:
            self.names = list(names)
        self.show_start()

    def open_merge(self, target: str, source: str, base: str | None, found: Source | None) -> None:
        def work() -> Session:
            load = merging(target, source, base, self.piped)
            return MergeSession(lambda: load(found))

        self._open(work, [target, source], in_terminal(target, source, base))

    def _open(
        self, work: Callable[[], Session], names: list[str], instead: tuple[str, str] = ("", "")
    ) -> None:
        """Read and compare in the background, because that can take some seconds."""
        self.request += 1
        request = self.request
        self._show_page("busy")

        def run() -> None:
            try:
                session = work()
            except InputError as error:
                GLib.idle_add(failed, str(error))
            except MemoryError:
                GLib.idle_add(failed, "not enough memory")
            else:
                GLib.idle_add(opened, session)

        def failed(problem: str) -> None:
            if request == self.request:
                self._show_page("comparison" if self.session else "start")
                self.show_problem(problem)

        def opened(session: Session) -> None:
            if request == self.request:
                self.names = names
                for name in self.piped.keys() - names:
                    del self.piped[name]
                self.show_session(session, instead)

        threading.Thread(target=run, daemon=True).start()

    def show_session(self, session: Session, instead: tuple[str, str]) -> None:
        """Show a comparison, or a merge with what to do in a terminal if it is not possible."""
        self._stop_search()
        self.session = session
        self.shift = 0
        if isinstance(session, CompareSession) and session.count:
            session.start_search()
        self._show_page("comparison")
        self.list.grab_focus()
        if isinstance(session, MergeSession):
            self._warn_before_merge(session, *instead)

    def _warn_before_merge(self, session: MergeSession, advice: str, command: str) -> None:
        useless = ""
        if session.merge.is_base_useless:
            # The terminal has lines of a fixed width.
            paragraphs = describe.USELESS_BASE.strip().split("\n\n")
            useless = "\n\n".join(paragraph.replace("\n", " ") for paragraph in paragraphs)
        if problem := save.obstacle(session.target):
            text = f"{problem}. The result cannot be saved in its place from this window."
            self.show_problem(
                "\n\n".join(filter(None, [useless, text, advice])),
                "This File Cannot Be Changed",
                command,
            )
        elif useless:
            self.show_problem(useless, "The Base Does Not Help")

    def compare_again(self) -> None:
        def again(session: Session) -> None:
            if session.can_read_again():
                line = session.view.table.nearest_line(session.nearest_row, session.active)
                session.compare_again(session.active, line)

        self._act(again)

    def edit(self, column: int) -> None:
        """Open a file with the program that the desktop uses for it."""

        def finish(launcher: Gtk.FileLauncher, result: Gio.AsyncResult, session: Session) -> None:
            try:
                launcher.launch_finish(result)
            except GLib.Error as error:
                session.message = f"no editor was opened: {safe(error.message)}"
            else:
                session.message = "press F5 after saving in the editor to compare again"
            if session is self.session:
                self._draw_status(session)

        def open_it(session: Session) -> None:
            before, session.active = session.active, session.view.columns[column]
            if place := session.place_to_edit():
                launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(place[0]))
                # Without this window as the parent, which can be gone before the editor is there
                launcher.launch(None, None, finish, session)
            else:
                session.active = before

        self._act(open_it)

    # --- Best alignment ---------------------------------------------------------------------------

    def _watch_search(self) -> None:
        """Look for the result of a search as long as one runs."""

        def look() -> bool:
            session = self.session
            if isinstance(session, CompareSession) and session.look_for_result():
                self.draw()
            self.is_polling = isinstance(session, CompareSession) and session.worker is not None
            return self.is_polling

        if isinstance(self.session, CompareSession) and self.session.worker and not self.is_polling:
            self.is_polling = True
            GLib.timeout_add(POLL, look)

    def _stop_search(self) -> None:
        if isinstance(self.session, CompareSession):
            self.session.stop_search()

    # --- Merging ----------------------------------------------------------------------------------

    def ask_for_merge(self) -> None:
        self.guarded(lambda: self._ask(MergeDialog(self.names, self.piped, self.open_merge)))

    def start_merge(self, names: Sequence[str]) -> None:
        """Ask about the merge of a target, perhaps with a source, that the command line names."""
        self.choose(names)
        if self.names:
            self.ask_for_merge()

    def toggle_preview(self) -> None:
        if session := self.merge_session:
            if session.is_preview:
                session.leave_preview()
            else:
                session.start_preview()
            self.draw()

    def ask_for_saving(self, problem: str = "") -> None:
        session = self.merge_session
        if session is None:
            return
        if not session.has_something_to_save():
            self.draw()
            return
        dialog = Adw.AlertDialog(
            heading="Not Saved" if problem else "Save the Result?",
            body=in_markup(
                describe.summary(session.merge, session.target, problem)
                + "\n\nA new file would be readable only for you."
            ),
            body_use_markup=True,
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("elsewhere", "Save as New File…")
        dialog.add_response("save", "Save")
        dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel" if problem else "save")
        dialog.set_close_response("cancel")

        def answer(_: Adw.AlertDialog, response: str) -> None:
            if response == "save":
                self._try_to_save(session.save)
            elif response == "elsewhere":
                self.ask_for_new_name()

        dialog.connect("response", answer)
        self._ask(dialog)

    def _try_to_save(self, action: Callable[[], None]) -> None:
        try:
            action()
        except SaveError as error:
            self.ask_for_saving(str(error))
        self.draw()

    def ask_for_new_name(self) -> None:
        dialog, session = Gtk.FileDialog(title="Save as New File"), self.merge_session

        def finish(_: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
            try:
                file = dialog.save_finish(result)
            except GLib.Error:
                return  # closed without a choice
            if (path := file.get_path()) and session is self.merge_session:
                self.save_as(Path(path))

        dialog.save(self, None, finish)

    def save_as(self, path: Path) -> None:
        if session := self.merge_session:
            self._try_to_save(lambda: session.save_as(path))

    def guarded(self, action: Callable[[], None]) -> None:
        """Do something that drops the decisions, but ask first if they are not saved."""
        session = self.merge_session
        if session is None or not session.is_unsaved:
            action()
            return
        dialog = Adw.AlertDialog(
            heading="Discard Decisions?",
            body=in_markup(f"The result has not been saved to {safe(session.target.name)}."),
            body_use_markup=True,
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("discard", "Discard")
        dialog.add_response("save", "Save…")
        dialog.set_response_appearance("discard", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_close_response("cancel")

        def answer(_: Adw.AlertDialog, response: str) -> None:
            if response == "discard":
                action()
            elif response == "save":
                self.ask_for_saving()

        dialog.connect("response", answer)
        self._ask(dialog)

    def _close_requested(self, _: Gtk.Window) -> bool:
        """Return whether the window stays open for now."""

        def leave() -> None:
            # Not close(), because that would only close the dialog with the question. The dialog
            # still has to finish with the answer.
            GLib.idle_add(self.destroy)

        if self.merge_session and self.merge_session.is_unsaved:
            self.guarded(leave)
            return True
        self._stop_search()
        return False

    # --- Dialogs ----------------------------------------------------------------------------------

    def _ask(self, dialog: Adw.Dialog) -> None:
        self.list.grab_focus()  # What has the focus now gets it back in the end.
        dialog.present(self)

    def show_problem(
        self, text: str, heading: str = "That Did Not Work", command: str = ""
    ) -> None:
        """Show a text, and below it a command that can be selected and copied."""
        dialog = Adw.AlertDialog(
            heading=heading, body=in_markup(safe_text(text)), body_use_markup=True
        )
        if command:
            label = Gtk.Label(label=command, selectable=True, wrap=True, xalign=0)
            label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            label.set_attributes(exact())
            label.add_css_class("monospace")
            dialog.set_extra_child(label)
        dialog.add_response("close", "Close")
        self._ask(dialog)

    def show_complete(self) -> None:
        if self.session and self.session.row is not None:
            lines = complete_lines(self.session.view, self.session.row)
            self._ask(TextDialog("Complete Lines", lines))

    def show_details(self) -> None:
        if self.session:
            text = describe.details(self.session.view)
            self._ask(TextDialog("About This Comparison", [(text, ())]))

    def show_symbols(self) -> None:
        self._ask(TextDialog("Meaning of the Symbols", [(SYMBOLS_HELP, ())]))

    def show_shortcuts(self) -> None:
        entries = [(c.group, c.title, c.keys) for c in self.commands if c.keys]
        self._ask(ShortcutDialog(entries))

    def show_about(self) -> None:
        about = Adw.AboutDialog(
            application_name="oddline",
            application_icon="io.github.oddline.Oddline",
            version=__version__,
            comments="Compare and merge kernel logs and config files",
            license_type=Gtk.License.GPL_3_0,
        )
        self._ask(about)


def safe_text(text: str) -> str:
    """Return a message that can have several lines and names of files in it."""
    return "\n".join(map(safe, text.split("\n")))
