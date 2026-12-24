"""时间轴的行：一行是一个能跑任务的地方。画在哪、排队时谁和谁占同一个桌面，都从这里认。

行标识：

- ``main``：Windows 主桌面
- ``desktop``：桌面分身
- ``user:<通道>``：一个本地多用户会话
- ``emu:<设备 ID>``：一台模拟器
- ``bg:<名字>``：不占桌面也不占设备的后台，可以有好几行
"""

from __future__ import annotations

from itertools import count
from typing import TYPE_CHECKING, Literal

from app.config import UiVisibility
from app.execution_session import ExecutionSessionSpec, sessions
from app.execution_session.errors import SessionUnavailable
from app.models.config import EmulatorEntry, ScriptEntry
from app.models.config.game_binding import GameBindingOwner
from app.models.config.script import GeneralConfig
from app.utils import IS_WINDOWS

if TYPE_CHECKING:
    from collections.abc import Iterator

    from app.execution_session.local_user_session.settings import LocalSessionSettings
    from app.execution_session.types import QueueSessionRef
    from app.models.config import QueueItem, ScriptConfigType

type LaneKind = Literal["desktop", "session", "emulator", "background"]

MAIN_LANE = "main"
CHILD_SESSION_LANE = "desktop"
DEFAULT_BACKGROUND_LANE = "bg:1"


def lane_kind(lane: str) -> LaneKind:
    if lane.startswith("emu:"):
        return "emulator"
    if lane.startswith("bg:"):
        return "background"
    return "desktop" if lane == MAIN_LANE else "session"


def background_lane(name: str) -> str:
    return f"bg:{name}" if name else DEFAULT_BACKGROUND_LANE


def session_lane(session: ExecutionSessionSpec) -> str:
    if session.kind == "local_user":
        return f"user:{session.channel_id}"
    return CHILD_SESSION_LANE if session.kind == "child_session" else MAIN_LANE


def _session_settings() -> LocalSessionSettings | None:
    """会话配置读不了时会话页会报，这里只是少画几行，不能让整页打不开。"""
    try:
        return sessions.local_settings()
    except SessionUnavailable:
        return None


def _planned_session(
    entry: ScriptConfigType, override: QueueSessionRef = "inherit"
) -> ExecutionSessionSpec:
    session = ExecutionSessionSpec.resolve(
        entry.execution_session.target if isinstance(entry, ScriptEntry) else "main",
        override,
    )
    if (
        session.kind != "main"
        and (settings := _session_settings()) is not None
        and settings.mode_stale(session)
    ):
        # 换过会话模式，原来选的那种受理时会改到主桌面跑
        return ExecutionSessionSpec()
    return session


def _only_emulator(entry: GameBindingOwner) -> bool:
    """没选目标时看得出它要的是模拟器，例如只收模拟器的 MAA。"""
    if isinstance(entry, GeneralConfig):
        return entry.Game.Type == "Emulator"
    spec = type(entry)._cfg_ref_specs.get(("game", "game_id"))
    return bool(
        spec
        and spec.entry_types
        and all(issubclass(kind, EmulatorEntry) for kind in spec.entry_types)
    )


def script_lane(
    entry: ScriptConfigType,
    session: ExecutionSessionSpec | None = None,
    *,
    background: str = "",
) -> str | None:
    """托管在指定会话里跑时占哪一行；要用模拟器却没选哪一台时为 None。

    会话里不会有模拟器，所以先看会话再看设备。
    """
    from app.core import Config

    session = session or _planned_session(entry)
    if session.kind != "main":
        return session_lane(session)
    if isinstance(entry, GeneralConfig) and not entry.Game.Enabled:
        # 没配置游戏的通用托管既不要桌面也不要设备
        return background_lane(background)
    if (
        isinstance(entry, GameBindingOwner)
        and entry._ui_visibility("game", "game_id") != UiVisibility.HIDE
    ):
        if entry.game.game_id == "-":
            return None if _only_emulator(entry) else MAIN_LANE
        target = Config.GameConfig.get(entry.game.game_id)
        if target is not None and target.info.type == "emulator":
            device = str(entry.game.device_id)
            return None if device == "-" else f"emu:{device}"
    return MAIN_LANE


def item_lane(item: QueueItem, entry: ScriptConfigType | None) -> str | None:
    """队列项占哪一行；托管已经不在、或者没选设备时为 None。"""
    if entry is None:
        return None
    return script_lane(
        entry,
        _planned_session(entry, item.Info.ExecutionSession),
        background=item.Info.BackgroundRow,
    )


def _current_sessions() -> list[ExecutionSessionSpec]:
    """现在的会话模式下有哪些会话；另一种模式的选了也不会在那里跑。"""
    settings = _session_settings()
    if not IS_WINDOWS or settings is None:
        return []
    if settings.mode == "desktop-session":
        return [ExecutionSessionSpec(kind="child_session")]
    return [
        ExecutionSessionSpec(kind="local_user", channel_id=channel.id)
        for channel in settings.channels
    ]


def takes_turns(entry: ScriptConfigType) -> bool:
    """它的模拟器软件或游戏没开「允许并行托管」：这样的不管在哪一行，全都一个个来。"""
    from app.core import Config

    # 不用游戏、没选设备的，运行时不订阅，也就不用等
    if (
        not isinstance(entry, GameBindingOwner)
        or entry._ui_visibility("game", "game_id") == UiVisibility.HIDE
        or entry.game.device_id == "-"
    ):
        return False
    target = Config.GameConfig.get(entry.game.game_id)
    return target is not None and not target.info.concurrent_execution


async def lanes_for(entry: ScriptConfigType) -> list[str]:
    """托管能放哪几行：选了模拟器的只有那一台，没选好的一行也没有。

    能不能进会话由插件按当前配置答，可能要读项目文件，所以是异步的。
    """
    from app.execution_session.admission import query_task_reason

    lane = script_lane(entry)
    if lane is None:
        return []
    match lane_kind(lane):
        case "emulator":
            return [lane]
        case "background":
            shown = (row for row in shown_lanes() if lane_kind(row) == "background")
            return list(dict.fromkeys([lane, *shown]))
    current = _current_sessions()
    # 同一时间只有一种会话，能进其中一个就都能进
    if current and await query_task_reason(entry, current[0]) is None:
        return [MAIN_LANE, *map(session_lane, current)]
    return [MAIN_LANE]


def shown_lanes() -> list[str]:
    """时间轴上要画的行：存下的按原来的顺序，有块在用、有托管选了的模拟器补在后面。"""
    from app.core import Config

    saved = [row.Id for row in Config.setting.Timeline.Rows]
    used = {
        lane
        for queue in Config.QueueConfig.values()
        for item in queue.QueueItem.values()
        if (lane := item_lane(item, Config.ScriptConfig.get(item.Info.ScriptId)))
    }
    sessions = map(session_lane, _current_sessions())
    # 只补模拟器：选了哪台就得在哪台跑，新建好托管那一行就该在
    chosen = {script_lane(entry) for entry in Config.ScriptConfig.values()}
    return list(
        dict.fromkeys(
            [
                *([] if MAIN_LANE in saved else [MAIN_LANE]),
                *saved,
                # 按模拟器自己的顺序：头一次放块上去，行的先后和颜色才不会变
                *(lane for lane, _ in _emulator_devices() if lane in chosen),
                *(lane for lane in sessions if lane in used),
                # 后台按编号，不跟着队列的先后走：合并两条队列，行不该对调
                *sorted(used, key=lambda lane: (len(lane), lane)),
            ]
        )
    )


def _emulator_devices() -> Iterator[tuple[str, str]]:
    from app.core import Config

    for game in Config.GameConfig.values():
        if game.info.type == "emulator":
            for uid, device in game.devices.items():
                if not device.info.tombstone:
                    yield f"emu:{uid}", device.info.name


def addable_lanes(shown: list[str]) -> list[str]:
    """还能加的行：没画出来的模拟器和会话，再来一条后台。"""
    rows = [lane for lane, _ in _emulator_devices()]
    rows += map(session_lane, _current_sessions())
    background = next(f"bg:{i}" for i in count(1) if f"bg:{i}" not in shown)
    return [lane for lane in [*rows, background] if lane not in shown]


def lane_names() -> dict[str, str]:
    """有自己名字的行：模拟器、会话，和用户改过名的。其余的由页面按哪一类叫。"""
    from app.core import Config

    settings = _session_settings()
    channels = settings.channels if settings is not None else []
    return {
        **{f"user:{channel.id}": channel.username for channel in channels},
        **dict(_emulator_devices()),
        **{row.Id: row.Name for row in Config.setting.Timeline.Rows if row.Name},
    }


__all__ = [
    "CHILD_SESSION_LANE",
    "DEFAULT_BACKGROUND_LANE",
    "MAIN_LANE",
    "LaneKind",
    "addable_lanes",
    "background_lane",
    "item_lane",
    "lane_kind",
    "lane_names",
    "lanes_for",
    "script_lane",
    "session_lane",
    "shown_lanes",
    "takes_turns",
]
