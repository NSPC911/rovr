import logging
import os
import tempfile
from hashlib import blake2b
from pathlib import Path
from shutil import which
from typing import Callable
from unittest.mock import patch

import pytest
from textual.dom import DOMNode
from textual.pilot import Pilot

# Patch environment BEFORE importing any rovr modules so config is initialized isolated
_test_config_dir = tempfile.mkdtemp(prefix="rovr_test_config_")
os.environ["ROVR_CONFIG_FOLDER"] = _test_config_dir

from rovr.variables import maps  # noqa: E402


async def iter_until(
    pilot: Pilot,
    method: Callable[[], bool],
    timeout: float = 2.0,
    interval: float = 0.1,
) -> None:
    """Helper function to repeatedly call a method until it returns True or a timeout is reached.
     Args:
        pilot: The Pilot instance to use for pausing between calls.
        method: A callable that returns a boolean indicating whether the desired condition is met.
        timeout: The maximum time to wait for the condition to be met, in seconds.
        interval: The time to wait between calls to the method, in seconds.

    Raises:
        AssertionError: If the method does not return True within the specified timeout.
    """  # noqa: DOC502
    for _ in range(int(timeout / interval)):
        await pilot.pause(interval)
        if method():
            return
    assert method()


async def workers_finished(
    pilot: Pilot,
    dom_node: DOMNode | str,
    timeout: float = 2.0,
    interval: float = 0.1,
) -> None:
    """Helper function to wait until there are no running workers associated with a specific DOM node.
    Args:
        pilot: The Pilot instance to use for pausing between checks.
        dom_node: The DOM node (or its selector) to check for associated workers.
        timeout: The maximum time to wait for the workers to stop, in seconds.
        interval: The time to wait between checks, in seconds.
    Raises:
        AssertionError: If there are still running workers associated with the DOM node after the specified timeout.
    """  # noqa: DOC502
    the_widget_in_question: DOMNode = (
        pilot.app.query_one(dom_node) if isinstance(dom_node, str) else dom_node
    )

    def can() -> bool:
        return not any(
            worker
            for worker in pilot.app.workers
            if worker.node == the_widget_in_question and worker.is_running
        )

    for _ in range(int(timeout / interval)):
        await pilot.pause(interval)
        if can():
            return
    assert can()


# Patch sys.__stdin__ early (before test collection imports application modules)
# so that textual_image skips terminal queries that require a real TTY.
# also no, i cannot use pytest fixures because the import of textual_image happens
# before the test even runs, so the patch has to be global and outside of any function.
logging.getLogger("textual_image._terminal").setLevel(logging.FATAL)
_stdin_patch = patch("sys.__stdin__", None)
_stdin_patch.start()


def get_blake(string: str) -> str:
    return blake2b(string.encode(), digest_size=8).hexdigest()


def use_7zip(monkeypatch: pytest.MonkeyPatch, enabled: bool) -> None:
    from rovr.functions import sevenzip

    monkeypatch.setattr(sevenzip, "is_enabled", enabled)
    if enabled:
        if not (executable := which("7zz") or which("7z")):
            pytest.skip("7-Zip not installed")
        monkeypatch.setattr(sevenzip, "sze", executable)


@pytest.fixture(autouse=True)
def isolate_test_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_dir = tmp_path / ("../config" + get_blake(tmp_path.as_posix()))
    # ensure cd
    monkeypatch.chdir(tmp_path)
    # reset
    monkeypatch.setattr("rovr.functions.pins.pins", {})
    monkeypatch.setattr("rovr.functions.folder_prefs.folder_prefs", {})

    config_root = config_dir.as_posix()
    monkeypatch.setattr(maps.RovrVars, "ROVRCONFIG", config_root)

    cache_root = (config_dir / "cache").as_posix()
    monkeypatch.setattr(maps.RovrVars, "ROVRTEMP", cache_root)
    monkeypatch.setattr(maps.RovrVars, "ROVRSTATE", cache_root)

    monkeypatch.setattr("rovr.functions.pins.PIN_PATH", str(config_dir / "pins.json"))
