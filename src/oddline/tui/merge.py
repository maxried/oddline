"""Decide about each difference between a target and a source, then save the target."""

from collections.abc import Callable
from pathlib import Path
from typing import ClassVar

from rich.segment import Segment
from textual.app import ComposeResult
from textual.binding import BindingType
from textual.screen import ModalScreen

from oddline.engine.merge import Choice
from oddline.engine.save import SaveError
from oddline.tui import layout
from oddline.tui.app import HELP, LineField, OddlineApp, TextArea, keys
from oddline.viewmodel.describe import USELESS_BASE, decision_texts, summary
from oddline.viewmodel.session import MergeSession

MERGE_HELP = """\
The left file is the target, the only one that is changed. For each group of
lines that differ you decide what the target gets:

t            take the lines of the source (right)
k            keep the lines of the target (left)
o            make it undecided again; the target keeps its lines for now
u            go to the next undecided group
T            take all groups, also those already decided
K            keep all groups that are undecided
z / y        undo / redo a decision
P            preview: compare the target with the result; again P goes back
w            save, after a summary

The sign between the columns is the decision: t taken, k kept, ? undecided.
After saving, kept groups stay kept, and nothing is taken by itself again.

A line that has moved is not recognized here: it is removed at one place and
added at another one, and each of them needs a decision. So v and m find
nothing, and M and V have nothing to hide.

"""
BASE_HELP = """\
With a base, the version that both files come from, the changes of only one
side are decided already. An asterisk marks these presets: t* is a change of
the source and will be taken, k* one of the target and will be kept. ? is a
conflict, because both sides have changed the same place in different ways.
Every preset can be changed. The columns show target (T) and source (S), the
symbols between them how both compare with the base (B), and so do the
numbers behind T: and S: in the status bar.

"""
HINT = "t: take   k: keep   w: save   ?: help"
PREVIEW_HINT = "P: back   w: save   ?: help"
UNSAVED = "not saved yet! w: save   q again: quit without saving"


SAVE_KEYS = """\

Enter    save
a        save as another new file, which only you can read
q        back
"""


class SaveScreen(ModalScreen[None]):
    """Shows the summary, saves, and shows it again if that failed."""

    BINDINGS: ClassVar[list[BindingType]] = keys(
        {
            "enter": "save",
            "a": "elsewhere",
            "escape,q": "dismiss",
        }
    )
    CSS = "TextArea { border: round $accent; } LineField { display: none; height: 3; }"

    def __init__(self, app: "MergeApp") -> None:
        super().__init__()
        self.merge_app = app
        self.problem = ""
        self.text = TextArea(self.build)
        # A small window does not show the end of the text.
        self.text.border_subtitle = "Enter: save   a: save as   q: back"
        self.field = LineField("Name of the new file, Escape to cancel", self.end_name)

    def build(self, width: int) -> list[list[Segment]]:
        session = self.merge_app.merging
        text = summary(session.merge, session.target, self.problem)
        return layout.paragraphs(f"{text}\n{SAVE_KEYS}", width)

    def compose(self) -> ComposeResult:
        yield self.text
        yield self.field

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Leave the keys to the field for the name while it is open."""
        return not isinstance(self.focused, LineField)

    def attempt(self, save: Callable[[], None]) -> None:
        try:
            save()
        except SaveError as error:
            self.problem = str(error)
            self.text.lay_out()
            self.text.scroll_home(animate=False)
        else:
            self.dismiss()
            self.merge_app.draw()

    def action_save(self) -> None:
        self.attempt(self.merge_app.merging.save)

    def action_elsewhere(self) -> None:
        self.field.display = True
        self.set_focus(self.field)

    def end_name(self, name: str | None) -> None:
        self.field.display = False
        self.set_focus(self.text)
        if name:
            self.attempt(lambda: self.merge_app.merging.save_as(Path(name)))


class MergeApp(OddlineApp):
    """Shows the comparison of target and source together with the decisions."""

    HELP_TEXT = MERGE_HELP + BASE_HELP + HELP
    CSS = OddlineApp.CSS + "StatusBar { height: 4; }"
    BINDINGS: ClassVar[list[BindingType]] = keys(
        {
            "t": "decide('taken')",
            "k": "decide('kept')",
            "o": "decide('undecided')",
            "u": "undecided",
            "T": "take_all",
            "K": "keep_undecided",
            "z": "undo",
            "y": "redo",
            "P": "preview",
            "escape": "leave_preview",
            "w": "write",
        }
    )

    def __init__(self, session: MergeSession) -> None:
        super().__init__(session)
        self.merging = session
        self.status_bar.hint = HINT
        self.status_bar.decisions = lambda: decision_texts(
            session.merge, session.block, is_preview=session.is_preview
        )

    def on_mount(self) -> None:
        # Textual calls this method of each class, the one of the base class comes next.
        if self.merging.merge.is_base_useless:
            self.show_text("Warning", USELESS_BASE)

    def draw(self) -> None:
        self.status_bar.hint = PREVIEW_HINT if self.merging.is_preview else HINT
        self.body.show()

    # --- Decisions --------------------------------------------------------------------------------

    def action_decide(self, choice: str) -> None:
        self.merging.decide(Choice(choice))
        self.draw()

    def action_take_all(self) -> None:
        self.merging.take_all()
        self.draw()

    def action_keep_undecided(self) -> None:
        self.merging.keep_undecided()
        self.draw()

    def action_undo(self) -> None:
        self.merging.undo()
        self.draw()

    def action_redo(self) -> None:
        self.merging.redo()
        self.draw()

    def action_undecided(self) -> None:
        self.merging.next_undecided()
        self.draw()

    # --- Preview and saving -----------------------------------------------------------------------

    async def action_preview(self) -> None:
        if self.merging.is_preview:
            self.merging.leave_preview()
        else:
            await self.announce("comparing the target with the result ...")
            self.merging.start_preview()
        self.draw()

    def action_leave_preview(self) -> None:
        self.merging.leave_preview()
        self.draw()

    def action_write(self) -> None:
        if self.merging.has_something_to_save():
            self.push_screen(SaveScreen(self))
        else:
            self.draw()

    async def action_quit(self) -> None:
        is_warned = self.session.message == UNSAVED and len(self.screen_stack) == 1
        if self.merging.is_unsaved and not is_warned:
            # A dialog would hide the warning.
            while len(self.screen_stack) > 1:
                self.pop_screen()
            self.session.go_to(None, UNSAVED)
            self.draw()
        else:
            self.exit()
