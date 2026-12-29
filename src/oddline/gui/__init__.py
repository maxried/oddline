"""The window for GNOME. Nothing outside of this package needs GTK."""

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw  # noqa: E402

if Adw.MINOR_VERSION < 7:
    raise ImportError(f"libadwaita 1.7 or later, not 1.{Adw.MINOR_VERSION}")
