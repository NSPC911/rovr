import os
from contextlib import suppress
from functools import partial
from typing import ClassVar, Literal

from textual import events, work
from textual.app import App
from textual.binding import BindingType
from textual.css.query import NoMatches
from textual.errors import NoWidget
from textual.reactive import var
from textual.widgets import OptionList
from textual.widgets.option_list import OptionDoesNotExist

from rovr.classes.config import _RightClickItem, _RightClickItemOptionsItem
from rovr.classes.textual_options import RightClickMenuOption
from rovr.classes.type_aliases import Command
from rovr.components.popup_option_list import PopupOptionList
from rovr.functions.cwd import getcwd
from rovr.functions.path import ifed
from rovr.functions.utils import check_key, expand_command
from rovr.variables.constants import bindings, config


async def get_shell_option(
    app: App,
    option: _RightClickItemOptionsItem | _RightClickItem,
    index: int,
) -> RightClickMenuOption | Literal[False] | None:
    """Provides a shell option based on the action, if it is a built in shell action, otherwise returns None

    Args:
        app: The app, needed to check if option should be disabled
        option: The option to provide
        index: The index of the option, used to create a unique id

    Returns:
        The option widget, False (if the object shouldn't be added) or None (if action isn't a shell action)"""
    if isinstance(option["action"], str):
        return None
    action = option["action"]["run"]
    action_parts = action if isinstance(action, list) else [action]
    disabled = False
    dir_entry: os.DirEntry | None = getattr(
        app.file_list.highlighted_option, "dir_entry", None
    )
    if any("${highlighted_file}" in part for part in action_parts):
        disabled = not dir_entry
    if not disabled and any("${selected_files}" in part for part in action_parts):
        disabled = await app.file_list.get_selected_objects() == []
    if "if" in option and ifed(app, option["if"]):
        return False

    return RightClickMenuOption(
        f" {option['label'].strip()} ",
        action=option["action"],
        id=f"shell_{index}",
        disabled=disabled,
    )


def give_me_an_option(
    app: App,
    option: _RightClickItemOptionsItem | _RightClickItem,
) -> RightClickMenuOption | None:
    """Provides an option based on the action, if it is a built in action, otherwise returns None

    Args:
        option: The option to provide
        app: The app, needed to check if option should be disabled

    Returns:
        The option widget, or None if the action is not a built in action
    """
    no_items: bool = (
        app.file_list.highlighted_option and app.file_list.highlighted_option.disabled
    )
    cannot_write: bool = app.file_list.options[0].id == "perm"
    no_clip: bool = not app.Clipboard.selected[1]
    PartialOption = partial(
        RightClickMenuOption, f" {option['label'].strip()} ", action=option["action"]
    )

    match option["action"]:
        case "rovr:copy":
            return PartialOption(id="copy", disabled=no_items)
        case "rovr:cut":
            return PartialOption(id="cut", disabled=no_items)
        case "rovr:paste":
            return PartialOption(id="paste", disabled=no_clip or cannot_write)
        case "rovr:new":
            return PartialOption(id="new", disabled=cannot_write)
        case "rovr:rename":
            return PartialOption(id="rename", disabled=no_items)
        case "rovr:delete":
            return PartialOption(id="delete", disabled=no_items)
        case "rovr:zip":
            return PartialOption(id="zip", disabled=no_items)
        case "rovr:unzip":
            return PartialOption(id="unzip", disabled=app.query_one("#unzip").disabled)
        case "rovr:follow_symlinks":
            return PartialOption(
                id="follow_symlinks",
                disabled=not (
                    hasattr(app.file_list.highlighted_option, "dir_entry")
                    and app.file_list.highlighted_option.dir_entry.is_symlink()
                ),
            )
        # TODO: consider a function-like syntax for `action_text` in
        # clipboard, not sure how it would be made, but i was hoping
        # `system:text("%h")` or along that lines to be made
        case "system:copy_highlighted":
            return PartialOption(id="copy_highlighted", disabled=no_items)
        case "system:copy_current_directory":
            try:
                getcwd()
                return PartialOption(id="copy_current_directory", disabled=False)
            except FileNotFoundError:
                return PartialOption(id="copy_current_directory", disabled=True)
        case "system:copy_to_system_clip":
            return PartialOption(id="copy_to_system_clip", disabled=no_items)


def watch_unzip(menu: PopupOptionList) -> None:
    # The archive check can finish while the menu is open.
    def update(disabled: bool) -> None:
        with suppress(OptionDoesNotExist):
            opt = menu.disable_option if disabled else menu.enable_option
            opt("unzip")

    menu.watch(menu.app.query_one("#unzip"), "disabled", update, init=False)


class FileListRightClickMenu(PopupOptionList, inherit_bindings=False):
    key_contexts = ("file_list_menu", "popup_list", "lists")
    BINDINGS: ClassVar[list[BindingType]] = list(bindings)

    def __init__(self, classes: str | None = None, id: str | None = None) -> None:
        # Only show unzip option for archive files
        super().__init__(
            id=id,
            classes=classes,
            force_highlight_option_list=True,
        )
        self.longest_prompt = 0

    def update_location(self, event: events.Click) -> None:
        super().update_location(event)
        if self.highlighted_option is not None and self.highlighted is not None:
            self.call_after_refresh(
                self.post_message,
                OptionList.OptionHighlighted(
                    self, self.highlighted_option, self.highlighted
                ),
            )

    def on_mount(self) -> None:
        watch_unzip(self)

    async def pre_show(self) -> None:
        options = []
        self.longest_prompt = 0
        for i, option in enumerate(config["settings"]["right_click"]):
            if "options" in option:
                new_option = RightClickMenuOption(
                    f" {option['label'].strip()} ",
                    action=None,
                    id=f"group_{i}",
                    disabled=ifed(self.app, option["if"]) if "if" in option else False,
                )
            elif shell_option := await get_shell_option(self.app, option, i):
                new_option = shell_option
            elif shell_option is False:
                continue
            else:
                new_option = give_me_an_option(self.app, option)
            if new_option is None:
                continue
            options.append(new_option)
            self.longest_prompt = max(self.longest_prompt, len(str(new_option.prompt)))
        for option in options:
            if option.id.startswith("group"):
                if getattr(option.prompt, "__len__", lambda: 0)() < self.longest_prompt:
                    option._set_prompt(f"{option.prompt:<{self.longest_prompt}} ")
                else:
                    option._set_prompt(f"{option.prompt} ")
        self.set_options(options)
        self.highlighted = None
        for i, option in enumerate(options):
            if not option.disabled:
                self.call_after_refresh(setattr, self, "highlighted", i)
                break

    @work
    async def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        # Get the highlighted option
        if event.option.id.startswith("group"):
            assert isinstance(event.option, RightClickMenuOption)
            try:
                child_menu = self.app.query_one(FileListRightClickChildMenu)
                child_menu.target_option = event.option
            except NoMatches:
                child_menu = FileListRightClickChildMenu(event.option, id="child_menu")
                await self.app.mount(child_menu)
            try:
                visible_region = self.screen.find_widget(self).visible_region
            except NoWidget:
                return

            # I swear Textual is on something (it is not _on to_ something)
            # for some reason, top_right is considered as bottom right, so i
            # need to manually parse and get the true top right to set the offset
            # but the funny part is that if i initially mount it in app, i
            # dont need to do this. so like idk man, whatever works
            child_menu.offset = visible_region.top_right - (
                0,
                self.size.height
                + (0 if self.styles.border_top[0] in ("hidden", "none") else 1)
                + (0 if self.styles.border_bottom[0] in ("hidden", "none") else 1),
            )
            await child_menu.pre_show()
            child_menu.display = True
            self.focus()
            self.display = True
        else:
            try:
                child_menu = self.app.query_one(FileListRightClickChildMenu)
                child_menu.display = False
            except NoMatches:
                pass

    @work
    async def on_option_list_option_selected(
        self, event: OptionList.OptionSelected
    ) -> None:
        # Handle menu item selection
        if event.option.id.startswith("group"):
            # need to handle the submenu options here soon
            child_menu = self.app.query_one(FileListRightClickChildMenu)
            child_menu.focus()
            if child_menu.highlighted is None:
                child_menu.highlighted = 0
            return
        self.app.hide_popups()
        if event.option.id.startswith("copy_") and hasattr(
            self.app.query_one("CopyButton"), f"{event.option.id}"
        ):
            self.call_next(
                getattr(
                    self.app.query_one("CopyButton"),
                    f"{event.option.id}",
                )
            )
        elif event.option.id == "follow_symlinks":
            highlighted = self.app.file_list.highlighted_option
            if highlighted is None:
                return
            try:
                resolved_path = os.readlink(highlighted.dir_entry.path)
            except OSError:
                return
            if not os.path.lexists(resolved_path):
                self.notify(
                    f"Path {resolved_path} does not exist\nTaking you to the closest parent directory",
                    severity="warning",
                )
            is_real_dir = os.path.isdir(resolved_path) and not os.path.islink(
                resolved_path
            )

            self.call_next(
                self.app.cd,
                resolved_path if is_real_dir else os.path.dirname(resolved_path),
                focus_on=None if is_real_dir else os.path.basename(resolved_path),
            )
        elif hasattr(self.app.file_list, f"action_{event.option.id}"):
            self.call_next(getattr(self.app.file_list, f"action_{event.option.id}"))
        elif event.option.id.startswith("shell_"):
            command: str | list[str] = await expand_command(
                self.app, event.option.action["run"]
            )
            self.app.run_command(
                Command(command, event.option.action["run_type"]),
                shell=event.option.action.get("shell", False),
            )

    def on_blur(self, event: events.Blur) -> None:  # ty: ignore[invalid-method-override]
        event.prevent_default().stop()
        try:
            child_menu = self.app.query_one(FileListRightClickChildMenu)
            # Only hide if the child menu isn't the one that stole focus and isn't currently displayed
            if self.app.focused is not child_menu:
                self.go_hide()
                child_menu.display = False
        except NoMatches:
            self.go_hide()


class FileListRightClickChildMenu(PopupOptionList, inherit_bindings=False):
    key_contexts = ("file_list_submenu", "popup_list", "lists")
    BINDINGS: ClassVar[list[BindingType]] = list(bindings)

    target_option: var[RightClickMenuOption] = var(RightClickMenuOption("", action=None))

    def __init__(
        self,
        target_option: RightClickMenuOption,
        classes: str | None = None,
        id: str | None = None,
    ) -> None:
        self.set_reactive(FileListRightClickChildMenu.target_option, target_option)
        super().__init__(
            id=id,
            classes=classes,
        )
        self.display = False

    def on_mount(self) -> None:
        watch_unzip(self)

    def watch_target_option(
        self, old: RightClickMenuOption, new: RightClickMenuOption
    ) -> None:
        if old != new:
            self.call_next(self.pre_show)

    async def pre_show(self) -> None:
        options = []
        try:
            target_group = int(self.target_option.id.split("_")[1])
        except IndexError:
            return
        for i, option in enumerate(
            config["settings"]["right_click"][target_group]["options"]
        ):
            if shell_option := await get_shell_option(self.app, option, i):
                options.append(shell_option)
            elif shell_option is False:
                continue
            elif new_option := give_me_an_option(self.app, option):
                options.append(new_option)
        self.set_options(options)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        option_list = self.app.query_one(FileListRightClickMenu)
        self.call_next(
            option_list.on_option_list_option_selected,
            OptionList.OptionSelected(self, event.option, event.option_index),
        )
        self.remove()

    @work
    async def on_blur(self, event: events.Blur) -> None:  # ty: ignore[invalid-method-override]
        from asyncio import sleep

        event.prevent_default().stop()
        await sleep(0)
        if not isinstance(self.app.focused, FileListRightClickMenu):
            self.display = False

    def on_key(self, event: events.Key) -> None:
        if check_key(event, config["keybinds"]["up_tree"]):
            event.prevent_default().stop()
            option_list = self.app.query_one(FileListRightClickMenu)
            option_list.focus()
