from textual.app import App

from rovr.components.slider import Slider


async def test_slider_controls_and_range_changes() -> None:
    slider = Slider(1, 10, step=2)
    changes = []

    class SliderApp(App):
        def on_slider_changed(self, event: Slider.Changed) -> None:
            changes.append(event.value)

    async with SliderApp().run_test(size=(19, 4)) as pilot:
        await pilot.app.mount(slider)
        slider.focus()
        await pilot.press("end", "left", "home", "right")
        assert changes == [10, 9, 1, 3]

        slider.min = 10
        slider.max = 49
        slider.step = 1
        assert slider.value == 10
        await pilot.mouse_down(slider, offset=(18, 0))
        assert slider.value == 49
        await pilot.hover(slider, offset=(0, 0))
        await pilot.mouse_up(slider)
        assert slider.value == 10
        await pilot.hover(slider, offset=(18, 0))
        assert slider.value == 10

        slider.value = 23
        slider.step = 4
        assert slider.value == 22
        slider.max = 10
        assert slider.value == 10
        assert slider.render_str(slider.render()).plain == "█" + "─" * 18
