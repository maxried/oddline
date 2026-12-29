"""Compare files and search for their best alignments in the background."""

from typing import ClassVar

from textual.binding import BindingType

from oddline.tui.app import HELP, OddlineApp, keys
from oddline.viewmodel.session import CompareSession

RANKING_HELP = """\

For small files the best of all possible alignments can be searched. Two equal
lines count 1000, two similar ones less, for every two files; moved lines do
not count. Start with --rank K to get the K best ones.
B            start the search, also again after it was stopped; while it runs:
             stop and show the best one so far
+ / -        show the next / previous of the best alignments
A ? between the columns marks lines that could belong to others just as well:
not all alignments with the best value have them together. Enter shows which.
"""
POLL = 0.1
"""Seconds between two looks for the result."""


class CompareApp(OddlineApp):
    HELP_TEXT = HELP + RANKING_HELP
    BINDINGS: ClassVar[list[BindingType]] = keys(
        {"B": "best", "plus": "rank(1)", "minus": "rank(-1)"}
    )

    def __init__(self, session: CompareSession) -> None:
        super().__init__(session)
        self.comparison = session

    def on_mount(self) -> None:
        self.set_interval(POLL, self.look_for_result)
        if self.comparison.count:
            self.comparison.start_search()
            self.show_progress()

    def on_unmount(self) -> None:
        self.comparison.stop_search()

    def show_progress(self) -> None:
        is_searching = self.comparison.worker is not None
        # The terminal gets nothing as long as nothing changes.
        if is_searching != self.status_bar.is_searching:
            self.status_bar.is_searching = is_searching
            self.status_bar.refresh()

    def look_for_result(self) -> None:
        if self.comparison.look_for_result():
            self.body.show()
        self.show_progress()

    def action_best(self) -> None:
        self.comparison.search_best()
        self.body.show()
        self.show_progress()

    def action_rank(self, step: int) -> None:
        self.comparison.next_rank(step)
        self.body.show()
