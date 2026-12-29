"""Command line entry point."""

import argparse
import os
import signal
import sys
from collections.abc import Callable, Iterable, Sequence
from contextlib import suppress
from select import poll
from threading import Thread
from typing import TYPE_CHECKING, NoReturn, TextIO

from oddline import __version__
from oddline.engine.diff import aligned, rank
from oddline.engine.errors import InputError
from oddline.engine.load import (
    about_base,
    bases_for,
    comparing,
    merging,
    new_versions,
    places_of,
)
from oddline.engine.model import Comparison
from oddline.engine.optimal import Limits
from oddline.engine.profiles import AUTO
from oddline.engine.read import STDIN, Source
from oddline.engine.report import to_json
from oddline.viewmodel.session import CompareSession, MergeSession
from oddline.viewmodel.table import Table
from oddline.viewmodel.text import safe
from oddline.viewmodel.view import View

if TYPE_CHECKING:
    from oddline.gui.window import Window
    from oddline.tui.app import OddlineApp

EXIT_SAME, EXIT_DIFFERENT, EXIT_ERROR = 0, 1, 2


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        """Report a usage error like every other error, with control characters spelled out."""
        raise InputError(f"{message}; see '{self.prog} --help'")

    def _print_message(self, message: str, file: object = None) -> None:
        """Print the help or the version. The original ignores that this can fail."""
        _print_result(message)


def _up_to(most: int) -> Callable[[str], int]:
    """Return a function that reads a number from 1 on."""

    def number(text: str) -> int:
        if text.isascii() and text.isdecimal() and len(text) < 10 and 1 <= int(text) <= most:
            return int(text)
        raise argparse.ArgumentTypeError(f"{text} is not a whole number from 1 to {most}")

    return number


def _add_common(parser: argparse.ArgumentParser, count: str = "+") -> None:
    parser.add_argument(
        "--profile",
        default=AUTO,
        metavar="NAME",
        help="what to ignore in each line: none, dmesg, journal, one of your own in "
        "~/.config/oddline/profiles, or auto (default) to pick one that fits all files",
    )
    parser.add_argument(
        "--reference",
        metavar="FILE",
        help="the one of the files that all others are compared with, by default the first",
    )
    optimal = parser.add_argument_group(
        "best alignment",
        "For small files: search for the alignment of all files with the highest value. Two equal "
        "lines count 1000, two similar ones less, for every two files. Moved lines do not count; "
        "they are searched among the other lines afterwards.",
    )
    optimal.add_argument("--optimal", action="store_true", help="search for the best alignment")
    optimal.add_argument(
        "--rank",
        type=_up_to(1000),
        metavar="K",
        help="search for the K best alignments, up to 1000; includes --optimal",
    )
    optimal.add_argument(
        "--time-limit",
        type=_up_to(1_000_000),
        default=60,
        metavar="SECONDS",
        help="then stop and show the best one so far (default 60)",
    )
    optimal.add_argument(
        "--memory-limit",
        type=_up_to(1_000_000),
        default=1000,
        metavar="MB",
        help="the same for the memory of the search (default 1000)",
    )
    # Only the window can do without files, and it reads none from stdin.
    stdin = "" if count == "*" else ", - for stdin"
    parser.add_argument(
        "files", nargs=count, metavar="FILE", help=f"2 to 9 files to compare{stdin}"
    )


def _view_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="oddline",
        description="Compare kernel logs and config files line by line in the terminal.",
        epilog="'oddline diff --json FILE FILE' prints the comparison as JSON. 'oddline merge FILE "
        "[FILE]' takes over differences into the first file. 'oddline gui [FILE ...]' opens a "
        "window. Each has its own --help. Write ./diff, ./merge or ./gui to compare a file with "
        "such a name.",
    )
    parser.add_argument("--version", action="version", version=f"oddline {__version__}")
    _add_common(parser)
    return parser


def _write(stream: TextIO, text: str) -> None:
    try:
        stream.flush()
        # The stream object depends on the environment: it can use another encoding, and without a
        # buffer it does not tell that only a part has been written.
        rest = memoryview(text.encode())
        while rest:
            rest = rest[os.write(stream.fileno(), rest) :]
    except OSError:
        # Python writes the rest at exit, which would fail again and change the exit status.
        os.dup2(os.open(os.devnull, os.O_WRONLY), stream.fileno())
        raise


def _print_result(text: str) -> None:
    # Python has no stream object if the standard output is closed.
    if sys.stdout is None:
        raise InputError("standard output is closed")
    try:
        _write(sys.stdout, text)
    except BrokenPipeError:
        raise
    except OSError as error:
        raise InputError(f"cannot write the result: {error.strerror}") from error


def _print_error(message: str) -> None:
    if sys.stderr is not None:
        with suppress(OSError):
            _write(sys.stderr, f"oddline: {safe(message)}\n")


def _diff_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="oddline diff",
        description="Print a comparison as JSON. "
        "Exit status: 0 no differences, 1 differences, 2 error.",
    )
    parser.add_argument("--json", action="store_true", required=True, help="output format")
    _add_common(parser)
    return parser


def _reference(options: argparse.Namespace) -> int:
    names: list[str] = options.files
    wanted: str | None = options.reference
    if wanted is None:
        return 0
    if wanted not in names:
        raise InputError(f"{wanted}: the reference has to be one of the files to compare")
    return names.index(wanted)


def _count(options: argparse.Namespace) -> int:
    """Return how many of the best alignments are wanted, 0 without a search."""
    count: int | None = options.rank
    return count or int(options.optimal)


def _limits(options: argparse.Namespace) -> Limits:
    return Limits(options.time_limit, options.memory_limit)


def _diff(load: Callable[[int], Comparison], reference: int, count: int, limits: Limits) -> int:
    comparison = load(reference)
    if count:
        comparison = aligned(comparison, rank(comparison, count, limits), 0)
    _print_result(to_json(comparison))
    return EXIT_DIFFERENT if comparison.is_different() else EXIT_SAME


def _use_terminal() -> None:
    """Make sure that there is a screen, and that keys come from it and not from a piped file."""
    if not all(stream and stream.isatty() for stream in (sys.stdout, sys.stderr)):
        raise InputError("the view needs a terminal; use 'oddline diff --json' for a file or pipe")
    if sys.stdin is None:
        raise InputError("standard input is closed, so no keys can be read")
    if not sys.stdin.isatty():
        try:
            terminal = os.open("/dev/tty", os.O_RDWR)
        except OSError as error:
            raise InputError(f"cannot read keys from the terminal: {error.strerror}") from error
        os.dup2(terminal, 0)
        os.close(terminal)


def _show(app: "OddlineApp") -> int:
    app.run()
    # Textual returns 1 after an error of its own, which would mean "different" here.
    return EXIT_ERROR if app.return_code == 1 else app.return_code or EXIT_SAME


def _end_with_the_terminal() -> None:
    """End the view when the terminal is closed, also while it reads the files.

    Without a terminal Textual would wait for it forever. The system may only tell the first process
    of the terminal, which can be a script that ignores it and stays. So a thread looks as well.
    """
    signal.signal(signal.SIGHUP, signal.SIG_DFL)
    if sys.stdout and sys.stdout.isatty():
        # Not /dev/tty, which does not exist after "su USER -c" or "setsid".
        terminal = os.dup(sys.stdout.fileno())
        Thread(target=_end_after, args=(terminal,), daemon=True).start()


def _end_after(terminal: int) -> None:
    end = poll()
    end.register(terminal, 0)  # The end is reported in any case, and here nothing else.
    while not end.poll(1000):
        pass
    os.kill(os.getpid(), signal.SIGHUP)


def _view(load: Callable[[int], Comparison], reference: int, count: int, limits: Limits) -> int:
    # Only the interactive view needs Textual, which takes a moment to import.
    from oddline.tui.ranking import CompareApp  # noqa: PLC0415

    _use_terminal()
    columns = (reference, 1 if reference == 0 else 0)
    view = View(Table.of(load(reference)), columns=columns)
    return _show(CompareApp(CompareSession(view, load, count, limits)))


def _merge_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="oddline merge",
        description="Take over differences from SOURCE into TARGET, one by one, in the terminal. "
        "Only TARGET is ever changed. Exit status: 0, or 2 after an error.",
    )
    parser.add_argument(
        "--base",
        metavar="BASE",
        help="the version that both files come from; what only one side changed since then is "
        "decided already. Without it, versions found on this computer are proposed",
    )
    parser.add_argument("target", metavar="TARGET", help="file to change")
    parser.add_argument(
        "source",
        nargs="?",
        metavar="SOURCE",
        help="where the differences come from; without it TARGET.dpkg-dist or TARGET.ucf-dist is "
        "proposed. One file can be - for stdin",
    )
    return parser


def _gui_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="oddline gui",
        description="Compare or merge files in a window for GNOME.",
        epilog="Needs GTK 4 and libadwaita with their Python bindings, see the README.",
    )
    _add_common(parser, "*")
    parser.add_argument(
        "--merge",
        action="store_true",
        help="take over differences from the second file into the first one",
    )
    parser.add_argument("--base", metavar="BASE", help="with --merge: the version both come from")
    parser.add_argument(
        "--install",
        action="store_true",
        help="add oddline to the applications of this user, also to 'Open With' for text files",
    )
    return parser


def _gui(options: argparse.Namespace) -> int:
    if os.geteuid() == 0:
        raise InputError("the window does not run as root; use 'oddline merge' in the terminal")
    names: list[str] = options.files
    base: str | None = options.base
    if options.merge and not (2 if base else 1) <= len(names) <= 2:
        raise InputError("--merge needs a target and a source; without --base a target is enough")
    if base and not options.merge:
        raise InputError("--base is only used together with --merge")
    if STDIN in [*names, base]:
        raise InputError("the window cannot read from standard input")
    try:
        from oddline.gui.app import create, install  # noqa: PLC0415
        from oddline.gui.window import Options  # noqa: PLC0415
    except (ImportError, ValueError) as error:
        raise InputError(
            f"the window needs GTK 4 and libadwaita 1.7, see the README: {error}"
        ) from error
    if options.install:
        for path in install():
            _print_result(f"{safe(str(path))}\n")
        return EXIT_SAME
    reference = _reference(options)

    def start(window: "Window") -> None:
        if base:
            window.open_merge(names[0], names[1], base, None)
        elif options.merge:
            window.start_merge(names)
        else:
            window.open_files(names, reference)

    status = create(Options(options.profile, _count(options), _limits(options)), start).run([])
    return EXIT_ERROR if status else EXIT_SAME


def _ask(question: str, *, default: bool) -> bool:
    # After a piped file the stream object has seen the end, but the terminal has not.
    _print_result(f"{question} [{'Y/n' if default else 'y/N'}] ")
    answer = b""
    while not answer.endswith(b"\n"):
        part = os.read(0, 1000)
        if not part:
            return False
        answer += part
    text = answer.strip().lower()
    return text in {b"y", b"yes"} or (default and not text)


def _proposed_source(places: Iterable[str]) -> str:
    """Ask for each new version of the package next to the target whether to use it."""
    found = new_versions(places)
    if not found:
        raise InputError("there is no .dpkg-dist or .ucf-dist next to the target; name a SOURCE")
    _use_terminal()
    for name in found:
        if _ask(f"Use {safe(name)} as the source?", default=True):
            return name
    raise InputError("no source chosen")


def _proposed_base(places: Iterable[str], other: bytes) -> Source | None:
    """Ask for each earlier version found on this computer whether to use it as the base."""
    bases, problems = bases_for(places)
    for problem in problems:
        _print_result(f"Not searched for a base: {safe(problem)}\n")
    for candidate, base in bases:
        _print_result(f"Found {safe(candidate.origin)}.\n{about_base(candidate, base, other)}\n")
        if _ask("Use it as the base, the version that both files come from?", default=False):
            return base
    if problems and not _ask("Continue without a base?", default=True):
        raise InputError("no base chosen")
    return None


def _merge(target: str, source_name: str | None, base_name: str | None) -> int:
    from oddline.tui.merge import MergeApp  # noqa: PLC0415

    if [target, source_name, base_name].count(STDIN) > 1:
        raise InputError("only one file can be read from standard input")
    places = places_of(target)
    if source_name is None:
        source_name = _proposed_source(places)
    load = merging(target, source_name, base_name, {})
    _use_terminal()
    found = None if base_name else _proposed_base(places, load(None)[1].files[-1].content)
    return _show(MergeApp(MergeSession(lambda: load(found))))


COMMANDS = {"diff": "diff", "merge": "merge", "gui": "gui", "--gui": "gui"}


def _run(words: Sequence[str]) -> int:
    command = COMMANDS.get(words[0], "") if words else ""
    parsers = {"diff": _diff_parser, "merge": _merge_parser, "gui": _gui_parser, "": _view_parser}
    try:
        options = parsers[command]().parse_args(words[1:] if command else words)
    except SystemExit:
        return EXIT_SAME  # after printing the help or the version
    if command in {"", "merge"}:
        _end_with_the_terminal()
    if command == "merge":
        return _merge(options.target, options.source, options.base)
    if command == "gui":
        return _gui(options)
    reference = _reference(options)
    load = comparing(options.files, options.profile, {}, is_search=_count(options) > 0)
    run = _diff if command == "diff" else _view
    return run(load, reference, _count(options), _limits(options))


def main(arguments: Sequence[str] | None = None) -> int:
    try:
        return _run(list(sys.argv[1:] if arguments is None else arguments))
    except InputError as error:
        _print_error(str(error))
    except MemoryError:
        _print_error("not enough memory")
    except BrokenPipeError:
        pass  # The reader, for example head, needs no more.
    except KeyboardInterrupt:
        pass  # The user knows why it ended.
    return EXIT_ERROR
