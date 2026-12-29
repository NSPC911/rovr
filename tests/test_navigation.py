import os
from pathlib import Path
from typing import Any, cast

import pytest
from textual import events, on
from textual.app import App
from textual.widgets import OptionList, Tabs

from rovr.app import Application
from rovr.classes.mixins import CursorNavigationMixin, ScrollOffMixin
from rovr.components.search_container import SearchInput
from rovr.functions.cwd import chdir, getcwd
from rovr.header.tabs import TablineTab
from rovr.navigation_widgets import BackButton
from rovr.variables.constants import config

from .conftest import iter_until, workers_finished


class TabNavigationApp(Application):
    def __init__(self, startup_path: str) -> None:
        super().__init__(startup_path)
        self.tab_activations = 0

    @on(Tabs.TabActivated)
    def count_tab_activations(self) -> None:
        self.tab_activations += 1


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="Creating symlinks may require privileges")
async def test_navigation_preserves_directory_symlink(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)

    app = Application(startup_path=link.as_posix())
    async with app.run_test(size=(143, 37)) as pilot:
        await iter_until(pilot, lambda: app.tabWidget.active_tab is not None)

        assert getcwd() == str(link)
        assert app.tabWidget.active_tab.directory == str(link)

        await pilot.click("UpButton")
        await iter_until(pilot, lambda: getcwd() == str(tmp_path))


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.name == "nt",
    reason="Deleting directories that are in use is not allowed on Windows",
)
async def test_dir_returns_last_known(tmp_path: Path) -> None:
    import shutil

    target = tmp_path / "target" / "nested" / "dir"
    target.mkdir(parents=True, exist_ok=True)
    chdir(target.as_posix())
    assert getcwd() == str(target)
    shutil.rmtree(tmp_path / "target")
    assert getcwd() == str(target)
    with pytest.raises(FileNotFoundError):
        os.getcwd()


@pytest.mark.asyncio
async def test_nav(tmp_path: Path) -> None:
    os.mkdir(tmp_path / "test")
    open(tmp_path / "test" / "file.txt", "w").close()
    app = Application(startup_path=tmp_path.as_posix())
    async with app.run_test(size=(143, 37)) as pilot:
        await iter_until(pilot, lambda: bool(app.file_list.get_option_at_index(0)))
        assert (nested_thing := app.file_list.get_option_at_index(0))
        assert (
            nested_thing.dir_entry.is_dir()
            and nested_thing.dir_entry.name == Path(tmp_path / "test").name
        )
        app.file_list.select(app.file_list.get_option_at_index(0))
        # honestly no better way to do that
        await iter_until(
            pilot, lambda: app.file_list.get_option_at_index(0).dir_entry.is_file()
        )
        assert app.file_list.get_option_at_index(0).dir_entry.name == "file.txt"
        await pilot.click(BackButton)
        await iter_until(
            pilot, lambda: app.file_list.get_option_at_index(0).dir_entry.is_dir()
        )


async def test_bypass_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    nested = tmp_path / "second" / "nested"
    nested.mkdir(parents=True)
    (nested / "file.txt").touch()
    (tmp_path / "first").mkdir()
    (nested.parent / ".hidden").touch()
    monkeypatch.setitem(
        cast(dict[str, Any], config["interface"]), "show_hidden_files", False
    )
    monkeypatch.setattr(
        "rovr.functions.path.is_hidden_file", lambda entry: entry.name == ".hidden"
    )

    app = Application(startup_path=str(nested))
    async with app.run_test(size=(143, 37)) as pilot:
        await iter_until(pilot, lambda: app.file_list.highlighted_option is not None)
        app.file_list.action_bypass_down_tree()
        assert Path.cwd() == nested
        app.file_list.action_bypass_up_tree()
        await iter_until(
            pilot,
            lambda: (
                app.file_list.highlighted_option is not None
                and app.file_list.highlighted_option.dir_entry.name == "second"
            ),
        )
        assert Path.cwd() == tmp_path
        app.file_list.action_bypass_down_tree()
        assert Path.cwd() == nested


@pytest.mark.asyncio
async def test_multiple_startup_paths_open_tabs(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()

    app = Application(startup_path=[first.as_posix(), second.as_posix()])
    async with app.run_test(size=(143, 37)) as pilot:
        await iter_until(pilot, lambda: app.tabWidget.active_tab is not None)

        assert len(app.tabWidget.query(TablineTab)) == 2
        assert isinstance(app.tabWidget.active_tab, TablineTab)
        assert app.tabWidget.active_tab.directory == str(first)
        assert Path.cwd() == first


@pytest.mark.asyncio
async def test_startup_file_is_highlighted(tmp_path: Path) -> None:
    target = tmp_path / "target.txt"
    target.touch()
    (tmp_path / "another.txt").touch()

    app = Application(startup_path=target.as_posix())
    async with app.run_test(size=(143, 37)) as pilot:
        await iter_until(
            pilot,
            lambda: (
                app.file_list.highlighted_option is not None
                and app.file_list.highlighted_option.dir_entry.name == target.name
            ),
        )

        assert Path.cwd() == tmp_path


@pytest.mark.asyncio
async def test_history_nav(tmp_path: Path) -> None:
    os.mkdir(tmp_path / "test1")
    app = Application(startup_path=tmp_path.as_posix())
    async with app.run_test(size=(143, 37)) as pilot:
        await iter_until(
            pilot,
            lambda: (
                app.query_one("BackButton").disabled
                and app.query_one("ForwardButton").disabled
                and (not app.query_one("UpButton").disabled)
            ),
        )
        await pilot.click("UpButton")
        await iter_until(
            pilot,
            lambda: (
                app.query_one("ForwardButton").disabled
                and (not app.query_one("BackButton").disabled)
                and (not app.query_one("UpButton").disabled)
            ),
        )
        await pilot.click("BackButton")
        await iter_until(
            pilot,
            lambda: (
                app.query_one("BackButton").disabled
                and (not app.query_one("ForwardButton").disabled)
                and (not app.query_one("UpButton").disabled)
            ),
        )
        await pilot.click("ForwardButton")
        await iter_until(
            pilot,
            lambda: (
                app.query_one("ForwardButton").disabled
                and (not app.query_one("BackButton").disabled)
                and (not app.query_one("UpButton").disabled)
            ),
        )


@pytest.mark.asyncio
async def test_tab_highlight(tmp_path: Path) -> None:
    for i in range(10):
        open(tmp_path / f"file{i}", "w").close()

    app = Application(startup_path=tmp_path.as_posix())
    async with app.run_test(size=(143, 37)) as pilot:
        await pilot.pause()
        app.file_list.highlighted = 5
        await pilot.pause()
        (name, index) = (
            app.file_list.highlighted_option.dir_entry.name,
            app.file_list.highlighted,
        )
        await app.tabWidget.add_tab("")
        await pilot.pause()
        app.tabWidget.action_next_tab()
        await pilot.pause()
        await iter_until(
            pilot,
            lambda: (
                app.file_list.highlighted_option.dir_entry.name == name
                and app.file_list.highlighted == index
            ),
        )


@pytest.mark.asyncio
async def test_activate_tab_offset_emits_once(tmp_path: Path) -> None:
    app = TabNavigationApp(tmp_path.as_posix())

    async with app.run_test(size=(143, 37)) as pilot:
        await pilot.pause()
        await app.tabWidget.add_tab("")
        await app.tabWidget.add_tab("")
        await pilot.pause()
        tabs = lambda: app.tabWidget._potentially_active_tabs
        active = app.tabWidget.active_tab
        assert active is not None
        app.tab_activations = 0

        app.action_cycle_tab(2)
        await pilot.pause()

        assert app.tabWidget.active_tab is tabs()[1]
        assert app.tab_activations == 1
        # it is reachable btw, ignore pyright
        await pilot.pause()
        app.tab_activations = 0
        await app.tabWidget.add_tab("", focus=False)
        app.action_cycle_tab(-2)
        await pilot.pause()
        assert app.tabWidget.active_tab is tabs()[3]
        assert app.tab_activations == 1


@pytest.mark.asyncio
async def test_activate_tab_absolute_emits_once(tmp_path: Path) -> None:
    app = TabNavigationApp(tmp_path.as_posix())

    async with app.run_test(size=(143, 37)) as pilot:
        await pilot.pause()
        await app.tabWidget.add_tab("")
        await app.tabWidget.add_tab("")
        await app.tabWidget.add_tab("", focus=False)
        await pilot.pause()
        tabs = app.tabWidget._potentially_active_tabs
        active = app.tabWidget.active_tab
        assert active is not None
        expected = tabs[1]
        app.tab_activations = 0

        app.action_activate_tab(1)
        await pilot.pause()

        assert app.tabWidget.active_tab is expected
        assert app.tab_activations == 1


@pytest.mark.asyncio
async def test_tab_search(tmp_path: Path) -> None:
    for i in range(10):
        open(tmp_path / f"file{i}.txt", "w").close()

    app = Application(startup_path=tmp_path.as_posix())
    async with app.run_test(size=(143, 37)) as pilot:
        await pilot.pause()
        app.file_list.highlighted = 5
        await pilot.pause()
        app.file_list.input.value = "file"
        (name, index) = (
            app.file_list.highlighted_option.dir_entry.name,
            app.file_list.highlighted,
        )
        await app.tabWidget.add_tab("")
        app.tabWidget.action_next_tab()
        await iter_until(pilot, lambda: bool(app.tabWidget.active_tab))
        await workers_finished(pilot, app.file_list)

        # this also helps to find issues with the watcher/session manager
        # don't ignore errors related to this please!
        await iter_until(pilot, lambda: bool(app.file_list.input.value == "file"))
        assert app.file_list.input.value == "file"
        assert app.tabWidget.active_tab.session.search == "file"
        assert app.file_list.highlighted_option.dir_entry.name == name
        assert app.file_list.highlighted == index


@pytest.mark.asyncio
async def test_tab_nav_keeps_selections(tmp_path: Path) -> None:
    for i in range(10):
        open(tmp_path / f"file{i}.txt", "w").close()

    app = Application(startup_path=tmp_path.as_posix())
    async with app.run_test(size=(143, 37)) as pilot:
        await pilot.pause()
        await app.file_list.toggle_mode()
        await app.file_list.action_select_cursor(4)
        await app.tabWidget.add_tab("", focus=True)
        await pilot.pause()
        app.tabWidget.action_next_tab()
        await pilot.pause()
        assert app.file_list.select_mode == "explicit"
        assert app.file_list.selected


@pytest.mark.asyncio
async def test_tab_search_clears_on_navigation(tmp_path: Path) -> None:
    os.mkdir(tmp_path / "nested")
    open(tmp_path / "file0.txt", "w").close()

    app = Application(startup_path=tmp_path.as_posix())
    async with app.run_test(size=(143, 37)) as pilot:
        await iter_until(pilot, lambda: bool(app.file_list.options))
        app.file_list.input.value = "file"
        await pilot.pause()
        assert app.tabWidget.active_tab.session.search == "file"

        app.cd((tmp_path / "nested").as_posix())
        await workers_finished(pilot, app.file_list)
        await pilot.pause(1)

        assert app.file_list.input.value == ""
        assert app.tabWidget.active_tab.session.search == ""


@pytest.mark.asyncio
async def test_sidebar_search_does_not_override_tab_search(tmp_path: Path) -> None:
    for i in range(3):
        open(tmp_path / f"file{i}.txt", "w").close()

    app = Application(startup_path=tmp_path.as_posix())
    async with app.run_test(size=(143, 37)) as pilot:
        await iter_until(pilot, lambda: bool(app.file_list.options))
        app.file_list.input.value = "file"
        await pilot.pause()
        assert app.tabWidget.active_tab.session.search == "file"

        sidebar_search = app.query_one("#pinned_sidebar_container").query_one(SearchInput)
        sidebar_search.value = "home"
        await pilot.pause()

        assert app.tabWidget.active_tab.session.search == "file"


@pytest.mark.asyncio
async def test_tab_multiselection(tmp_path: Path) -> None:
    for i in range(10):
        open(tmp_path / f"file{i}", "w").close()

    app = Application(startup_path=tmp_path.as_posix())
    async with app.run_test(size=(143, 37)) as pilot:
        await pilot.pause()
        app.file_list.highlighted = 5
        await pilot.pause()
        await app.file_list.toggle_mode()
        for index in [2, 4, 7, 0]:
            app.file_list.select(app.file_list.get_option_at_index(index))
        await app.tabWidget.add_tab("")
        await pilot.pause()
        app.tabWidget.action_next_tab()
        await workers_finished(pilot, app.file_list)

        assert app.file_list.select_mode == "explicit"
        indexes = [0, 2, 4, 7]
        for selected_id in app.file_list.selected:
            assert app.file_list.get_option_index(selected_id) in indexes
            indexes.remove(app.file_list.get_option_index(selected_id))


@pytest.mark.asyncio
async def test_preview_bypass_folder(tmp_path: Path) -> None:
    os.makedirs(tmp_path / "folder" / "subfolder")
    open(tmp_path / "folder" / "file.txt", "w").close()
    open(tmp_path / "folder" / "subfolder" / "subfoldered-file.txt", "w").close()
    app = Application(startup_path=tmp_path.as_posix())
    async with app.run_test(size=(143, 37)) as pilot:
        await pilot.pause()
        assert app.file_list.highlighted == 0
        await workers_finished(pilot, app.query_one("PreviewContainer"))
        app.query_one("PreviewContainer").query_one("FileList").highlighted = 0
        await pilot.pause()
        app.query_one("PreviewContainer").query_one("FileList").action_select()
        await pilot.pause()
        await workers_finished(pilot, app.file_list)
        assert app.file_list.highlighted == 0
        assert app.file_list.highlighted_option.dir_entry.name == "subfoldered-file.txt"


@pytest.mark.asyncio
async def test_right_click_empty(tmp_path: Path) -> None:
    os.makedirs(tmp_path / "folder")
    app = Application(startup_path=(tmp_path / "folder").as_posix())
    async with app.run_test(size=(143, 37)) as pilot:
        await pilot.pause()
        await pilot._post_mouse_events(
            [events.MouseDown, events.MouseUp, events.Click],
            app.file_list,
            (8, 0),
            button=3,
            shift=False,
            meta=False,
            control=False,
            times=1,
        )


class ScrollList(ScrollOffMixin, CursorNavigationMixin, OptionList):
    pass


@pytest.mark.parametrize("count", [11, 12])
async def test_scrolloff_centers_and_wraps(count: int) -> None:
    options = ScrollList(*(str(i) for i in range(count)))
    async with App().run_test(size=(30, 8)) as pilot:
        await pilot.app.mount(options)
        await pilot.pause()
        assert options.scrollable_content_region.height == 6
        options.highlighted = 0
        for direction in (-1, 1):
            for step in range(1, count + 1):
                options.action_cursor(direction)
                index = direction * step % count
                assert options.highlighted == index
                assert options.scroll_offset.y == min(max(index - 3, 0), count - 6)
