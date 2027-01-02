from __future__ import annotations

import errno
import os
import shutil
import stat
import subprocess
import sys
import time
import zipfile
from contextlib import closing
from functools import partial
from os import path
from pathlib import PurePath
from tempfile import TemporaryDirectory
from threading import get_ident
from typing import Any, Callable, Literal, TypeVar

from textual import events, work
from textual.app import ComposeResult
from textual.color import Gradient
from textual.containers import HorizontalGroup, VerticalGroup, VerticalScroll
from textual.geometry import clamp
from textual.reactive import reactive
from textual.renderables.bar import Bar as BarRenderable
from textual.screen import Screen, ScreenResultType
from textual.timer import Timer
from textual.types import UnusedParameter
from textual.widget import Widget
from textual.widgets import Label, ProgressBar
from textual.widgets._progress_bar import UNUSED

import rovr.screens as screens
from rovr import RESOURCE_PACKAGE
from rovr.classes.mixins import Action, Actionable
from rovr.classes.type_aliases import BarPanicDismissible, BarPanicNotify, CallableNone
from rovr.functions import archive as archive_utils
from rovr.functions import icons, sevenzip
from rovr.functions import path as path_utils
from rovr.functions.archive import MULTIARCHIVE_FORMATS, Algos, ArchiveOptions
from rovr.functions.cwd import getcwd
from rovr.functions.utils import ExitNow, check_cancel, is_being_used, should_cancel
from rovr.screens.yes_or_no import YesOrNo
from rovr.variables.constants import WIN32, config

P = TypeVar("P")
type ConflictAction = Literal["overwrite", "rename", "skip", "cancel"]
type PermissionPrompt = Callable[[CallableNone, str], bool]
type MemberResolver = Callable[..., tuple[str | None, bool]]


class ThickBar(BarRenderable):
    HALF_BAR_LEFT = "▐"
    BAR = "█"
    HALF_BAR_RIGHT = "▌"


class ProcessProgressBar(ProgressBar):
    _update_timer: Timer | None = None
    _finished: bool = False
    BAR_RENDERABLE = ThickBar

    def _on_mount(self, event: events.Mount) -> None:
        event.prevent_default()
        self.update()
        self._clock.reset()
        if not self._finished:
            self._update_timer = self.set_interval(1, self.update)

    def finish(self) -> None:
        self._finished = True
        if self._update_timer is not None:
            self._update_timer.stop()
            self._update_timer = None

    def _compute_percentage(self) -> float | None:
        if self.total:
            # i just didnt like how inaccurate 99.5% looks (it shows 100%, which is stupid af)
            return clamp(int(100 * (self.progress / self.total)) / 100, 0.0, 1.0)
        if self.total == 0:
            return 1.0
        return None


def is_link(item: str) -> bool:
    return path.islink(item) or path.isjunction(item)


def is_real_dir(item: str) -> bool:
    return not is_link(item) and path.isdir(item)


def unlink(item: str) -> None:
    if path.isjunction(item):
        os.rmdir(item)
    else:
        os.unlink(item)


def is_path_in_directory(parent: str, child: str, resolve: bool = True) -> bool:
    """Checks if the absolute path of a child is within the absolute path of a parent directory.
    Args:
        parent (str): The parent directory path.
        child (str): The child path to check.
        resolve (bool): Whether to resolve symbolic links and relative paths. Defaults to True.
    Returns:
        bool: True if the resolved child path is within the resolved parent directory, False otherwise.
    """
    func = path.realpath if resolve else path.abspath
    parent = path.normcase(func(parent))
    child = path.normcase(func(child))
    try:
        return path.commonpath([parent, child]) == parent
    except ValueError:
        return False


def helper_rename(target: str) -> str:
    """Helper function to rename a file or directory if it already exists.
    Args:
        target (str): The target file or directory path.
    Returns:
        str: The new name for the file or directory that does not conflict with existing names.
    """
    base_name, extension = path.splitext(target)
    tested_number = 1
    while True:
        new_name = f"{base_name} ({tested_number}){extension}"
        if not path.lexists(new_name):
            return new_name
        tested_number += 1


copy_func = partial(
    shutil.copy2 if config["settings"]["copy_includes_metadata"] else shutil.copy,
    follow_symlinks=False,
)


def display_path(item: str, relative_to: str) -> str:
    try:
        return path.relpath(item, relative_to)
    except Exception:
        return item


def panic_cancel(bar: ProgressBarContainer) -> bool:
    if should_cancel():
        bar.panic(bar_text="Worker Cancelled.")
        return True
    return False


class ProgressBarContainer(VerticalGroup, inherit_bindings=False):
    def __init__(
        self,
        total: int | None = None,
        label: str = "",
        text_interval: float = 0.25,
        advance_interval: float = 0,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(
            id=id,
            classes=classes,
            markup=False,
        )
        self.progress_bar = ProcessProgressBar(
            total=total,
            show_percentage=config["interface"]["show_progress_percentage"],
            show_eta=config["interface"]["show_progress_eta"],
        )
        self.icon_label = Label(id="icon")
        self.text_label = Label(label, id="label")
        self.label_container = HorizontalGroup(self.icon_label, self.text_label)
        self.text_interval = text_interval
        self.advance_interval = advance_interval
        self.__state: Literal["error", "done", "running"] = "running"
        self._advance_by: float = 0
        self._last_text_update: float | None = None
        self._last_advance: float | None = None
        self.in_thread = lambda: self.app._thread_id != get_ident()
        self._can_set_text: bool = True
        self._queued_text: tuple[str, bool] = ("", False)

    def compose(self) -> ComposeResult:
        yield self.label_container
        yield self.progress_bar

    def on_mount(self) -> None:
        self.progress_bar.gradient = self.get_gradient("default")

    def get_gradient(self: Widget, state: str) -> Gradient | None:
        gradient_colors = getattr(
            self.app.get_theme(self.app.theme),
            "bar_gradient",
            {},
        ).get(state)
        if gradient_colors is not None:
            try:
                return Gradient.from_colors(*reversed(gradient_colors))
            except ValueError:
                return None

    def call_safe(self, func: Callable[..., P], *args: Any, **kwargs: Any) -> P:
        if self.in_thread():
            return self.app.call_from_thread(func, *args, **kwargs)
        return func(*args, **kwargs)

    def set_text(self, label: str, is_path: bool = True, force: bool = False) -> None:
        """
        Updates the text label
        Args:
            label (str): The new label
            is_path (bool) = True: Whether the text is a path or not
        """
        self._queued_text = (label, is_path)
        if not (self.__state == "running" or force):
            return

        now = time.monotonic()
        if (
            not force
            and self._last_text_update is not None
            and now - self._last_text_update < self.text_interval
        ):
            return
        self._last_text_update = now

        if is_path:
            if config["interface"]["truncate_progress_file_path"]:
                parts = PurePath(label).parts
                if len(parts) > 1:
                    label = path.join(parts[0], *(p[0] for p in parts[1:-1]), parts[-1])
            label = path_utils.control(label)

        self.call_safe(self.text_label.update, label)

    def set_icon(self, icon: str) -> None:
        self.call_next(self.icon_label.update, icon)

    def set_progress(
        self,
        total: float | UnusedParameter = UNUSED,
        progress: float | UnusedParameter = UNUSED,
    ) -> None:
        self.call_safe(self.progress_bar.update, total=total, progress=progress)

    def advance(self, amount: float = 1) -> None:
        if self.__state != "running":
            return
        self._advance_by += amount
        now = time.monotonic()
        if (
            self._last_advance is not None
            and now - self._last_advance < self.advance_interval
        ):
            return
        self._last_advance = now
        self._flush_advance()

    def _flush_advance(self) -> None:
        amount, self._advance_by = self._advance_by, 0
        if not amount:
            return
        self.call_safe(self.progress_bar.advance, amount)

    def _set_panic_state(self, bar_text: str, notify: BarPanicNotify | None) -> None:
        self._flush_advance()
        if bar_text:
            self.set_text(bar_text, False, force=True)
        else:
            self.set_text(*self._queued_text, force=True)
        if self.progress_bar.total is None:
            self.progress_bar.update(total=1, progress=0)
        self.progress_bar.finish()
        self.add_class("error")
        self.progress_bar.gradient = self.get_gradient("error")
        assert isinstance(self.icon_label.content, str)
        self.set_icon(
            f"{self.icon_label.content} {icons.get_icon('general', 'close')[0]}"
        )

        if notify:
            self.notify(
                message=notify["message"], severity="error", title=notify["title"]
            )
        self.app.Clipboard.checker_wrapper()

    def panic(
        self,
        dismiss_with: BarPanicDismissible | None = None,
        notify: BarPanicNotify | None = None,
        bar_text: str = "",
        exceptions: list[tuple[str, Exception]] | tuple[str, Exception] | None = None,
        action: str = "handle",
    ) -> None:
        """Do something when an error occurs.
        Args:
            dismiss_with(dict): The message for the Dismissible screen (must contain `message` and `subtitle`)
            notify(dict): The notify message (must contain `message` and `title`)
            bar_text(str): The new text to update the label
            exceptions(list): A list of tuples containing the file and the exception that occurred
            action(str): The action that was being performed when the error occurred
        """
        was_running = self.__state == "running"
        if was_running:
            self.__state = "error"
            self.call_safe(self._set_panic_state, bar_text, notify)

        if isinstance(exceptions, tuple):
            exceptions = [exceptions]

        for file, exc in exceptions or []:
            self.notify(
                message=f"Failed to {action} {file} due to {exc!r}",
                severity="error",
                markup=False,
            )
            path_utils.dump_exc(self, exc)

        if dismiss_with and was_running:
            self.call_safe(
                self.app.push_screen,
                screens.Dismissible(
                    dismiss_with["message"], border_subtitle=dismiss_with["subtitle"]
                ),
            )

    def ok(self, text: str = "") -> None:
        """Do something when the process is successful.
        Args:
            text(str): The new text to update the label
        """
        if self.__state != "running":
            return
        if self.in_thread():
            self.app.call_from_thread(self.ok, text)
            return
        self.__state = "done"
        self._flush_advance()
        if text:
            self.set_text(text, False, force=True)
        else:
            self.set_text(*self._queued_text, force=True)
        if self.progress_bar.total is None:
            self.progress_bar.update(total=1, progress=1)
        else:
            self.progress_bar.update(progress=self.progress_bar.total)
        self.progress_bar.finish()
        self.add_class("done")
        assert isinstance(self.icon_label.content, str)
        self.set_icon(
            f"{self.icon_label.content} {icons.get_icon('general', 'check')[0]}"
        )
        self.app.Clipboard.checker_wrapper()

    def complete(self, action: str, errors: list[tuple[str, Exception]]) -> bool:
        if not errors:
            self.ok()
            return True
        message = f"Failed to {action} {len(errors)} items"
        self.panic(
            notify={"message": f"{message}.", "title": f"{action.capitalize()} Error"},
            bar_text=message,
            exceptions=errors,
            action=action,
        )
        return False


class ProcessContainer(Actionable, VerticalScroll):
    key_contexts = ("processes", "scroll")
    theme: reactive[str] = reactive("textual-dark")
    ACTIONS = [Action("delete", config["keybinds"]["delete"])]

    def __init__(self) -> None:
        super().__init__(id="processes")

    def mount_bar(
        self,
        label: str,
        icon: str,
        *,
        total: int | None = None,
        advance_interval: float = 0,
    ) -> ProgressBarContainer:
        bar = ProgressBarContainer(
            label=label, classes="active", total=total, advance_interval=advance_interval
        )
        self.app.call_from_thread(self.mount, bar, before=0)
        bar.set_icon(icons.get_icon("general", icon)[0])
        return bar

    def get_conflict_resolver(self) -> Callable[..., ConflictAction]:
        remembered: ConflictAction | None = None

        def ask(
            message: str,
            *,
            allow_overwrite: bool,
            border_subtitle: str,
            border_title: str = "",
        ) -> ConflictAction:
            nonlocal remembered
            if remembered is not None and (allow_overwrite or remembered != "overwrite"):
                return remembered
            response: screens.FileNameConflict.ReturnType = self.push_screen(
                screens.FileNameConflict(
                    message,
                    border_title=border_title,
                    border_subtitle=border_subtitle,
                    allow_overwrite=allow_overwrite,
                )
            )
            if response["same_for_next"]:
                remembered = response["value"]
            return response["value"]

        return ask

    def watch_theme(self, theme: str) -> None:
        error_gradient = ProgressBarContainer.get_gradient(self, "error")
        default_gradient = ProgressBarContainer.get_gradient(self, "default")

        for bar in self.query(ProgressBarContainer):
            if bar.has_class("error") and error_gradient:
                bar.progress_bar.gradient = error_gradient
            elif default_gradient:
                bar.progress_bar.gradient = default_gradient
            else:
                bar.progress_bar.gradient = None

    def handle_file_in_use_error(
        self,
        action_on_file_in_use: str,
        item_display_name: str,
        retry_func: Callable[[], Any],
    ) -> tuple[str, str]:
        """Ask how to handle an item in use and retry when requested.

        Returns:
            The action for this item and the remembered action for later items.

        Raises:
            PermissionError: The retry failed for a reason other than file use.
            OSError: The retry failed for a reason other than file use.
        """
        default_action = action_on_file_in_use
        action = default_action

        while True:
            if action == "ask":
                response: screens.FileInUse.ReturnType = self.app.call_from_thread(
                    self.app.push_screen_wait,
                    screens.FileInUse(
                        "The file appears to be open elsewhere and cannot be changed."
                        f"\nPath: {item_display_name}"
                    ),
                )
                action = response["value"]
                if response["toggle"]:
                    default_action = action

            if action != "try_again":
                return action, default_action

            try:
                retry_func()
                return action, default_action
            except FileNotFoundError:
                return action, default_action
            except (PermissionError, OSError) as exc:
                if not is_being_used(exc):
                    raise
                # A remembered retry gets one attempt, then asks instead of looping.
                action = "ask"

    @work(thread=True)
    def delete_files(self, files: list[str]) -> None:
        """Permanently remove files from the filesystem, bypassing the recycle bin.

        Args:
            files (list[str]): List of file paths to remove.
        """

        def work_size(item: str) -> int:
            if not is_real_dir(item):
                return 1
            size = 1
            for root, dirs, file_names in os.walk(item, topdown=True):
                size += len(dirs) + len(file_names)
                dirs[:] = [name for name in dirs if not is_link(path.join(root, name))]
            return size

        bar = self.mount_bar(
            "Getting files to delete...", "delete", advance_interval=0.25
        )
        bar.set_progress(total=sum(map(work_size, files)))
        errors: list[tuple[str, Exception]] = []

        action_on_file_in_use = "ask"

        def remove_file(item: str) -> bool:
            nonlocal action_on_file_in_use

            bar.set_text(item)
            try:
                unlink(item)
            except PermissionError as exc:
                if is_being_used(exc) and WIN32:
                    try:
                        action, action_on_file_in_use = self.handle_file_in_use_error(
                            action_on_file_in_use, item, partial(unlink, item)
                        )
                    except Exception as retry_exc:
                        errors.append((item, retry_exc))
                        return True
                    if action == "cancel":
                        bar.panic(bar_text="Deletion cancelled.")
                        return False
                    if action == "skip":
                        bar.advance()
                        return True
                elif is_being_used(exc):
                    raise
                elif path_utils.force_obtain_write_permission(item):
                    try:
                        unlink(item)
                    except Exception as retry_exc:
                        errors.append((item, retry_exc))
                        return True
                else:
                    errors.append((item, exc))
                    return True
            except FileNotFoundError:
                pass
            except Exception as exc:
                errors.append((item, exc))
                return True

            bar.advance()
            return True

        for file in files:
            if panic_cancel(bar):
                # use break so errors can still be reported if any
                break
            if not path.lexists(file):
                # ignore
                bar.advance()
                continue
            if is_real_dir(file):
                bar.set_text(file)
                if shutil.rmtree.avoids_symlink_attacks:
                    size = work_size(file)

                    def onexc(
                        func: Callable[..., Any], item: str, exc: BaseException
                    ) -> None:
                        if isinstance(exc, Exception):
                            errors.append((item, exc))
                        else:
                            raise exc

                    shutil.rmtree(file, onexc=onexc)
                    bar.advance(size)
                    continue
                directories: list[str] = []
                for root, dirs, file_names in os.walk(file, topdown=True):
                    for name in file_names:
                        if panic_cancel(bar):
                            return
                        file_path = path.join(root, name)
                        if not remove_file(file_path):
                            return
                    for name in list(dirs):
                        if panic_cancel(bar):
                            return
                        dir_path = path.join(root, name)
                        if is_link(dir_path):
                            dirs.remove(name)
                            if not remove_file(dir_path):
                                return
                        else:
                            directories.append(dir_path)
                for dir_path in reversed(directories):
                    bar.set_text(dir_path)
                    try:
                        os.rmdir(dir_path)
                        bar.advance()
                    except OSError as exc:
                        if exc.errno != errno.ENOTEMPTY:
                            errors.append((dir_path, exc))
                if panic_cancel(bar):
                    break
                bar.set_text(file)
                try:
                    os.rmdir(file)
                    bar.advance()
                except FileNotFoundError:
                    # it's gone, so why care?
                    bar.advance()
                except OSError as exc:
                    if exc.errno != errno.ENOTEMPTY:
                        errors.append((file, exc))
            elif not remove_file(file):
                return
        if not files:
            # this cannot happen, but just as an easter egg
            bar.ok("Successfully deleted nothing!")
        else:
            bar.complete("delete", errors)

        import gc

        gc.collect()

    @work(thread=True)
    def trash_files(self, files: list[str]) -> None:
        """Send files to the recycle bin.

        Folders are recycled as-is, so that a selected folder becomes a single
        trash entry instead of one entry per file it contains (recursively)

        Args:
            files (list[str]): List of top-level file/folder paths to trash.
        """
        if not config["settings"]["use_recycle_bin"]:
            self.notify("Recycle Bin is disabled in settings.", severity="warning")
            return
        from pytrash import RecycleBin

        recycle_bin = RecycleBin()
        bar = self.mount_bar(
            "Getting files to trash...",
            "trash",
            total=len(files) + 1,
            advance_interval=0.1,
        )
        failed: list[tuple[str, Exception]] = []
        action_on_file_in_use = "ask"
        for file in files:
            if panic_cancel(bar):
                break
            bar.set_text(file)
            if not path.lexists(file):
                # ignore
                bar.advance()
                continue
            try:
                file = path.normpath(file)
                recycle_bin.recycle([file])
                bar.advance()
            except FileNotFoundError:
                # it's gone, so why care?
                bar.advance()
            except (PermissionError, OSError) as exc:
                is_file_in_use = is_being_used(exc)
                if is_file_in_use and WIN32:
                    try:
                        action, action_on_file_in_use = self.handle_file_in_use_error(
                            action_on_file_in_use,
                            file,
                            lambda: recycle_bin.recycle([file]),
                        )
                        if action == "cancel":
                            bar.panic(bar_text="Trashing cancelled.")
                            return
                        bar.advance()
                    except Exception as retry_exc:
                        retry_exc.__cause__ = exc
                        failed.append((file, retry_exc))
                elif path_utils.force_obtain_write_permission(file):
                    try:
                        recycle_bin.recycle([file])
                        bar.advance()
                    except Exception as e:
                        failed.append((file, e))
                else:
                    failed.append((file, exc))
            except Exception as exc:
                failed.append((file, exc))
        bar.complete("trash", failed)

        import gc

        gc.collect()

    @work(thread=True)
    def create_archive(self, files: list[str], options: ArchiveOptions) -> None:
        start = getcwd()
        archive_name = path_utils.normalise(start, options.path)
        algo = options.algo
        files = [path.normpath(path.join(start, file)) for file in files]
        bar = self.mount_bar("Getting files to archive...", "zip", advance_interval=0.25)
        try:
            if not files:
                raise ValueError("No files selected")
            previous = os.lstat(archive_name) if path.lexists(archive_name) else None
            if any(
                path.normcase(file) == path.normcase(archive_name)
                or (previous is not None and path.samestat(previous, os.lstat(file)))
                or is_path_in_directory(file, path.dirname(archive_name))
                for file in files
            ):
                raise ValueError("Choose an archive path outside the selected files.")
            if previous and not self.push_screen(
                YesOrNo(f"Replace {archive_name}?", destructive=True)
            ):
                raise ExitNow
            fmt = sevenzip.get_info().formats.get(algo)
            with path_utils.HiddenTemporaryDirectory(path.dirname(archive_name)) as temp:
                output = path.join(temp, path.basename(archive_name))
                if fmt:
                    bar.set_text(f"Creating {archive_name}", is_path=False)
                    result = sevenzip.create_archive(
                        files,
                        output,
                        fmt,
                        options,
                        cwd=start,
                        on_progress=lambda val: bar.set_progress(progress=val, total=100),
                    )
                    result.check()
                elif algo in MULTIARCHIVE_FORMATS:
                    if (
                        options.password
                        or options.encrypt_names
                        or options.absolute_paths
                        or options.method
                    ):
                        raise ValueError("The selected archive options require 7-Zip.")
                    self._create_multiarchive(
                        files, output, algo, options.level, start, bar
                    )
                else:
                    raise ValueError(f"Unsupported archive format: {algo}")
                check_cancel()
                # 7z a updates existing archives. Only publish a fresh, complete file.
                if previous is not None:
                    if stat.S_ISREG(previous.st_mode):
                        os.chmod(output, previous.st_mode & 0o777)
                    if not path_utils.same_stat(os.lstat(archive_name), previous):
                        raise FileExistsError(f"Destination changed: {archive_name}")
                archive_utils.publish_archive_file(
                    output, archive_name, previous is not None
                )
        except ExitNow:
            bar.panic(bar_text="Compression cancelled.")
        except Exception as exc:
            bar.panic(
                notify={"title": "Archive Error", "message": str(exc)},
                bar_text=f"Failed to create {archive_name}",
            )
        else:
            bar.ok()

    def _create_multiarchive(
        self,
        files: list[str],
        archive_name: str,
        algo: Algos,
        level: int,
        start: str,
        bar: ProgressBarContainer,
    ) -> None:
        from multiarchive import Archive

        files_to_archive: list[path_utils.FileObj] = []
        for file in files:
            check_cancel()
            objs = path_utils.get_recursive_files(file, True)
            if objs == ([], []):
                # likely because empty folder, if so, add the folder itself
                files_to_archive.append({
                    "path": file,
                    "relative_loc": path.relpath(file, start),
                })
                continue
            files_to_archive.extend(objs[0])
            files_to_archive.extend(
                {
                    "path": folder,
                    "relative_loc": (
                        path.relpath(folder, start) if path.isabs(folder) else folder
                    ),
                }
                for folder in objs[1]
                if not os.listdir(folder)
            )

        sizes = [
            path.getsize(obj["path"]) if path.isfile(obj["path"]) else 0
            for obj in files_to_archive
        ]
        bar.set_progress(total=sum(sizes) + 1, progress=0)
        with Archive(archive_name, algo, "w", level, strict_timestamps=False) as archive:
            for obj, size in zip(files_to_archive, sizes):
                check_cancel()
                bar.set_text(display_path(obj["path"], start))
                if algo == "zip":
                    info = zipfile.ZipInfo.from_file(
                        obj["path"], obj["relative_loc"], strict_timestamps=False
                    )
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info.compress_level = level
                    target = archive.open(info, "w")
                    assert target is not None
                    with target:
                        if not info.is_dir():
                            with open(obj["path"], "rb") as source:
                                while chunk := source.read(1024 * 1024):
                                    check_cancel()
                                    target.write(chunk)
                                    bar.advance(len(chunk))
                else:
                    archive.add(obj["path"], obj["relative_loc"])
                    bar.advance(size)

    def _ask_archive_password(self, retry: bool) -> str:
        password = self.push_screen(
            screens.ModalInput(
                border_title="Incorrect password. Try again"
                if retry
                else "Enter password for archive",
                border_subtitle="Escape to cancel",
                password=True,
                allow_initial=False,
            )
        )
        if not password or should_cancel():
            raise ExitNow
        return password

    def _get_permission_prompt(self) -> PermissionPrompt:
        permissionres: Literal["try_again", "cancel", "skip"] | None = None

        def run_with_permission_prompt(func: CallableNone, path_str: str) -> bool:
            nonlocal permissionres
            use_remembered = True
            while True:
                try:
                    func()
                    return True
                except PermissionError:
                    action = permissionres if use_remembered else None
                    if action is None:
                        response: screens.FileInUse.ReturnType = self.push_screen(
                            screens.FileInUse(
                                f"Permission denied while extracting:\n{path_str}",
                                border_title="Permission Error",
                            ),
                        )
                        action = response["value"]
                        if response["toggle"]:
                            permissionres = action
                    if action == "skip":
                        return False
                    if action == "cancel":
                        raise ExitNow

                    retry_target = (
                        path_str if path.lexists(path_str) else path.dirname(path_str)
                    )
                    if retry_target:
                        path_utils.force_obtain_write_permission(retry_target)
                    # Do not loop forever when a remembered retry keeps failing.
                    use_remembered = False

        return run_with_permission_prompt

    def _get_member_resolver(
        self,
        destination_path: str,
        allow_absolute: bool,
        run_with_permission_prompt: PermissionPrompt,
    ) -> MemberResolver:
        ask_conflict = self.get_conflict_resolver()
        directory_targets: dict[str, str | None] = {}

        def resolve_conflict(target: str, is_dir: bool) -> tuple[str | None, bool]:
            if not path.lexists(target):
                return target, False
            existing_is_dir = is_real_dir(target)
            if is_dir and existing_is_dir:
                return target, False
            shown = (
                display_path(target, destination_path)
                if is_path_in_directory(destination_path, target, False)
                else target
            )
            action = ask_conflict(
                f"{shown} already exists in destination.\nWhat do you want to do?",
                border_subtitle=f"Extracting to {destination_path}",
                allow_overwrite=is_dir == existing_is_dir,
            )
            if action == "cancel":
                raise ExitNow
            if action == "skip":
                return None, False
            if action == "rename":
                return helper_rename(target), False
            return target, True

        def resolve_directory(directory: str, root: str, mode: int = 0o777) -> str | None:
            relative = path.relpath(directory, root)
            if relative == path.curdir:
                return root

            original = target = root
            for part in relative.split(path.sep):
                original = path.join(original, part)
                key = path.normcase(original)
                if key not in directory_targets:
                    candidate = path.join(target, part)
                    resolved, _ = resolve_conflict(candidate, is_dir=True)
                    if resolved is not None:
                        if is_link(resolved):
                            raise ValueError(f"Cannot extract through link: {resolved}")
                        permissions = mode if original == directory else 0o777
                        if not run_with_permission_prompt(
                            partial(os.makedirs, resolved, permissions, exist_ok=True),
                            resolved,
                        ):
                            resolved = None
                    directory_targets[key] = resolved
                resolved = directory_targets[key]
                if resolved is None:
                    return None
                if not is_real_dir(resolved):
                    raise ValueError(f"Unsafe extraction directory: {resolved}")
                target = resolved
            return target

        def resolve_member(
            name: PurePath, is_dir: bool, mode: int = 0o777
        ) -> tuple[str | None, bool]:
            root = (
                name.anchor if allow_absolute and name.is_absolute() else destination_path
            )
            relative = name.relative_to(name.anchor) if name.anchor else name
            original = path.abspath(path.join(root, relative))
            if not is_path_in_directory(root, original, False):
                raise ValueError(f"Archive path escapes the destination: {name}")
            if is_dir:
                return resolve_directory(original, root, mode), False
            if path.normcase(original) == path.normcase(root):
                raise ValueError(f"Invalid archive path: {name}")
            parent = resolve_directory(path.dirname(original), root)
            if parent is None:
                return None, False
            return resolve_conflict(path.join(parent, path.basename(original)), False)

        return resolve_member

    @work(thread=True)
    def extract_archive(
        self,
        archive_path: str,
        destination_path: str,
        allow_links: bool = False,
        allow_absolute: bool = False,
    ) -> None:
        """Extract an archive, optionally restoring external links and absolute paths."""  # noqa: DOC501
        bar = self.mount_bar("Preparing to extract...", "open")
        archive_path = path.abspath(archive_path)
        destination_path = path.abspath(destination_path)
        try:
            os.makedirs(destination_path, exist_ok=True)
        except OSError as e:
            bar.panic(
                notify={
                    "title": "Destination Error",
                    "message": f"Failed to create destination {destination_path} due to {e!r}",
                },
                bar_text=f"Couldn't create {destination_path}",
                exceptions=(destination_path, e),
            )
            return

        run_with_permission_prompt = self._get_permission_prompt()
        resolve_member = self._get_member_resolver(
            destination_path, allow_absolute, run_with_permission_prompt
        )

        def check_link(target: str, link: str) -> None:
            if not allow_links and (
                path.isabs(link)
                or not is_path_in_directory(
                    destination_path, path.join(path.dirname(target), link)
                )
            ):
                raise ValueError(f"Unsafe archive link: {target} -> {link}")

        def move_staged(staging: str, password: str | None) -> None:
            names = (
                sevenzip.staged_names(archive_path, staging, password)
                if allow_absolute
                else {}
            )
            for entry, name, is_dir in sevenzip.staged_members(staging, names):
                bar.set_text(str(name))
                if is_dir:
                    resolve_member(
                        name, True, entry.stat(follow_symlinks=False).st_mode & 0o777
                    )
                    continue
                target, overwrite = resolve_member(name, False)
                if target is None:
                    continue
                if entry.is_symlink():
                    link = os.readlink(entry.path)
                    check_link(target, link)
                    # 7-Zip prefixes absolute link targets with its output directory.
                    if path.isabs(link) and is_path_in_directory(staging, link, False):
                        os.unlink(entry.path)
                        os.symlink(path.sep + path.relpath(link, staging), entry.path)
                elif not entry.is_file(follow_symlinks=False):
                    raise ValueError(f"Unsupported archive entry: {entry.name}")
                run_with_permission_prompt(
                    partial(
                        archive_utils.publish_archive_file, entry.path, target, overwrite
                    ),
                    target,
                )

        try:
            if not sevenzip.is_available() or not self._extract_7z(
                archive_path, destination_path, bar, allow_links, move_staged
            ):
                self._extract_multiarchive(
                    archive_path,
                    bar,
                    resolve_member,
                    check_link,
                    run_with_permission_prompt,
                )
        except ExitNow:
            bar.panic(bar_text="Extraction cancelled.")
        except Exception as exc:
            bar.panic(
                notify={
                    "message": f"Failed to extract archive {archive_path} due to {exc!r}",
                    "title": "Archive Error",
                },
                bar_text=f"{type(exc).__name__} found when extracting archive",
            )
            path_utils.dump_exc(self, exc)
        else:
            bar.ok()

    def _extract_7z(
        self,
        archive_path: str,
        destination_path: str,
        bar: ProgressBarContainer,
        allow_links: bool,
        move_staged: Callable[[str, str | None], None],
    ) -> bool:
        password = None
        while True:
            # A failed password attempt can leave partial files behind.
            with path_utils.HiddenTemporaryDirectory(destination_path) as temp:
                bar.set_text(f"Extracting {archive_path}", is_path=False)
                result = sevenzip.extract_archive(
                    archive_path,
                    temp,
                    password,
                    lambda val: bar.set_progress(progress=val, total=100),
                    allow_links,
                )
                check_cancel()
                if not result.needs_password:
                    if result.unsupported:
                        return False
                    result.check()
                    move_staged(temp, password)
                    return True
            password = self._ask_archive_password(password is not None)

    def _extract_multiarchive(
        self,
        archive_path: str,
        bar: ProgressBarContainer,
        resolve_member: MemberResolver,
        check_link: Callable[[str, str], None],
        run_with_permission_prompt: PermissionPrompt,
    ) -> None:
        from multiarchive import Archive, ArchiveMemberInfo

        password = None
        while True:
            try:
                archive = Archive.open_archive(archive_path, "r", pwd=password)
                break
            except (KeyError, ValueError) as exc:
                if not archive_utils.password_required(exc):
                    raise
                password = self._ask_archive_password(password is not None).encode()

        def read_link(member: ArchiveMemberInfo) -> str:
            if member.link_target is not None:
                return member.link_target
            # ZIP and older RAR store the target as file data. Bound the read.
            source = archive.open(member)
            if source is None:
                raise ValueError(f"Missing link target: {member.name}")
            with source:
                data = source.read(4097)
            if len(data) > 4096:
                raise ValueError(f"Link target too long: {member.name}")
            return os.fsdecode(data)

        def extract_member(
            member: ArchiveMemberInfo, target_path: str, overwrite: bool
        ) -> None:
            nonlocal extracted_bytes
            with path_utils.HiddenTemporaryDirectory(path.dirname(target_path)) as temp:
                output = path.join(temp, "member")
                if member.kind == "symlink":
                    link = read_link(member)
                    check_link(target_path, link)
                    os.symlink(link, output)
                else:
                    source = archive.open(member)
                    if not source:
                        return
                    with source, open(output, "wb") as target:
                        copied = 0
                        while chunk := source.read(1024 * 1024):
                            check_cancel()
                            target.write(chunk)
                            copied += len(chunk)
                            if copied > extracted_bytes:
                                bar.advance(copied - extracted_bytes)
                                extracted_bytes = copied
                check_cancel()
                archive_utils.publish_archive_file(output, target_path, overwrite)

        with closing(archive):
            members = archive.infolist()
            bar.set_progress(
                total=sum(member.uncompressed_size for member in members) + 1,
                progress=0,
            )
            for member in members:
                check_cancel()
                bar.set_text(member.name)
                target, overwrite = resolve_member(PurePath(member.name), member.is_dir)
                extracted_bytes = 0
                if not member.is_dir and target is not None:
                    if member.kind == "junction":
                        raise ValueError(f"Cannot extract junction: {member.name}")
                    run_with_permission_prompt(
                        partial(extract_member, member, target, overwrite), target
                    )
                if extracted_bytes < member.uncompressed_size:
                    bar.advance(member.uncompressed_size - extracted_bytes)

    @work(thread=True)
    def paste_items(
        self, type_of_selection: Literal["copy", "cut"], paths: list[str], dest: str = ""
    ) -> None | Literal[True]:
        dest = path.abspath(dest or getcwd())
        bar = self.mount_bar(
            f"Getting items to {'move' if type_of_selection == 'cut' else 'copy'}",
            type_of_selection,
        )
        sources = list(
            {path.normcase(path.abspath(p)): path.normpath(p) for p in paths}.values()
        )

        # A selected directory already includes any selected descendants.
        # because of ipc allowing it to happen
        sources = [
            source
            for source in sources
            if not any(
                source != other
                and is_real_dir(other)
                and is_path_in_directory(other, source, False)
                for other in sources
            )
        ]

        work_sizes: dict[str, int] = {}

        def work_size(item: str) -> int:
            key = path.normcase(path.abspath(item))
            if key in work_sizes:
                return work_sizes[key]
            if not is_real_dir(item):
                work_sizes[key] = 1
                return 1
            try:
                entries = list(os.scandir(item))
            except OSError:
                work_sizes[key] = 1
                return 1
            size = sum(work_size(entry.path) for entry in entries) or 1
            work_sizes[key] = size
            return size

        bar.set_progress(total=sum(map(work_size, sources)) + 1, progress=0)

        errors: list[tuple[str, Exception]] = []
        if path.lexists(dest) and not path.isdir(dest):
            self.notify(
                f"Paste destination is not a directory: {dest}",
                title="Paste Error",
                severity="error",
                markup=False,
            )
            bar.panic(bar_text="Invalid paste destination")
            return
        ask_conflict = self.get_conflict_resolver()
        action_on_file_in_use = "ask"

        def transfer(source: str, destination: str) -> bool:
            if should_cancel():
                raise ExitNow
            if not path.lexists(source):
                bar.advance(work_size(source))
                return True

            bar.set_text(display_path(destination, dest))
            source_is_dir = is_real_dir(source)
            created_directory = False

            def copy_link(link_path: str) -> None:
                if path.isjunction(source):
                    # #luv_windows
                    target = path.realpath(source)
                    if target.startswith("\\\\?\\UNC\\"):
                        target = f"\\\\{target[8:]}"
                    elif target.startswith("\\\\?\\"):
                        target = target[4:]
                    result = subprocess.run(
                        'mklink /J "%ROVR_JUNCTION_DESTINATION%" "%ROVR_JUNCTION_TARGET%"',
                        shell=True,
                        capture_output=True,
                        env=os.environ
                        | {
                            "ROVR_JUNCTION_DESTINATION": link_path,
                            "ROVR_JUNCTION_TARGET": target,
                        },
                        text=True,
                    )
                    if result.returncode:
                        raise OSError(result.stderr.strip() or result.stdout.strip())
                    return

                target = os.readlink(source)
                target_is_directory = path.isdir(source) or bool(
                    getattr(os.lstat(source), "st_file_attributes", 0)
                    & stat.FILE_ATTRIBUTE_DIRECTORY
                )
                try:
                    os.symlink(
                        target,
                        link_path,
                        target_is_directory=target_is_directory,
                    )
                except OSError as exc:
                    sudo = (
                        shutil.which("sudo")
                        if getattr(exc, "winerror", None) == 1314
                        else None
                    )
                    if not sudo:
                        bar.panic(
                            notify={
                                "message": "Failed to create a symbolic link. "
                                "You may need to run this program with elevated privileges (or have sudo.exe)",
                                "title": "Symlink Error",
                            },
                            bar_text="Failed to create a symbolic link. "
                            "You may need to run this program with elevated privileges.",
                            exceptions=[(source, exc)],
                            action="paste",
                        )
                        raise ExitNow from exc
                    if RESOURCE_PACKAGE != "rovr":
                        pyexec: str | None = (
                            shutil.which("python")
                            or shutil.which("python3")
                            or shutil.which("py")
                            or shutil.which("py3")
                        )
                        if pyexec is None:
                            bar.panic(
                                notify={
                                    "message": "Failed to find a Python executable to run with elevated privileges.",
                                    "title": "Symlink Error",
                                },
                                bar_text="Failed to find a Python executable to run with elevated privileges.",
                                exceptions=[(source, exc)],
                                action="paste",
                            )
                            raise ExitNow from exc
                    else:
                        pyexec = sys.executable
                    command = [
                        sudo,
                        pyexec,
                        "-c",
                        "import os,sys;os.symlink(sys.argv[1],sys.argv[2],target_is_directory=sys.argv[3]=='1')",
                        target,
                        link_path,
                        str(int(target_is_directory)),
                    ]
                    if self.push_screen(
                        YesOrNo(
                            "Creating a symbolic link requires elevated privileges."
                            "\nI'm going to run this command, and UAC will prompt you."
                            f"\n{subprocess.list2cmdline(command)}"
                            "\nYou can reject this prompt or UAC and the symlink creation will be cancelled.",
                            border_title=f"{type_of_selection.capitalize()} a symlink",
                            destructive=False,
                        )
                    ):
                        out = subprocess.run(
                            command,
                            capture_output=True,
                        )
                        if out.returncode:
                            bar.panic(
                                bar_text="UAC declined elevation to create a symlink",
                                exceptions=[(source, exc)],
                                action="paste",
                            )
                            raise ExitNow from exc
                    else:
                        bar.panic(
                            bar_text="Declined elevation to create a symlink",
                            exceptions=[(source, exc)],
                            action="paste",
                        )
                        raise ExitNow from exc

            if path.lexists(destination):
                destination_is_dir = is_real_dir(destination)
                try:
                    same_path = path.samefile(source, destination)
                except OSError:
                    same_path = False

                action = ask_conflict(
                    "The destination already contains an item with this name.\n"
                    "What do you want to do?",
                    border_title=display_path(destination, dest),
                    border_subtitle=(
                        f"{'Moving' if type_of_selection == 'cut' else 'Copying'} "
                        f"from {path.dirname(source)}"
                    ),
                    allow_overwrite=(
                        type_of_selection == "copy"
                        and source_is_dir == destination_is_dir
                        and not same_path
                    ),
                )
                if action == "cancel":
                    raise ExitNow
                if action == "skip" and not (
                    type_of_selection == "copy"
                    and source_is_dir
                    and destination_is_dir
                    and not same_path
                ):
                    bar.advance(work_size(source))
                    return False
                if action == "rename":
                    destination = helper_rename(destination)
                    bar.set_text(display_path(destination, dest))
                elif not (source_is_dir and destination_is_dir):
                    if path.islink(source):
                        with TemporaryDirectory(dir=path.dirname(destination)) as tmp:
                            temp_link = path.join(tmp, "link")
                            copy_link(temp_link)
                            os.replace(temp_link, destination)
                        bar.advance()
                        return True
                    unlink(destination)

            if not path.lexists(destination):
                # Avoid walking whole trees when no merge or nested conflict is needed.
                os.makedirs(path.dirname(destination), exist_ok=True)
                if type_of_selection == "cut":
                    shutil.move(source, destination)
                    bar.advance(work_size(source))
                    return True
                if source_is_dir:
                    os.mkdir(destination)
                    created_directory = True
                else:
                    if is_link(source):
                        copy_link(destination)
                    else:
                        copy_func(source, destination)
                    bar.advance()
                if not source_is_dir:
                    return True

            complete = True
            entries = list(os.scandir(source))
            if not entries:
                bar.advance()
            for entry in entries:
                if not transfer(entry.path, path.join(destination, entry.name)):
                    complete = False
            # A skipped child must remain at its source during a cut.
            if type_of_selection == "cut" and complete:
                os.rmdir(source)
            elif created_directory and config["settings"]["copy_includes_metadata"]:
                shutil.copystat(source, destination, follow_symlinks=False)
            return complete

        for source in sources:
            if panic_cancel(bar):
                return
            if not path.lexists(source):
                bar.advance(work_size(source))
                continue
            destination = path.join(dest, path.basename(path.normpath(source)))
            # Copying into a descendant would recursively consume the new copy.
            if is_real_dir(source) and (
                is_path_in_directory(source, dest, False)
                or is_path_in_directory(source, dest)
            ):
                errors.append((
                    source,
                    ValueError("Cannot paste a directory inside itself"),
                ))
                bar.advance(work_size(source))
                continue

            try:
                transfer(source, destination)
            except ExitNow:
                bar.panic(bar_text="Pasting cancelled.")
                return
            except (PermissionError, OSError) as exc:
                if is_being_used(exc) and WIN32:
                    try:
                        action, action_on_file_in_use = self.handle_file_in_use_error(
                            action_on_file_in_use,
                            source,
                            lambda: transfer(source, destination),
                        )
                    except ExitNow:
                        bar.panic(bar_text="Pasting cancelled.")
                        return
                    except Exception as retry_exc:
                        errors.append((source, retry_exc))
                    else:
                        if action == "cancel":
                            bar.panic(bar_text="Pasting cancelled.")
                            return
                else:
                    errors.append((source, exc))
            except Exception as exc:
                errors.append((source, exc))

        if bar.complete("paste", errors):
            return True

    @work(thread=True)
    def remote_download(self, uris: list[str], paths: list[str]) -> None:
        """Pull from remote uris

        Args:
            uris (list[str]): A list of uris to download from

        Raises:
            HTTPError: If the request fails
        """
        from contextlib import ExitStack
        from urllib import error, request

        chunk_size = 1024 * 1024

        dest = getcwd()
        bar = self.mount_bar("Downloading items...", "down", total=len(uris) + 1)

        with ExitStack() as stack:
            reqs = (
                request.Request(uri, headers={"User-Agent": "Mozilla/5.0"})
                for uri in uris
            )

            opened: list[tuple[Any, str, int]] = []
            failures: list[tuple[str, Exception]] = []
            for req, filename in zip(reqs, paths):
                full_path = (
                    filename if path.isabs(filename) else path.join(dest, filename)
                )
                bar.set_text(display_path(full_path, dest))
                try:
                    resp: Any = stack.enter_context(request.urlopen(req, timeout=5))
                    if resp.status != 200:
                        raise error.HTTPError(
                            resp.url,
                            resp.status,
                            resp.reason,
                            resp.headers,
                            None,
                        )
                    opened.append((resp, full_path, resp.length))
                except Exception as e:
                    failures.append((filename, e))
                    if isinstance(e, error.HTTPError):
                        bar.set_text(e.msg)
                    elif isinstance(e, error.URLError):
                        bar.set_text(str(e.reason))
                    else:
                        bar.set_text(f"Failed to open {filename}: {e}. Skipping...")

            # set the max of progress bar to be total size of all successfully opened files
            bar.set_progress(
                sum((size or 1) for _, _, size in opened) + len(failures) + 1
            )

            for resp, filename, size in opened:
                bar.set_text(display_path(filename, dest))
                try:
                    with open(filename, "wb") as file:
                        while chunk := resp.read(chunk_size):
                            if should_cancel():
                                bar.panic(bar_text="Download cancelled.")
                                return
                            file.write(chunk)
                            if size:
                                bar.advance(len(chunk))
                    if not size:
                        bar.advance()
                except (error.URLError, error.HTTPError, OSError) as e:
                    # Handles network drops midway through an active stream or disk write errors
                    failures.append((filename, e))
                    bar.set_text(f"Error reading/saving {path.basename(filename)}: {e}")
                    continue
            bar.complete("download", failures)

    def action_delete(self) -> None:
        self.remove_children(".done, .error")

    def push_screen(self, screen: Screen) -> ScreenResultType:
        """Push a screen onto the screen stack.

        Args:
            screen (Screen): The screen to push.

        Returns:
            ScreenResultType: The result of the screen when it is popped off the stack.
        """
        return self.app.call_from_thread(self.app.push_screen_wait, screen)
