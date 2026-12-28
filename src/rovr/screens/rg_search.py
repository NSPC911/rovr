from functools import partial
from os import path
from typing import ClassVar

from textual import on
from textual.app import ComposeResult
from textual.binding import BindingType
from textual.containers import VerticalGroup
from textual.widgets import Input, SelectionList
from textual.widgets.option_list import Option
from textual.widgets.selection_list import Selection

from rovr.classes.mixins import (
    CheckboxRenderingMixin,
    ScrollOffMixin,
    SelectionNavigationMixin,
)
from rovr.classes.textual_options import OptionWithValue
from rovr.components.base_search_screen import FilterInput, SubprocessSearchScreen
from rovr.components.special_option_lists import DoubleClickableOptionList
from rovr.functions import path as path_utils
from rovr.functions.icons import get_icon_for_file, get_icon_for_folder
from rovr.variables.constants import bindings, config


class ContentSearchToggles(
    ScrollOffMixin, CheckboxRenderingMixin, SelectionNavigationMixin, SelectionList
):
    key_contexts = ("content_search_filters", "lists")

    BINDINGS: ClassVar[list[BindingType]] = list(bindings)

    def __init__(self) -> None:
        super().__init__(
            Selection(
                "Case Sensitive",
                "case_sensitive",
                config["plugins"]["rg"]["case_sensitive"],
            ),
            Selection(
                "Follow Symlinks",
                "follow_symlinks",
                config["plugins"]["rg"]["follow_symlinks"],
            ),
            Selection(
                "Search Hidden Files",
                "search_hidden",
                config["plugins"]["rg"]["search_hidden"],
            ),
            Selection(
                "No Ignore Parents",
                "no_ignore_parent",
                config["plugins"]["rg"]["no_ignore_parent"],
            ),
            id="content_search_toggles",
        )

    def on_mount(self) -> None:
        self.border_title = "rg options"


class ContentSearch(SubprocessSearchScreen):
    """Search file contents recursively using rg."""

    key_contexts = ("content_search", "filter_modal")

    def compose(self) -> ComposeResult:
        with VerticalGroup(id="content_search_group"):
            yield FilterInput(
                id="content_search_input",
                placeholder="Type to search files (rg)",
            )
            yield DoubleClickableOptionList(
                Option("  No input provided", disabled=True),
                id="content_search_options",
                classes="empty",
            )
        yield ContentSearchToggles()

    def on_mount(self) -> None:
        super().on_mount()
        self.search_input.border_title = "Find in files"
        self.search_options.border_title = "Results"
        self.rg_updater("")

    def on_input_changed(self, event: Input.Changed) -> None:
        self.rg_updater(event.value)

    def rg_updater(self, term: str) -> None:
        settings = config["plugins"]["rg"]
        rg_cmd = [settings["executable"], "--count", "--color=never"]
        if settings["search_hidden"]:
            rg_cmd.append("--hidden")
        if settings["follow_symlinks"]:
            rg_cmd.append("--follow")
        if settings["no_ignore_parent"]:
            rg_cmd.append("--no-ignore-parent")
        if not settings["case_sensitive"]:
            rg_cmd.append("--ignore-case")
        if settings["threads"]:
            rg_cmd.extend(("--threads", str(settings["threads"])))
        self.stream_search(rg_cmd, term, float(settings["timeout"]), self.create_option)

    @on(SelectionList.SelectionToggled)
    def toggles_toggled(self, event: SelectionList.SelectionToggled) -> None:
        if event.selection.value in config["plugins"]["rg"]:
            config["plugins"]["rg"][event.selection.value] = (
                event.selection.value in event.selection_list.selected
            )
        self.post_message(Input.Changed(self.search_input, value=self.search_input.value))

    def create_option(self, raw_line: str) -> OptionWithValue | None:
        if ":" not in raw_line:
            return None
        raw_path, raw_count = raw_line.rsplit(":", 1)
        try:
            count = int(raw_count.strip())
        except ValueError:
            return None

        file_path = str(path_utils.normalise(raw_path.strip()))
        if not file_path:
            return None

        display_text = f" {file_path}:[dim]{count}[/]"
        if path.isdir(file_path):
            icon_factory = partial(get_icon_for_folder, file_path)
        else:
            icon_factory = partial(get_icon_for_file, file_path)
        return OptionWithValue(icon_factory, display_text, file_path)
