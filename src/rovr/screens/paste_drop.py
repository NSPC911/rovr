from contextlib import suppress
from os import path
from typing import Literal, NamedTuple

import oslex
from textual import events, on
from textual.app import ComposeResult
from textual.containers import Grid, HorizontalGroup
from textual.screen import ModalScreen
from textual.widgets import Button, OptionList

from rovr.classes.mixins import Action, Actionable, CursorNavigationMixin
from rovr.classes.textual_options import OptionWithValue
from rovr.functions.icons import get_icon_smart
from rovr.functions.utils import dismiss, get_shortcut
from rovr.variables.constants import config


class PasteDropOptionList(CursorNavigationMixin, OptionList):
    key_contexts = ("paste_drop_list", "lists")


class PasteDropScreen(Actionable, ModalScreen["PasteDropScreen.ReturnType | None"]):
    key_contexts = ("paste_drop",)

    class ReturnType(NamedTuple):
        paths: list[str]
        action: Literal["copy", "move"]

    def __init__(
        self,
        source: events.Paste | list[str],
    ) -> None:
        super().__init__()
        self.file_paths: set[str] = set()
        if isinstance(source, events.Paste):
            self.call_after_refresh(self.post_message, source)
        else:
            self.file_paths.update(filter(path.lexists, source))
            self.call_after_refresh(self._update_options)

    def compose(self) -> ComposeResult:
        copy_bind = get_shortcut("paste_drop", "copy", "drag_and_drop")
        move_bind = get_shortcut("paste_drop", "move", "drag_and_drop")
        cancel_bind = get_shortcut("paste_drop", "cancel", "drag_and_drop")
        with Grid(id="dialog"):
            yield PasteDropOptionList(id="drag_and_drop_list")
            yield Button(f"\\[{copy_bind}] Copy", id="copy", variant="success")
            yield Button(f"\\[{move_bind}] Move", id="move", variant="warning")
            with HorizontalGroup():
                yield Button(f"\\[{cancel_bind}] Cancel", id="cancel", variant="primary")

    def on_mount(self) -> None:
        self.query_one(Grid).border_title = "Drag and Drop"
        self.ACTIONS = [
            Action(
                self.query_one("#copy", Button).press,
                config["keybinds"]["drag_and_drop"]["copy"],
            ),
            Action(
                self.query_one("#move", Button).press,
                config["keybinds"]["drag_and_drop"]["move"],
            ),
            Action(
                self.query_one("#cancel", Button).press,
                config["keybinds"]["drag_and_drop"]["cancel"],
            ),
        ]

    @on(Button.Pressed, "#copy")
    def action_copy(self) -> None:
        dismiss(
            self,
            PasteDropScreen.ReturnType(sorted(list(self.file_paths)), "copy"),
        )

    @on(Button.Pressed, "#move")
    def action_move(self) -> None:
        dismiss(
            self,
            PasteDropScreen.ReturnType(sorted(list(self.file_paths)), "move"),
        )

    @on(Button.Pressed, "#cancel")
    def action_cancel(self) -> None:
        dismiss(self, None)

    @on(events.Paste)
    def on_paste(self, event: events.Paste) -> None:
        # attempt to parse it
        # first check if it is a full filepath
        event.text = event.text.strip()
        if path.lexists(event.text):
            self.file_paths.add(event.text.strip().strip('"').strip("'"))
        # otherwise, try to parse it as a list of arguments
        else:
            file_paths: list[str] = []
            with suppress(ValueError):
                file_paths = [
                    fp.strip().strip('"').strip("'") for fp in oslex.split(event.text)
                ]
            for file_path in file_paths:
                if path.lexists(file_path):
                    self.file_paths.add(file_path)

        self._update_options(event)

    def _update_options(self, event: events.Paste | None = None) -> None:
        options: list[OptionWithValue] = []
        for file_path in sorted(list(self.file_paths)):
            options.append(
                OptionWithValue(
                    lambda file_path=file_path: get_icon_smart(file_path),
                    path.basename(file_path),
                    file_path,
                )
            )
        if len(options):
            self.query_one(OptionList).set_options(options)
        else:
            dismiss(self, None, event)

    def on_click(self, event: events.Click) -> None:
        if event.widget is self:
            # ie click outside
            event.stop()
            dismiss(self, None, event)
