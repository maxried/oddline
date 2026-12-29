"""Start the window."""

import os
import subprocess
from collections.abc import Callable
from importlib.resources import files
from pathlib import Path

from gi.repository import Adw, Gdk, Gio, Gtk

from oddline.engine.errors import InputError
from oddline.gui.window import Options, Window, program

APPLICATION_ID = "io.github.oddline.Oddline"


def create(options: Options, start: Callable[[Window], None]) -> Adw.Application:
    """Return the application; start gets the first window."""
    if not Gdk.Display.get_default():
        raise InputError("the window needs a graphical session; use oddline in the terminal")
    # Each call has its own files, so there is no reason to hand them to a running program.
    application = Adw.Application(
        application_id=APPLICATION_ID, flags=Gio.ApplicationFlags.NON_UNIQUE
    )

    def activate(_: Adw.Application) -> None:
        style = Gtk.CssProvider()
        style.load_from_string(files("oddline.gui").joinpath("style.css").read_text("utf-8"))
        display = Gdk.Display.get_default()
        if display:
            icons = str(files("oddline.gui").joinpath("share"))
            Gtk.IconTheme.get_for_display(display).add_search_path(icons)
            Gtk.StyleContext.add_provider_for_display(
                display, style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
        window = Window(application, options)
        window.present()
        start(window)

    application.connect("activate", activate)
    return application


def install() -> list[Path]:
    """Copy desktop file and icons to where GNOME looks for those of this user."""
    share = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    result = []
    try:
        for name, target in (
            (f"{APPLICATION_ID}.desktop", "applications"),
            (f"{APPLICATION_ID}.svg", "icons/hicolor/scalable/apps"),
            (f"{APPLICATION_ID}-symbolic.svg", "icons/hicolor/symbolic/apps"),
        ):
            text = files("oddline.gui").joinpath("share", name).read_text("utf-8")
            if target == "applications":
                # The program is often in a directory that the desktop does not search.
                text = text.replace("Exec=oddline", f"Exec={_quoted(program())}")
            path = share / target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, "utf-8")
            result.append(path)
    except OSError as error:
        raise InputError(f"{error.filename}: {error.strerror}") from error
    update = "update-desktop-database", str(share / "applications")
    try:
        subprocess.run(update, check=True)
    except (OSError, subprocess.CalledProcessError) as error:
        # "Open With" only knows the programs in the list that this writes.
        raise InputError(f"installed, but 'Open With' will not offer oddline: {error}") from error
    return result


def _quoted(text: str) -> str:
    """Quote an argument of Exec as the specification of desktop files says."""
    for char in '\\"`$':
        text = text.replace(char, "\\" + char)
    # The value is a string of its own, in which a backslash and a percent sign are doubled.
    return '"' + text.replace("\\", "\\\\").replace("%", "%%") + '"'
