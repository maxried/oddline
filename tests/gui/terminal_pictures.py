"""Draw what the terminal version shows in a real terminal, for the guide."""

import os
import re
from collections.abc import Sequence
from pathlib import Path

import cairo  # type: ignore[import-not-found]  # Only the Python of the system has it.
from gi.repository import Pango, PangoCairo
from rich.cells import cell_len
from rich.color import Color, blend_rgb
from rich.color_triplet import ColorTriplet
from rich.console import Console
from rich.segment import Segment
from rich.style import Style
from rich.text import Text

from tests.corpus_files import config_triples, log
from tests.terminal import Terminal, oddline

GUIDE = Path(__file__).parents[2] / "docs" / "guide.md"
WIDTH = 110
CELL = (10, 20)
FONT = "Adwaita Mono 16px"
TEXT, BACKGROUND = Color.parse("#e0e0e0"), Color.parse("#121212")
SERVERS = (
    "server {\n  listen 80;\n}\nserver {\n  listen 443;\n}\n",
    "server {\n  listen 80;\n}\nserver {\n  listen 8080;\n}\nserver {\n  listen 443;\n}\n",
)
SESSIONS = (
    "2026-03-02 08:00:01 start of version 1.8\n"
    "2026-03-02 08:00:02 session 4711 opened for anna\n"
    "2026-03-02 08:00:09 cache has 512 MB\n",
    "2026-03-09 07:59:58 start of version 1.9\n"
    "2026-03-09 08:00:01 session 5290 opened for anna\n"
    "2026-03-09 08:00:05 cache has 512 MB\n",
)


def _draw(lines: Sequence[str], path: Path) -> None:
    width, height = CELL
    surface = cairo.ImageSurface(cairo.Format.RGB24, WIDTH * width, len(lines) * height)
    context = cairo.Context(surface)
    layout = PangoCairo.create_layout(context)

    def fill(color: ColorTriplet) -> None:
        red, green, blue = color
        context.set_source_rgb(red / 255, green / 255, blue / 255)

    def cell(char: str, column: int, row: int, segment: Segment) -> None:
        style = segment.style or Style()
        color, behind = (
            (default if found is None or found.is_default else found).get_truecolor()
            for found, default in ((style.color, TEXT), (style.bgcolor, BACKGROUND))
        )
        if style.reverse:
            color, behind = behind, color
        if style.dim:
            color = blend_rgb(color, behind, 0.4)
        fill(behind)
        context.rectangle(column * width, row * height, cell_len(char) * width, height)
        context.fill()
        font = Pango.FontDescription.from_string(FONT)
        font.set_weight(Pango.Weight.BOLD if style.bold else Pango.Weight.NORMAL)
        font.set_style(Pango.Style.ITALIC if style.italic else Pango.Style.NORMAL)
        layout.set_font_description(font)
        layout.set_text(char, -1)
        fill(color)
        context.move_to(column * width, row * height)
        PangoCairo.show_layout(context, layout)

    fill(BACKGROUND.get_truecolor())
    context.paint()
    console = Console(width=WIDTH, color_system="truecolor")
    for row, line in enumerate(lines):
        column = 0
        for segment in Text.from_ansi(line, end="").render(console):
            for char in segment.text:
                cell(char, column, row, segment)
                column += cell_len(char)
    surface.write_to_png(str(path))


def terminal_pictures(directory: Path) -> None:
    """Press keys in the terminal version, and write a picture of each screen."""
    os.environ["COLORTERM"] = "truecolor"
    files = {"before.log": log("baseline-1"), "after.log": log("ram")}
    for number, name in enumerate(("baseline-1", "baseline-2", "baseline-3", "ram"), 1):
        files[f"boot-{number}.log"] = log(name)
    names = ("base", "sshd_config", "sshd_config.dpkg-dist")
    files |= zip(names, config_triples()["openssh"], strict=True)
    files |= {f"nginx-{number}": text.encode() for number, text in enumerate(SERVERS, 1)}
    files |= {f"app-{number}.log": text.encode() for number, text in enumerate(SESSIONS, 1)}
    for name, content in files.items():
        (directory / name).write_bytes(content)
    profile = re.search(r"```toml\n(.*?)```", GUIDE.read_text("utf-8"), re.DOTALL)
    assert profile
    profiles = Path.home() / ".config" / "oddline" / "profiles"
    profiles.mkdir(parents=True)
    (profiles / "app.toml").write_text(profile[1], "utf-8")

    merge = ("merge", "--base", *names)
    boots = [f"boot-{number}.log" for number in range(1, 5)]
    for name, height, arguments, keys in (
        ("compare", 24, ("before.log", "after.log"), ""),
        ("changes", 24, ("before.log", "after.log"), "I U M n n"),
        ("same", 10, boots[:2], "U M V"),
        ("ignored", 32, ("before.log", "after.log"), "i"),
        ("one-boot", 24, boots, "4 I O n"),
        ("merge", 38, merge, "u"),
        ("save", 13, merge, "u k u k w"),
        ("ranking", 17, ("--rank", "3", "nginx-1", "nginx-2"), ""),
        ("profile", 12, ("app-1.log", "app-2.log"), ""),
    ):
        with Terminal(f"cd {directory}; {oddline(*arguments)}", WIDTH, height) as terminal:
            terminal.wait_for_text("rank 1 of" if name == "ranking" else "row 1 of")
            for key in keys.split():
                terminal.press(key)
            terminal.wait_for_calm(lambda _: True)
            lines = terminal.tmux("capture-pane", "-p", "-e").split("\n")[:-1]
        _draw(lines, directory / f"terminal-{name}.png")
