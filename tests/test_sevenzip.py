import errno
import gzip
import inspect
import os
import subprocess
import tarfile
import zipfile
from pathlib import Path
from unittest.mock import Mock

import pytest
from textual.app import App
from textual.widgets import Input

from rovr.app import Application
from rovr.classes.textual_options import RightClickMenuOption
from rovr.core.file_list_right_click_menu import (
    FileListRightClickChildMenu,
    FileListRightClickMenu,
)
from rovr.footer import process_container
from rovr.footer.process_container import ProcessContainer
from rovr.functions import archive as archive_utils
from rovr.functions import sevenzip, utils
from rovr.functions.archive import ArchiveOptions, is_archive
from rovr.functions.icons import get_toggle_button_icon
from rovr.screens import SevenZipCreationScreen, YesOrNo

from .conftest import iter_until, use_7zip

# Run the worker bodies synchronously without starting Textual.
create = inspect.unwrap(ProcessContainer.create_archive)
extract = inspect.unwrap(ProcessContainer.extract_archive)


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> ProcessContainer:
    container = ProcessContainer()
    monkeypatch.setattr(container, "mount_bar", Mock())
    monkeypatch.setattr(container, "push_screen", Mock())
    monkeypatch.setattr(process_container.path_utils, "dump_exc", Mock())
    return container


@pytest.fixture
def info_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Mock]:
    executable = tmp_path / "7z"
    executable.touch()
    monkeypatch.setattr(sevenzip, "is_enabled", True)
    monkeypatch.setattr(sevenzip, "which", lambda _: str(executable))
    monkeypatch.setattr(sevenzip, "dump_exc", Mock())
    run = Mock()
    run.return_value.stdout = "Formats:\nC  zip  zip\nCodecs:\nED 40108 Deflate\n"
    monkeypatch.setattr(subprocess, "run", run)
    return executable, run


def test_info_cache(info_command: tuple[Path, Mock]) -> None:
    executable, run = info_command
    sevenzip.get_info().formats.clear()
    assert sevenzip.get_supported_compression_methods() == {"zip": ("Deflate",)}
    run.assert_called_once()

    os.utime(executable, (1, 1))
    run.return_value.stdout = "Formats:\nC  7z  7z\nCodecs:\nED 21 LZMA2\n"
    assert sevenzip.get_supported_compression_methods() == {"7z": ("LZMA2",)}
    assert run.call_count == 2


def test_info_retry(info_command: tuple[Path, Mock]) -> None:
    _, run = info_command
    run.side_effect = [
        subprocess.CalledProcessError(2, "7z i"),
        Mock(stdout=""),
        Mock(stdout="Codecs:\nED 21 LZMA2\n"),
    ]
    assert sevenzip.get_info().formats == {}
    assert sevenzip.get_supported_compression_methods() == {}
    assert sevenzip.get_info().encoders == ("LZMA2",)


@pytest.fixture
def archive_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    use_7zip(monkeypatch, True)
    return tmp_path


def test_tarball_round_trip(
    archive_dir: Path, worker: ProcessContainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 7z a must not pick up an existing TAR when building a pipeline.
    (archive_dir / "unrelated").touch()
    with tarfile.open("archive.tar", "w") as tar:
        tar.add("unrelated")
    monkeypatch.setattr(sevenzip, "config", {"plugins": {"7zip": {"threads": 2}}})
    popen = Mock(wraps=subprocess.Popen)
    monkeypatch.setattr(subprocess, "Popen", popen)
    source = archive_dir / "99% done"
    source.write_bytes(bytes(range(256)))
    create(worker, [source.name], ArchiveOptions("test.tar.gz", "tar.gz", 5))
    extract(worker, "test.tar.gz", "out")
    output = archive_dir / "out" / source.name
    assert list(output.parent.iterdir()) == [output]
    assert output.read_bytes() == source.read_bytes()
    for stage, progress in [("-so", "-bsp2"), ("-si", "-bsp0")]:
        commands = [
            call.args[0] for call in popen.call_args_list if stage in call.args[0]
        ]
        assert len(commands) >= 2  # Older builds retry extraction without -snld.
        assert all("-mmt=2" in cmd and progress in cmd for cmd in commands)


def test_pipeline_progress() -> None:
    progress = []
    update = sevenzip.progress_handler(progress.append)
    for chunk in [b" 25%\b 10%", b"\b 25% 80% done", b"\b  5%", b"\b10", b"0%"]:
        update(chunk)
    assert progress == [25, 99]


def test_pipeline_reports_producer_error(archive_dir: Path) -> None:
    result = sevenzip.run_7z(["x", "missing.7z"], pipe_to=["a", "-tgzip", "empty.gz"])
    assert result.returncode != 0
    assert "missing.7z" in result.stderr
    assert "\b" not in result.stderr


@pytest.mark.parametrize("algo", ["zip", "7z", "tar", "tar.gz"])
def test_list_archive(archive_dir: Path, worker: ProcessContainer, algo: str) -> None:
    folder = archive_dir / "folder"
    folder.mkdir()
    (folder / "001 = 2").write_bytes(b"hello")
    (archive_dir / "000").touch()
    password = "secret" if algo == "7z" else None
    name = f"-test.{algo}"
    create(
        worker,
        ["folder", "000"],
        ArchiveOptions(name, algo, 5, password=password, encrypt_names=bool(password)),
    )

    items = {entry.path: entry for entry in sevenzip.list_7z_archive(name, password)}
    assert items["folder"].folder
    assert items["000"].size == 0
    file = items[os.path.join("folder", "001 = 2")]
    assert not file.folder
    assert file.size == 5
    assert file.encrypted == bool(password)


def test_archive_listfile(archive_dir: Path, worker: ProcessContainer) -> None:
    names = ["-one", "@two", "three four"]
    if os.name != "nt":
        names.extend(['"quoted"', " padded ", "a*b", "one\ntwo", "@three\rfour"])
    for name in [*names, "unselected", "axb"]:
        (archive_dir / name).touch()

    create(worker, names, ArchiveOptions("test.zip", "zip", 5))
    with zipfile.ZipFile("test.zip") as archive:
        assert sorted(archive.namelist()) == sorted(names)


def test_listing_failure(archive_dir: Path) -> None:
    name = "wrong password.zip"
    (archive_dir / name).write_text("invalid")
    assert not is_archive(name)
    with pytest.raises(RuntimeError, match=r"wrong password\.zip"):
        list(sevenzip.list_7z_archive(name))


def test_archive_check_cancels_subprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "test.zip"
    with zipfile.ZipFile(source, "w"):
        pass
    proc = Mock(stdout=None, stderr=None)
    proc.poll.return_value = None
    cancelled = Mock(return_value=False)
    proc.wait.side_effect = lambda **kwargs: setattr(cancelled, "return_value", True)
    monkeypatch.setattr(sevenzip, "is_enabled", True)
    monkeypatch.setattr(sevenzip, "which", lambda _: "7z")
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=proc))
    monkeypatch.setattr(utils, "should_cancel", cancelled)
    assert not is_archive(str(source))
    proc.kill.assert_called_once()
    proc.wait.assert_called_with()


def test_diagnostic_in_filename() -> None:
    result = sevenzip.ArchiveResult(2, "ERROR: Data Error : wrong password")
    assert not result.needs_password
    result = sevenzip.ArchiveResult(2, "ERROR: Data Error : unsupported method.zip")
    assert not result.unsupported
    assert sevenzip.ArchiveResult(2, "ERROR: Unsupported Method : file").unsupported


@pytest.mark.skipif(os.name == "nt", reason="Literal wildcards are POSIX filenames")
def test_literal_archive_name(archive_dir: Path, worker: ProcessContainer) -> None:
    (archive_dir / "bad.7z").write_text("ordinary text")
    create(worker, ["bad.7z"], ArchiveOptions("*.7z", "7z", 5))
    assert is_archive("*.7z")


@pytest.mark.skipif(os.name == "nt", reason="POSIX filenames")
@pytest.mark.parametrize("algo", ["zip", "7z", "tar", "tar.gz"])
def test_absolute_newlines(
    archive_dir: Path, worker: ProcessContainer, algo: str
) -> None:
    folder = archive_dir / "my\nfolder"
    folder.mkdir()
    sources = [folder / "one\ntwo", folder / "one_two", folder / "end\r"]
    for source in sources:
        source.write_bytes(source.name.encode())
    name = f"backup.{algo}"
    create(worker, [folder.name], ArchiveOptions(name, algo, 5, absolute_paths=True))
    for source in sources:
        source.unlink()
    folder.rmdir()
    extract(worker, name, "out", allow_absolute=True)
    for source in sources:
        assert source.read_bytes() == source.name.encode()
    assert not (archive_dir / "my_folder").exists()
    assert not list((archive_dir / "out").iterdir())


@pytest.mark.skipif(os.name == "nt", reason="POSIX absolute paths")
def test_ambiguous_absolute_newline(archive_dir: Path, worker: ProcessContainer) -> None:
    target = archive_dir / "one\ntwo"
    relative = target.relative_to(target.anchor).with_name("one_two")
    with zipfile.ZipFile("mixed.zip", "w") as archive:
        archive.writestr(str(target), "absolute")
        archive.writestr(str(relative), "relative")
    extract(worker, "mixed.zip", "out", allow_absolute=True)
    worker.mount_bar.return_value.panic.assert_called_once()
    assert not target.exists()
    assert not target.with_name("one_two").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX absolute paths")
@pytest.mark.parametrize(
    ("absolute", "relative"),
    [("file", "sibling"), ("one\ntwo", "one_two/file")],
)
def test_mixed_paths(
    archive_dir: Path, worker: ProcessContainer, absolute: str, relative: str
) -> None:
    target = archive_dir / "original" / absolute
    sibling = target.parent.relative_to(target.anchor) / relative
    with zipfile.ZipFile("mixed.zip", "w") as archive:
        archive.writestr(str(target), "absolute")
        archive.writestr(str(sibling), "relative")
    extract(worker, "mixed.zip", "out", allow_absolute=True)
    assert target.read_text() == "absolute"
    assert (archive_dir / "out" / sibling).read_text() == "relative"
    assert list(target.parent.iterdir()) == [target]


@pytest.mark.parametrize(
    ("algo", "encryption", "native"),
    [("7z", "AES256", True), ("zip", "AES256", True), ("zip", "ZipCrypto", False)],
)
def test_password_retry(
    archive_dir: Path,
    worker: ProcessContainer,
    algo: str,
    encryption: str,
    native: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    name = f"test.{algo}"
    source = archive_dir / "-99% done"
    source.write_bytes(b"private")
    popen = Mock(wraps=subprocess.Popen)
    monkeypatch.setattr(subprocess, "Popen", popen)
    options = ArchiveOptions(
        name,
        algo,
        5,
        password="test-hi bye",
        encryption=encryption,
        encrypt_names=algo == "7z",
    )
    assert "test-hi bye" not in repr(options)
    create(worker, [str(source)], options)
    monkeypatch.setattr(sevenzip, "is_enabled", native)
    assert is_archive(name)
    worker.push_screen.side_effect = ["incorrect", "test-hi bye"]
    extract(worker, name, "out")
    assert (archive_dir / "out" / source.name).read_bytes() == b"private"
    assert worker.push_screen.call_count == 2
    assert all(call.args[0].password for call in worker.push_screen.call_args_list)
    assert "test-hi bye" not in repr(popen.call_args_list)
    assert "incorrect" not in repr(popen.call_args_list)
    assert not list((archive_dir / "out").glob(".rovr-*"))


@pytest.mark.parametrize(
    ("action", "absolute"),
    [
        ("skip", False),
        ("overwrite", False),
        ("rename", False),
        ("cancel", False),
        ("rename", True),
    ],
)
def test_staged_conflict(
    archive_dir: Path, worker: ProcessContainer, action: str, absolute: bool
) -> None:
    folder = archive_dir / "folder"
    folder.mkdir()
    source = folder / "file.txt"
    source.write_text("new")
    create(
        worker,
        ["folder"],
        ArchiveOptions("test.tar.gz", "tar.gz", 5, absolute_paths=absolute),
    )
    source.write_text("old")
    worker.push_screen.return_value = {"value": action, "same_for_next": True}
    worker.mount_bar.reset_mock()
    extract(worker, "test.tar.gz", "out" if absolute else ".", allow_absolute=absolute)
    worker.push_screen.assert_called_once()
    bar = worker.mount_bar.return_value
    if action == "cancel":
        bar.panic.assert_called_once_with(bar_text="Extraction cancelled.")
    else:
        bar.ok.assert_called_once()
    assert source.read_text() == ("new" if action == "overwrite" else "old")
    if action == "rename":
        assert (folder / "file (1).txt").read_text() == "new"
    if absolute:
        assert not list((archive_dir / "out").iterdir())
    assert not list(archive_dir.glob(".rovr-*"))


@pytest.mark.parametrize("mode", ["w", "w:gz", "w:bz2", "w:xz"])
def test_extensionless_tar(
    archive_dir: Path, worker: ProcessContainer, mode: str
) -> None:
    (archive_dir / "file").write_text("content")
    with tarfile.open("backup", mode) as archive:
        archive.add("file")
    extract(worker, "backup", "out")
    assert (archive_dir / "out" / "file").read_text() == "content"


@pytest.mark.parametrize("ext", ["gz", "bz2", "xz"])
def test_empty_tarball(archive_dir: Path, worker: ProcessContainer, ext: str) -> None:
    name = f"empty.tar.{ext}"
    with tarfile.open(name, f"w:{ext}"):
        pass
    assert list(sevenzip.list_7z_archive(name)) == []
    extract(worker, name, "out")
    worker.mount_bar.return_value.ok.assert_called_once()
    assert not list((archive_dir / "out").iterdir())


@pytest.mark.skipif(os.name == "nt", reason="Creating symlinks may require privileges")
@pytest.mark.parametrize("algo", ["7z", "tar.gz"])
@pytest.mark.parametrize("external", [False, True])
def test_archive_symlink(
    archive_dir: Path, worker: ProcessContainer, algo: str, external: bool
) -> None:
    target = "../../outside" if external else "../file"
    (archive_dir / "file").write_text("content")
    (archive_dir / "dir").mkdir()
    (archive_dir / "dir/link").symlink_to(target)
    name = f"test.{algo}"
    create(worker, ["dir", "file"], ArchiveOptions(name, algo, 5))
    worker.mount_bar.return_value.panic.assert_not_called()
    extract(worker, name, "out")
    link = archive_dir / "out/dir/link"
    if external:
        worker.mount_bar.return_value.panic.assert_called_once()
        assert not link.is_symlink()
    else:
        assert os.readlink(link) == target
        assert link.read_text() == "content"


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("notes.gz", b"notes"),
        ("notes.tar.gz", b"notes"),
        ("data.gz", bytes(512) + b"x"),
        ("data.tar.gz", bytes(1024) + b"x"),
        ("zeros.gz", bytes(1024)),
    ],
)
def test_single_gzip_file(
    archive_dir: Path, worker: ProcessContainer, name: str, content: bytes
) -> None:
    (archive_dir / name).write_bytes(gzip.compress(content))
    extract(worker, name, "out")
    assert (archive_dir / "out" / Path(name).stem).read_bytes() == content


@pytest.mark.parametrize("name", ["test.zip", "test.tar.gz"])
def test_duplicate_members(
    archive_dir: Path, worker: ProcessContainer, name: str
) -> None:
    source = archive_dir / "file"
    source.write_text("first")
    if name.endswith(".zip"):
        with zipfile.ZipFile(name, "w") as archive:
            archive.write(source, "file")
            with pytest.warns(UserWarning, match="Duplicate name"):
                archive.writestr("file", "second")
    else:
        with tarfile.open(name, "w:gz") as tar:
            tar.add("file")
            source.write_text("second")
            tar.add("file")
    extract(worker, name, "out")
    assert sorted(p.read_text() for p in (archive_dir / "out").iterdir()) == [
        "first",
        "second",
    ]


def test_publish_cross_device(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "source"
    source.write_text("new")
    target = tmp_path / "target"
    target.write_text("old")
    replace = os.replace

    def cross_device(src: str, dst: str) -> None:
        if src == str(source):
            raise OSError(errno.EXDEV, "cross-device rename")
        assert Path(src).parent.parent == target.parent
        replace(src, dst)

    monkeypatch.setattr(os, "replace", cross_device)
    archive_utils.publish_archive_file(str(source), str(target), True)
    assert target.read_text() == "new"
    assert not list(tmp_path.glob(".rovr-*"))


@pytest.mark.skipif(os.name == "nt", reason="Windows uses exclusive rename")
@pytest.mark.parametrize("error", [errno.EOPNOTSUPP, errno.EPERM])
def test_publish_without_hardlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: int
) -> None:
    monkeypatch.setattr(os, "link", Mock(side_effect=OSError(error, "no hard links")))
    source = tmp_path / "source"
    source.write_bytes(b"contents")
    source.chmod(0o600)
    archive_utils.publish_archive_file("source", "target", False)
    target = tmp_path / "target"
    assert target.read_bytes() == b"contents"
    assert target.stat().st_mode & 0o777 == 0o600
    target.write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        archive_utils.publish_archive_file("source", "target", False)
    assert target.read_bytes() == b"keep"

    (tmp_path / "link").symlink_to("missing")
    archive_utils.publish_archive_file("link", "new-link", False)
    assert os.readlink("new-link") == "missing"


@pytest.mark.skipif(os.name == "nt", reason="Windows uses exclusive rename")
@pytest.mark.parametrize("replaced", [False, True])
def test_cancel_publish_without_hardlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replaced: bool
) -> None:
    monkeypatch.setattr(os, "link", Mock(side_effect=OSError(errno.EPERM, "no links")))
    (tmp_path / "source").write_bytes(b"data")
    target = tmp_path / "target"

    def cancel() -> bool:
        if replaced:
            target.unlink()
            target.write_bytes(b"other writer")
        return True

    monkeypatch.setattr(utils, "should_cancel", cancel)
    with pytest.raises(utils.ExitNow):
        archive_utils.publish_archive_file("source", "target", False)
    if replaced:
        assert target.read_bytes() == b"other writer"
    else:
        assert not target.exists()


@pytest.mark.usefixtures("info_command")
@pytest.mark.parametrize("existing", [False, True])
def test_destination_changed(
    tmp_path: Path,
    worker: ProcessContainer,
    monkeypatch: pytest.MonkeyPatch,
    existing: bool,
) -> None:
    (tmp_path / "file").touch()
    target = tmp_path / "test.zip"
    if existing:
        target.write_bytes(b"original")
        worker.push_screen.return_value = True

    def compress(
        files: list[str], output: str, *args, **kwargs
    ) -> sevenzip.ArchiveResult:
        Path(output).write_bytes(b"archive")
        target.write_bytes(b"other")
        return sevenzip.ArchiveResult(0, "")

    monkeypatch.setattr(sevenzip, "create_archive", compress)
    create(worker, ["file"], ArchiveOptions("test.zip", "zip", 5))
    worker.mount_bar.return_value.panic.assert_called_once()
    assert worker.push_screen.call_count == int(existing)
    assert target.read_bytes() == b"other"
    assert not list(tmp_path.glob(".rovr-*"))


@pytest.mark.parametrize("native", [True, False])
def test_extraction_target_appears(
    tmp_path: Path,
    worker: ProcessContainer,
    monkeypatch: pytest.MonkeyPatch,
    native: bool,
) -> None:
    use_7zip(monkeypatch, native)
    with zipfile.ZipFile("test.zip", "w") as archive:
        archive.writestr("file", "archived")
    publish = archive_utils.publish_archive_file

    def race(source: str, target: str, overwrite: bool) -> None:
        Path(target).write_text("other writer")
        publish(source, target, overwrite)

    monkeypatch.setattr(archive_utils, "publish_archive_file", race)
    extract(worker, "test.zip", "out")
    assert (tmp_path / "out/file").read_text() == "other writer"
    worker.mount_bar.return_value.panic.assert_called_once()


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory permissions")
def test_directory_permissions(archive_dir: Path, worker: ProcessContainer) -> None:
    private = archive_dir / "private"
    private.mkdir(mode=0o700)
    (private / "file").touch()
    create(worker, ["private"], ArchiveOptions("test.7z", "7z", 5))
    extract(worker, "test.7z", "out")
    assert (archive_dir / "out/private").stat().st_mode & 0o777 == 0o700
    existing = archive_dir / "existing/private"
    existing.mkdir(parents=True)
    existing.chmod(0o750)
    extract(worker, "test.7z", "existing")
    assert (existing / "file").exists()
    assert existing.stat().st_mode & 0o777 == 0o750


@pytest.mark.skipif(os.name == "nt", reason="Creating symlinks may require privileges")
def test_archive_output_alias(tmp_path: Path, worker: ProcessContainer) -> None:
    source = tmp_path / "input"
    source.write_text("keep")
    (tmp_path / "alias").symlink_to(".", target_is_directory=True)
    create(worker, ["input"], ArchiveOptions("alias/input", "zip", 5))
    worker.push_screen.assert_not_called()
    worker.mount_bar.return_value.panic.assert_called_once()
    assert source.read_text() == "keep"


def test_archive_replacement(tmp_path: Path, worker: ProcessContainer) -> None:
    (tmp_path / "file").write_text("new")
    (tmp_path / "test.zip").write_text("old")
    worker.push_screen.return_value = True
    create(worker, ["file"], ArchiveOptions("test.zip", "zip", 5))
    worker.push_screen.assert_called_once()
    with zipfile.ZipFile("test.zip") as archive:
        assert archive.read("file") == b"new"


def test_fallback_never_drops_password(
    tmp_path: Path, worker: ProcessContainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sevenzip, "is_enabled", False)
    (tmp_path / "file").write_text("private")
    create(worker, ["file"], ArchiveOptions("test.zip", "zip", 5, password="secret"))
    worker.mount_bar.return_value.panic.assert_called_once()
    assert not (tmp_path / "test.zip").exists()


@pytest.mark.parametrize("enabled", [False, True])
def test_multiarchive_fallback(
    tmp_path: Path,
    worker: ProcessContainer,
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
) -> None:
    monkeypatch.setattr(sevenzip, "is_enabled", enabled)
    if enabled:
        monkeypatch.setattr(sevenzip, "is_available", lambda: True)
        monkeypatch.setattr(
            sevenzip, "get_info", Mock(return_value=sevenzip.SevenZipInfo({}, ()))
        )
        result = sevenzip.ArchiveResult(2, "ERROR: Unsupported archive type")
        monkeypatch.setattr(sevenzip, "extract_archive", Mock(return_value=result))
    (tmp_path / "file").write_text("content")
    create(worker, ["file"], ArchiveOptions("test.zip", "zip", 5))
    extract(worker, "test.zip", "out")
    assert (tmp_path / "out" / "file").read_text() == "content"


@pytest.fixture(name="screen")
def creator() -> SevenZipCreationScreen:
    methods = {
        "zip": ("Deflate", "Copy"),
        "7z": ("LZMA2", "LIZARD"),
        "tar.gz": ("Deflate",),
    }
    return SevenZipCreationScreen("notes.txt.zip", methods)


async def test_zip_password_validation(screen: SevenZipCreationScreen) -> None:
    async with App().run_test() as pilot:
        await pilot.app.push_screen(screen)
        for password, repeat, disabled in [
            ("x", "", True),
            ("x", "y", True),
            ("a" * 99, "a" * 99, False),
            ("a" * 100, "a" * 100, True),
        ]:
            screen.password_input.value = password
            screen.repeat.value = repeat
            await pilot.pause()
            assert screen.create_button.disabled == disabled
        assert "99" in (screen.query_one("#sevenzip_options").border_subtitle or "")
        screen.repeat.focus()
        await pilot.press("enter")
        assert pilot.app.screen is screen
        screen.encryption.value = "ZipCrypto"
        await pilot.pause()
        assert not screen.create_button.disabled
        screen.password_input.value = screen.repeat.value = "páss"
        await pilot.pause()
        assert screen.create_button.disabled
        screen.format_select.value = "7z"
        await pilot.pause()
        assert not screen.create_button.disabled


async def test_unzip_menu_updates(tmp_path: Path) -> None:
    app = Application(startup_path=str(tmp_path))
    async with app.run_test() as pilot:
        menu = FileListRightClickMenu()
        child = FileListRightClickChildMenu(
            RightClickMenuOption("More", action=None, id="group_0")
        )
        await app.mount(menu, child)
        for popup in (menu, child):
            popup.set_options([
                RightClickMenuOption(
                    "Extract", action="rovr:unzip", id="unzip", disabled=True
                )
            ])
        for disabled in (False, True):
            app.query_one("#unzip").disabled = disabled
            await pilot.pause()
            assert menu.get_option("unzip").disabled == disabled
            assert child.get_option("unzip").disabled == disabled


async def test_creator_controls(screen: SevenZipCreationScreen) -> None:
    async with App().run_test(size=(110, 35)) as pilot:
        await pilot.app.push_screen(screen)
        await pilot.pause()
        toggle = screen.absolute_paths
        assert toggle.render_line(0).text.strip() == get_toggle_button_icon("inner")
        await pilot.click(toggle)
        assert toggle.render_line(0).text.strip() == get_toggle_button_icon(
            "inner_filled"
        )
        await pilot.click("#format", offset=(2, 0))
        assert screen.format_select.expanded
        await pilot.click("#sevenzip_options", offset=(3, 2))
        assert not screen.format_select.expanded
        await pilot.click("#method")
        assert screen.method.expanded
        await pilot.click("#method")
        assert not screen.method.expanded


async def test_creator_formats(screen: SevenZipCreationScreen) -> None:
    async with App().run_test(size=(110, 35)) as pilot:
        await pilot.app.push_screen(screen)
        filename = screen.query_one("#input", Input)
        screen.password_input.value = screen.repeat.value = "x"
        screen.method.value = "Copy"
        await pilot.pause()
        assert not screen.level.parent.display
        filename.value = "folder.v1.tar.gz"
        await pilot.pause()
        assert screen.format_select.value == "tar.gz"
        assert screen.method.disabled
        assert not screen.password_input.parent.display
        for ext, method, levels in [
            ("7z", "LIZARD", (10, 49, 10)),
            ("tar.zst", None, (1, 22, 3)),
        ]:
            screen.format_select.value = ext
            await pilot.pause()
            assert filename.value == f"folder.v1.{ext}"
            if method:
                screen.method.value = method
                await pilot.pause()
            assert screen.method.parent.display == bool(method)
            assert screen.absolute_paths.parent.display == (ext in screen.methods)
            assert (screen.level.min, screen.level.max, screen.level.value) == levels
        await pilot.click("#create")
        assert isinstance(pilot.app.screen, YesOrNo)
        await pilot.click("#no")
        assert pilot.app.screen is screen


@pytest.mark.parametrize("name", ["backup", "backup.tar.lz4"])
async def test_creator_keeps_extra_tarball_suffix(name: str) -> None:
    screen = SevenZipCreationScreen("backup.tar.lz4", {"tar.lz4": ("lz4",)})
    result = Mock()
    async with App().run_test() as pilot:
        await pilot.app.push_screen(screen, result)
        screen.query_one("#input", Input).value = name
        await pilot.press("enter")
        await iter_until(pilot, lambda: result.called)
        assert result.call_args.args[0].path == "backup.tar.lz4"
