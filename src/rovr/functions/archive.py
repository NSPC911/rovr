import errno
import os
import shutil
from contextlib import suppress
from dataclasses import dataclass, field
from functools import partial
from os import path
from typing import Literal, TypeAlias, get_args

from rovr.functions import utils
from rovr.functions.path import HiddenTemporaryDirectory
from rovr.variables.constants import WIN32

Algos: TypeAlias = Literal["zip", "tar", "tar.gz", "tar.bz2", "tar.xz", "tar.zst"]
MULTIARCHIVE_FORMATS: tuple[Algos, ...] = get_args(Algos)


@dataclass
class ArchiveOptions:
    path: str
    algo: str
    level: int
    method: str | None = None
    solid: bool = True
    block_size: int = -1
    password: str | None = field(default=None, repr=False)
    encrypt_names: bool = False
    encryption: str = "AES256"
    absolute_paths: bool = False


def password_required(exc: KeyError | ValueError) -> bool:
    message = str(exc).lower()
    return "password required" in message or "invalid password" in message


def is_archive(filename: str) -> bool:
    if not path.isfile(filename):
        return False

    from rovr.functions import sevenzip

    if sevenzip.is_available():
        try:
            result = sevenzip.run_7z(
                ["l", "-spd", "--", path.abspath(filename)], cancelled=utils.should_cancel
            )
            if utils.should_cancel():
                return False
            if result.returncode == 0 or result.needs_password:
                return True
        except (OSError, RuntimeError):
            pass

    from multiarchive import Archive

    try:
        with Archive(filename):
            return True
    except (KeyError, ValueError) as exc:
        return password_required(exc)
    except Exception:
        return False


def publish_archive_file(source: str, target: str, overwrite: bool) -> None:
    try:
        _publish_local(source, target, overwrite)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        # An absolute destination may be on a different filesystem.
        with HiddenTemporaryDirectory(path.dirname(target)) as temp:
            output = path.join(temp, "member")
            shutil.copy2(source, output, follow_symlinks=False)
            utils.check_cancel()
            _publish_local(output, target, overwrite)


def _publish_local(source: str, target: str, overwrite: bool) -> None:
    if overwrite:
        os.replace(source, target)
        return
    if WIN32:
        os.rename(source, target)
        return
    try:
        # POSIX rename overwrites a file created since the conflict check.
        os.link(source, target, follow_symlinks=False)
        return
    except OSError as exc:
        if exc.errno not in (errno.EOPNOTSUPP, errno.ENOTSUP, errno.EPERM):
            raise

    if path.islink(source):
        os.symlink(os.readlink(source), target)
        return

    # Without hard links, the destination is visible while we copy.
    info = os.stat(source)
    opener = partial(os.open, mode=info.st_mode & 0o777)
    created = None
    try:
        with open(source, "rb") as src, open(target, "xb", opener=opener) as dst:
            created = os.fstat(dst.fileno())
            while chunk := src.read(1024 * 1024):
                utils.check_cancel()
                dst.write(chunk)
            dst.flush()
            if os.utime in os.supports_fd:
                os.utime(dst.fileno(), ns=(info.st_atime_ns, info.st_mtime_ns))
    except (OSError, utils.ExitNow):
        with suppress(FileNotFoundError):
            if created is not None and path.samestat(created, os.lstat(target)):
                os.unlink(target)
        raise
