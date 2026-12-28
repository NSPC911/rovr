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

from rovr.classes.mixins import CheckboxRenderingMixin, SelectionNavigationMixin
from rovr.classes.textual_options import OptionWithValue
from rovr.components.base_search_screen import FilterInput, SubprocessSearchScreen
from rovr.components.special_option_lists import DoubleClickableScrollOffOptionList
from rovr.functions import path as path_utils
from rovr.functions.icons import get_icon_for_file, get_icon_for_folder
from rovr.variables.constants import bindings, config
from rovr.variables.maps import FD_TYPE_TO_ALIAS

FILTER_TYPES: dict[str, bool] = {
    ft: (ft in config["plugins"]["fd"]["default_filter_types"]) for ft in FD_TYPE_TO_ALIAS
}


class FileSearchToggles(
    CheckboxRenderingMixin,
    SelectionNavigationMixin,
    SelectionList,
    inherit_bindings=False,
):
    key_contexts = ("file_search_filters", "lists")

    BINDINGS: ClassVar[list[BindingType]] = list(bindings)

    def __init__(self) -> None:
        super().__init__(
            Selection(
                "Relative Paths",
                "relative_paths",
                config["plugins"]["fd"]["relative_paths"],
            ),
            Selection(
                "Follow Symlinks",
                "follow_symlinks",
                config["plugins"]["fd"]["follow_symlinks"],
            ),
            Selection(
                "No Ignore Parents",
                "no_ignore_parent",
                config["plugins"]["fd"]["no_ignore_parent"],
            ),
            Selection(
                "Search Hidden",
                "search_hidden",
                config["plugins"]["fd"]["search_hidden"],
            ),
            Selection(" Filter Type", "", False, disabled=True),
            Selection("Files", "file", FILTER_TYPES["file"]),
            Selection("Folders", "directory", FILTER_TYPES["directory"]),
            Selection("Symlinks", "symlink", FILTER_TYPES["symlink"]),
            Selection("Executables", "executable", FILTER_TYPES["executable"]),
            Selection("Empty", "empty", FILTER_TYPES["empty"]),
            Selection("Socket", "socket", FILTER_TYPES["socket"]),
            Selection("Pipe", "pipe", FILTER_TYPES["pipe"]),
            Selection("Char-Device", "char-device", FILTER_TYPES["char-device"]),
            Selection("Block-Device", "block-device", FILTER_TYPES["block-device"]),
            id="file_search_toggles",
        )

    def on_mount(self) -> None:
        self.border_title = "fd options"


class FileSearch(SubprocessSearchScreen):
    """Search for files recursively using fd."""

    key_contexts = ("file_search", "filter_modal")

    def compose(self) -> ComposeResult:
        with VerticalGroup(id="file_search_group", classes="file_search_group"):
            yield FilterInput(
                id="file_search_input",
                placeholder="Type to search files (fd)",
            )
            yield DoubleClickableScrollOffOptionList(
                Option("  No input provided", disabled=True),
                id="file_search_options",
                classes="empty",
            )
        yield FileSearchToggles()

    def on_mount(self) -> None:
        super().on_mount()
        self.search_input.border_title = "Find Files"
        self.search_options.border_title = "Files"
        self.fd_updater("")

    def on_input_changed(self, event: Input.Changed) -> None:
        self.fd_updater(event.value)

    def fd_updater(self, term: str) -> None:
        settings = config["plugins"]["fd"]
        fd_cmd = [settings["executable"]]
        if settings["search_hidden"]:
            fd_cmd.append("--hidden")
        if not settings["relative_paths"]:
            fd_cmd.append("--absolute-path")
        if settings["follow_symlinks"]:
            fd_cmd.append("--follow")
        if settings["no_ignore_parent"]:
            fd_cmd.append("--no-ignore-parent")
        if settings["threads"]:
            fd_cmd.extend(("--threads", str(settings["threads"])))
        for filter_type, should_use in FILTER_TYPES.items():
            if should_use:
                fd_cmd.extend(["--type", FD_TYPE_TO_ALIAS[filter_type]])
        self.stream_search(fd_cmd, term, float(settings["timeout"]), self.create_option)

    @on(SelectionList.SelectionToggled)
    def toggles_toggled(self, event: SelectionList.SelectionToggled) -> None:
        if event.selection.value in FILTER_TYPES:
            FILTER_TYPES[event.selection.value] = (
                event.selection.value in event.selection_list.selected
            )
        elif event.selection.value in config["plugins"]["fd"]:
            config["plugins"]["fd"][event.selection.value] = (
                event.selection.value in event.selection_list.selected
            )
        self.post_message(Input.Changed(self.search_input, value=self.search_input.value))

    def create_option(self, raw_line: str) -> OptionWithValue | None:
        file_path = path_utils.normalise(raw_line.strip())
        file_path_str = str(file_path)
        if not file_path_str:
            return None
        display_text = f" {file_path_str}"
        if path.isdir(file_path_str):
            icon_factory = partial(get_icon_for_folder, file_path_str)
        else:
            icon_factory = partial(get_icon_for_file, file_path_str)
        return OptionWithValue(
            icon_factory,
            display_text,
            file_path_str,
        )
