import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from time import monotonic

from textual import events, on, work
from textual.dom import DOMNode
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList
from textual.widgets.option_list import Option

from rovr.classes.mixins import Action, Actionable
from rovr.classes.textual_options import OptionWithValue
from rovr.components.special_option_lists import DoubleClickableOptionList
from rovr.functions.utils import dismiss
from rovr.variables.constants import config


class FilterInput(Input):
    key_contexts = ("filter_input", "inputs")


def can_do_keybind(self: DOMNode) -> bool:
    return bool(isinstance(self.focused, Input) and self.search_options.options)


class ModalSearchScreen(Actionable, ModalScreen, inherit_bindings=False):
    """Base class for search-as-you-type modal screens."""

    key_contexts = ("filter_modal",)

    border_subtitle_index: int = 0
    is_loading: bool = False

    def action_exit(self) -> None:
        dismiss(self, None)

    def action_cursor(self, offset: int, wrap: bool = True) -> None:
        self.search_options.action_cursor(offset, wrap)

    def action_cursor_page(self, pages: float) -> None:
        self.search_options.action_cursor_page(pages)

    def on_mount(self) -> None:
        self.search_input: Input = self.query_one(Input)
        self.search_options: DoubleClickableOptionList = self.query_one(
            DoubleClickableOptionList
        )
        self.search_input.focus()
        self.search_options.can_focus = False
        self.ACTIONS: list[Action] = (
            [
                Action(
                    lambda: dismiss(self, None),
                    config["keybinds"]["filter_modal"]["exit"],
                ),
            ]
            + [
                Action(
                    getattr(self.search_options, f"action_{part}"),
                    config["keybinds"]["filter_modal"][another],
                    lambda self=self: can_do_keybind(self),
                )
                for part, another in (
                    ("cursor_down", "down"),
                    ("cursor_up", "up"),
                    ("page_down", "page_down"),
                    ("page_up", "page_up"),
                )
            ]
            + [
                Action(self.focus_next, "tab"),
                Action(self.focus_previous, "shift+tab"),
            ]
        )

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if self.search_options.highlighted is None:
            self.search_options.highlighted = 0
        if self.search_options.option_count == 0 or (
            self.search_options.highlighted_option
            and self.search_options.highlighted_option.disabled
        ):
            return
        self.search_options.action_select()

    @on(OptionList.OptionHighlighted)
    def update_subtitle(self) -> None:
        if (
            self.search_options.option_count == 0
            or self.search_options.get_option_at_index(0).disabled
        ):
            border_subtitle = "0/0"
        else:
            if self.search_options.highlighted is None:
                highlighted = 0
            else:
                highlighted = self.search_options.highlighted + 1
            border_subtitle = f"{highlighted}/{self.search_options.option_count}"
        if self.is_loading:
            self.border_subtitle_index = (self.border_subtitle_index + 1) % len(
                config["interface"]["spinner"]
            )
            border_subtitle = f"{config['interface']['spinner'][self.border_subtitle_index]} {border_subtitle}"
        self.search_options.border_subtitle = border_subtitle

    @on(OptionList.OptionSelected)
    async def handle_option_selected(self, event: OptionList.OptionSelected) -> None:
        if not isinstance(event.option, OptionWithValue):
            dismiss(self, None)
            return
        selected_value: str | None = event.option.value
        if isinstance(selected_value, str) and not event.option.disabled:
            dismiss(self, selected_value)
        else:
            dismiss(self, None)

    def on_click(self, event: events.Click) -> None:
        if event.widget is self:
            # ie click outside
            event.stop()
            dismiss(self, None)


class SubprocessSearchScreen(ModalSearchScreen):
    """Run search commands and clean them up when the query changes."""

    STREAM_BATCH_TIME = 0.25

    @asynccontextmanager
    async def _process(
        self, command: list[str]
    ) -> AsyncIterator[asyncio.subprocess.Process]:
        self.log(f"Creating process: {' '.join(command)}")
        start = asyncio.create_task(
            asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        )
        try:
            yield await asyncio.shield(start)
        finally:
            # Cancellation can arrive before create_subprocess_exec returns.
            process = await start
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await asyncio.shield(process.communicate())

    async def run_subprocess(self, command: list[str], timeout: float) -> bytes:
        async with self._process(command) as process, asyncio.timeout(timeout):
            stdout, _ = await process.communicate()
            return stdout

    async def _batches(
        self,
        stdout: asyncio.StreamReader,
        timeout: float,
        create_option: Callable[[str], OptionWithValue | None],
    ) -> AsyncIterator[list[OptionWithValue]]:
        pending: list[OptionWithValue] = []
        last_flush = monotonic()
        while line := await asyncio.wait_for(stdout.readline(), timeout):
            option = create_option(line.decode(errors="replace"))
            if option is None:
                continue
            pending.append(option)
            if monotonic() - last_flush >= self.STREAM_BATCH_TIME:
                yield pending
                pending = []
                last_flush = monotonic()
        if pending:
            yield pending

    @work(exclusive=True, group="search")
    async def stream_search(
        self,
        command: list[str],
        term: str,
        timeout: float,
        create_option: Callable[[str], OptionWithValue | None],
    ) -> None:
        options = self.search_options
        self.is_loading = False
        options.border_subtitle = ""
        term = term.strip()
        if not term:
            options.add_class("empty")
            options.clear_options()
            return

        await asyncio.sleep(0.15)
        options.set_options([Option("  Searching...", disabled=True)])
        first_batch = True
        try:
            async with self._process([*command, "--", term]) as process:
                assert process.stdout is not None
                self.is_loading = True
                async for batch in self._batches(process.stdout, timeout, create_option):
                    if first_batch:
                        options.set_options(batch)
                        options.remove_class("empty")
                        first_batch = False
                    else:
                        options.add_options(batch)
                    if options.highlighted is None:
                        options.highlighted = 0
                    self.update_subtitle()
                await asyncio.wait_for(process.wait(), timeout)
        except OSError as exc:
            self.is_loading = False
            msg = (
                f"  {command[0]} took too long to respond"
                if isinstance(exc, TimeoutError)
                else f"  {command[0]} is missing on $PATH or cannot be executed"
            )
            options.set_options([
                Option(msg, disabled=True),
                Option(f"{type(exc).__name__}: {exc}", disabled=True),
            ])
            return

        self.is_loading = False
        if first_batch:
            options.set_options([Option("  --No matches found--", disabled=True)])
            options.add_class("empty")
            options.border_subtitle = ""
        else:
            self.update_subtitle()
