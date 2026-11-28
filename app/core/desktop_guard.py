"""保证桌面上始终有真实的显示输出。

所有真实输出都断开时，Windows 不会让桌面消失，而是保留一块占位的**幻影屏**。它照旧
上报一个分辨率（实测甚至会继承上一块屏的模式），`EnumDisplayMonitors` 看起来一切正常，
但那块屏背后没有任何输出：游戏能否正常渲染、截图链路是否可靠都没有保证，DXGI 桌面复制
在这种屏上尤其容易出问题。

冷启动时更糟——没有输出的情况下 Windows 会以一个很小的安全分辨率起来，被托管的 PC 端
游戏窗口跟着被压小，脚本侧的分辨率闸门把整轮任务打掉；游戏还会把这个坏尺寸记进自己的
配置，而自动运行每轮只活几十秒，游戏来不及纠正自己，于是坏值一直留着，之后每天都在
同一处失败。

所以判据不是「桌面够不够大」而是「有没有真实输出」：前者要挑阈值，而且幻影屏报的尺寸
本来就不可信；后者是个二值事实。

设计取舍：

- **跟着显示输出走，不跟着任务边界走。** 后端在跑就一直守着：没有任何真实输出就挂一块
  虚拟屏，真实显示器一回来就把自己那块拆掉。早先是「整轮任务开一次、结束拆一次」，
  于是任务之外的时间桌面仍旧只有一块幻影屏——游戏窗口是在那段时间里被压坏并被游戏
  自己记住的，等下一轮任务开跑才插屏已经晚了。
- **只拆自己挂的那块。** 判「真实显示器回来了」用的是 `real_display_devices()` 里除掉
  自己设备名之后还剩不剩东西，不是「有没有真实输出」——我们自己挂的那块本身就算真实
  输出，拿它当判据会永远认为显示器已经回来。
- **真实显示器回来时：没任务在跑就拆，有任务在跑不拆、改为问用户。** 拆屏会让 Windows
  把窗口挪到回来的那块屏上、尺寸也可能跟着变，PC 端游戏正按坐标点的脚本会当场被打掉，
  所以任务期间默认不拆（#802 曾改成一律立即拆，被这个原因撤回）。但也不能像更早那样
  静默推迟：虚拟屏是主显示器，回来的真实屏只是第二块，任务栏和主窗口都留在看不见的那
  块上，用户面前一片空白、什么提示都没有，只能重启。所以任务期间改为在**回来的那块屏**
  右下角弹窗，说明拆了会打掉 PC 端游戏任务，让用户自己选：现在拆，或者留到任务结束自动
  拆；设置页另给一个「立即拆除」按钮兜底。
- **判据要连续成立才动手。** 拓扑变更本身带中间态（切模式、驱动重载、KVM 切换、睡眠
  恢复），单次采样为真就插拔会来回抖，而每次插拔都会移动用户已经打开的窗口。
- **用轮询而不是 `WM_DISPLAYCHANGE`。** 收窗口消息要自己开 message-only 窗口和消息泵，
  而两个判据都只是几次 user32 调用，几秒一次的代价可以忽略。
- **进程被强杀会留下孤儿屏，必须主动清理。** 上游文档称停止心跳约 1 秒后虚拟屏会自动
  拔掉，实测不成立（杀掉进程 6 秒后屏仍在）。因此挂屏时把 index 记进状态文件，下次启动
  时若记录还在、而记录里的进程已经死了，就先把那块孤儿拆掉。只拆自己记过的 index——
  同一个驱动可能同时被 Parsec 本体或别的程序使用。
- **只在没有任何真实输出时才插**，显示器正常时绝不凭空多挂一块。实测无头时挂上虚拟屏，
  幻影屏是**被替换**而不是并存，所以桌面上仍然只有一块屏，没有多屏歧义。
- **插完立刻重验**，不满足就拆掉——驱动可能因为被显卡驱动更新搞坏、或与其它虚拟显示
  驱动冲突而「插上了但没生效」。
- **失败之后要退避。** 没装驱动的用户不该每几秒被探测一次，同一条失败原因也只说一遍。
- 任何一步失败都只记日志、照常往下跑：这一层是尽力而为的改善项，不该反过来把本来
  能跑的任务打掉。
"""

import asyncio
import json
import os
import time
from contextlib import suppress

from app.core import Config
from app.utils import IS_WINDOWS, get_logger
from app.utils.common.process.scope import detached_process_context

logger = get_logger("桌面保障")

# 目标客户区。取脚本侧常见的最低要求：够放下一个 1280x720 的窗口就算够用。
DESKTOP_MIN_CLIENT = (1280, 720)
# 记账文件。落在受保护的 data/ 下，和 MaaFW job 文件同级。
STATE_FILE = Config.data_path / "virtual_display.json"

# 轮询间隔（秒）。
POLL_INTERVAL = 5.0
# 拓扑判据要连续成立几次才动手。开关被用户关掉不走这条路，那是明示的意图，立即生效。
CONFIRM_TICKS = 2
# 挂载失败后的静默期（秒）。
FAILURE_BACKOFF = 300.0

# 一次巡检得出的动作。
IDLE = "idle"
ATTACH = "attach"  # 没有真实输出，挂一块
DETACH = "detach"  # 真实显示器回来了，拆掉自己那块
PROMPT = "prompt"  # 真实显示器回来了但有任务在跑，不拆，问用户
RELEASE = "release"  # 开关被关掉，拆掉自己那块
LOST = "lost"  # 自己那块屏已经不在桌面上，就地认账


_warned: set[str] = set()


def _warn_once(message: str) -> None:
    """同一条巡检期故障只说一遍。

    守卫每几秒跑一次，底层查询若持续失败，不去重会把日志刷爆。
    """

    if message in _warned:
        return
    if len(_warned) > 32:
        _warned.clear()
    _warned.add(message)
    logger.warning(message)


def _write_state(index: int) -> None:
    """记下「本进程挂了哪块屏」。进程被强杀时靠它清理孤儿。"""

    with suppress(Exception):
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(
            json.dumps({"index": index, "pid": os.getpid()}, ensure_ascii=False),
            encoding="utf-8",
        )


def _clear_state() -> None:
    with suppress(Exception):
        STATE_FILE.unlink(missing_ok=True)


def _pid_alive(pid: int) -> bool:
    try:
        import psutil

        return psutil.pid_exists(pid)
    except Exception:
        # 判断不了就当它还活着：宁可留下孤儿，也不要误拆别人的屏。
        return True


def cleanup_orphan_display() -> None:
    """清理上一次进程留下的虚拟屏。

    只拆自己记过的 index，且只在记录里的进程确实已经死了的时候拆——同一个驱动可能同时
    被 Parsec 本体或别的程序使用，按 index 乱拆会拆掉别人的屏。
    """

    try:
        raw = STATE_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return
    except Exception as exc:
        logger.warning(f"读取虚拟显示器记账文件失败: {exc}")
        return

    try:
        state = json.loads(raw)
        index = int(state["index"])
        pid = int(state["pid"])
    except Exception:
        logger.warning("虚拟显示器记账文件无法解析，已丢弃")
        _clear_state()
        return

    if pid == os.getpid() or _pid_alive(pid):
        # 还活着说明不是孤儿——可能是同一台机器上另一个 MAS 实例正在用。
        return

    from app.utils import vdd as _utils_vdd

    if _utils_vdd.remove_display_index(index):
        logger.info(f"已清理上次遗留的虚拟显示器（index={index}, pid={pid}）")
    _clear_state()


def _has_real_output() -> bool:
    """桌面上有没有真实输出。查不到信息时按「有」处理，宁可不插屏也不乱动拓扑。"""

    from app.utils import display as _utils_display

    try:
        return _utils_display.has_real_display()
    except Exception as exc:
        _warn_once(f"查询显示输出失败，按有真实输出处理: {exc}")
        return True


def _real_devices() -> set[str] | None:
    """当前有真实输出的显示设备名。**查询失败返回 None，本轮不做判断。**

    不能回落到空集：挂着屏的时候空集会被 `decide()` 判成「自己那块屏没了」，于是把一块
    好好的屏拆掉再重挂一遍。查不到就什么都别做。
    """

    from app.utils import display as _utils_display

    try:
        return _utils_display.real_display_devices()
    except Exception as exc:
        _warn_once(f"枚举显示设备失败: {exc}")
        return None


def _task_running() -> bool:
    """有没有代理任务正在跑。

    只用来决定「拆」还是「问」。查不出来时按「有」处理：多问一次只是桌面上多个弹窗，
    抽掉正在跑的任务脚下那块则会直接打掉整轮。**import 也要放在 try 里**，否则这句
    承诺在导入失败时不成立。

    `ScriptConfig` 不算：那是 MAS 替用户打开脚本自己的配置界面，人就坐在机器前，窗口
    可以开着不关。把它算进来，用户忘了关设置窗口就等于永远只问不拆。
    """

    try:
        from app.core import TaskManager

        return any(info.mode == "AutoProxy" for info in TaskManager.task_info.values())
    except Exception as exc:
        _warn_once(f"查询任务状态失败，按有任务在跑处理: {exc}")
        return True


def _monitor_work_rect(devices: set[str]):
    """回来的那几块真实屏里任选一块，取它的工作区（物理像素）。读不到返回 None。

    弹窗必须落在用户看得见的那块屏上，而前端只认桌面坐标、认不出设备名，所以由这里把
    矩形交过去。
    """

    from app.models.schema import WSDisplayMonitorRectData
    from app.utils import display as _utils_display

    try:
        for monitor in _utils_display.list_monitors():
            if monitor.device in devices:
                left, top, right, bottom = monitor.work
                return WSDisplayMonitorRectData(
                    left=left, top=top, right=right, bottom=bottom
                )
    except Exception as exc:
        _warn_once(f"读取显示器工作区失败，弹窗位置交给前端自行决定: {exc}")
    return None


def _desktop_has_room() -> bool:
    """插屏之后用：新挂的屏放不放得下目标窗口。"""

    from app.utils import display as _utils_display

    try:
        return _utils_display.find_host_monitor(*DESKTOP_MIN_CLIENT) is not None
    except Exception as exc:
        logger.warning(f"查询显示器失败，按可用处理: {exc}")
        return True


def _describe() -> str:
    from app.utils import display as _utils_display

    try:
        return _utils_display.describe_monitors()
    except Exception as exc:
        return f"（读取失败: {exc}）"


def parse_mode(text: str) -> tuple[int, int, int]:
    """把配置里的 `1920x1080@60` 解析成 (宽, 高, 刷新率)。

    解析失败时回落到默认模式而不是抛错：这一层不该因为一个配置字符串把任务打掉。
    """

    from app.utils import vdd as _utils_vdd

    try:
        size, _, refresh = text.partition("@")
        width, _, height = size.partition("x")
        return int(width), int(height), int(refresh)
    except (AttributeError, ValueError):
        logger.warning(f"虚拟显示器模式配置无法解析，按默认处理: {text!r}")
        return _utils_vdd.DEFAULT_VDD_MODE


def decide(
    *,
    enabled: bool,
    holding: str | None,
    has_real_output: bool,
    real_devices: set[str],
    task_running: bool = False,
) -> tuple[str, str]:
    """由一次观测决定下一步动作，返回 (动作, 原因)。

    `holding` 是自己挂的那块屏的设备名（`\\\\.\\DISPLAYn`），没挂时为 None。

    拆分成纯函数是因为判据本身才是这一层容易出错的地方：挂上之后自己那块屏也算「真实
    输出」，继续拿 `has_real_output` 当判据会永远认为显示器已经回来，于是插一块拆一块
    地空转。挂着的时候只看「除自己以外还有没有真实输出」。
    """

    if holding is None:
        if not enabled or has_real_output:
            return IDLE, ""
        return ATTACH, "桌面上没有任何真实显示输出"
    if not enabled:
        # 关开关是用户明示的意图，任务在不在跑都照办——否则开关看着像坏了。
        return RELEASE, "虚拟显示器开关已关闭"
    if holding not in real_devices:
        return LOST, "自己挂的虚拟显示器已不在桌面上"
    if real_devices - {holding}:
        if task_running:
            # 拆屏会让 Windows 把窗口挪到回来的那块屏上、尺寸也可能跟着变，而脚本正按坐标
            # 点——这一下足以打掉整轮 PC 端游戏任务。不拆，交给用户决定。
            return PROMPT, "真实显示输出已恢复，但有任务正在运行"
        return DETACH, "真实显示输出已恢复"
    return IDLE, ""


class _DesktopGuard:
    """常驻的显示输出守卫。后端生命周期内单例。"""

    def __init__(self) -> None:
        self._display = None
        self._task: asyncio.Task | None = None
        self._mode_override: str | None = None
        self._enabled_override: bool | None = None
        # 与设置页的「检测」按钮互斥：那个按钮会真的插一块屏再拆掉，和巡检撞车会让
        # 驱动进入坏状态（实测快速反复插拔后 VDD_IOCTL_ADD 报 WinError 31）。
        self._lock = asyncio.Lock()
        # 正在跑的挂屏任务。它不随调用方一起被取消，见 `_attach`。
        self._attaching: asyncio.Task | None = None
        self._pending: tuple[str, str] = (IDLE, "")
        self._pending_ticks = 0
        self._quiet_until = 0.0
        self._last_failure = ""
        # 已经问过用户的那批「回来的真实屏」。同一批只问一次；换了一批（拔掉再插回来）
        # 再问。主连接没就绪时发布器会把消息丢掉，所以还要记住到底送没送到。
        self._prompted: frozenset[str] | None = None
        self._prompt_delivered = False
        # 弹窗挂着期间连续几轮没再看到回来的屏。收回和弹出一样要判据连续成立。
        self._prompt_idle_ticks = 0
        # 挂着虚拟屏期间的「保持显示开启」请求，见 `_sync_display_hold`。
        self._display_hold = None

    @property
    def lock(self) -> asyncio.Lock:
        return self._lock

    @property
    def running(self) -> bool:
        """Whether the display guard loop is active."""

        return self._task is not None

    @property
    def device(self) -> str | None:
        """自己挂的那块屏的设备名；没挂时为 None。"""

        display = self._display
        return display.device if display is not None else None

    def describe_holding(self) -> str | None:
        """给设置页用的一行说明；没挂时为 None。"""

        display = self._display
        if display is None or display.device is None:
            return None
        mode = display.applied_mode
        if mode is None:
            return f"{display.device}"
        return f"{display.device} {mode[0]}x{mode[1]}@{mode[2]}"

    async def start(
        self, *, enabled: bool | None = None, mode: str | None = None
    ) -> None:
        if not IS_WINDOWS or self._task is not None:
            return
        self._enabled_override = enabled
        self._mode_override = mode
        # 孤儿清理放在开关判断**之前**、也放在第一次巡检之前：用户在崩溃之后把开关关掉，
        # 那块没人认领的屏同样得能被清掉；而孤儿本身就算「真实输出」，不先清掉的话
        # 巡检判据会一路放行。清理只动自己记账过、且记录进程已死的 index。
        with suppress(Exception):
            await asyncio.to_thread(cleanup_orphan_display)
        self._task = asyncio.create_task(
            self._loop(), name="desktop-guard", context=detached_process_context()
        )
        logger.info("桌面显示输出守卫已启动")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        attaching, self._attaching = self._attaching, None
        if attaching is not None and not attaching.done():
            # **不能 cancel 它**：线程已经在插屏了，取消只会让我们不知道结果，屏照样插上。
            # 等它把 `_display` 赋好，下面的 `_teardown` 才拆得掉。
            with suppress(Exception):
                await attaching
        # 后端要退出了，没人会再来收尾这块屏，必须自己拆掉。
        async with self._lock:
            await self._teardown("后端正在退出")
        self._enabled_override = None
        self._mode_override = None

    async def ensure_now(
        self, *, enabled: bool | None = None, mode: str | None = None
    ) -> None:
        """立刻巡检一次并等它落定。

        任务开跑前调用：轮询有几秒的窗口，而任务一旦在幻影屏上起来，游戏就会把坏掉的
        窗口尺寸记进自己的配置，事后再插屏也纠正不回来。所以「挂上」这一档在这里免防抖，
        「拆除」不免——一次误判就会把任务脚下的屏抽掉。
        """

        if not IS_WINDOWS:
            return
        if enabled is not None:
            self._enabled_override = enabled
        if mode is not None:
            self._mode_override = mode
        async with self._lock:
            await self._tick(confirm=False)

    async def _loop(self) -> None:
        while True:
            try:
                async with self._lock:
                    await self._tick(confirm=True)
                    # MAS 执行睡眠 / 休眠前会撤掉所有请求，醒来后屏还挂着就在这里补回。
                    self._sync_display_hold()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # 守卫本身绝不能因为一次异常就停摆——它一停，后面所有无人值守的轮次
                # 都会退回到幻影屏上，而且没有任何迹象。
                logger.warning(f"桌面显示输出巡检出错，下一轮继续: {exc}")
            await asyncio.sleep(POLL_INTERVAL)

    async def _tick(self, *, confirm: bool) -> None:
        enabled = (
            self._enabled_override
            if self._enabled_override is not None
            else bool(Config.setting.Display.IfEnableVirtualDisplay)
        )
        holding = self.device

        has_real = True
        real: set[str] = set()
        task_running = False
        # 开关关着时一次显示查询都不做：没挂就什么都不用判（最常见的一档），挂着就直接
        # 走 RELEASE——那是用户明示的意图，不能让一次枚举失败把它挡在后面。
        if enabled:
            if holding is None:
                has_real = await asyncio.to_thread(_has_real_output)
            else:
                devices = await asyncio.to_thread(_real_devices)
                if devices is None:
                    # 查询不可信，这一轮什么都不做。
                    self._pending, self._pending_ticks = (IDLE, ""), 0
                    return
                real = devices
                task_running = _task_running()

        action, reason = decide(
            enabled=enabled,
            holding=holding,
            has_real_output=has_real,
            real_devices=real,
            task_running=task_running,
        )

        if action == IDLE:
            self._pending, self._pending_ticks = (IDLE, ""), 0
            if self._prompted is not None:
                # 挂着、也没有别的真实输出：要么显示器又被拔掉了，要么刚才那次枚举是中间
                # 态。收回弹窗和弹出一样要连续成立才动手，否则一次抖动会让窗口闪没再闪回。
                self._prompt_idle_ticks += 1
                if self._prompt_idle_ticks >= CONFIRM_TICKS:
                    await self._close_prompt()
            return
        if action == RELEASE:
            # 用户明示的意图，不等防抖。
            self._pending, self._pending_ticks = (IDLE, ""), 0
            await self._teardown(reason)
            return

        # 只有「挂上」这一档能免防抖：任务马上要跑了，没时间等判据连续成立。拆除反过来——
        # 一次误判就会把任务脚下的屏抽掉，宁可晚几秒。
        if confirm or action != ATTACH:
            if (action, reason) == self._pending:
                self._pending_ticks += 1
            else:
                self._pending, self._pending_ticks = (action, reason), 1
            if self._pending_ticks < CONFIRM_TICKS:
                return
        self._pending, self._pending_ticks = (IDLE, ""), 0

        if action == LOST:
            logger.warning(f"{reason}，已就地释放（可能是驱动重载或睡眠恢复）")
            await self._teardown(reason)
            return
        if action == PROMPT:
            await self._prompt(real - {holding})
            return
        if action == DETACH:
            # 记下是哪块屏回来的：拆屏会把用户开着的窗口全部挪过去，事后排查「窗口怎么跑到
            # 那边去了」全靠这一行；拆完再报一次桌面现状，拆前的描述里还带着自己那块。
            returned = ", ".join(sorted(real - {holding}))
            await self._teardown(f"{reason}: {returned}")
            logger.info(f"当前桌面: {await asyncio.to_thread(_describe)}")
            return
        await self._attach(reason)

    async def _prompt(self, returned: set[str]) -> None:
        """真实显示器回来了但有任务在跑：不拆，在回来的那块屏上问用户。

        同一批屏只问一次。主连接没就绪时发布器会把消息丢掉，那就下一轮再发、直到送达
        为止——这个弹窗是用户此刻唯一看得见的东西，漏掉等于回到静默推迟的老样子。
        """

        from app.core import Publisher
        from app.core.ws import protocol
        from app.models.schema import WSDisplayDetachPromptData

        key = frozenset(returned)
        self._prompt_idle_ticks = 0
        if self._prompted == key and self._prompt_delivered:
            return
        if self._prompted != key:
            self._prompted, self._prompt_delivered = key, False
            logger.info(
                f"真实显示输出已恢复（{', '.join(sorted(returned))}），但有任务正在运行，"
                "不拆虚拟显示器，改为在回来的那块屏上询问用户"
            )

        rect = await asyncio.to_thread(_monitor_work_rect, returned)
        self._prompt_delivered = await Publisher.send(
            id=protocol.ID_MAIN,
            type=protocol.DISPLAY_DETACH_PROMPT,
            data=WSDisplayDetachPromptData(returned=sorted(returned), monitor=rect),
        )
        if not self._prompt_delivered:
            logger.debug("询问弹窗未能送达前端，下一轮巡检重发")

    async def _close_prompt(self) -> None:
        """提示的前提不成立了（屏又没了、已经拆掉、开关关了），让前端把弹窗收掉。"""

        if self._prompted is None:
            return
        delivered = self._prompt_delivered
        self._prompted, self._prompt_delivered = None, False
        self._prompt_idle_ticks = 0
        if not delivered:
            return
        from app.core import Publisher
        from app.core.ws import protocol

        await Publisher.send(
            id=protocol.ID_MAIN, type=protocol.DISPLAY_DETACH_PROMPT_CLOSED
        )

    async def detach_now(self, reason: str) -> bool:
        """用户明示要拆：弹窗上的「关闭虚拟显示器」和设置页的「立即拆除」都走这里。

        任务在不在跑都照办——用户看过提示还是要拆，那就是他的决定。拆完之后巡检照常：
        桌面上还有真实输出就什么都不做；一块都没有（在无头机上按了这个按钮）会在下一轮
        把屏重新挂上，那是开关的语义，要彻底停用得关开关。

        返回有没有真的拆掉一块屏。
        """

        if not IS_WINDOWS:
            return False
        async with self._lock:
            attaching = self._attaching
            if attaching is not None and not attaching.done():
                # 上一次挂屏的线程可能还在插（调用方被取消不代表它停了，见 `_attach`）。
                # 等它把 `_display` 赋好再拆，否则这里回「没挂」，屏随后却挂上了。
                with suppress(Exception):
                    await attaching
            if self._display is None:
                await self._close_prompt()
                return False
            self._pending, self._pending_ticks = (IDLE, ""), 0
            await self._teardown(reason)
            logger.info(f"当前桌面: {await asyncio.to_thread(_describe)}")
            return True

    async def _attach(self, reason: str) -> None:
        if self._attaching is not None and not self._attaching.done():
            # 上一次挂屏还在跑。调用方被取消了不代表它停了（见 `_insert`），等它落定再说。
            return
        if time.monotonic() < self._quiet_until:
            return

        from app.utils import vdd as _utils_vdd

        result = await asyncio.to_thread(_utils_vdd.probe)
        if result.status is not _utils_vdd.VddStatus.OK:
            self._fail(
                f"无法挂载虚拟显示器（{_probe_hint(result)}）。"
                "没有真实显示输出时 Windows 只保留一块占位的幻影屏，游戏渲染与截图都可能不可靠；"
                "请接回显示器、使用显示器假负载，或安装 Parsec 虚拟显示驱动"
            )
            return

        # 详情放在探测通过之后再说：没装驱动的用户每个静默期都被刷一行幻影屏概况没有意义，
        # 该说的话 `_fail` 里已经说了，而且那条会去重。
        logger.warning(
            f"{reason}，当前只有系统占位的幻影屏: {await asyncio.to_thread(_describe)}"
        )

        selected_mode = self._mode_override or Config.setting.Display.VirtualDisplayMode
        mode = parse_mode(selected_mode)
        # 挂屏跑在守卫自己的任务里，用 shield 隔开调用方的取消。
        #
        # 任务开跑前的强制巡检是从 `TaskManager` 里 await 的，用户点「停止」会 cancel 掉
        # 那条任务；而 `asyncio.to_thread` 被取消**不会**打断已经跑起来的线程——
        # `__enter__` 照常把屏插上（光是 settle 就要 1.5 秒）。若让取消把 `_attach` 打断，
        # `self._display` 永远赋不上、记账也不写，桌面上就留下一块守卫不认、下次启动的
        # 孤儿清理也捡不到的屏，而且它本身算「真实输出」，此后每轮巡检都会放行。
        self._attaching = asyncio.create_task(
            self._insert(display_mode=mode), context=detached_process_context()
        )
        await asyncio.shield(self._attaching)

    async def _insert(self, *, display_mode: tuple[int, int, int]) -> None:
        from app.utils import vdd as _utils_vdd

        mode = display_mode
        display = _utils_vdd.VirtualDisplay(mode=mode)
        try:
            await asyncio.to_thread(display.__enter__)
        except Exception as exc:
            # `__enter__` 可能在屏已经插上之后才失败（认不出对应的显示设备）。这时屏就在
            # 桌面上，而记账还没写，既没人认领也清不掉——必须由我们就地收尾。
            with suppress(Exception):
                await asyncio.to_thread(display.close)
            self._fail(f"挂载虚拟显示器失败，按原样继续: {exc}")
            return

        self._display = display
        if display.index is not None:
            # 记账必须在挂上之后立刻写：进程随时可能被强杀，写晚了这块屏就成了没人认领的孤儿。
            await asyncio.to_thread(_write_state, display.index)

        effective = await asyncio.to_thread(
            _has_real_output
        ) and await asyncio.to_thread(_desktop_has_room)
        if not effective:
            # 调得动不等于有效果：这一步才是「检测通过」的真正判据。
            detail = await asyncio.to_thread(_describe)
            self._silence()
            await self._teardown(f"挂上了但桌面仍不满足要求: {detail}")
            return

        if display.applied_mode != mode:
            # 分辨率没切成不致命（默认模式本来就是 1920x1080@60），但必须说出来，
            # 否则用户选了 30Hz 却静默跑在 60Hz 上。
            logger.warning(
                f"虚拟显示器未能切换到 {mode[0]}x{mode[1]}@{mode[2]}，"
                f"实际为 {display.applied_mode}"
            )
        self._quiet_until = 0.0
        self._last_failure = ""
        logger.info(f"已挂载虚拟显示器: {await asyncio.to_thread(_describe)}")
        self._sync_display_hold()

    def _sync_display_hold(self) -> None:
        """挂着虚拟屏期间保持显示开启，拆掉就撤销。

        Windows 到点熄屏是整机状态，虚拟屏照样跟着熄；熄屏时鹰角启动器这类网页界面不出
        画面，MaaEnd「🚀启动游戏（PC）」在里面什么都认不出（2026-10-17/18 生产两晚失败，
        亮屏 5 秒即过）。挂着虚拟屏说明没有真实显示器亮着，保持开启不会点亮任何东西。
        """

        from app.utils import power

        hold = self._display_hold
        if self._display is not None:
            if hold is None or not hold.active:
                self._display_hold = power.hold_display("虚拟显示器")
        elif hold is not None:
            self._display_hold = None
            hold.release()

    async def _teardown(self, reason: str) -> None:
        # 屏都要没了，问用户拆不拆的弹窗自然作废，先收掉。
        await self._close_prompt()
        display, self._display = self._display, None
        self._sync_display_hold()
        if display is None:
            return
        with suppress(Exception):
            await asyncio.to_thread(display.close)
        _clear_state()
        logger.info(f"已拆除虚拟显示器（{reason}）")

    def _silence(self) -> None:
        """进入静默期。失败之后不该每几秒重试一次。"""

        self._quiet_until = time.monotonic() + FAILURE_BACKOFF

    def _fail(self, message: str) -> None:
        """记一次失败并进入静默期。同一条原因只说一遍。"""

        self._silence()
        if message != self._last_failure:
            self._last_failure = message
            logger.warning(message)


async def ensure_desktop_available() -> None:
    """任务开跑前强制巡检一次。守卫没启动时也能安全调用。"""
    from app.core import DesktopGuard

    await DesktopGuard.ensure_now()


def _probe_hint(result) -> str:
    from app.utils import vdd as _utils_vdd

    if result.status is _utils_vdd.VddStatus.NOT_INSTALLED:
        return "未安装 Parsec 虚拟显示驱动"
    if result.status is _utils_vdd.VddStatus.ACCESS_DENIED:
        # 与「未安装」是两种完全不同的故障，提示必须分开。
        return "驱动已安装但当前权限打不开设备"
    return f"驱动异常: {result.detail}"


async def probe_virtual_display_driver():
    """只跑前两段（装没装 / 能不能调），不改变桌面拓扑。

    供设置页在打开时自动调用，用来决定开关能不能打开。实测一次 0.2ms，所以**不缓存也
    不持久化**：存下来的状态只会变陈旧（驱动可能被卸载、被显卡驱动更新搞坏、或者配置
    被同步到另一台机器），而实时问一次永远是对的。
    """
    from app.core import DesktopGuard
    from app.models.schema import (
        VirtualDisplayCheckOut,
        VirtualDisplayCheckResultItem,
    )

    def item(stage: str, passed: bool, message: str):
        return VirtualDisplayCheckResultItem(
            stage=stage, passed=passed, message=message
        )

    if not IS_WINDOWS:
        return VirtualDisplayCheckOut(
            message="虚拟显示器仅支持 Windows",
            results=[item("installed", False, "当前系统不支持")],
        )

    from app.utils import vdd as _utils_vdd

    result = await asyncio.to_thread(_utils_vdd.probe)
    if result.status is _utils_vdd.VddStatus.NOT_INSTALLED:
        return VirtualDisplayCheckOut(
            message="未安装 Parsec 虚拟显示驱动",
            results=[item("installed", False, "未找到驱动，请先安装")],
        )
    if result.status is not _utils_vdd.VddStatus.OK:
        return VirtualDisplayCheckOut(
            message=_probe_hint(result),
            results=[
                item("installed", True, "驱动已安装"),
                item("openable", False, _probe_hint(result)),
            ],
        )
    return VirtualDisplayCheckOut(
        message="驱动可用",
        driverVersion=result.version,
        holding=DesktopGuard.describe_holding(),
        results=[
            item("installed", True, "驱动已安装"),
            item("openable", True, f"握手成功，驱动版本 0.{result.version}"),
        ],
    )


async def check_virtual_display_driver(*, mode: str | None = None):
    """设置页「检测」按钮的三段式检查。

    第三段会真的插一块屏再拆掉，改变桌面拓扑，所以只在用户手动触发时跑。
    检测结果**不做持久化**：驱动可能被卸载、或被显卡驱动更新搞坏，一个永久的
    「检测通过」标记就是下一个假信号来源。运行时每次重新探测前两段，第三段由
    实际挂载后的重验代替。

    守卫此刻正挂着屏时不再插第二块：那既是多余的拓扑变更，又会让「除自己以外还有没有
    真实输出」的判据在检测期间成立，守卫紧接着就把自己那块拆了。直接拿现挂的那块报结果。
    """
    from app.core import DesktopGuard
    from app.models.schema import (
        VirtualDisplayCheckOut,
        VirtualDisplayCheckResultItem,
    )

    def item(stage: str, passed: bool, message: str):
        return VirtualDisplayCheckResultItem(
            stage=stage, passed=passed, message=message
        )

    if not IS_WINDOWS:
        return VirtualDisplayCheckOut(
            message="虚拟显示器仅支持 Windows",
            results=[item("installed", False, "当前系统不支持")],
        )

    from app.utils import vdd as _utils_vdd

    async with DesktopGuard.lock:
        result = await asyncio.to_thread(_utils_vdd.probe)
        monitors = await asyncio.to_thread(_describe)

        if result.status is _utils_vdd.VddStatus.NOT_INSTALLED:
            return VirtualDisplayCheckOut(
                message="未安装 Parsec 虚拟显示驱动",
                monitors=monitors,
                results=[item("installed", False, "未找到驱动，请先安装后再检测")],
            )
        if result.status is not _utils_vdd.VddStatus.OK:
            return VirtualDisplayCheckOut(
                message=_probe_hint(result),
                monitors=monitors,
                results=[
                    item("installed", True, "驱动已安装"),
                    item("openable", False, _probe_hint(result)),
                ],
            )

        results = [
            item("installed", True, "驱动已安装"),
            item("openable", True, f"握手成功，驱动版本 0.{result.version}"),
        ]

        holding = DesktopGuard.describe_holding()
        if holding is not None:
            results.append(
                item("effective", True, f"当前正挂载着虚拟显示器（{holding}）")
            )
            return VirtualDisplayCheckOut(
                message="检测通过（当前没有真实显示输出，虚拟显示器正在使用中）",
                driverVersion=result.version,
                monitors=monitors,
                results=results,
            )

        selected_mode = mode or Config.setting.Display.VirtualDisplayMode
        mode = parse_mode(selected_mode)
        display = _utils_vdd.VirtualDisplay(mode=mode)
        try:
            await asyncio.to_thread(display.__enter__)
        except Exception as exc:
            with suppress(Exception):
                await asyncio.to_thread(display.close)
            results.append(item("effective", False, f"挂载失败: {exc}"))
            return VirtualDisplayCheckOut(
                message="驱动可调用，但挂载虚拟显示器失败",
                driverVersion=result.version,
                monitors=monitors,
                results=results,
            )

        try:
            applied = display.applied_mode
            monitors = await asyncio.to_thread(_describe)
            if applied == mode:
                results.append(
                    item(
                        "effective",
                        True,
                        f"已挂载 {applied[0]}x{applied[1]}@{applied[2]} 并成功拆除",
                    )
                )
                message = "检测通过"
            else:
                results.append(
                    item(
                        "effective",
                        False,
                        f"挂载成功但模式为 {applied}，与所选的 "
                        f"{mode[0]}x{mode[1]}@{mode[2]} 不一致",
                    )
                )
                message = "驱动不支持所选的分辨率或刷新率，请换一档"
        finally:
            await asyncio.to_thread(display.close)

    return VirtualDisplayCheckOut(
        message=message,
        driverVersion=result.version,
        monitors=monitors,
        results=results,
    )


DesktopGuard = _DesktopGuard()

__all__ = ["DesktopGuard"]
