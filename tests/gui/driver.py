"""Drive the window in a test, without a main loop of its own."""

import time
from collections.abc import Callable, Iterator
from functools import cache
from pathlib import Path

from gi.repository import Adw, Gdk, GLib, Graphene, Gsk, Gtk, Pango

from oddline.gui.app import create
from oddline.gui.window import Options, Window


def wait_for(condition: Callable[[], bool], seconds: float = 20) -> None:
    """Handle events until something is true."""
    context = GLib.MainContext.default()
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "the window did not change as expected"
        if not context.iteration(may_block=False):
            time.sleep(0.002)


def settle(window: Window) -> None:
    """Wait until everything is laid out and drawn, or the window is gone."""
    clock = window.get_frame_clock()
    assert clock is not None
    start = clock.get_frame_counter()
    window.queue_draw()

    def is_drawn() -> bool:
        window.queue_draw()
        return clock.get_frame_counter() >= start + 3 or not window.get_mapped()

    wait_for(is_drawn)


@cache
def application() -> Adw.Application:
    """Return the only application of this process; it opens a first window without files."""
    result = create(Options(), lambda _: None)
    result.register(None)
    result.hold()
    result.activate()
    settings = Gtk.Settings.get_default()
    assert settings
    # Pictures of dialogs would be taken while they are still half transparent.
    settings.set_property("gtk-enable-animations", False)
    return result


def new_window(options: Options | None = None) -> Window:
    window = Window(application(), options or Options())
    window.present()
    wait_for(window.get_mapped)
    return window


def close(window: Window) -> None:
    window.destroy()
    wait_for(lambda: not window.get_mapped())


def shows(window: Window, name: str) -> Callable[[], bool]:
    return lambda: window.stack.get_visible_child_name() == name


def compare(window: Window, *paths: Path, reference: int = 0) -> None:
    window.open_files([str(path) for path in paths], reference)
    wait_for(shows(window, "comparison"))
    settle(window)


def merge(window: Window, *paths: Path) -> None:
    """Merge a target and a source, or a base, a target and a source."""
    *base, target, source = map(str, paths)
    window.open_merge(target, source, base[0] if base else None, None)
    wait_for(shows(window, "comparison"))
    settle(window)


def do(window: Window, *actions: str) -> None:
    for action in actions:
        assert window.actions[action].get_enabled(), action
        window.actions[action].activate(None)


def dialog(window: Window) -> Adw.Dialog:
    found = window.get_visible_dialog()
    assert found is not None
    return found


def body(window: Window) -> str:
    """Return the text of a message without its markup."""
    alert = dialog(window)
    assert isinstance(alert, Adw.AlertDialog)
    assert alert.get_body_use_markup()
    return Pango.parse_markup(alert.get_body(), -1, "\0")[2]


def answer(window: Window, response: str) -> None:
    alert = dialog(window)
    assert isinstance(alert, Adw.AlertDialog)
    alert.emit("response", response)
    alert.force_close()
    settle(window)


def widgets(root: Gtk.Widget) -> Iterator[Gtk.Widget]:
    """Yield a widget and everything in it that is visible."""
    yield root
    child = root.get_first_child()
    while child:
        if child.get_visible():
            yield from widgets(child)
        child = child.get_next_sibling()


def texts(root: Gtk.Widget) -> list[str]:
    return [widget.get_text() for widget in widgets(root) if isinstance(widget, Gtk.Label)]


def screenshot(window: Window, path: Path) -> None:
    settle(window)
    width, height = window.get_width(), window.get_height()
    paintable = Gtk.WidgetPaintable.new(window)
    nodes: list[Gsk.RenderNode] = []

    def is_drawn() -> bool:
        snapshot = Gtk.Snapshot()
        paintable.snapshot(snapshot, width, height)
        nodes.extend(filter(None, [snapshot.to_node()]))
        return bool(nodes)

    wait_for(is_drawn)
    renderer = window.get_renderer()
    assert renderer is not None
    area = Graphene.Rect().init(0, 0, width, height)
    texture: Gdk.Texture = renderer.render_texture(nodes[0], area)
    texture.save_to_png(str(path))
