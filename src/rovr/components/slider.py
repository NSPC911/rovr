from __future__ import annotations

from textual import events
from textual.app import RenderResult
from textual.binding import Binding
from textual.content import Content
from textual.message import Message
from textual.reactive import reactive
from textual.style import Style
from textual.widget import Widget


class Slider(Widget, can_focus=True):
    """A horizontal integer slider. Steps are counted from min."""

    key_contexts = ("slider",)

    COMPONENT_CLASSES = {"slider--handle", "slider--track"}
    DEFAULT_CSS = """
    Slider {
        height: 1;
        width: 1fr;
        color: $primary;
        .slider--handle { color: $surface-lighten-3 }
        .slider--track { color: $panel-lighten-3 }
        &:light {
            .slider--handle { color: $surface-darken-3 }
            .slider--track { color: $panel-darken-3 }
        }
        &:focus {
            .slider--handle { color: $primary-lighten-3 }
            &:light .slider--handle { color: $primary-darken-3 }
            .slider--track { color: $secondary }
        }
    }
    """
    ALLOW_SELECT = False
    BINDINGS = [
        Binding("left", "move(-1)", show=False),
        Binding("right", "move(1)", show=False),
        Binding("home", "first", show=False),
        Binding("end", "last", show=False),
    ]

    min = reactive(0, init=False)
    max = reactive(100, init=False)
    step = reactive(1, init=False)
    value = reactive(0, init=False)

    class Changed(Message):
        def __init__(self, slider: Slider) -> None:
            super().__init__()
            self.slider = slider
            self.value = slider.value

        @property
        def control(self) -> Slider:
            return self.slider

    def __init__(
        self,
        min: int = 0,
        max: int = 100,
        *,
        step: int = 1,
        value: int | None = None,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
        disabled: bool = False,
    ) -> None:
        super().__init__(name=name, id=id, classes=classes, disabled=disabled)
        if min > max:
            raise ValueError("min must not exceed max")
        self.set_reactive(Slider.min, min)
        self.set_reactive(Slider.max, max)
        self.set_reactive(Slider.step, self.validate_step(step))
        self.set_reactive(
            Slider.value, self.validate_value(min if value is None else value)
        )

    def validate_step(self, step: int) -> int:
        if step <= 0:
            raise ValueError("step must be positive")
        return step

    def validate_value(self, value: int) -> int:
        if value <= self.min:
            return self.min
        if value >= self.max:
            return self.max
        lower = value - (value - self.min) % self.step
        upper = min(lower + self.step, self.max)
        return lower if value - lower < upper - value else upper

    def watch_min(self) -> None:
        if self.min > self.max:
            self.max = self.min
        self.value = self.value

    def watch_max(self) -> None:
        if self.max < self.min:
            self.min = self.max
        self.value = self.value

    def watch_step(self) -> None:
        self.value = self.value

    def watch_value(self) -> None:
        self.post_message(self.Changed(self))

    def render(self) -> RenderResult:
        span = max(1, self.max - self.min)
        width = max(0, self.content_size.width - 1)
        position = round((self.value - self.min) * width / span)
        gen = lambda txt, cmp: Content(txt).stylize(
            Style.from_rich_style(self.get_component_rich_style(cmp))
        )
        return (
            gen("━" * position, "slider--track")
            + gen("█", "slider--handle")
            + gen("─" * (width - position), "slider--track")
        )

    def action_move(self, direction: int) -> None:
        remainder = (self.value - self.min) % self.step
        self.value += direction * (remainder or self.step)

    def action_first(self) -> None:
        self.value = self.min

    def action_last(self) -> None:
        self.value = self.max

    def _seek(self, event: events.MouseEvent) -> None:
        x = event.get_content_offset_capture(self).x
        width = max(1, self.content_size.width - 1)
        self.value = self.min + round(x * (self.max - self.min) / width)
        event.stop()

    def on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button == 1:
            self.focus()
            self.capture_mouse()
            self._seek(event)

    def on_mouse_move(self, event: events.MouseMove) -> None:
        if self.app.mouse_captured is self:
            self._seek(event)

    def on_mouse_up(self, event: events.MouseUp) -> None:
        if event.button == 1 and self.app.mouse_captured is self:
            self.release_mouse()
            event.stop()
