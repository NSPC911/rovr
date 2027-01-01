from __future__ import annotations

import asyncio
import base64
import os
import re
import stat
import sys
from contextlib import contextmanager, suppress
from functools import lru_cache, partial
from os import path
from tempfile import TemporaryDirectory
from typing import Any, Callable, Generator, Literal, TypedDict, overload

import oslex
from rich.console import Console
from textual import work
from textual.app import App
from textual.dom import DOMNode

from rovr import pprint
from rovr.classes.config import (
    _RightClickIf,
    _RovrConfigSettingsOpenersGroupsAdditionalpropertiesItemOneof1If,
)
from rovr.classes.type_aliases import Command, RaiseNow, SortByOptions
from rovr.variables.constants import WIN32, log_name
from rovr.variables.maps import CONTROL_PICTURES

from .drive_workers import normalise
from .icons import get_icon_for_file, get_icon_for_folder

PATH_SEPARATORS = (path.sep, path.altsep) if path.altsep else (path.sep,)
natsort_compiled = re.compile(r"(\d+)")


def sanitize_path_input(value: str) -> str:
    from pathvalidate import sanitize_filename, sanitize_filepath

    if altsep := path.altsep:
        value = value.replace(altsep, path.sep)
        sanitized = sanitize_filepath(value, platform="auto")
        if value.endswith(path.sep) and not sanitized.endswith(path.sep):
            sanitized += path.sep
        return sanitized

    # pathvalidate's filepath sanitizer treats backslashes as separators on POSIX too.
    return path.sep.join(
        sanitize_filename(part, platform="auto") if part not in ("", ".", "..") else part
        for part in value.split(path.sep)
    )


@lru_cache(maxsize=2048)
def _natsort(key: str) -> tuple[str | int, ...]:
    return tuple(
        int(text) if text.isdigit() else text for text in natsort_compiled.split(key)
    )


def natsort(key: str, cache: bool = True) -> tuple[str | int, ...]:
    if cache:
        return _natsort(key)
    return _natsort.__wrapped__(key)


def is_hidden_file(entry: os.DirEntry) -> bool:
    """Check whether a `DirEntry` represents a hidden item.

    Args:
        entry: A DirEntry from os.scandir.

    Returns:
        True if the entry is hidden, False otherwise.
    """
    if sys.platform not in ("win32", "darwin"):
        return entry.name.startswith(".")
    try:
        file_stat = entry.stat(follow_symlinks=False)
    except OSError:
        return False

    if sys.platform == "darwin":
        return bool(file_stat.st_flags & stat.UF_HIDDEN)
    if sys.platform == "win32":
        return bool(file_stat.st_file_attributes & stat.FILE_ATTRIBUTE_HIDDEN)
    return False


# insanely scuffed implementation, but it's required due
# to Textual's strict limitation for ids to consist of
# letters, numbers, underscores, or hyphens, and must
# not begin with a number
def compress(text: Any) -> str:
    text = str(text)
    return "u_" + base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").replace(
        "=", "_"
    )


def decompress(text: str) -> str:
    return base64.urlsafe_b64decode(text[2:].replace("_", "=").encode("ascii")).decode(
        "utf-8"
    )


def samefile(path1: str, path2: str) -> bool:
    """Check if two paths refer to the same file.

    Args:
        path1 (str): The first file path.
        path2 (str): The second file path.

    Returns:
        bool: True if both paths refer to the same file, False otherwise.
    """
    try:
        return os.path.samefile(path1, path2)
    except (OSError, FileNotFoundError):
        return False


create_proc = partial(
    asyncio.create_subprocess_exec,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.PIPE,
)


@work
async def open_file(app: App, filepath: str) -> None:
    """Cross-platform function to open files with their default application.

    Args:
        app (App): The Textuall application instance
        filepath (str): Path to the file to open
    """
    system = sys.platform
    # check if it is available first
    if not path.exists(filepath):
        app.notify(
            f"File not found: {filepath}",
            title="Open File",
            severity="error",
            markup=False,
        )
        return

    try:
        match system:
            case "win32":
                process = await create_proc("cmd", "/c", "start", "", filepath)
            case "darwin":  # macOS
                process = await create_proc("open", filepath)
            case _:  # Linux and other Unix-like
                process = await create_proc("xdg-open", filepath)
        _, stderr = await process.communicate()
        if process.returncode != 0:
            if system == "win32":
                # try with powershell
                _, stderr = await (
                    process := await create_proc(
                        "powershell",
                        "-NoProfile",
                        "-Command",
                        "Start-Process",
                        filepath,
                    )
                ).communicate()
                if process.returncode and process.returncode != 0:
                    # honestly cant do anything about this, i dont want to risk
                    # stdout corruption (stares at pixelorama) by trying os.startfile
                    # so just raise it and let the user deal with it
                    app.notify(
                        str(stderr.decode().strip()),
                        title=f"Open File (exited with code {process.returncode})",
                        severity="error",
                        markup=False,
                    )
            else:
                app.notify(
                    f"stderr: {stderr.decode().strip()}",
                    title=f"Open File (exited with code {process.returncode})",
                    severity="error",
                    markup=False,
                )
        elif process.returncode and process.returncode != 0:
            app.notify(
                f"Process exited with return code {process.returncode}",
                title="Open File",
                severity="error",
                markup=False,
            )
    except Exception as e:
        app.notify(str(e), title="Open File", severity="error", markup=False)


def get_filtered_dir_names(cwd: str | bytes, show_hidden: bool = False) -> set[str]:
    """
    Get the names of all items in a directory, respecting the show_hidden setting.
    This function is used for comparison in file watchers to avoid refresh loops.

    Args:
        cwd(str): The working directory to check
        show_hidden(bool): Whether to include hidden files/folders

    Returns:
        set[str]: A set of item names in the directory

    Raises:
        PermissionError: When access to the directory is denied
    """
    try:
        listed_dir = os.scandir(cwd)
    except (PermissionError, FileNotFoundError, OSError):
        raise PermissionError(f"PermissionError: Unable to access {cwd}")

    names = set()
    for item in listed_dir:
        if not show_hidden and is_hidden_file(item):
            continue
        names.add(item.name)

    return names


class CWDObjectReturnDict(TypedDict):
    name: str
    icon: Callable[[], tuple[str, str]]
    dir_entry: os.DirEntry


def get_extension_sort_key(file_dict: dict) -> tuple[int, str]:
    name = file_dict["name"]
    if "." not in name:
        # files without extensions
        return (1, name.lower())
    if name.startswith(".") and name.count(".") == 1:
        # dotfiles
        return (2, name[1:].lower())
    # files with extensions
    return (3, name.split(".")[-1].lower())


def sorter(
    thing: CWDObjectReturnDict, sort_st: Literal["birthtime", "mtime", "size"]
) -> int | float:
    try:
        match sort_st:
            case "birthtime":
                return get_birthtime(thing["dir_entry"]) or 0
            case "mtime":
                return thing["dir_entry"].stat(follow_symlinks=False).st_mtime_ns
            case "size":
                return thing["dir_entry"].stat(follow_symlinks=False).st_size
    except FileNotFoundError:
        return 0


@overload
def sync_get_cwd_object(
    dom_node: DOMNode,
    cwd: str,
    show_hidden: bool = False,
    sort_by: SortByOptions | None = "name",
    reverse: bool = False,
) -> tuple[list[CWDObjectReturnDict], list[CWDObjectReturnDict]]: ...


@overload
def sync_get_cwd_object(
    dom_node: DOMNode,
    cwd: str,
    show_hidden: bool = False,
    sort_by: SortByOptions | None = "name",
    reverse: bool = False,
    return_nothing_if_this_returns_true: Callable[[], bool] | None = None,
) -> tuple[list[CWDObjectReturnDict], list[CWDObjectReturnDict]] | tuple[None, None]: ...


def sync_get_cwd_object(
    dom_node: DOMNode,
    cwd: str,
    show_hidden: bool = False,
    sort_by: SortByOptions | None = "name",
    reverse: bool = False,
    return_nothing_if_this_returns_true: Callable[[], bool] | None = None,
) -> tuple[list[CWDObjectReturnDict], list[CWDObjectReturnDict]] | tuple[None, None]:
    """
    Get the objects (files and folders) in a provided directory
    Args:
        dom_node(DOMNode): The DOM node requesting this operation
        cwd(str): The working directory to check
        show_hidden(bool): Whether to include hidden files/folders (dot-prefixed on Unix; flagged hidden on Windows/macOS)
        sort_by(str): What to sort by
        reverse(bool): Whether to reverse the sorting
        return_nothing_if_this_returns_true(Callable[[], bool] | None): A callable that returns a bool. If it returns True, the function returns None.

    Returns:
        tuple[list[dict], list[dict]]: (folders, files) on success
        tuple[None, None]: When early termination is triggered

    Raises:
        TypeError: if the wrong type is received
        FileNotFoundError: if the directory does not exist
        PermissionError: if the directory cannot be accessed
        OSError: if an OS-level error occurs during scanning
    """

    try:
        scanned_entries = os.scandir(cwd)
    except (PermissionError, FileNotFoundError, OSError) as exc:
        dom_node.log(exc)
        raise

    with scanned_entries as entries:
        if (
            return_nothing_if_this_returns_true is not None
            and return_nothing_if_this_returns_true()
        ):
            if globals().get("is_dev", False):
                print("Cut off early after scandir")
            return None, None

        folders: list[CWDObjectReturnDict] = []
        files: list[CWDObjectReturnDict] = []

        for item in entries:
            if not isinstance(item, os.DirEntry):
                raise TypeError(f"Expected a DirEntry object but got {type(item)}")
            if not show_hidden and is_hidden_file(item):
                continue

            if item.is_dir(follow_symlinks=False):
                folders.append({
                    "name": item.name,
                    "icon": lambda item=item: get_icon_for_folder(
                        item.path, is_symlink=item.is_symlink() or item.is_junction()
                    ),
                    "dir_entry": item,
                })
            else:
                files.append({
                    "name": item.name,
                    "icon": lambda item=item: get_icon_for_file(
                        item.path, is_symlink=item.is_symlink()
                    ),
                    "dir_entry": item,
                })
            if (
                return_nothing_if_this_returns_true is not None
                and return_nothing_if_this_returns_true()
            ):
                dom_node.log("Cut off early during dictionary building")
                return None, None

    dom_node.log(f"Collected {len(folders)} folders and {len(files)} files in {cwd}")

    # sort order
    match sort_by:
        case "name":
            folders.sort(key=lambda x: x["name"].lower(), reverse=reverse)
            files.sort(key=lambda x: x["name"].lower(), reverse=reverse)
        case "natural":
            should_cache = len(folders) < 1024
            folders.sort(key=lambda x: natsort(x["name"], should_cache), reverse=reverse)
            should_cache = len(files) < 1024
            files.sort(key=lambda x: natsort(x["name"], should_cache), reverse=reverse)
        case "created":
            folders.sort(key=lambda x: sorter(x, "birthtime"), reverse=reverse)
            files.sort(key=lambda x: sorter(x, "birthtime"), reverse=reverse)
        case "modified":
            folders.sort(key=lambda x: sorter(x, "mtime"), reverse=reverse)
            files.sort(key=lambda x: sorter(x, "mtime"), reverse=reverse)
        case "size":
            # no we will not be calculating the folder size
            folders.sort(key=lambda x: x["name"].lower(), reverse=reverse)
            files.sort(key=lambda x: sorter(x, "size"), reverse=reverse)
        case "extension":
            # folders dont have extensions btw
            # and i will not count dot prepended folders
            folders.sort(key=lambda x: x["name"].lower(), reverse=reverse)
            files.sort(key=get_extension_sort_key, reverse=reverse)
        case None:
            pass

    if (
        return_nothing_if_this_returns_true is not None
        and return_nothing_if_this_returns_true()
    ):
        dom_node.log("Cut off early before reversing results")
        return None, None

    dom_node.log(f"Found {len(folders)} folders and {len(files)} files in {cwd}")
    return folders, files


def force_obtain_write_permission(item_path: str) -> bool:
    """
    Forcefully obtain write permission to a file or directory.

    Args:
        item_path (str): The path to the file or directory.

    Returns:
        bool: True if permission was granted successfully, False otherwise.
    """
    if not path.exists(item_path):
        return False
    try:
        current_permissions = stat.S_IMODE(os.lstat(item_path).st_mode)
        os.chmod(item_path, current_permissions | stat.S_IWRITE)
        return True
    except (OSError, PermissionError) as e:
        pprint(
            f"[bright_red]Permission Error:[/] Failed to change permission for {item_path}: {e}"
        )
        return False


class FileObj(TypedDict):
    path: str
    relative_loc: str


@overload
def get_recursive_files(object_path: str) -> list[FileObj]: ...


@overload
def get_recursive_files(
    object_path: str, with_folders: Literal[False]
) -> list[FileObj]: ...


@overload
def get_recursive_files(
    object_path: str, with_folders: Literal[True]
) -> tuple[list[FileObj], list[str]]: ...


def get_recursive_files(
    object_path: str, with_folders: bool = False
) -> list[FileObj] | tuple[list[FileObj], list[str]]:
    """Get the files available at a directory recursively, regardless of whether it is a directory or not
    Args:
        object_path (str): The object's path
        with_folders (bool): Return a list of folders as well

    Returns:
        list: A list of dictionaries, with a "path" key and "relative_loc" key
        OR
        list: A list of dictionaries, with a "path" key and "relative_loc" key for files
        list: A list of path strings that were involved in the file list.
    """
    if not path.isdir(object_path):
        if with_folders:
            return [
                FileObj(
                    path=normalise(object_path),
                    relative_loc=path.basename(object_path),
                )
            ], []
        return [
            FileObj(
                path=normalise(object_path),
                relative_loc=path.basename(object_path),
            )
        ]
    files = []
    folders = []
    for folder, folders_in_folder, files_in_folder in os.walk(object_path):
        if with_folders:
            for folder_in_folder in folders_in_folder:
                full_path = normalise(path.join(folder, folder_in_folder))
                if full_path not in folder:
                    folders.append(full_path)
        for file in files_in_folder:
            full_path = normalise(path.join(folder, file))  # normalise the path
            files.append(
                FileObj(
                    path=full_path,
                    relative_loc=normalise(
                        path.relpath(full_path, path.join(object_path, ".."))
                    ),
                )
            )
    if with_folders:
        return files, folders
    return files


def ensure_existing_directory(directory: str) -> str:
    while not (path.exists(directory) and path.isdir(directory)):
        parent = path.dirname(directory)
        # If we can't even access the root then there is a bigger problem
        # and this could result in infinite loop
        if parent == directory:
            break

        directory = parent
    if directory == "":
        directory = "."
    return directory


def get_direntry_for(file_path: str) -> os.DirEntry | None:
    """Get the DirEntry object for a given file path.

    Args:
        file_path (str): The path to the file

    Returns:
        DirEntryType | None: The DirEntry object if found, else None
    """
    parent_dir = path.dirname(file_path)
    base_name = path.basename(file_path)
    try:
        with os.scandir(parent_dir) as it:
            for filepath in it:
                if filepath.name == base_name:
                    return filepath
    except (PermissionError, FileNotFoundError, OSError):
        return None
    return None


# trust me ruff, I know what I'm doing
def dump_exc(widget: DOMNode | None, exc: Exception | Traceback) -> str | None:  # noqa: F821
    """Dump an exception to the console for debugging purposes.

    Args:
        widget (DOMNode, None): The widget where the exception occurred.
        exc (Exception, Traceback): The exception to dump.

    Returns:
        str: The path to the log file where the exception was dumped.
    """
    from datetime import datetime

    from rich.panel import Panel
    from rich.traceback import Traceback

    from rovr.variables.maps import RovrVars

    rich_traceback = (
        Traceback.from_exception(
            type(exc),
            exc,
            exc.__traceback__,
            width=None,
            code_width=None,
            show_locals=True,
            max_frames=5,
        )
        if isinstance(exc, Exception)
        else exc
    )
    if isinstance(widget, DOMNode):
        widget.log(rich_traceback)

    dump_path = path.join(
        path.realpath(RovrVars.ROVRTEMP),
        "logs",
        f"{log_name}.log",
    )
    os.makedirs(path.dirname(dump_path), exist_ok=True)

    log_dir = path.dirname(dump_path)
    log_files = sorted(f for f in os.listdir(log_dir) if f.endswith(".log"))
    available_slots = 50 if path.basename(dump_path) in log_files else 49
    for log_file in log_files[: max(0, len(log_files) - available_slots)]:
        oldest = path.join(log_dir, log_file)
        with suppress(OSError):
            os.remove(oldest)

    with open(dump_path, "a", encoding="utf-8") as file_log:
        # don't need to handle OS Error, Textual automatically chains errors
        error_log = Console(file=file_log, legacy_windows=True)
        # section it with time and date
        error_log.print(
            Panel(rich_traceback, title=f"Exception dumped on {str(datetime.now())}")
        )
    return dump_path


def is_os(allowed: list[str]) -> bool:
    import sys

    if sys.platform == "win32":
        accepted = {"windows", "win32", "win64", "win", "ms-windows"}
    elif sys.platform == "darwin":
        accepted = {"macos", "darwin", "osx", "mac"}
    elif sys.platform.startswith("linux"):
        accepted = {"linux"}
    else:
        accepted = {sys.platform.lower()}
    return any(os_name.lower() in accepted for os_name in allowed)


def ifed(
    app: App,
    conditions: _RightClickIf
    | _RovrConfigSettingsOpenersGroupsAdditionalpropertiesItemOneof1If,
) -> bool:
    """Checks if the conditions for an option are met, used to determine if an option should be disabled

    Args:
        app: The app, needed to check the conditions
        conditions: The conditions to check, can be based on the highlighted file, current directory, os, or if the highlighted file is a directory

    Returns:
        Whether the option should be disabled based on the conditions
    """
    from fnmatch import fnmatch

    dir_entry: os.DirEntry | None = getattr(
        app.file_list.highlighted_option, "dir_entry", None
    )
    disabled = False
    for thing in conditions:
        match thing:
            case "path":
                disabled = not (
                    any(
                        dir_entry and fnmatch(dir_entry.path, pattern)
                        for pattern in conditions.get("path", [])
                    )
                )
            case "os":
                disabled = not is_os(conditions["os"])
            case "cwd":
                disabled = not (
                    any(
                        fnmatch(app.file_list.current_directory, pattern)
                        for pattern in conditions["cwd"]
                    )
                )
            case "directory":
                if conditions["directory"]:
                    disabled = not (dir_entry and dir_entry.is_dir())
                else:
                    disabled = not (dir_entry and not dir_entry.is_dir())
            case "ipc":
                disabled = conditions.get("ipc", "null") != app.ipc_running
            case "link":
                disabled = not (
                    dir_entry and (dir_entry.is_symlink() or dir_entry.is_junction())
                )
        if disabled:
            break
    return disabled


async def run_opener(app: App, target_path: str) -> None:
    from fnmatch import fnmatch

    from rovr.variables.constants import config

    groups = config["settings"].get("openers", {}).get("groups", {})
    matches = config["settings"].get("openers", {}).get("match", {})

    for pattern, group_names in matches.items():
        if not fnmatch(target_path, pattern):
            continue
        for group_name in group_names:
            if group_name not in groups:
                app.notify(
                    f"Opener group '{group_name}' not found in configuration.",
                    title="Opener Error",
                    severity="warning",
                    markup=False,
                )
                continue
            for opener in groups[group_name]:
                if isinstance(opener, str):
                    runner = opener
                elif ifed(app, opener.get("if", {})):
                    continue
                elif isinstance(opener["run"], (list, str)):
                    runner = opener["run"]
                else:
                    return
                if isinstance(runner, str):
                    to_run = runner.replace("${path}", oslex.quote(target_path))
                else:
                    to_run = [part.replace("${path}", target_path) for part in runner]
                if to_run == runner:
                    if isinstance(runner, str):
                        to_run = runner + " " + oslex.quote(target_path)
                    else:
                        to_run = runner + [target_path]
                run_type = (
                    ("orphan" if opener.get("orphan", True) else "suspend")
                    if isinstance(opener, dict)
                    else "orphan"
                )
                try:
                    returncode = await app.run_command(
                        Command(to_run, run_type),
                        shell=opener.get("shell", True)
                        if isinstance(opener, dict)
                        else True,
                        title=None,
                        on_error=RaiseNow,
                    ).wait()
                except Exception:
                    continue
                if returncode in (None, 0):
                    return
    open_file(app, target_path)


def get_birthtime(dir_entry: os.DirEntry) -> float | None:
    """Return a directory entry's birth time when the platform provides it.

    Returns:
        The birth time in seconds, or None when unavailable.

    Raises:
        OSError: If the directory entry cannot be read.
    """
    birthtime: float | None = getattr(
        dir_entry.stat(follow_symlinks=False), "st_birthtime", None
    )
    if (birthtime) is not None or sys.platform != "linux":
        return birthtime

    import ctypes

    statx_btime = 0x00000800
    libc = ctypes.CDLL(None, use_errno=True)
    statx = getattr(libc, "statx", None)
    if statx is None:
        return None

    statx.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_uint,
        ctypes.c_void_p,
    ]
    statx.restype = ctypes.c_int
    statx_buf = ctypes.create_string_buffer(256)
    result = statx(
        -100,
        os.fsencode(dir_entry.path),
        0x100,
        statx_btime,
        statx_buf,
    )
    if result != 0:
        error_num = ctypes.get_errno()
        raise OSError(error_num, os.strerror(error_num), dir_entry.path)
    if not ctypes.c_uint32.from_buffer(statx_buf).value & statx_btime:
        return None

    tv_sec = ctypes.c_int64.from_buffer(statx_buf, 80).value
    tv_nsec = ctypes.c_uint32.from_buffer(statx_buf, 88).value
    return tv_sec + tv_nsec / 1e9


def control(string: str) -> str:
    """Turn the string gay to show control pictures for better visibility in the terminal.
    Args:
        string (str): The string to translate.
    Returns:
        str: The translated string with control pictures.
    """
    return string.translate(CONTROL_PICTURES)


@contextmanager
def HiddenTemporaryDirectory(parent: str) -> Generator[str]:  # ruff: ignore[invalid-function-name]
    with TemporaryDirectory(dir=parent, prefix=".rovr-") as temp:
        with suppress(OSError):
            if sys.platform == "darwin":
                os.chflags(temp, os.stat(temp).st_flags | stat.UF_HIDDEN)
            elif WIN32:
                import ctypes

                ctypes.windll.kernel32.SetFileAttributesW(
                    temp, os.stat(temp).st_file_attributes | stat.FILE_ATTRIBUTE_HIDDEN
                )
        yield temp


def same_stat(stat1: os.stat_result | None, stat2: os.stat_result | None) -> bool:
    if stat1 is None or stat2 is None:
        return False
    return (
        stat1.st_ino == stat2.st_ino
        and stat1.st_dev == stat2.st_dev
        and stat1.st_mode == stat2.st_mode
        and stat1.st_size == stat2.st_size
        and stat1.st_mtime_ns == stat2.st_mtime_ns
        and stat1.st_ctime_ns == stat2.st_ctime_ns
    )
