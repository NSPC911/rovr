import os
import typing

T = typing.TypeVar("T")

KeyMap: typing.TypeAlias = "dict[str, KeyBinding | KeyMap | str]"

SortByOptions: typing.TypeAlias = typing.Literal[
    "name", "size", "modified", "created", "extension", "natural"
]

ShellRunTypes: typing.TypeAlias = typing.Literal["suspend", "background", "orphan"]

KeysConfig: typing.TypeAlias = dict[str, KeyMap]

type CacheSource = tuple[str, os.stat_result, tuple[str, str]]

CallableNone: typing.TypeAlias = typing.Callable[[], None]


class BarPanicDismissible(typing.TypedDict):
    message: str
    subtitle: str


class BarPanicNotify(typing.TypedDict):
    message: str
    title: str


class KeyBinding(typing.TypedDict):
    action: str
    desc: typing.NotRequired[str]


class Command(typing.NamedTuple):
    command: str | list[str]
    run_type: ShellRunTypes


class RaiseNow(object): ...
