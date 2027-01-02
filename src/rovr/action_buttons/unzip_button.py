from __future__ import annotations

from os import path
from time import sleep

from textual import work
from textual.widgets import Button

import rovr.screens as screens
from rovr.classes.textual_validators import IsValidFilePath
from rovr.functions import archive, utils
from rovr.functions.cwd import getcwd
from rovr.functions.icons import get_icon
from rovr.functions.path import normalise
from rovr.variables.constants import config


class UnzipButton(Button):
    ALLOW_MAXIMIZE = False

    def __init__(self) -> None:
        super().__init__(
            get_icon("general", "open")[0], classes="option", id="unzip", disabled=True
        )
        if config["interface"]["tooltips"]:
            self.tooltip = "Extract selected archive"

    @work(thread=True, exclusive=True, group="unzip-check")
    def update_state(self, paths: list[str]) -> None:
        """Determine whether the highlighted file is an archive, off the main thread.

        Args:
            paths (list[str]): The paths of the selected files.
        """
        if not self.disabled:
            self.app.call_from_thread(setattr, self, "disabled", True)
        if len(paths) != 1:
            self.app.call_from_thread(setattr, self, "disabled", True)
            return
        sleep(0.25)
        if utils.should_cancel():
            return
        is_archive = archive.is_archive(paths[0])
        if utils.should_cancel():
            return
        self.app.call_from_thread(setattr, self, "disabled", not is_archive)

    @work
    async def on_button_pressed(self, event: Button.Pressed) -> None:
        if self.disabled:
            return
        selected_files = await self.app.file_list.get_selected_objects()
        if not selected_files or len(selected_files) != 1:
            self.notify(
                "Please select exactly one archive to extract.",
                title="Unzip File",
                severity="warning",
            )
            return

        archive_path = selected_files[0]
        archive_name = path.basename(archive_path)

        default_folder_name = archive_name.rsplit(".", 1)[0]

        screen = screens.ArchiveExtractionScreen(
            border_title="Extract Archive",
            border_subtitle=f"Extract '{archive_name}' to a new folder:",
            initial_value=default_folder_name,
            validators=[IsValidFilePath()],
            is_path=True,
            is_folder=True,
        )
        response: str | None = await self.app.push_screen(screen, wait_for_dismiss=True)
        if not response:
            return

        destination_path = normalise(path.join(getcwd(), str(response)))

        self.app.query_one("ProcessContainer").extract_archive(
            archive_path,
            destination_path,
            allow_links="allow_links" in screen.options.selected,
            allow_absolute="allow_absolute" in screen.options.selected,
        )
        self.app.file_list.focus()
