from textual import events, on
from textual.app import ComposeResult
from textual.containers import HorizontalGroup, VerticalScroll
from textual.content import Content
from textual.style import Style
from textual.widget import Widget
from textual.widgets import Button, Checkbox, Input, Label, Select
from textual.widgets._select import SelectCurrent, SelectOverlay

from rovr.classes.mixins import CursorNavigationMixin, ScrollOffMixin
from rovr.classes.textual_validators import IsValidFilePath
from rovr.components.slider import Slider
from rovr.functions import sevenzip
from rovr.functions.archive import MULTIARCHIVE_FORMATS, ArchiveOptions
from rovr.functions.icons import get_toggle_button_icon
from rovr.functions.path import sanitize_path_input
from rovr.functions.utils import dismiss
from rovr.screens.archive_creator import ArchiveCreationScreen
from rovr.screens.input import ModalInputField
from rovr.screens.yes_or_no import YesOrNo


def row(control: Widget) -> HorizontalGroup:
    assert isinstance(control.parent, HorizontalGroup)
    return control.parent


class Toggle(Checkbox):
    def render(self) -> Content:
        return self._button

    @property
    def _button(self) -> Content:
        """The button, reflecting the current value."""

        # Grab the button style.
        button_style = self.get_visual_style("toggle--button")

        # Building the style for the side characters. Note that this is
        # sensitive to the type of character used, so pay attention to
        # BUTTON_LEFT and BUTTON_RIGHT.
        side_style = Style(
            foreground=button_style.background,
            background=self.background_colors[1],
        )

        return Content.assemble(
            (get_toggle_button_icon("left"), side_style),
            (
                get_toggle_button_icon("inner" + ("_filled" if self.value else "")),
                button_style,
            ),
            (get_toggle_button_icon("right"), side_style),
        )


class ArchiveSelectOverlay(ScrollOffMixin, CursorNavigationMixin, SelectOverlay):
    key_contexts = ("lists",)

    def on_focus(self, event: events.Focus) -> None:
        if (
            event.from_app_focus
            and isinstance(self.parent, ArchiveSelect)
            and not self.parent.expanded
        ):
            self.parent.focus(scroll_visible=False)


class ArchiveSelect(Select[str]):
    def focus_on_click(self) -> bool:
        return not self.expanded

    def compose(self) -> ComposeResult:
        yield SelectCurrent(self.prompt)
        yield ArchiveSelectOverlay(type_to_search=False).data_bind(compact=Select.compact)


class SevenZipCreationScreen(ArchiveCreationScreen):
    ALLOW_SELECT = False

    def __init__(self, initial_value: str, methods: dict[str, tuple[str, ...]]) -> None:
        super().__init__(initial_value, [IsValidFilePath()], is_path=True)
        self.methods = methods
        self.formats = tuple(dict.fromkeys(("zip", *methods, *MULTIARCHIVE_FORMATS)))
        self.extension = self._extension(initial_value) or "zip"
        self.format_select = ArchiveSelect.from_values(
            self.formats,
            value=self.extension,
            allow_blank=False,
            id="format",
        )
        self.method = ArchiveSelect.from_values(
            ["Deflate"], allow_blank=False, id="method"
        )
        self.level = Slider(1, 9, value=5, id="level")
        self.solid = Toggle("", True, id="solid")
        # maybe it should be customisable?
        self.block_size = Slider(-1, 13, id="block_size")
        self.password_input = ModalInputField(
            placeholder="Password (optional)", password=True, id="password"
        )
        self.repeat = ModalInputField(
            placeholder="Repeat password",
            password=True,
            id="repeat_password",
        )
        self.encryption = ArchiveSelect.from_values(
            sevenzip.ENCRYPTION_METHODS["zip"],
            value="AES256",
            allow_blank=False,
            id="encryption",
        )
        self.encrypt_names = Toggle("", id="encrypt_names")
        self.absolute_paths = Toggle("", id="absolute_paths")
        self.create_button = Button("Create", variant="primary", id="create")

    def compose_options(self) -> ComposeResult:
        with VerticalScroll(id="sevenzip_options", can_focus=False):
            yield HorizontalGroup(Label("Format"), self.format_select, classes="field")
            yield HorizontalGroup(Label("Method"), self.method, classes="field")
            yield HorizontalGroup(
                Label("Level"),
                Label("5", id="level_value"),
                self.level,
            )
            yield HorizontalGroup(Label("Solid compression"), self.solid)
            yield HorizontalGroup(
                Label("Block size"),
                Label("auto", id="block_value"),
                self.block_size,
            )
            yield HorizontalGroup(Label("Absolute paths"), self.absolute_paths)
            yield HorizontalGroup(Label("Password"), self.password_input, classes="field")
            yield HorizontalGroup(Label("Confirm"), self.repeat, classes="field")
            yield HorizontalGroup(Label("Encryption"), self.encryption, classes="field")
            yield HorizontalGroup(Label("Encrypt filenames"), self.encrypt_names)
        with HorizontalGroup(id="archive_actions"):
            yield Button("Cancel", id="cancel")
            yield self.create_button

    def on_mount(self) -> None:
        self._update_format()

    def on_resize(self, event: events.Resize) -> None:
        # Leave the filename and action buttons visible when the options scroll.
        self.query_one("#sevenzip_options").styles.max_height = max(
            3, event.size.height - 6
        )

    @on(events.Click)
    def close_dropdown(self, event: events.Click) -> None:
        for select in self.query(Select):
            if (
                select.expanded
                and event.widget
                and select not in event.widget.ancestors_with_self
            ):
                select.expanded = False
                if select.has_focus_within:
                    select.focus()
                event.prevent_default()

    @on(events.Key)
    async def control_keys(self, event: events.Key) -> None:
        # rovr's keymap replaces Textual's widget bindings.
        binding = self.active_bindings.get(event.key)
        if binding and binding.node is self.focused:
            event.prevent_default().stop()
            await self.app.run_action(binding.binding.action, self.focused)

    def _extension(self, name: str) -> str | None:
        name = name.lower()
        return next((ext for ext in self.formats if name.endswith("." + ext)), None)

    @on(Input.Changed)
    def input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "input":
            if ext := self._extension(event.value):
                self.format_select.value = ext
        else:
            # Only the filename goes through ModalInput's path validation.
            event.prevent_default().stop()
            self._update_password()

    @on(Select.Changed, "#format")
    def format_changed(self) -> None:
        ext = str(self.format_select.value)
        if ext == self.extension:
            return
        self.extension = ext
        filename = self.query_one("#input", Input)
        old = self._extension(filename.value)
        if old != ext:
            base = filename.value[: -len(old) - 1] if old else filename.value
            filename.value = f"{base}.{ext}"
        self._update_format()

    def _update_format(self) -> None:
        ext = self.extension
        native = ext in self.methods
        choices = self.methods.get(ext, ())
        row(self.method).display = bool(choices)
        if choices:
            self.method.set_options((name, name) for name in choices)
            self.method.disabled = len(choices) == 1
        row(self.solid).display = ext == "7z"
        row(self.absolute_paths).display = native
        row(self.password_input).display = native and ext in sevenzip.ENCRYPTION_METHODS
        if row(self.password_input).display:
            encryption = sevenzip.ENCRYPTION_METHODS[ext]
            self.encryption.set_options((name, name) for name in encryption)
            self.encryption.value = "AES256"
            self.encryption.disabled = len(encryption) == 1
        self._update_level()
        self._update_password()

    @on(Select.Changed, "#method")
    def _update_level(self) -> None:
        method = str(self.method.value) if self.methods.get(self.extension) else ""
        if self.extension == "tar.zst":
            method = "ZSTD"
        row(self.level).display = (
            self.extension not in ("tar", "wim")
            and method not in sevenzip.COMPRESSION_METHODS_WITHOUT_LEVELS
        )
        self.level.min, self.level.max, self.level.value = (
            sevenzip.COMPRESSION_LEVELS.get(method.lower(), (1, 9, 5))
        )
        self._update_block()

    @on(Checkbox.Changed)
    def _update_block(self) -> None:
        row(self.block_size).display = self.extension == "7z" and self.solid.value

    @on(Slider.Changed)
    def update_slider_labels(self, event: Slider.Changed) -> None:
        if event.slider.id == "level":
            self.query_one("#level_value").update(str(self.level.value))
        elif event.slider.id == "block_size":
            size = self.block_size.value
            self.query_one("#block_value").update(
                "auto" if size == -1 else f"{1 << size} MiB"
            )

    @on(Select.Changed, "#encryption")
    def _update_password(self) -> None:
        if not self.password_input.value:
            self.repeat.value = ""
        active = row(self.password_input).display and bool(self.password_input.value)
        row(self.repeat).display = active
        row(self.encryption).display = active
        row(self.encrypt_names).display = active and self.extension == "7z"
        error = None
        if active and self.extension == "zip":
            error = sevenzip.zip_password_error(
                self.password_input.value, str(self.encryption.value)
            )
        self.query_one("#sevenzip_options").border_subtitle = error or ""
        if not error and active and self.password_input.value != self.repeat.value:
            error = "Passwords do not match"
        self.create_button.disabled = bool(error)
        self.create_button.tooltip = error

    @on(Input.Submitted)
    @on(Button.Pressed, "#create")
    def submit_archive(self, event: Input.Submitted | Button.Pressed) -> None:
        event.prevent_default().stop()
        filename = self.query_one("#input", Input)
        if not filename.value or not filename.is_valid:
            filename.focus()
            return
        password = self.password_input.value if row(self.password_input).display else ""
        self._update_password()
        if self.create_button.disabled:
            if password != self.repeat.value:
                self.repeat.focus()
            else:
                self.password_input.focus()
            return
        name = sanitize_path_input(filename.value)
        # Extra 7-Zip codecs need the suffix to identify the inner TAR.
        if (
            self.extension.startswith("tar.")
            and self.extension not in MULTIARCHIVE_FORMATS
            and not name.lower().endswith("." + self.extension)
        ):
            name += "." + self.extension
        result = ArchiveOptions(
            path=name,
            algo=self.extension,
            level=self.level.value if row(self.level).display else 0,
            method=str(self.method.value) if row(self.method).display else None,
            solid=self.solid.value,
            block_size=self.block_size.value,
            password=password or None,
            encrypt_names=row(self.encrypt_names).display and self.encrypt_names.value,
            encryption=str(self.encryption.value),
            absolute_paths=self.extension in self.methods and self.absolute_paths.value,
        )
        if self.password_input.value and not password:
            self.app.push_screen(
                YesOrNo(
                    f"Password protection is unavailable for .{self.extension}.\n"
                    "Create the archive without encryption?",
                    destructive=True,
                ),
                lambda confirmed: dismiss(self, result) if confirmed else None,
            )
        else:
            dismiss(self, result, event)

    @on(Button.Pressed, "#cancel")
    def cancel_archive(self, event: Button.Pressed) -> None:
        dismiss(self, None, event)
