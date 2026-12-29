"""The Textual application."""

import asyncio
import os
import shlex
import signal
import subprocess
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from typing import ClassVar

from rich.segment import Segment
from rich.style import Style
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.drivers.linux_driver import LinuxDriver
from textual.events import Event, Key, Paste, Resize
from textual.geometry import Region, Size
from textual.screen import ModalScreen
from textual.scroll_view import ScrollView
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import Input

from oddline.engine.model import MAX_FILES, Status
from oddline.tui import layout
from oddline.viewmodel.describe import current_files, details
from oddline.viewmodel.session import SHOW_FIRST, Session
from oddline.viewmodel.text import first_line, safe
from oddline.viewmodel.view import Only

Lines = list[list[Segment]]


def keys(actions: Mapping[str, str]) -> list[BindingType]:
    """Bind keys to actions so that each one takes effect before the next one is looked at.

    Without priority Textual hands a key to one task after the other, and keys that are typed
    quickly would overtake each other: a decision would apply to another line.
    """
    return [Binding(key, action, priority=True) for key, action in actions.items()]


SHIFT = 16
"""Columns that one key press scrolls sideways."""
ROOM_FOR_CURRENT_ROW = 10
"""In a lower window the status bar and the rows are more important."""
EDITORS_WITH_LINE = frozenset(
    {"vi", "vim", "nvim", "view", "nano", "emacs", "emacsclient", "micro", "joe", "jed", "mg", "ne"}
)
"""Editors that open a file at a line when given +N."""

HELP = """\
n / p        go to the next / previous group of differences; if it is longer
             than the screen n goes on inside it, and p goes to its start
v            go to the next moved line
m            go to the other place of this moved line
/            search in all lines, then f / F for the next / previous match
Enter        show the complete lines of this row
Left / Right scroll the text sideways; « and » mark text that is cut off,
             reversed if there are changes in it
Up / Down, Page Up / Page Down, Home / End

Symbols: how the right file compares with the left one
             (none) equal
  ~          masked: differs only in what the profile ignores, see i
  ≠          changed, at the same place
  ↕          moved: the same line, but in another order; the empty place
             next to it names its line in the file of that column
  ↕≠         moved and changed
  +          added: only in the right file
  -          removed: only in the left file

U            hide or show unchanged lines
M            hide or show masked lines
V            hide or show lines that only moved
O            show only lines of the right file that no other file has, both
             new and changed ones
D            show only places where all other files have the same line and
             the right one has a different one or none
I            hide or show ignored text at the start of each line
             The place of hidden lines always shows how many they are.

Tab          choose the file for the editor, marked with ▸
e            open $EDITOR at this line, then compare again
i            what the profile ignores, how often, and limits of the search
? / F1       this help
q            quit

The lines above the status bar show the current row of the files on the
screen in the full width, with the letter or number of the file in front.

With three to nine files the left column shows the reference, with which all
files are compared, and the right column one of the others:
1 to 9       show this file on the right
r            exchange both files; the right one becomes the reference
Between the columns there is one symbol per file, as above but = for equal
and ⇅ for moved and changed; R stands for a line of the reference. U, M and
V only hide rows in which this is so for all files.

Reversed text is a change inside the line, dim text ignored by the profile.
Blue italic text stands for characters that cannot be shown: ␛ is an escape
character, ␍ a carriage return, → a tab, <FF> a byte that is not UTF-8 and
<U+202E> an invisible character. ␊ is the end of a line and only shown if it
belongs to a change, <no newline> a missing one at the end of the file.
"""


class TextArea(ScrollView, can_focus=True):
    """Scrollable lines that are laid out again for every width."""

    # The base class would scroll slowly, and only after the next key has been looked at.
    BINDINGS: ClassVar[list[BindingType]] = keys(
        {
            "up": "scroll(-1)",
            "down": "scroll(1)",
            "pageup": "page(-1)",
            "pagedown": "page(1)",
            "home": "scroll(-1_000_000_000)",
            "end": "scroll(1_000_000_000)",
        }
    )

    def __init__(self, build: Callable[[int], Lines]) -> None:
        super().__init__()
        self.build = build
        self.lines: Lines = [[Segment("one moment ...")]]
        """The text for the current width; a line of 1 MB takes some seconds."""

    def on_resize(self, _: Resize) -> None:
        self.lay_out()

    def lay_out(self) -> None:
        width = self.scrollable_content_region.width
        self.lines = self.build(max(1, width))
        self.virtual_size = Size(width, len(self.lines))
        self.refresh()

    def action_scroll(self, lines: int) -> None:
        self.scroll_to(y=self.scroll_offset.y + lines, animate=False, force=True, immediate=True)

    def action_page(self, direction: int) -> None:
        self.action_scroll(direction * max(1, self.size.height - 1))

    def render_line(self, y: int) -> Strip:
        index = self.scroll_offset.y + y
        segments = self.lines[index] if index < len(self.lines) else []
        return Strip(segments).adjust_cell_length(self.size.width)


class TextScreen(ModalScreen[None]):
    BINDINGS: ClassVar[list[BindingType]] = keys({"escape,enter,q": "dismiss"})

    def __init__(self, title: str, build: Callable[[int], Lines]) -> None:
        super().__init__()
        self.area = TextArea(build)
        self.area.border_title = title
        self.area.border_subtitle = "Up / Down to scroll, q to close"

    def compose(self) -> ComposeResult:
        yield self.area


class LineField(Input):
    """Handles Enter and Escape itself, as Textual would do so only after the following keys."""

    BINDINGS: ClassVar[list[BindingType]] = [
        # With priority for the same reason as in keys().
        replace(binding, priority=True)
        for binding in Input.BINDINGS
        if isinstance(binding, Binding) and binding.key != "enter"
    ]

    def __init__(self, placeholder: str, finish: Callable[[str | None], None]) -> None:
        super().__init__(placeholder=placeholder, select_on_focus=False)
        self.finish = finish
        """Gets the text after Enter and None after Escape."""

    def on_key(self, event: Key) -> None:
        if event.key in {"enter", "escape"}:
            event.prevent_default().stop()
            self.finish(self.value if event.key == "enter" else None)

    def on_paste(self, event: Paste) -> None:
        """Insert one line as it is shown in the comparison, without any control characters."""
        event.prevent_default().stop()
        self.replace(first_line(event.text), *self.selection)


class Header(Widget):
    """File names above their columns."""

    def __init__(self, body: "Body") -> None:
        super().__init__()
        self.body = body

    def render_line(self, y: int) -> Strip:
        # The body is narrower by its scroll bar.
        width = self.body.scrollable_content_region.width
        session = self.body.session
        segments = layout.header_segments(session.view, width, session.active, session.shown_merge)
        return Strip(segments).adjust_cell_length(self.size.width)


class CurrentRow(Widget):
    """The text at the cursor, one line per file in the full width."""

    def __init__(self, body: "Body") -> None:
        super().__init__()
        self.body = body
        self.set_height()

    def set_height(self) -> None:
        self.styles.height = len(current_files(self.body.session.view))

    def render_line(self, y: int) -> Strip:
        session, width = self.body.session, self.size.width
        lines = layout.current_row(session.view, session.position, width, self.body.shift)
        # Until the new height is in effect after a change, there can be more places than lines.
        return Strip(lines[y] if y < len(lines) else []).adjust_cell_length(width)


class StatusBar(Widget):
    """Profile, number of lines per status, hidden lines and the last message."""

    def __init__(self, session: Session) -> None:
        super().__init__()
        self.session = session
        self.decisions: Callable[[], Sequence[str]] | None = None
        """Only for a merge: returns one more line about the decisions, the longest text first."""
        self.hint = layout.HINT
        self.is_searching = False
        """Whether the search for the best alignment runs in the background."""

    def render_line(self, y: int) -> Strip:
        session = self.session
        message = session.message
        if group := session.rest_of_group_text():
            message = f"{message}   {group}" if message else f"{group}   ?: help"
        *counters, last = layout.status_texts(
            session.view,
            session.position,
            self.size.width,
            session.note,
            message,
            self.hint,
            is_searching=self.is_searching,
        )
        if self.decisions:
            counters.append(layout.best_fitting(self.decisions(), self.size.width))
        texts = [*counters, last]
        style = Style(reverse=texts[y] is not last)
        return Strip([Segment(texts[y], style)]).adjust_cell_length(self.size.width, style)


class Body(ScrollView, can_focus=True):
    """The rows of all files side by side, drawn together so that they cannot drift apart."""

    FOCUS_ON_CLICK = False
    """Otherwise a click would leave a search field open that gets no more keys."""

    # The base class has these keys as well, but would scroll without moving the cursor.
    BINDINGS: ClassVar[list[BindingType]] = keys(
        {
            "up": "app.move(-1)",
            "down": "app.move(1)",
            "pageup": "app.page(-1)",
            "pagedown": "app.page(1)",
            "home": "app.move(-1_000_000_000)",
            "end": "app.move(1_000_000_000)",
            "left": "app.shift(-1)",
            "right": "app.shift(1)",
        }
    )

    def __init__(self, session: Session) -> None:
        super().__init__()
        self.session = session
        self.shift = 0

    def on_mount(self) -> None:
        self.show()

    def on_resize(self, _: Resize) -> None:
        self.show()

    def show(self) -> None:
        """Draw what is in the session, and scroll as far as needed."""
        session = self.session
        self.virtual_size = Size(0, len(session.view.visible))
        position = session.position
        rows = min(session.in_sight.stop - position, max(1, self.size.height))
        # The next key needs to know what is on the screen, so this must not wait.
        self.scroll_to_region(
            Region(0, position, 1, max(1, rows)), animate=False, force=True, immediate=True
        )
        session.position = position
        self.refresh_all()

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        """Keep the cursor on the screen when the mouse scrolls."""
        super().watch_scroll_y(old_value, new_value)
        top = self.scroll_offset.y
        self.session.position = max(top, min(self.session.position, top + self.size.height - 1))
        self.refresh_all()

    def refresh_all(self) -> None:
        if self.size.height:
            top = self.scroll_offset.y
            self.session.on_screen = range(top, top + self.size.height)
        self.refresh()
        self.app.query_one(Header).refresh()
        current = self.app.query_one(CurrentRow)
        current.display = self.app.size.height >= ROOM_FOR_CURRENT_ROW
        # The preview of a three-way merge has one file less.
        current.set_height()
        current.refresh()
        self.app.query_one(StatusBar).refresh()

    def render_line(self, y: int) -> Strip:
        width = self.scrollable_content_region.width
        session = self.session
        position = self.scroll_offset.y + y
        if position >= len(session.view.visible):
            return Strip.blank(width)
        is_cursor = position == session.position
        segments = layout.row_segments(
            session.view,
            position,
            width,
            self.shift,
            session.is_short,
            is_cursor,
            session.shown_merge,
        )
        return Strip(segments, width)


class Driver(LinuxDriver):
    """Goes on after a key that is not UTF-8, which would end the program otherwise."""

    def run_input_thread(self) -> None:
        while not self.exit_event.is_set():
            with suppress(UnicodeDecodeError):
                super().run_input_thread()


class OddlineApp(App[None]):
    """Shows a session. Each key calls one of its methods and then draws the result."""

    TITLE = "oddline"
    HELP_TEXT = HELP
    ENABLE_COMMAND_PALETTE = False
    CSS = """
    Screen { layers: default above; }
    Header { height: 1; dock: top; }
    Body { height: 1fr; overflow-x: hidden; overflow-y: scroll; scrollbar-size-vertical: 1; }
    StatusBar { height: 3; }
    Input { display: none; height: 3; dock: bottom; layer: above; }
    TextArea {
        border: round $accent; border-title-align: left;
        overflow-x: hidden; overflow-y: scroll; scrollbar-size-vertical: 1;
    }
    """
    BINDINGS: ClassVar[list[BindingType]] = keys(
        {
            "n": "difference(True)",
            "p": "difference(False)",
            "m": "counterpart",
            "v": "moved",
            "slash": "search",
            "f": "match(1)",
            "F": "match(-1)",
            "enter": "complete",
            "U": "filter('equal')",
            "M": "filter('masked')",
            "V": "filter('moved')",
            "O": "only('HERE')",
            "D": "only('ODD')",
            **{str(number): f"file({number})" for number in range(1, MAX_FILES + 1)},
            "r": "exchange",
            "I": "short",
            "tab": "activate",
            "e": "edit",
            "i": "details",
            "question_mark,f1": "help",
            "q": "leave",
        }
    )

    def __init__(self, session: Session) -> None:
        super().__init__(driver_class=Driver)
        self.session = session
        self.body = Body(session)
        self.status_bar = StatusBar(session)
        self.search_field = LineField(
            "Search text, Enter to start, Escape to cancel", self.end_search
        )

    def compose(self) -> ComposeResult:
        yield Header(self.body)
        yield self.body
        yield CurrentRow(self.body)
        yield self.status_bar
        yield self.search_field

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Leave the keys to a text field or another screen, except for Ctrl-Q and Ctrl-C."""
        is_elsewhere = len(self.screen_stack) > 1 or isinstance(self.focused, Input)
        return action in {"quit", "help_quit"} or not is_elsewhere

    async def on_event(self, event: Event) -> None:
        """Wait until a text field has handled its input, which decides who gets the next key."""
        field = self.focused if isinstance(event, (Key, Paste)) else None
        await super().on_event(event)
        if isinstance(field, Input):
            handled = asyncio.Event()
            field.call_next(handled.set)
            await handled.wait()

    def on_load(self) -> None:
        """Prepare for signals before Textual changes the terminal."""
        for number in (signal.SIGTERM, signal.SIGQUIT):
            # Leave in the normal way, which repairs the terminal, with the usual status for this.
            asyncio.get_running_loop().add_signal_handler(number, self.exit, None, 128 + number)

    def on_mount(self) -> None:
        # A subclass may already show another screen.
        self.body.screen.set_focus(self.body)

    async def announce(self, message: str) -> None:
        """Show a message at once, because what follows can take a while."""
        self.session.message = message
        self.status_bar.refresh()
        is_drawn = asyncio.Event()
        self.status_bar.call_after_refresh(is_drawn.set)
        await is_drawn.wait()

    # --- Moving -----------------------------------------------------------------------------------

    def action_move(self, rows: int) -> None:
        self.session.go_to(self.session.position + rows)
        self.body.show()

    def action_page(self, direction: int) -> None:
        self.action_move(direction * max(1, self.body.size.height - 1))

    def action_shift(self, direction: int) -> None:
        self.body.shift = max(0, self.body.shift + direction * SHIFT)
        self.action_move(0)

    def action_difference(self, forward: bool) -> None:
        self.session.difference(forward=forward)
        self.body.show()

    def action_moved(self) -> None:
        self.session.next_moved()
        self.body.show()

    def action_counterpart(self) -> None:
        self.session.counterpart()
        self.body.show()

    # --- Search -----------------------------------------------------------------------------------

    def action_search(self) -> None:
        self.search_field.value = ""
        self.search_field.display = True
        self.screen.set_focus(self.search_field)

    def end_search(self, text: str | None) -> None:
        self.search_field.display = False
        self.screen.set_focus(self.body)
        if text is not None:
            self.session.search(text)
            self.body.show()

    def action_match(self, step: int) -> None:
        self.session.match(step)
        self.body.show()

    # --- Filters, files and other screens ---------------------------------------------------------

    def action_filter(self, status: str) -> None:
        self.session.toggle(Status(status))
        self.body.show()

    def action_only(self, name: str) -> None:
        self.session.toggle_only(Only[name])
        self.body.show()

    def action_file(self, number: int) -> None:
        self.session.choose_file(number)
        self.body.show()

    def action_exchange(self) -> None:
        self.session.exchange()
        self.body.show()

    def action_short(self) -> None:
        self.session.toggle_short()
        self.body.show()

    def action_activate(self) -> None:
        self.session.activate_other()
        self.body.show()

    async def action_leave(self) -> None:
        await self.action_quit()

    def show_text(self, title: str, text: str) -> None:
        self.push_screen(TextScreen(title, lambda width: layout.paragraphs(text, width)))

    def action_help(self) -> None:
        self.show_text("Help", self.HELP_TEXT)

    def action_details(self) -> None:
        self.show_text("This comparison", details(self.session.view))

    def action_complete(self) -> None:
        view, row = self.session.view, self.session.row
        if row is not None:
            self.push_screen(
                TextScreen("Complete lines", lambda width: layout.complete_row(view, row, width))
            )
        else:
            self.session.go_to(None, SHOW_FIRST if view.visible else "there is no line to show")
            self.body.show()

    # --- Editor -----------------------------------------------------------------------------------

    def action_edit(self) -> None:
        if place := self.session.place_to_edit():
            status = self.run_editor(*place)
            if status is not None:
                self.session.compare_again(self.session.active, place[1])
            if status:
                message = f"{self.session.message}, the editor ended with status {status}"
                self.session.go_to(None, message)
        self.body.show()

    def run_editor(self, name: str, number: int) -> int | None:
        """Open a file at a line and return the status of the editor, or say why that failed."""
        try:
            command = shlex.split(os.environ.get("EDITOR", "")) or ["vi"]
        except ValueError as error:
            self.session.go_to(None, f"$EDITOR cannot be used: {error}")
            return None
        if Path(command[0]).name in EDITORS_WITH_LINE:
            command.append(f"+{number}")
        # A path that starts like this cannot be mistaken for an option.
        command.append(name if Path(name).is_absolute() else f"./{name}")
        status = None
        with self.suspend():
            # Exceptions must not leave this block, otherwise the terminal stays suspended.
            # Ctrl-C belongs to the editor. Unlike an ignored signal, a handler is not inherited.
            before = signal.signal(signal.SIGINT, lambda *_: None)
            try:
                status = subprocess.run(command, check=False).returncode
            except OSError as error:
                self.session.go_to(None, f"{safe(command[0])}: {error.strerror}")
            finally:
                signal.signal(signal.SIGINT, before)
        return status
