"""Press real keys on a display of its own: python -m tests.gui.keys NAME DIRECTORY."""

import sys
from dataclasses import replace
from functools import partial
from pathlib import Path

from gi.repository import Gdk, Gio, GLib, Gtk

from oddline.gui.window import Command, Options, Window
from oddline.viewmodel.session import MergeSession
from tests.gui.driver import (
    application,
    compare,
    do,
    merge,
    new_window,
    settle,
    wait_for,
    widgets,
)

KEYS = {
    "next-difference": ["n"],
    "last-difference": ["p"],
    "next-moved": ["v"],
    "counterpart": ["m"],
    "find": ["Control+f", "slash"],
    "next-match": ["f", "F3"],
    "last-match": ["Shift+F", "Shift+F3"],
    "left": ["Left"],
    "right": ["Right"],
    "equal": ["Shift+U"],
    "masked": ["Shift+M"],
    "moved": ["Shift+V"],
    "only-here": ["Shift+O"],
    "only-odd": ["Shift+D"],
    "short": ["Shift+I"],
    "exchange": ["r"],
    **{f"file-{number}": [str(number)] for number in range(1, 10)},
    "details": ["i"],
    "best": ["Shift+B"],
    "next-rank": ["Shift+plus"],
    "last-rank": ["minus"],
    "merge": ["Control+m"],
    "take": ["t"],
    "keep": ["k"],
    "undecide": ["o"],
    "next-undecided": ["u"],
    "take-all": ["Shift+T"],
    "keep-rest": ["Shift+K"],
    "undo": ["z", "Control+z"],
    "redo": ["y", "Control+Shift+Z"],
    "preview": ["Shift+P"],
    "save": ["w", "Control+s"],
    "open": ["Control+o"],
    "edit-left": ["Shift+E"],
    "edit-right": ["e"],
    "again": ["F5", "Control+r"],
    "shortcuts": ["F1", "question"],
    "close": ["Control+w", "Control+q"],
}
"""What each key has to do; the same letters as in the terminal."""


LEFT_BUTTON = 0x110
SCREEN = 5000
"""More than width and height of the screen."""


class Keyboard:
    """A keyboard and a mouse of the compositor, as a remote desktop has it."""

    def __init__(self) -> None:
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        found = self._call("/org/gnome/Mutter/RemoteDesktop", "", "CreateSession", None)
        self.session = found.get_child_value(0).get_string()
        self._call(self.session, ".Session", "Start", None)
        # Without a keyboard no window is active, and it only exists after its first key.
        self._send(Gdk.KEY_Shift_L, is_pressed=True)
        self._send(Gdk.KEY_Shift_L, is_pressed=False)

    def _call(
        self, path: str, interface: str, method: str, values: GLib.Variant | None
    ) -> GLib.Variant:
        name = "org.gnome.Mutter.RemoteDesktop"
        return self.bus.call_sync(
            name, path, name + interface, method, values, None, Gio.DBusCallFlags.NONE, -1, None
        )

    def _send(self, value: int, *, is_pressed: bool) -> None:
        numbers = GLib.Variant("(ub)", (value, is_pressed))
        self._call(self.session, ".Session", "NotifyKeyboardKeysym", numbers)

    def _move(self, x: float, y: float) -> None:
        distance = GLib.Variant("(dd)", (x, y))
        self._call(self.session, ".Session", "NotifyPointerMotionRelative", distance)

    def click(self, window: Window, widget: Gtk.Widget) -> None:
        """Click with the mouse on something in a window that fills the screen."""
        settle(window)
        is_found, bounds = widget.compute_bounds(window)
        assert is_found
        released: list[int] = []

        def remember(controller: Gtk.EventControllerLegacy, _: object) -> bool:
            # The event that is handed over is not always one that Python can use.
            event = controller.get_current_event()
            if event and event.get_event_type() is Gdk.EventType.BUTTON_RELEASE:
                released.append(LEFT_BUTTON)
            return False

        pointer = Gtk.EventControllerMotion()
        widget.add_controller(pointer)
        buttons = Gtk.EventControllerLegacy(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        buttons.connect("event", remember)
        window.add_controller(buttons)
        while not pointer.contains_pointer():
            # First to the corner, since only movements can be sent. Without a mouse the first ones
            # only create it.
            self._move(-SCREEN, -SCREEN)
            settle(window)  # Otherwise both could be one movement that ends where it began.
            self._move(bounds.get_center().x, bounds.get_center().y)
            settle(window)
        for is_pressed in (True, False):
            button = GLib.Variant("(ib)", (LEFT_BUTTON, is_pressed))
            self._call(self.session, ".Session", "NotifyPointerButton", button)
        wait_for(partial(_has, released, 1))
        settle(window)
        widget.remove_controller(pointer)
        window.remove_controller(buttons)

    def press(self, window: Window, *keys: str) -> None:
        """Press keys such as n or Control+Shift+Z one after the other."""
        released: list[int] = []
        # A dialog keeps its keys for itself.
        controllers = {}
        for widget in filter(None, [window, window.get_visible_dialog()]):
            controller = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
            controller.connect("key-released", lambda _, value, *__: released.append(value))
            widget.add_controller(controller)
            controllers[widget] = controller
        wait_for(window.is_active)
        for key in keys:
            # A widget that has just got the focus only takes keys once it has been laid out.
            settle(window)
            *modifiers, name = key.split("+")
            values = [Gdk.keyval_from_name(f"{part}_L") for part in modifiers]
            values.append(Gdk.keyval_from_name(name))
            released.clear()
            for value in values:
                self._send(value, is_pressed=True)
            for value in reversed(values):
                self._send(value, is_pressed=False)
            wait_for(partial(_has, released, len(values)))
        settle(window)
        for widget, controller in controllers.items():
            widget.remove_controller(controller)


def _has(items: list[int], count: int) -> bool:
    return len(items) >= count


def written(directory: Path, *contents: str) -> list[Path]:
    paths = [directory / name for name in ("one", "two")]
    for path, content in zip(paths, contents, strict=True):
        path.write_text(content, "utf-8")
    return paths


def every_key(directory: Path) -> None:
    """Each key reaches its command, wherever the focus is."""
    done: list[str] = []

    class Recorder(Window):
        def _commands(self) -> list[Command]:
            return [
                replace(command, run=partial(done.append, command.name))
                for command in super()._commands()
            ]

    window = Recorder(application(), Options())
    window.present()
    merge(window, *written(directory, "1\n2\n", "1\n3\n"))
    keyboard = Keyboard()
    label = window.lines.get_last_child()
    assert label
    for place in (window.list, label.get_last_child(), window.save_button):
        assert place
        for name, keys in KEYS.items():
            if place is not window.list and name in {"left", "right"}:
                continue  # They move the cursor in the text there.
            for key in keys:
                for action in window.actions.values():
                    action.set_enabled(True)
                place.grab_focus()
                done.clear()
                keyboard.press(window, key)
                assert done == [name], (key, done)
    listed = {command.name for command in window.commands if command.keys}
    assert listed == {*KEYS, "complete"}


def effects(directory: Path) -> None:
    """What keys do in a merge and in the search field."""
    long = "x" * 300
    contents = f"1\n2\n3 {long}\n4\n5\n", f"1\ntwo\n3 {long}\nfour\n5\n"
    window = new_window()
    merge(window, *written(directory, *contents))
    session = window.session
    assert isinstance(session, MergeSession)
    keyboard = Keyboard()
    keyboard.press(window, "n", "t", "n", "k")
    assert [choice.value for choice in session.merge.choices] == ["taken", "kept"]
    keyboard.press(window, "Down", "Right", "Right", "Left")
    assert window.shift == 16
    # Tab leaves the list, and the decision still belongs to the row with the cursor.
    position = session.position
    keyboard.press(window, "Tab")
    focus = window.get_focus()
    assert focus
    assert not focus.is_ancestor(window.list)
    keyboard.press(window, "Shift+Tab")
    focus = window.get_focus()
    assert focus
    assert focus.is_ancestor(window.list)
    assert session.position == position
    before = session.merge
    keyboard.press(window, "Control+f", "t", "w", "o", "Return")
    assert window.entry.get_text() == "two"
    assert session.merge is before
    assert "match 1 of" in session.message
    keyboard.press(window, "Escape", "Return")
    is_complete(window)


def after_a_click(directory: Path) -> None:
    """Keys go on working after a button in the header, and after a dialog that it opened."""
    left = "".join(f"line number {number}\n" for number in range(12))
    right = "".join(f"line number {number}{' x' * (number % 3 == 0)}\n" for number in range(12))
    window = new_window()
    merge(window, *written(directory, left, right))
    window.fullscreen()
    wait_for(window.is_fullscreen)
    session = window.session
    assert isinstance(session, MergeSession)
    keyboard = Keyboard()
    next_difference = window.navigation.get_last_child()
    assert next_difference
    session.go_to(1)
    window.draw()
    keyboard.click(window, next_difference)
    assert session.position == 3
    keyboard.press(window, "Down")
    assert session.position == 4
    keyboard.press(window, "n", "n", "t")
    assert session.position == 9
    keyboard.click(window, window.save_button)
    assert window.get_visible_dialog()
    keyboard.press(window, "k", "n", "Escape")
    wait_for(lambda: window.get_visible_dialog() is None)
    assert [choice.value for choice in session.merge.choices] == ["undecided"] * 3 + ["taken"]
    keyboard.press(window, "k")
    assert session.merge.choices[-1].value == "kept"
    keyboard.press(window, "Up")
    assert session.position == 8
    for button in widgets(window.decision_bar):
        if isinstance(button, Gtk.Button) and button.get_sensitive():
            if session.is_preview:
                do(window, "preview")
            keyboard.click(window, button)
            before = session.merge
            session.go_to(3)
            window.draw()
            keyboard.press(window, "Down")
            assert session.position == 4
            keyboard.press(window, "Return")
            is_complete(window)
            assert session.merge is before
    if session.is_preview:
        do(window, "preview")
    undo = next(
        widget
        for widget in widgets(window.decision_bar)
        if isinstance(widget, Gtk.Button) and widget.get_action_name() == "win.undo"
    )
    while len(session.merge.past) > 1:
        do(window, "undo")
    session.go_to(3)
    window.draw()
    undo.grab_focus()  # As with Tab
    keyboard.press(window, "Return")
    assert not undo.get_sensitive()
    keyboard.press(window, "Down")
    assert session.position == 4
    keyboard.press(window, "n")
    assert session.position == 6
    before = session.merge
    for keys, position in (
        (["Return"], 3),
        (["Down", "Down"], 5),
        (["Up"], 2),
        (["n", "Down"], 7),
    ):
        session.go_to(3)
        window.draw()
        click_on_text(keyboard, window)
        keyboard.press(window, *keys)
        assert session.position == position, keys
        if keys == ["Return"]:
            is_complete(window)
        # Enter does not press a button that only the arrow keys have led to.
        keyboard.press(window, "Return")
        is_complete(window)
        assert session.merge is before


def click_on_text(keyboard: Keyboard, window: Window) -> None:
    line = window.lines.get_last_child()
    text = line.get_last_child() if line else None
    assert text
    keyboard.click(window, text)
    assert window.get_focus() is text


def after_a_popover(directory: Path) -> None:
    """The main menu and the list of files give the focus back when they are closed."""
    paths = written(directory, "1\n2\n3\n", "1\ntwo\n3\n")
    window = new_window()
    compare(window, *paths, paths[0])
    window.fullscreen()
    wait_for(window.is_fullscreen)
    session = window.session
    assert session
    keyboard = Keyboard()
    for kind, command in ((Gtk.MenuButton, ""), (Gtk.MenuButton, "shortcuts"), (Gtk.DropDown, "")):
        session.go_to(0)
        window.draw()
        button = next(w for w in widgets(window) if isinstance(w, kind))
        keyboard.click(window, button)
        popover = (
            button.get_popover() if isinstance(button, Gtk.MenuButton) else button.get_last_child()
        )
        assert isinstance(popover, Gtk.Popover)
        wait_for(popover.get_mapped)
        popover.popdown()
        if command:
            do(window, command)
            settle(window)
            keyboard.press(window, "Escape")
            wait_for(lambda: window.get_visible_dialog() is None)
        settle(window)
        keyboard.press(window, "Down")
        assert session.position == 1, (kind, command)
        keyboard.press(window, "Return")
        is_complete(window)


def another_file(directory: Path) -> None:
    """Choose a file from the list above the right column, and go on with the keys."""
    paths = written(directory, "1\n2\n3\n", "1\ntwo\n3\n")
    third = directory / "three"
    third.write_text("1\n2\nthree\n")
    window = new_window()
    compare(window, *paths, third)
    window.fullscreen()
    wait_for(window.is_fullscreen)
    session = window.session
    assert session
    keyboard = Keyboard()
    choice = next(w for w in widgets(window.file_bar) if isinstance(w, Gtk.DropDown))
    keyboard.click(window, choice)
    popover = choice.get_last_child()
    assert isinstance(popover, Gtk.Popover)
    wait_for(popover.get_mapped)
    popover.popdown()
    choice.set_selected(1)
    settle(window)
    assert session.view.columns == (0, 2)
    position = session.position
    keyboard.press(window, "Down")
    assert session.position == position + 1
    keyboard.press(window, "Return")
    is_complete(window)
    for widget in list(widgets(window.file_bar)):
        if isinstance(widget, Gtk.Button):
            session.go_to(0)
            widget.grab_focus()
            keyboard.press(window, "n", "Down", "Return")
            is_complete(window)


def is_complete(window: Window) -> None:
    dialog = window.get_visible_dialog()
    assert dialog
    assert dialog.get_title() == "Complete Lines"
    dialog.force_close()
    settle(window)


def find_pasted(directory: Path) -> None:
    window = new_window()
    line = "key\tvalue \x1b[31mone"
    compare(window, *written(directory, f"1\n{line}\n", "1\n2\n"))
    clipboard = window.get_clipboard()
    clipboard.set(f"{line}\nmore\n")
    keyboard = Keyboard()
    keyboard.press(window, "Control+f", "Control+v")
    wait_for(lambda: bool(window.entry.get_text()))
    keyboard.press(window, "Return")
    settle(window)
    assert "match 1 of 1" in window.message.get_text()


SCENARIOS = {
    function.__name__: function
    for function in (every_key, effects, after_a_click, another_file, after_a_popover, find_pasted)
}

if __name__ == "__main__":
    SCENARIOS[sys.argv[1]](Path(sys.argv[2]))
