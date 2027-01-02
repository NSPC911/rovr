import os
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from contextlib import ExitStack, closing, suppress
from functools import lru_cache
from os import path, stat
from pathlib import PurePath
from shutil import which
from tempfile import NamedTemporaryFile, TemporaryFile
from typing import Generator, NamedTuple

from rovr.functions.archive import ArchiveOptions
from rovr.functions.path import dump_exc
from rovr.functions.utils import ExitNow, check_cancel, should_cancel
from rovr.variables.constants import config


class CompressionFormat(NamedTuple):
    name: str
    extension: str
    is_tarball: bool


class SevenZipInfo(NamedTuple):
    formats: dict[str, CompressionFormat]
    encoders: tuple[str, ...]


is_enabled = config["plugins"]["7zip"]["enabled"]
sze = config["plugins"]["7zip"]["executable"]
is_available = lambda: is_enabled and which(sze) is not None


def progress_handler(on_progress: Callable[[int], None]) -> Callable[[bytes], None]:
    pending = b"\n"
    last = -1

    def update(chunk: bytes) -> None:
        nonlocal pending, last
        data = pending + chunk
        matches = re.findall(rb"[\b\r\n] *(100|[0-9]{1,2})%", data)
        # Keep a partial percentage across reads, including its redraw character.
        pending = data[-4:].rsplit(b"%", 1)[-1]
        percent = min(99, max(map(int, matches), default=-1))
        if percent > last:
            on_progress(percent)
            last = percent

    return update


class ArchiveResult(NamedTuple):
    returncode: int
    stderr: str

    def check(self) -> None:
        if self.returncode == 255 or should_cancel():
            raise ExitNow
        if self.returncode:
            raise RuntimeError(self.stderr or f"7-Zip exited with code {self.returncode}")

    def _has_error(self, *messages: str) -> bool:
        # A file name after " : " can itself contain an error message.
        return self.returncode == 2 and any(
            line.removeprefix("error: ").partition(" : ")[0].rstrip("\r") in messages
            for line in self.stderr.lower().split("\n")
        )

    @property
    def needs_password(self) -> bool:
        # With stdin closed 7-Zip reports EOF at a password prompt as a break.
        return (
            self.returncode == 255 and self.stderr == "Break signaled"
        ) or self._has_error(
            "wrong password",
            "wrong password?",
            "cannot open encrypted archive. wrong password?",
            "can not open encrypted archive. wrong password?",
            "data error in encrypted file. wrong password?",
        )

    @property
    def unsupported(self) -> bool:
        return self._has_error(
            "cannot open the file as archive",
            "unsupported archive type",
            "unsupported method",
        )


def _send_password(
    proc: subprocess.Popen[bytes], password: str, *, confirm: bool = False
) -> None:
    assert proc.stdin is not None
    with suppress(BrokenPipeError), proc.stdin:
        proc.stdin.write((password + "\n").encode() * (2 if confirm else 1))


def run_7z(
    args: Sequence[str],
    pipe_to: Sequence[str] | None = None,
    cwd: str | None = None,
    on_progress: Callable[[int], None] | None = None,
    cancelled: Callable[[], bool] = should_cancel,
    password: str | None = None,
) -> ArchiveResult:
    """Run a 7-Zip operation, optionally piping it into a second one.

    Start each argument list with the command (a, x or l). The runner supplies
    the executable, stream switches and, for pipelines, -so and -si.

    Returns:
        Exit status and diagnostics from both stages. Cancellation returns 255.

    Raises:
        RuntimeError: If 7-Zip is disabled or missing.
        ValueError: If a pipeline already needs stdin for archive data.
    """
    if not is_enabled or not (executable := which(sze)):
        raise RuntimeError("7-Zip is not available or enabled.")
    if cancelled():
        return ArchiveResult(255, "")
    if password and pipe_to is not None:
        raise ValueError("Cannot supply a password to a TAR pipeline.")

    processes: list[subprocess.Popen[bytes]] = []
    with TemporaryFile() as errors, ExitStack() as stack:
        progress = updates = None
        if on_progress or pipe_to is not None:
            progress = stack.enter_context(NamedTemporaryFile(delete_on_close=False))
            if on_progress:
                updates = stack.enter_context(open(progress.name, "rb"))  # noqa: FURB101
        command = [
            path.abspath(executable),
            "-bso0",
            "-bse2",
            "-sccUTF-8",
            f"-mmt={config['plugins']['7zip']['threads']}",
        ]
        try:
            source = None
            if pipe_to is not None:
                # stdout is the archive itself
                producer = subprocess.Popen(
                    [*command, "-bsp2", "-so", *args],
                    cwd=cwd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=progress,
                )
                processes.append(producer)
                source = producer.stdout
                args = ["-si", *pipe_to]
            processes.append(
                subprocess.Popen(
                    [*command, "-bsp1" if updates and not source else "-bsp0", *args],
                    cwd=cwd,
                    stdin=source or (subprocess.PIPE if password else subprocess.DEVNULL),
                    stdout=progress if updates and not source else subprocess.DEVNULL,
                    stderr=errors,
                )
            )
            if source:
                source.close()
            elif password:
                _send_password(processes[-1], password, confirm=args[0] == "a")

            update = progress_handler(on_progress) if on_progress else None
            while True:
                running = next((p for p in processes if p.poll() is None), None)
                if cancelled():
                    return ArchiveResult(255, "")
                if update and updates and (chunk := updates.read()):
                    update(chunk)
                if running is None:
                    break
                with suppress(subprocess.TimeoutExpired):
                    running.wait(timeout=0.1)
        finally:
            for proc in reversed(processes):
                if proc.poll() is None:
                    proc.kill()
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()
                proc.wait()

        errors.seek(0)
        codes = [proc.returncode for proc in processes]
        code = next((code for code in reversed(codes) if code not in (0, 1)), max(codes))
        stderr = errors.read()
        if pipe_to is not None and progress and codes[0]:
            # Drop progress redraws from the producer's diagnostics.
            progress.seek(0)
            stderr = b"".join(line.rsplit(b"\b", 1)[-1] for line in progress) + stderr
        return ArchiveResult(code, stderr.decode(errors="replace").strip())


def _parse_formats(output: str) -> dict[str, CompressionFormat]:
    formatstr = output.partition("Formats:")[2].partition("Codecs:")[0]
    # regex honestly pmo
    # ⌄ yes it has whitespace
    #  0 C...F..........c.a.m+.. w...0  7z       7z        …
    #                                            ^^ (\S+)  # non-whitespace
    #                                     ^^^^^^^ [ \t+]   # whitespace
    #                                   ^^ (\S+)           # non-whitespace
    #                                 ^^ ` {2,}`           # repeated whitespace
    #                           ^^^^^^ (?: \S{5})?         # stupid optional string
    #    ^^^^^^^^^^^^^^^^^^^^^^ (C\S*)                     # handler, optional 5-char string
    #   ^ [ \t]+                                           # trailing whitespace
    #  ^ \d+                                               # number
    # ^ [ \t]*                                             # leading whitespace
    formats: list[tuple[str, str, str]] = re.findall(
        r"^[ \t]*(?:\d+[ \t]+)?(C\S*)(?: \S{5})? {2,}(\S+)[ \t]+(\S+)",
        formatstr,
        re.MULTILINE,
    )
    formatted: dict[str, CompressionFormat] = {}
    for handler, name, ext in formats:
        if name == "Hash":
            continue
        is_tarball = handler.startswith("CK")
        if is_tarball:
            ext = f"tar.{ext}"
        formatted[ext] = CompressionFormat(name, ext, is_tarball)
    return formatted


def _parse_encoders(output: str) -> tuple[str, ...]:
    codecs = output.partition("Codecs:")[2].partition("Hashers:")[0]
    encoders: list[str] = []

    for line in codecs.splitlines():
        fields = line.split()
        if len(fields) < 3:
            continue

        flags = fields[-3]
        if flags == "ED":
            encoders.append(fields[-1])
    return tuple(encoders)


@lru_cache(maxsize=1)
def _get_info(executable: str, mtime_ns: int) -> SevenZipInfo:
    output = subprocess.run(
        (executable, "i"),
        capture_output=True,
        encoding="utf-8",
        check=True,
        errors="replace",
    ).stdout
    if not output.strip():
        raise ValueError("7-Zip returned no information")
    return SevenZipInfo(_parse_formats(output), _parse_encoders(output))


def get_info() -> SevenZipInfo:
    if is_enabled and (executable := which(sze)):
        try:
            executable = path.abspath(executable)
            info = _get_info(executable, stat(executable).st_mtime_ns)
            return SevenZipInfo(info.formats.copy(), info.encoders)
        except (OSError, subprocess.CalledProcessError, ValueError) as exc:
            dump_exc(None, exc)
    return SevenZipInfo({}, ())


def get_supported_compression_methods() -> dict[str, tuple[str, ...]]:
    info = get_info()
    encoders = {encoder.lower() for encoder in info.encoders}
    methods: dict[str, tuple[str, ...]] = {}
    for format in info.formats.values():
        choices = COMPRESSION_METHODS.get(format.name, ())
        if encoders:
            choices = tuple(method for method in choices if method.lower() in encoders)
        methods[format.extension] = choices
    return methods


# this is a big problem with 7z since `7z i` doesn't tell you what compression
# methods are supported for each format, so we have to hardcode it here
# i don't know of any alternative methods, for future person, any suggestions either?
COMPRESSION_METHODS = {
    "7z": (
        "LZMA2",
        "LZMA",
        "FLZMA2",
        "PPMD",
        "BZip2",
        "Deflate",
        "ZSTD",
        "LZ4",
        "LZ5",
        "LIZARD",
        "BROTLI",
        "Copy",
    ),
    "zip": (
        "Deflate",
        "Deflate64",
        "BZip2",
        "LZMA",
        "PPMD",
        "ZSTD",
        "Copy",
    ),
    # if format doesn't exist in COMPRESSION_SWITCHES, it should be shown
    # but not be added as a flag basically
    "gzip": ("Deflate",),
    "bzip2": ("BZip2",),
    "xz": ("LZMA2",),
    "zstd": ("ZSTD",),
    "brotli": ("brotli",),
    "lz4": ("lz4",),
    "lz5": ("lz5",),
    "lizard": ("lizard",),
    "tar": (),
    "wim": (),
}

COMPRESSION_SWITCHES = {"7z": "-m0=", "zip": "-mm="}
COMPRESSION_METHODS_WITHOUT_LEVELS = ("Copy",)
# min, max, default = COMPRESSION_LEVELS.get(method, (1, 9, 5))
COMPRESSION_LEVELS = {
    "zstd": (1, 22, 3),
    "brotli": (0, 11, 3),
    "lz4": (1, 12, 3),
    "lz5": (1, 15, 3),
    "lizard": (10, 49, 10),
}
ENCRYPTION_METHODS = {
    # same here, show if one, dont add as a flag
    "7z": ("AES256",),
    "zip": ("ZipCrypto", "AES128", "AES192", "AES256"),
}


def zip_password_error(password: str, encryption: str) -> str | None:
    if not password.isascii() or any(ord(char) < 32 for char in password):
        return "ZIP passwords require ASCII characters without control codes."
    if encryption.startswith("AES") and len(password) > 99:
        return "ZIP AES passwords are limited to 99 characters."
    return None


def create_archive(
    files: list[str],
    output: str,
    fmt: CompressionFormat,
    settings: ArchiveOptions,
    cwd: str,
    on_progress: Callable[[int], None],
) -> ArchiveResult:
    options = ["a", f"-t{fmt.name}", "-sae"]
    method = settings.method
    if fmt.name in COMPRESSION_SWITCHES:
        method = method or ("LZMA2" if fmt.name == "7z" else "Deflate")
        if method not in get_supported_compression_methods().get(fmt.extension, ()):
            raise ValueError(f"Unsupported {fmt.name} compression method: {method}")
        options.append(COMPRESSION_SWITCHES[fmt.name] + method)
    if fmt.name not in ("tar", "wim") and method != "Copy":
        options.append(f"-mx={settings.level}")
    if fmt.name == "7z":
        block_size = settings.block_size
        if not -1 <= block_size <= 16:
            raise ValueError("Invalid solid block size")
        size = "on" if block_size == -1 else f"{1 << block_size}m"
        options.append(f"-ms={size if settings.solid else 'off'}")
    password = settings.password
    if settings.encrypt_names and (fmt.name != "7z" or not password):
        raise ValueError("Filename encryption requires a 7z archive and a password.")
    if password:
        encryption = settings.encryption
        if encryption not in ENCRYPTION_METHODS.get(fmt.name, ()):
            raise ValueError(f"Unsupported encryption for {fmt.name}")
        if fmt.name == "zip" and (error := zip_password_error(password, encryption)):
            raise ValueError(error)
        if "\n" in password or "\r" in password or "\0" in password:
            raise ValueError("Archive passwords cannot contain line breaks or NUL.")
        options.append("-p")
        if fmt.name == "zip":
            options.append(f"-mem={encryption}")
        elif settings.encrypt_names:
            options.append("-mhe=on")

    # Only the stage reading files from disk needs path switches.
    inputs = ["-spd", "-snl"]
    if settings.absolute_paths:
        inputs.append("-spf")
    else:
        files = [path.relpath(file, cwd) for file in files]
    pipe_to = None
    if fmt.is_tarball:
        pipe_to = [*options, "--", output]
        options = ["a", "-ttar"]
        # Even with -so, 7z updates a matching TAR if it already exists.
        output = path.join(path.dirname(output), "archive.tar")

    with NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        newline="\n",
        dir=path.dirname(output),
        delete_on_close=False,
    ) as listing:
        direct = []
        for file in files:
            # 7-Zip trims unquoted names and can't escape line breaks in listfiles.
            if "\n" in file or "\r" in file:
                direct.append(file)
            else:
                listing.write(f'"{file}"\n')
        if listing.tell():
            inputs.extend(("-scsUTF-8", f"-i@{listing.name}"))
        listing.close()
        return run_7z(
            [*options, *inputs, "--", output, *direct],
            pipe_to=pipe_to,
            cwd=cwd,
            on_progress=on_progress,
            password=password,
        )


def _is_compressed_tar(archive: str) -> bool:
    # probe for tarball
    with open(archive, "rb") as source:
        if not source.read(6).startswith((
            b"\x1f\x8b",
            b"BZh",
            b"\xfd7zXZ\x00",
            b"\x28\xb5\x2f\xfd",
        )):
            # Only fall back to the suffix for codecs tarfile can't probe.
            name = archive.lower()
            return any(
                fmt.is_tarball
                and fmt.extension not in ("tar.gz", "tar.bz2", "tar.xz", "tar.zst")
                and name.endswith("." + fmt.extension)
                for fmt in get_info().formats.values()
            )
    if sys.version_info < (3, 14):
        from backports.zstd import tarfile  # ty: ignore[unresolved-import]
    else:
        import tarfile

    try:
        with tarfile.open(archive) as tar:
            if tar.next() is not None:
                return True
            # An empty tarball looks identical to a file full of zeros.
            stem, ext = path.splitext(archive.lower())
            if not stem.endswith(".tar") and ext not in (
                ".tgz",
                ".tbz",
                ".tbz2",
                ".txz",
                ".tzst",
            ):
                return False
            if tar.fileobj.read(tarfile.BLOCKSIZE) != bytes(tarfile.BLOCKSIZE):
                return False
            while padding := tar.fileobj.read(tarfile.RECORDSIZE):
                if len(padding) % tarfile.BLOCKSIZE or any(padding) or should_cancel():
                    return False
            return True
    except (tarfile.TarError, EOFError):
        return False


def extract_archive(
    archive: str,
    directory: str,
    password: str | None,
    on_progress: Callable[[int], None],
    allow_links: bool = False,
) -> ArchiveResult:
    args = ["x", "-spd"]
    pipe_to = None
    if _is_compressed_tar(archive):
        pipe_to = ["x", "-ttar"]
    # -spf would write outside staging before conflict and password checks.
    writer = pipe_to or args
    writer.append("-aou")
    # Level 6 allows ../ targets within the extraction root and checks link chains.
    writer.append("-snld20" if allow_links else "-snld6")

    def run() -> ArchiveResult:
        return run_7z(
            [*args, "--", path.abspath(archive)],
            pipe_to=pipe_to,
            cwd=directory,
            on_progress=on_progress,
            password=password,
        )

    result = run()
    if not allow_links and result.returncode == 7 and "-snld" in result.stderr:
        # Older 7-Zip builds don't recognize -snld.
        writer.pop()
        return run()
    return result


# For now don't need more fields unless people complain ig
class ArchiveEntry(NamedTuple):
    path: str
    folder: bool = False
    size: int = 0
    encrypted: bool = False

    @classmethod
    def from_fields(cls, fields: dict[str, str]) -> "ArchiveEntry":
        attributes = fields.get("Attributes") or fields.get("Mode")
        folder = fields.get("Folder")
        return cls(
            path=fields["Path"],
            folder=folder == "+" if folder else (attributes or "").startswith(("D", "d")),
            size=int(fields.get("Size") or 0),
            encrypted=fields.get("Encrypted") == "+",
        )


def list_7z_archive(
    archive_path: str, password: str | None = None
) -> Generator[ArchiveEntry]:
    if not is_enabled or not (executable := which(sze)):
        raise RuntimeError("7-Zip is not available or enabled.")

    source = ["-spd", "--", path.abspath(archive_path)]
    listing = [executable, "l", "-slt", "-ba", "-sccUTF-8"]
    with TemporaryFile() as errors, ExitStack() as stack:
        producer = None
        stdin = subprocess.PIPE if password else subprocess.DEVNULL
        if _is_compressed_tar(archive_path):
            producer = stack.enter_context(
                subprocess.Popen(
                    [executable, "x", "-so", *source],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=errors,
                )
            )
            stack.callback(producer.kill)
            source = ["-si", "-ttar"]

        proc = stack.enter_context(
            subprocess.Popen(
                [*listing, *source],
                stdin=producer.stdout if producer else stdin,
                stdout=subprocess.PIPE,
                stderr=errors,
            )
        )
        # A preview may stop consuming entries before 7-Zip finishes.
        stack.callback(proc.kill)
        if producer and producer.stdout:
            producer.stdout.close()
        if proc.stdin and password:
            _send_password(proc, password)

        assert proc.stdout is not None
        fields: dict[str, str] = {}
        for line in proc.stdout:
            line = line.removesuffix(b"\n")
            if sys.platform == "win32":
                line = line.removesuffix(b"\r")
            key, sep, value = line.decode(errors="replace").partition(" = ")
            if sep:
                fields[key] = value
            elif not key and fields:
                if "Path" in fields:
                    yield ArchiveEntry.from_fields(fields)
                fields.clear()
        if "Path" in fields:
            yield ArchiveEntry.from_fields(fields)
        code = proc.wait() or (producer.wait() if producer else 0)
        if code:
            errors.seek(0)
            message = errors.read().decode(errors="replace").strip()
            if ArchiveResult(code, message).needs_password:
                raise ValueError("Archive password required")
            raise RuntimeError(message or "7-Zip listing failed")


def _walk_staging(
    directory: str, parent: PurePath = PurePath()
) -> Generator[tuple[os.DirEntry[str], PurePath, bool]]:
    with os.scandir(directory) as entries:
        for entry in entries:
            check_cancel()
            if entry.is_junction():
                raise ValueError(f"Cannot extract junction: {entry.name}")
            relative = parent / entry.name
            is_dir = entry.is_dir(follow_symlinks=False)
            yield entry, relative, is_dir
            if is_dir:
                yield from _walk_staging(entry.path, relative)


def staged_names(
    archive: str, staging: str, password: str | None
) -> dict[PurePath, PurePath]:
    anchors: dict[tuple[PurePath, bool], str] = {}
    remaining: Counter[tuple[PurePath, bool]] = Counter()
    with closing(list_7z_archive(archive, password)) as members:
        for member in members:
            check_cancel()
            name = PurePath(member.path)
            relative = name.relative_to(name.anchor) if name.anchor else name
            if ".." in relative.parts or relative.anchor:
                raise ValueError(f"Invalid archive path: {name}")
            key = relative, member.folder
            if anchors.setdefault(key, name.anchor) != name.anchor:
                raise ValueError(f"Ambiguous archive path: {name}")
            if name.is_absolute():
                remaining[key] += 1

    if not remaining:
        return {}

    # 7z l prints newlines as underscores. Keep the real name from 7z x.
    names = {}
    for _, actual, is_dir in _walk_staging(staging):
        key = PurePath(str(actual).replace("\n", "_")), is_dir
        if key in anchors:
            names[actual] = PurePath(anchors[key], actual)
        if key in remaining:
            remaining[key] -= 1
    for (name, _), count in remaining.items():
        if count:
            raise ValueError(f"Missing or ambiguous staged archive entry: {name}")
    return names


def staged_members(
    staging: str, names: dict[PurePath, PurePath]
) -> Generator[tuple[os.DirEntry[str], PurePath, bool]]:
    for entry, relative, is_dir in _walk_staging(staging):
        # An implicit parent can contain both relative and absolute entries.
        if names and is_dir and relative not in names:
            continue
        yield entry, names.get(relative, relative), is_dir
