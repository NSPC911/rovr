import asyncio
import json
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest

from rovr.functions import ipc_receiver


class Writer:
    def __init__(self, port: int = 4321) -> None:
        self.data = b""
        self.port = port
        self.closed = False
        self.drained = False

    def write(self, data: bytes) -> None:
        self.data += data

    def get_extra_info(self, _name: str) -> tuple[str, int]:
        return ("127.0.0.1", self.port)

    async def drain(self) -> None:
        self.drained = True

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        pass


def reader_for(message: Any) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(json.dumps(message).encode() + b"\n")
    reader.feed_eof()
    return reader


def response(writer: Writer) -> dict[str, Any]:
    return json.loads(writer.data)


@pytest.mark.parametrize(("permission", "expected"), [("allow", True), ("deny", False)])
async def test_check_permission_uses_action_permission(
    monkeypatch: pytest.MonkeyPatch, permission: str, expected: bool
) -> None:
    monkeypatch.setattr(
        ipc_receiver,
        "config",
        {"settings": {"ipc": {"permissions": {"quit": permission}}}},
    )

    assert (
        await ipc_receiver.check_permission(cast(Any, object()), "quit", []) is expected
    )


async def test_check_permission_uses_subaction_and_prompts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        ipc_receiver,
        "config",
        {"settings": {"ipc": {"permissions": {"clipboard.copy": "prompt"}}}},
    )
    screens: list[Any] = []

    def push_screen(screen: Any, callback: Any) -> None:
        screens.append(screen)
        callback(True)

    app = SimpleNamespace(push_screen=push_screen)

    assert await ipc_receiver.check_permission(cast(Any, app), "clipboard", ["copy", "a"])
    assert screens


def test_assemble_and_write_selects_output_or_error() -> None:
    success = Writer()
    failure = Writer()

    ipc_receiver.assemble_and_write(cast(Any, success), True, out=0)
    ipc_receiver.assemble_and_write(cast(Any, failure), False, err="bad")

    assert response(success) == {"ok": True, "out": 0}
    assert response(failure) == {"ok": False, "err": "bad"}


async def test_conn_rejects_wrong_token() -> None:
    writer = Writer()

    await ipc_receiver.conn(
        cast(Any, object()),
        reader_for({"token": "wrong", "action": "quit", "args": []}),
        cast(Any, writer),
        "secret",
    )

    assert response(writer) == {"ok": False, "err": "unauthorized"}


async def test_conn_identifies_instance(monkeypatch: pytest.MonkeyPatch) -> None:
    writer = Writer(9876)
    monkeypatch.setattr(ipc_receiver.os, "getpid", lambda: 123)

    await ipc_receiver.conn(
        cast(Any, object()),
        reader_for({"token": "secret", "action": "_show_urself", "args": []}),
        cast(Any, writer),
        "secret",
    )

    assert response(writer) == {
        "ok": True,
        "out": {"pid": 123, "port": 9876},
    }


@pytest.mark.parametrize(
    ("action", "args", "error"),
    [
        ("cd", [], "path not provided"),
        ("cd", ["one", "two"], "too many arguments"),
        ("clipboard", [], "clipboard action not provided"),
        ("clipboard", ["invalid"], "clipboard action is not valid"),
        ("tab", [], "tab action not provided"),
        ("tab", ["invalid"], "tab action is not valid"),
        ("tab", ["focus"], "too few arguments"),
        ("tab", ["focus", "0", "1"], "too many arguments"),
        ("theme", [], "theme action not provided"),
        ("theme", ["invalid"], "theme action is not valid"),
        ("theme", ["set"], "theme name not provided"),
        ("theme", ["set", "one", "two"], "too many arguments"),
        ("invalid", [], "action is not valid"),
    ],
)
async def test_conn_validates_actions(action: str, args: list[str], error: str) -> None:
    writer = Writer()

    await ipc_receiver.conn(
        cast(Any, object()),
        reader_for({"token": "secret", "action": action, "args": args}),
        cast(Any, writer),
        "secret",
    )

    assert response(writer) == {"ok": False, "err": error}


@pytest.mark.parametrize(
    "args",
    [
        ["new"],
        ["new", "--focus"],
        ["new", ".", "--focus"],
        ["focus", "1"],
        ["close"],
        ["close", "1"],
        ["history"],
        ["history", "1"],
    ],
)
async def test_tab_arguments(args: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    tab = SimpleNamespace(
        directory=".", session=SimpleNamespace(directories=["."], historyIndex=0)
    )
    tabs = Mock(tabs=[object(), tab], active_tab=tab)
    tabs.add_tab = AsyncMock(return_value=tab)
    tabs.remove_tab = AsyncMock()
    monkeypatch.setattr(ipc_receiver, "check_permission", AsyncMock(return_value=True))
    writer = Writer()
    await ipc_receiver.conn(
        cast(Any, SimpleNamespace(tabWidget=tabs)),
        reader_for({"token": "secret", "action": "tab", "args": args}),
        cast(Any, writer),
        "secret",
    )
    assert response(writer)["ok"]
    match args[0]:
        case "new":
            tabs.add_tab.assert_awaited_once_with(
                ipc_receiver.getcwd(), focus="--focus" in args
            )
        case "focus":
            tabs.action_activate_tab.assert_called_once_with(1)
        case "close":
            tabs.remove_tab.assert_awaited_once_with(tab)
        case "history":
            assert response(writer)["out"] == {"directories": ["."], "index": 0}


async def test_conn_copies_existing_items(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    existing = tmp_path / "existing"
    existing.touch()
    calls: list[tuple[list[str], str]] = []
    clipboard = SimpleNamespace(
        copy_to_clipboard=lambda paths, selection: calls.append((paths, selection)),
        cut_to_clipboard=lambda _paths, _selection: None,
    )
    app = SimpleNamespace(Clipboard=clipboard)

    async def allow(_app: Any, _action: str, _args: list[str]) -> bool:
        return True

    monkeypatch.setattr(ipc_receiver, "check_permission", allow)
    writer = Writer()

    await ipc_receiver.conn(
        cast(Any, app),
        reader_for({
            "token": "secret",
            "action": "clipboard",
            "args": [
                "copy",
                str(existing),
                str(existing),
                "missing",
            ],
        }),
        cast(Any, writer),
        "secret",
    )

    assert calls == [([str(existing)], False)]
    assert response(writer) == {"ok": True, "out": ["missing"]}


@pytest.mark.parametrize(
    ("operation", "items"),
    [("copy", ["item"]), ("cut", ["item"])],
)
async def test_conn_pastes_clipboard_block(
    monkeypatch: pytest.MonkeyPatch, operation: str, items: list[str]
) -> None:
    calls: list[tuple[list[str], list[str]]] = []

    class PasteWorker:
        result = True

        async def wait(self) -> None:
            pass

    process_container = SimpleNamespace(
        paste_items=lambda copied, cut, _dest: (
            calls.append((copied, cut)) or PasteWorker()
        )
    )
    app = SimpleNamespace(
        Clipboard=SimpleNamespace(selected=(operation, ["item"])),
        query_one=lambda _selector: process_container,
    )
    app.app = app

    async def allow(_app: Any, _action: str, _args: list[str]) -> bool:
        return True

    monkeypatch.setattr(ipc_receiver, "check_permission", allow)
    writer = Writer()
    await ipc_receiver.conn(
        cast(Any, app),
        reader_for({
            "token": "secret",
            "action": "clipboard",
            "args": ["paste"],
        }),
        cast(Any, writer),
        "secret",
    )

    assert calls == [(operation, items)]


async def test_conn_selects_and_unselects_clipboard_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clipboard = SimpleNamespace(options=[object()], index=None, _active=None)

    def set_index(index: int | None) -> None:
        clipboard.index = index
        clipboard._active = None if index is None else clipboard.options[index]

    clipboard.set_index = set_index
    app = SimpleNamespace(Clipboard=clipboard)

    async def allow(_app: Any, _action: str, _args: list[str]) -> bool:
        return True

    monkeypatch.setattr(ipc_receiver, "check_permission", allow)

    select_writer = Writer()
    await ipc_receiver.conn(
        cast(Any, app),
        reader_for({
            "token": "secret",
            "action": "clipboard",
            "args": ["select", "0"],
        }),
        cast(Any, select_writer),
        "secret",
    )
    assert clipboard.index == 0
    assert clipboard._active is clipboard.options[0]
    assert response(select_writer) == {"ok": True}

    unselect_writer = Writer()
    await ipc_receiver.conn(
        cast(Any, app),
        reader_for({
            "token": "secret",
            "action": "clipboard",
            "args": ["unselect"],
        }),
        cast(Any, unselect_writer),
        "secret",
    )
    assert clipboard.index is None
    assert clipboard._active is None
    assert response(unselect_writer) == {"ok": True, "out": 0}


async def test_wrapper_reports_internal_errors_and_closes_writer() -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(b"not json\n")
    reader.feed_eof()
    writer = Writer()

    await ipc_receiver.wrapper(cast(Any, object()), "secret", reader, cast(Any, writer))

    assert response(writer)["err"].startswith("internal exception (JSONDecodeError)")
    assert writer.drained
    assert writer.closed
