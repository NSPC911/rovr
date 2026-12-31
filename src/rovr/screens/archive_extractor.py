from textual.app import ComposeResult
from textual.containers import HorizontalGroup, VerticalGroup
from textual.widgets import SelectionList
from textual.widgets.selection_list import Selection

from rovr.classes.mixins import CheckboxRenderingMixin, SelectionNavigationMixin
from rovr.classes.textual_validators import ControlHighlighter

from .input import ModalInput, ModalInputField


class ArchiveExtractionOptions(
    CheckboxRenderingMixin,
    SelectionNavigationMixin,
    SelectionList,
):
    key_contexts = ("lists",)

    def __init__(self) -> None:
        super().__init__(
            Selection("Allow external links", value="allow_links"),
            Selection("Restore absolute paths", value="allow_absolute"),
        )


class ArchiveExtractionScreen(ModalInput):
    ALLOW_SELECT = False

    def compose(self) -> ComposeResult:
        self.options = ArchiveExtractionOptions()
        with VerticalGroup(id="modalInput_group"):
            with HorizontalGroup():
                yield self.icon_widget
                yield ModalInputField(
                    id="input",
                    compact=True,
                    value=self.initial_value,
                    password=self.password,
                    valid_empty=False,
                    validators=self.validators,
                    validate_on=[
                        "changed",
                        "submitted",
                    ],
                    highlighter=ControlHighlighter(),
                )
            yield self.options
