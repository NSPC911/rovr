from typing import Literal

from textual.containers import Grid

from rovr.classes.textual_options import PasteScreenOption
from rovr.components.special_option_lists import SpecialOptionList
from rovr.screens.yes_or_no import YesOrNo


class PasteScreen(YesOrNo):
    key_contexts = ("paste_screen", "yes_or_no")

    def __init__(
        self,
        message: str,
        paths: list[str],
        type_of_selection: Literal["copy", "cut"],
        with_toggle: bool = False,
        border_title: str = "",
        border_subtitle: str = "",
    ) -> None:
        super().__init__(message, True, with_toggle, border_title, border_subtitle)
        self.paths = paths
        self.options = [PasteScreenOption(path, type_of_selection) for path in paths]

    async def on_mount(self) -> None:
        await self.query_one("#dialog", Grid).mount(
            SpecialOptionList(*self.options), after=0
        )
