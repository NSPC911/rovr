from os.path import splitext

from rich.cells import cell_len
from textual.content import Content
from textual.strip import Strip
from textual.style import Style
from textual.visual import RenderOptions


class MiddleLabel(Content):
    def __init__(
        self, content: Content, *, prefix: int = 0, filename: bool = False
    ) -> None:
        super().__init__(content.plain, list(content.spans))
        self.prefix = prefix
        self.filename = filename

    def fit(self, width: int) -> Content:
        if self.cell_length <= width:
            return self
        if width <= 0:
            return Content("")
        text = self.plain
        available = width - cell_len(text[: self.prefix]) - 1
        if available < 0:
            return Content("…")
        suffix = splitext(text[self.prefix :])[1] if self.filename else ""
        remaining = max(0, available - cell_len(suffix))
        left = (remaining + 1) // 2
        right = available - left
        start = self.prefix + left
        end = len(text) - right
        while cell_len(text[self.prefix : start]) > left:
            start -= 1
        while cell_len(text[end:]) > right:
            end += 1
        return self[:start] + Content("…") + self[end:]

    def render_strips(
        self, width: int, height: int | None, style: Style, options: RenderOptions
    ) -> list[Strip]:
        return Content.render_strips(self.fit(width), width, height, style, options)
