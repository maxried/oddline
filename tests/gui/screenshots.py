"""Write pictures of window and terminal as a tar archive to standard output: ./dev screenshots."""

import sys
import tarfile
from pathlib import Path

from gi.repository import Adw

from oddline.gui.window import Window
from tests.corpus_files import config_triples, log
from tests.gui.driver import close, compare, dialog, do, merge, new_window, screenshot, settle
from tests.gui.terminal_pictures import terminal_pictures

SCHEMES = {
    "light": Adw.ColorScheme.FORCE_LIGHT,
    "dark": Adw.ColorScheme.FORCE_DARK,
}


def written(directory: Path, contents: dict[str, bytes]) -> list[Path]:
    paths = [directory / name for name in contents]
    for path, content in zip(paths, contents.values(), strict=True):
        path.write_bytes(content)
    return paths


def pictures(directory: Path, scheme: str) -> None:
    def take(window: Window, name: str) -> None:
        settle(window)
        screenshot(window, directory / f"{name}-{scheme}.png")

    Adw.StyleManager.get_default().set_color_scheme(SCHEMES[scheme])
    start = new_window()
    take(start, "start")
    close(start)

    logs = ("baseline-1", "baseline-2", "baseline-3", "machine-type")
    paths = written(directory, {f"{name}.log": log(name) for name in logs})
    window = new_window()
    compare(window, paths[0], paths[3])
    do(window, "equal", "masked", *["next-difference"] * 9)
    take(window, "compare")
    compare(window, *paths)
    do(window, "file-4", "only-here", "next-difference")
    take(window, "one-boot-of-four")
    do(window, "shortcuts")
    take(window, "shortcuts")
    dialog(window).force_close()
    close(window)

    base, target, source = config_triples()["openssh"]
    config = {"base": base, "sshd_config": target, "sshd_config.dpkg-dist": source}
    window = new_window()
    files = written(directory, config)
    window.start_merge([str(path) for path in files[1:]])
    take(window, "merge-dialog")
    dialog(window).force_close()
    merge(window, *files)
    do(window, "next-undecided")
    take(window, "merge")
    window.set_default_size(460, 800)
    take(window, "narrow")
    window.set_default_size(1200, 800)
    do(window, "keep", "save")
    take(window, "save")
    dialog(window).force_close()
    window.destroy()


def main() -> None:
    # The names of the files are visible, and the same state has to give the same pictures.
    directory = Path("/tmp/example")
    directory.mkdir()
    for scheme in SCHEMES:
        pictures(directory, scheme)
    terminal_pictures(directory)
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as archive:
        for path in sorted(directory.glob("*.png")):
            archive.add(path, path.name)


if __name__ == "__main__":
    main()
