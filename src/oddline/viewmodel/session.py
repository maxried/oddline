"""What the keys and buttons do, without knowing how anything is drawn.

The terminal and the window call these methods and then draw what is in the session, so both do the
same. A session never asks the user anything.
"""

import gc
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from oddline.engine import save
from oddline.engine.diff import aligned, compare
from oddline.engine.errors import InputError
from oddline.engine.merge import Choice
from oddline.engine.model import Comparison, Status
from oddline.engine.optimal import Limits, Ranking
from oddline.engine.profiles import FOR_MERGE
from oddline.engine.read import STDIN, is_special, source
from oddline.engine.save import Target, read_target
from oddline.engine.worker import Worker
from oddline.viewmodel.merge import Merge
from oddline.viewmodel.ranking import better, end_of_ranking
from oddline.viewmodel.table import Table
from oddline.viewmodel.text import safe
from oddline.viewmodel.view import HiddenRows, Only, View

SHOW_FIRST = "hidden lines have to be shown first, see ? for the keys"


class Session:
    """One comparison on the screen; load reads the files again and compares them."""

    def __init__(self, view: View, load: Callable[[int], Comparison]) -> None:
        self.view = view
        self.load = load
        self.position = 0
        """The row with the cursor."""
        self.in_sight = range(1)
        """The rows that should be visible, from the cursor on as many as possible."""
        self.on_screen = range(len(view.visible))
        """Only the user interface knows these rows, and not before it has been drawn."""
        self.active = view.columns[0]
        """The file that the editor opens."""
        self.is_short = False
        """Whether ignored text at the start of each line is left out."""
        self.message = ""
        """Goes away with the next action."""
        self.note = ""
        """Stays until it is not true any more."""
        self.searched = ""
        self.matches: tuple[int, ...] = ()
        """The rows with the text that was searched last."""
        self.last_match: tuple[View, int, int] | None = None
        """Where the cursor went and to which match. Several can be in one run of hidden rows."""
        # What lasts is hidden from the garbage collector, which would delay a key press for it.
        gc.freeze()

    @property
    def shown_merge(self) -> Merge | None:
        """The decisions that are on the screen, if any."""
        return None

    # --- Moving -----------------------------------------------------------------------------------

    def go_to(self, position: int | None, otherwise: str = "", whole_group: bool = False) -> None:
        """Move the cursor, or say why that is not possible."""
        self.message = otherwise if position is None else ""
        wanted = self.position if position is None else position
        self.position = max(0, min(wanted, len(self.view.visible) - 1))
        group = self.view.difference_at(self.position) if whole_group else None
        self.in_sight = range(self.position, group.stop if group else self.position + 1)

    def go_to_row(self, index: int, message: str) -> None:
        """Move the cursor to a row; if a filter hides it, to the place where it is hidden."""
        position = self.view.position_of(index)
        self.go_to(position, whole_group=True)
        is_hidden = isinstance(self.view.visible[position], HiddenRows)
        self.message = message + (" (hidden by a filter)" if is_hidden else "")

    def rest_of_group(self) -> tuple[range, range]:
        """Return the rows above and below the screen that belong to the group at the cursor."""
        group, seen = self.view.difference_at(self.position) or range(0), self.on_screen
        return (
            range(group.start, min(group.stop, seen.start)),
            range(max(group.start, seen.stop), group.stop),
        )

    def rest_of_group_text(self) -> str:
        above, below = self.rest_of_group()
        parts = [f"{len(above)} above (p)"] if above else []
        parts += [f"{len(below)} below (n)"] if below else []
        return f"more rows of this group: {', '.join(parts)}" if parts else ""

    def difference(self, *, forward: bool) -> None:
        if not forward:
            target, otherwise = self.view.previous_difference(self.position), "no difference above"
        elif below := self.rest_of_group()[1]:
            target, otherwise = below.start, ""
        else:
            target = self.view.next_difference(self.position)
            is_last = self.view.difference_at(self.position)
            otherwise = "this is the last group" if is_last else "no difference below"
        if target is None and self.view.hides_difference(self.position, forward):
            otherwise += ", others are hidden"
        self.go_to(target, otherwise, whole_group=True)

    def next_moved(self) -> None:
        hidden = ", but some are hidden" if self.view.hides_moved() else ""
        before = self.position
        target = self.view.next_moved(before)
        self.go_to(target, f"no moved line to show{hidden}", whole_group=True)
        if target is not None and target <= before:
            self.message = f"first moved line again{hidden}"

    @property
    def row(self) -> int | None:
        """The row at the cursor in the list of all rows, None if there is none or it is hidden."""
        item = self.view.visible[self.position] if self.view.visible else None
        return item if isinstance(item, int) else None

    @property
    def nearest_row(self) -> int:
        """The row at the cursor, or the first one that is hidden there."""
        return self.view.row_at(self.position) if self.view.visible else 0

    def counterpart(self) -> None:
        if self.row is None:
            self.go_to(None, SHOW_FIRST if self.view.visible else "there is no line to show")
        elif (index := self.view.table.counterpart(self.row)) is None:
            self.go_to(None, "this line has not moved")
        else:
            self.go_to_row(index, "other place of the moved line")

    # --- Search -----------------------------------------------------------------------------------

    def search(self, text: str) -> None:
        self.searched = text
        self.matches = self.view.table.search(text)
        self.match(0)

    def match(self, step: int) -> None:
        """Go to the next (1) or previous (-1) match, or to the first one from here on (0)."""
        if not self.matches or not self.searched:
            self.go_to(None, "not found" if self.searched else "no text to search for")
            return
        last = self.last_match
        if step and last and last[0] is self.view and last[1] == self.position:
            number = last[2] + step
        else:
            is_hidden = isinstance(self.view.visible[self.position], HiddenRows)
            start = self.nearest_row + (step > 0 and not is_hidden)
            number = bisect_left(self.matches, start) - (step < 0)
        number %= len(self.matches)
        self.go_to_row(self.matches[number], f"match {number + 1} of {len(self.matches)}")
        self.last_match = self.view, self.position, number

    # --- What is shown ----------------------------------------------------------------------------

    def toggle(self, status: Status) -> None:
        self.change_view(self.view.with_toggled(status))

    def toggle_only(self, only: Only) -> None:
        self.change_view(self.view.with_only(only))

    def change_view(self, view: View) -> None:
        """Show the same table in another way and stay at the same row."""
        index = self.nearest_row
        self.view = view
        self.keep_active()
        self.go_to(view.position_of(index))

    def keep_active(self) -> None:
        """The active file is always one that is shown."""
        if self.active not in self.view.columns:
            self.active = self.view.columns[0]

    def choose_file(self, number: int) -> None:
        """Show another file on the right, counted from 1."""
        files, (left, _) = len(self.view.comparison.files), self.view.columns
        if number > files:
            self.go_to(None, f"there are only {files} files")
        elif number - 1 == left:
            self.go_to(None, "this file is already on the left; r exchanges both")
        else:
            self.change_view(replace(self.view, columns=(left, number - 1)))

    def exchange(self) -> None:
        """Compare again with the file on the right as the reference."""
        left, right = self.view.columns
        line = self.view.table.nearest_line(self.nearest_row, right)
        self.compare_again(right, line, (right, left))

    def toggle_short(self) -> None:
        self.is_short = not self.is_short
        self.go_to(self.position)

    def activate_other(self) -> None:
        left, right = self.view.columns
        self.active = right if self.active == left else left
        self.go_to(self.position)

    # --- New content ------------------------------------------------------------------------------

    def can_read_again(self) -> bool:
        """Tell whether nothing is lost if the files are read again, or say why not."""
        return True

    def place_to_edit(self) -> tuple[str, int] | None:
        """Return name and line for the editor, or say why there is nothing to edit."""
        name = self.view.comparison.files[self.active].name
        if name == STDIN or is_special(name):
            self.go_to(None, "only regular files can be edited, not standard input or a pipe")
            return None
        return name, self.view.table.nearest_line(self.nearest_row, self.active)

    def compare_again(self, file: int, number: int, columns: tuple[int, int] | None = None) -> None:
        """Read the files again and go to a line of one of them.

        New columns also mean a new reference, the first one.
        """
        reference = columns[0] if columns else self.view.comparison.reference
        self.show_result_of(lambda: self.load(reference), file, number, columns)

    def show_result_of(
        self,
        load: Callable[[], Comparison],
        file: int,
        number: int,
        columns: tuple[int, int] | None = None,
    ) -> None:
        """Show another comparison and go to a line, or say why there is none."""
        try:
            table = Table.of(load())
        except InputError as error:
            self.note = "NOT UP TO DATE   "
            self.go_to(None, safe(str(error)))
            return
        self.note = ""
        self.show_table(table, file, number, columns)
        self.message = "compared again"

    def show_table(
        self, table: Table, file: int, number: int, columns: tuple[int, int] | None = None
    ) -> None:
        """Show another table and go to a line of one of the files."""
        self.view = replace(self.view, table=table, columns=columns or self.view.columns)
        self.keep_active()
        self.matches = table.search(self.searched)
        self.go_to(self.view.position_of(table.row_of_line(file, number)))
        gc.freeze()


class CompareSession(Session):
    """Can also search for the best alignments in the background."""

    def __init__(
        self, view: View, load: Callable[[int], Comparison], count: int, limits: Limits
    ) -> None:
        super().__init__(view, load)
        self.count = count
        """How many alignments are searched for, 0 as long as nobody asked for it."""
        self.limits = limits
        self.worker: Worker | None = None

    def start_search(self) -> None:
        try:
            self.worker = Worker(self.view.comparison, self.count, self.limits)
        except InputError as error:
            self.go_to(None, str(error))

    def stop_search(self) -> None:
        if self.worker:
            self.worker.stop()
        self.worker = None

    def look_for_result(self) -> bool:
        """Return whether the search has ended since the last look."""
        if self.worker is None:
            return False
        try:
            ranking = self.worker.result()
        except EOFError:
            self.stop_search()
            self.go_to(None, "the search ended without a result, perhaps for lack of memory")
            return True
        if ranking:
            self.stop_search()
            self.message = ""
            self.show_rank(better(self.view.comparison.ranking, ranking), 0)
        return ranking is not None

    def show_rank(self, ranking: Ranking, number: int) -> None:
        """Show one of the best alignments and stay at the same line."""
        line = self.view.table.nearest_line(self.nearest_row, self.active)
        table = Table.of(aligned(self.view.comparison, ranking, number))
        self.show_table(table, self.active, line)

    def search_best(self) -> None:
        """Start the search for the best alignments or stop it."""
        if self.worker:
            self.worker.cancel()
            self.go_to(None, "stopping")
        elif (ranking := self.view.comparison.ranking) and ranking.is_complete:
            self.go_to(None, "these are the best alignments already, see i")
        else:
            self.count = max(1, self.count)
            self.go_to(self.position)
            self.start_search()

    def next_rank(self, step: int) -> None:
        comparison = self.view.comparison
        ranking, number = comparison.ranking, comparison.rank + step
        if ranking is None:
            running = "the search is still running"
            self.go_to(None, running if self.worker else "B searches for the best alignment first")
        elif 0 <= number < len(ranking.alignments):
            self.show_rank(ranking, number)
        else:
            self.go_to(None, end_of_ranking(ranking, step))

    def compare_again(self, file: int, number: int, columns: tuple[int, int] | None = None) -> None:
        self.stop_search()
        super().compare_again(file, number, columns)
        if self.count and self.view.comparison.ranking is None:
            self.start_search()


class MergeSession(Session):
    """The comparison of a target and a source, perhaps with a base, together with the decisions."""

    def __init__(self, load: Callable[[], tuple[Target, Comparison]]) -> None:
        def load_and_remember(_: int) -> Comparison:
            self.target, comparison = load()
            return comparison

        table = Table.of(load_and_remember(0))
        files = len(table.comparison.files)
        super().__init__(View(table, columns=(files - 2, files - 1)), load_and_remember)
        self.saved = self.merge = Merge.of(table)
        self.decided_view: tuple[View, int] | None = None
        """What was on the screen before the preview."""

    @property
    def is_preview(self) -> bool:
        return self.decided_view is not None

    @property
    def is_unsaved(self) -> bool:
        """Whether leaving now would lose decisions that change the target."""
        is_new = self.merge.decisions != self.saved.decisions
        return is_new and self.merge.result() != self.target.content

    @property
    def block(self) -> int | None:
        """The block at the cursor. The preview has other rows, and nothing to decide."""
        if self.row is None or self.is_preview:
            return None
        return self.merge.block_of_row[self.row]

    @property
    def shown_merge(self) -> Merge | None:
        return None if self.is_preview else self.merge

    def is_blocked(self) -> bool:
        """Say so if something is not possible in the preview."""
        if self.is_preview:
            self.go_to(None, "not in the preview, P goes back")
        return self.is_preview

    def toggle(self, status: Status) -> None:
        if status is Status.EQUAL:
            super().toggle(status)
        else:
            self.go_to(None, "in a merge no line counts as moved, and nothing is ignored")

    def toggle_only(self, only: Only) -> None:
        self.go_to(None, "a merge shows all differences, only U hides something")

    def choose_file(self, number: int) -> None:
        self.go_to(None, "a merge always shows the target and the source")

    def exchange(self) -> None:
        self.go_to(None, "target and source cannot be exchanged in a merge")

    # --- Decisions --------------------------------------------------------------------------------

    def _change(self, merge: Merge, message: str) -> None:
        if not self.is_blocked():
            self.go_to(None, "nothing to change" if merge is self.merge else message)
            self.merge = merge

    def decide(self, choice: Choice) -> None:
        if self.is_blocked():
            return
        if self.block is None:
            self.go_to(None, "no difference in this row, n goes to the next one")
        else:
            self._change(self.merge.decided(self.block, choice), choice.value)

    def take_all(self) -> None:
        self._change(self.merge.all_taken(), "all taken")

    def keep_undecided(self) -> None:
        self._change(self.merge.undecided_kept(), "all undecided ones kept")

    def undo(self) -> None:
        self._change(self.merge.undone(), "undone")

    def redo(self) -> None:
        self._change(self.merge.redone(), "done again")

    def next_undecided(self) -> None:
        if not self.is_blocked():
            row = self.merge.next_undecided(self.nearest_row)
            if row is None:
                self.go_to(None, "everything is decided")
            else:
                self.go_to_row(row, "undecided")

    # --- Preview and saving -----------------------------------------------------------------------

    def start_preview(self) -> None:
        """Compare the target with the result. This can take a while."""
        self.decided_view = self.view, self.position
        old = source(self.merge.comparison.files[-2].name, self.target.content)
        new = source("result, not saved yet", self.merge.result())
        self._show_view(View(Table.of(compare([old, new], FOR_MERGE))), 0)

    def leave_preview(self) -> None:
        if self.decided_view is not None:
            view, position = self.decided_view
            self.decided_view = None
            self._show_view(view, position)

    def _show_view(self, view: View, position: int) -> None:
        self.view = view
        self.keep_active()
        self.matches = view.table.search(self.searched)
        self.go_to(position)

    def has_something_to_save(self) -> bool:
        has_changes = self.merge.result() != self.target.content
        if not has_changes:
            self.go_to(None, "the result is the same as the target, so there is nothing to save")
        return has_changes

    def save(self) -> None:
        """Replace the target and compare it with the other files again; can raise SaveError."""
        is_durable = save.replace(self.target, self.merge.result())
        self.saved = self.merge
        self.leave_preview()

        def load() -> Comparison:
            # The source is not read again: the decisions belong to what was compared.
            target = read_target(self.target.name)
            if target.content == self.merge.result():
                comparison = self.merge.saved_comparison()
            else:
                files = [source(file.name, file.content) for file in self.merge.comparison.files]
                files[-2] = source(files[-2].name, target.content)
                comparison = compare(files, FOR_MERGE)
            # Only now: a target that is not on the screen must not be replaced without a warning.
            self.target = target
            self.merge = self.merge.written()
            return comparison

        self.show_result_of(load, *self.merge.place_after_saving(self.nearest_row))
        problem = self.message if self.note else ""
        self.go_to(None, saved(self.target.path, is_durable, problem))

    def save_as(self, path: Path) -> None:
        """Write the result to a new file; can raise SaveError."""
        is_durable = save.create(path, self.merge.result())
        self.saved = self.merge
        self.go_to(None, saved(path, is_durable))

    def show_table(
        self, table: Table, file: int, number: int, columns: tuple[int, int] | None = None
    ) -> None:
        super().show_table(table, file, number, columns)
        self.saved = self.merge = self.merge.carried_to(table)

    def can_read_again(self) -> bool:
        if self.is_blocked():
            return False
        if self.merge.past:
            self.go_to(None, "save first, or undo the decisions with z: they would be lost")
            return False
        return True

    def place_to_edit(self) -> tuple[str, int] | None:
        if self.active != self.view.columns[0] and not self.is_preview:
            self.go_to(None, "only the target can be edited in a merge, the file on the left")
            return None
        return super().place_to_edit() if self.can_read_again() else None


def saved(path: Path, is_durable: bool, problem: str = "") -> str:
    """Say that a file was saved, and why the screen does not show it, if there is a problem."""
    # The doubt comes first, because a narrow window cuts the end of a long text.
    if not is_durable:
        return f"saved, but it may not survive a power failure: {problem or safe(str(path))}"
    return f"saved, but {problem}" if problem else f"saved {safe(str(path))}"
