from __future__ import annotations

from asyncio import to_thread
from os import path
from typing import cast

from textual import work
from textual.widgets import Button

import rovr.screens as screens
from rovr.classes.textual_validators import (
    IsValidFilePath,
)
from rovr.functions.archive import ArchiveOptions
from rovr.functions.cwd import getcwd
from rovr.functions.icons import get_icon
from rovr.functions.path import normalise
from rovr.functions.sevenzip import get_supported_compression_methods
from rovr.variables.constants import config


class ZipButton(Button):
    ALLOW_MAXIMIZE = False

    def __init__(self) -> None:
        super().__init__(get_icon("general", "zip")[0], classes="option", id="zip")
        if config["interface"]["tooltips"]:
            self.tooltip = "Compress selected files"

    @work
    async def on_button_pressed(self) -> None:
        if self.disabled:
            return
        selected_files = await self.app.file_list.get_selected_objects()
        if not selected_files:
            self.notify(
                "No files selected to zip.",
                title="Zip Files",
                severity="warning",
            )
            return

        if len(selected_files) == 1:
            default_zip_name = f"{path.basename(selected_files[0])}.zip"
        else:
            default_zip_name = f"{path.basename(getcwd())}.zip"

        methods = await to_thread(get_supported_compression_methods)
        if methods:
            screen = screens.SevenZipCreationScreen(default_zip_name, methods)
        else:
            screen = screens.ArchiveCreationScreen(
                initial_value=default_zip_name,
                validators=[IsValidFilePath()],
                is_path=True,
            )
        response = await self.app.push_screen(screen, wait_for_dismiss=True)

        if not response:
            return

        response = cast(ArchiveOptions, response)
        response.path = normalise(getcwd(), response.path)
        self.app.query_one("ProcessContainer").create_archive(selected_files, response)
        self.app.file_list.focus()
