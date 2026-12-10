#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#
#   This file is part of AUTO-MAS.
#
#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.
#
#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

"""OK-NTE（异环）强制账号切换。

参照 OK-WW 强制切号骨架重写（前台 pyautogui + DPI 适配 + 1080p 帧坐标空间，
OCR 复用通用工具集 `app.tools.ocr`）。异环部分界面元素没有文本可识别，
无文本元素按 1080p 帧相对坐标点击。

流程::

    标题界面点右上角退出图标位置（相对坐标，双入口）→ 已登录：确认弹窗
    点「确认」；未登录：直接打开登录面板 → HOTTA STUDIO 登录面板
    → 点账号卡片展开列表 → 按手机号后 4 位选择目标账号（超出可见范围时
    滚轮翻页）→ 点「登 录」→ 等待登录面板消失（登录成功）

退出图标位置的点击是双入口：已登录时弹出「是否退出当前账号」确认弹窗，
未登录时该点击直接打开登录面板，按点击后弹出的界面分流。
"""

import asyncio
import inspect
import re
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Literal

import numpy as np
from PIL import Image

from app.tools import error_screenshot as _tool_error_screenshot
from app.tools import ocr as _tool_ocr
from app.utils import IS_WINDOWS, get_logger, is_process_alive
from app.utils import display as _utils_display
from app.utils.common import game_window as _game_window

from .launcher_start import dismiss_screensaver

if IS_WINDOWS:
    # pyautogui 与 pywin32 仅 Windows 可用（无图形会话导入即失败），随入口的
    # IS_WINDOWS 检查一并惰性导入，避免非 Windows 环境在未启用切号时导入崩溃
    import pyautogui
    import win32gui

logger = get_logger("OK-NTE 账号切换")
_monotonic = time.monotonic
_sleep = time.sleep

# 诊断文件（debug/oknte-account-switch/switch-detail-*.log）：记录切换过程各步骤
# OCR 文本，供用户反馈登录失败时对照定位识别漂移；切换串行独占前台，单例写入。
_DIAGNOSTIC_PATH: Path | None = None


def _write_diagnostic(text: str) -> None:
    """向诊断文件追加一行（旁路，失败时静默忽略）。"""
    if _DIAGNOSTIC_PATH is not None:
        try:
            with _DIAGNOSTIC_PATH.open("a", encoding="utf-8") as handle:
                handle.write(text)
        except OSError:
            pass


# ── 异环客户端窗口识别（与 OkNte/AutoProxy 的 _NTE_CLIENT_PROCESS 一致）──
_NTE_CLIENT_PROCESS = "HTGame.exe"

# 游戏窗口就绪宽限期：进程拉起到窗口可见通常存在启动延迟，且设备性能越差窗口
# 创建/亮相越慢。账号切换紧随定长 WaitTime 之后立即执行，须在宽限期内轮询等待
# 窗口就绪，否则慢设备会误报「未找到异环游戏窗口」。
_GAME_WINDOW_WAIT_SECONDS = 60.0
# 窗口轮询间隔。
_WINDOW_POLL_INTERVAL = 1.0
# 切号入口的进程消失宽限期：游戏自更新/启动交接会「旧进程退出→数秒后新进程出
# 现」（_reacquire_game_hwnd 处理的重启换窗即此类流程），进程消失后不得立即判
# 死。持续消失超过该宽限期仍无进程也无窗口，才判永久退出快速失败；长交接（>宽
# 限期）原本也会因窗口宽限超时而失败，报错更准确。
_PROCESS_GONE_GRACE_SECONDS = 30.0
# 启动界面稳定等待：窗口已出现但尚未进入可执行态（仍停在 splash/加载/游戏内更新
# 过渡帧）时，在硬上限内轮询等待「标题界面」或「登录面板」出现。异环更新频繁，点
# 「开始游戏」后游戏内更新可能耗时很长，故界面仍在变化（有进展）时持续顺延等待；
# 只有持续 ``_IN_GAME_STALL_SECONDS`` 无任何进展（界面静止且仍非标题/登录）才判失败。
# 异环更新频繁且包体大，慢网下 30 分钟不够，硬上限放宽到 2 小时；真挂起由无进展
# 检测在 60s 内提前失败，不会傻等满上限。
_IN_GAME_UPDATE_TIMEOUT = 7200.0
# 长时间无进展判定：界面静止达到该时长仍非标题/登录面板则视为卡死，提前失败。
_IN_GAME_STALL_SECONDS = 60.0
# 游戏内更新/加载等待的轮询间隔（比窗口等待更宽松，降低长等待期 OCR 负载）。
_IN_GAME_POLL_INTERVAL = 3.0
_STARTUP_OCR_REFRESH_SECONDS = 9.0
_TITLE_VERIFY_INTERVAL = 0.6
_LOGOUT_RESPONSE_TIMEOUT = 15.0
_LOGOUT_RETRY_GRACE_SECONDS = 3.5
# 长等待期诊断 OCR 的落盘节流：更新可能耗时数十分钟，若每个轮询都全量写诊断文件，
# 单次切换会累积数千行；改为每 N 次轮询（≈ N*3s）写一次，既能保留过渡帧采样又不膨胀。
_DIAGNOSTIC_DUMP_EVERY_POLLS = 10

# 截图基准分辨率（16:9），OCR 与点击均在此坐标空间计算后再映射回真实窗口
_FRAME_WIDTH = _game_window.FRAME_WIDTH
_FRAME_HEIGHT = _game_window.FRAME_HEIGHT

# 异常与日志里的窗口称呼
_WINDOW_LABEL = "异环游戏窗口"

# 标题界面右上角退出图标（无文本可 OCR，按 2048x1152 参考截图换算 1080p 坐标；
# 图标中心 x≈1962/2048→1839，y≈363/1152→340，原 1865 偏右落在图标右缘外导致点击不生效）
_LOGOUT_ICON_POINT = (1839, 340)
# 账号列表滚动中心（HOTTA STUDIO 面板中部），目标账号超出可见范围时滚轮翻页
_LIST_SCROLL_POINT = (960, 600)

# 1920×1080 基准帧上的文本框中心范围（左、上、右、下，含边界）。
_TITLE_BUTTON_BOUNDS = (760, 850, 1160, 990)
_LOGIN_PANEL_BOUNDS = (600, 200, 1320, 820)
_LOGOUT_DIALOG_BOUNDS = (600, 300, 1320, 820)
_STARTUP_SPLASH_TEXTS = (
    "健康游戏忠告",
    "抵制不良游戏",
    "警告：请在游戏前详阅",
    "请在游戏前详阅",
)

# 掩码账号形如 130*****6220
_MASKED_ACCOUNT = re.compile(r"\d{3}\*+\d{4}")
_MASKED_SUFFIX = re.compile(r"\d+\*+(\d{4})")


# ── 窗口定位 ────────────────────────────────────────────────────────────


def _find_game_hwnd(*, wait: bool = True, fail_on_exit: bool = False) -> int:
    """按所属进程名定位异环主窗口。

    异环窗口类未实测稳定，故只用 ``EnumWindows + psutil.Process(pid).name()``
    过滤 HTGame.exe 的可见窗口（规避提权进程 name 读取被拒导致的漏判），
    同进程存在多个窗口时取面积最大者。

    Args:
        wait: 为 True 时在宽限期 ``_GAME_WINDOW_WAIT_SECONDS`` 内轮询等待窗口就绪，
            吸收进程拉起后窗口延迟亮相的启动阶段；为 False 时单次枚举立即返回。
        fail_on_exit: 切号入口专用。为 True 时，等待期间观察到异环进程先出现后
            全部消失，且持续 ``_PROCESS_GONE_GRACE_SECONDS`` 仍无进程也无窗口
            （窗口不会再出现）才抛错；消失宽限期容忍游戏自更新/启动交接的短暂
            缺席。从未观察到进程（URL 协议拉起慢等启动延迟）不触发，保持宽限
            轮询。默认 False：重启换新窗口等进程缺席属预期的调用方维持原语义。

    Raises:
        RuntimeError: 宽限期结束仍未定位到异环游戏窗口；或 ``fail_on_exit`` 且
            异环进程先出现后持续消失超过宽限期。
    """
    if not wait:
        hwnd = _game_window.find_window(_NTE_CLIENT_PROCESS)
        if hwnd is None:
            raise RuntimeError(f"未找到异环游戏窗口（进程 {_NTE_CLIENT_PROCESS}）")
        return hwnd
    return _game_window.wait_window(
        _NTE_CLIENT_PROCESS,
        alive=lambda: is_process_alive(_NTE_CLIENT_PROCESS),
        timeout=_GAME_WINDOW_WAIT_SECONDS,
        label="异环游戏",
        poll_interval=_WINDOW_POLL_INTERVAL,
        gone_grace=_PROCESS_GONE_GRACE_SECONDS if fail_on_exit else None,
    )


# ── 截图 / 交互（前台 pyautogui + DPI 适配）─────────────────────────────


def _activate_window(hwnd: int) -> None:
    _game_window.activate_window(hwnd, label=_WINDOW_LABEL)


def _client_size(hwnd: int) -> tuple[int, int]:
    width, height = _game_window.client_size(hwnd, label=_WINDOW_LABEL)
    _game_window.warn_non_16_9(width, height, label=_WINDOW_LABEL)
    return width, height


def _capture_window_image(hwnd: int, *, activate: bool = True) -> Image.Image:
    return _game_window.capture_window_image(
        hwnd, label=_WINDOW_LABEL, activate=activate
    )


def _capture_window(hwnd: int, *, activate: bool = True) -> np.ndarray:
    return _game_window.capture_window(hwnd, label=_WINDOW_LABEL, activate=activate)


def _dump_ocr_items(items: list[_tool_ocr.OCRItem]) -> None:
    """诊断旁路：把一次 OCR 的全部识别文本写入诊断文件（标注调用函数）。"""
    if _DIAGNOSTIC_PATH is None:
        return
    caller = ""
    frame = inspect.currentframe()
    if frame is not None and frame.f_back is not None:
        caller = frame.f_back.f_code.co_name
    _write_diagnostic(f"\n[{datetime.now():%H:%M:%S}] OCR[{caller}] {len(items)} 条:\n")
    for text, box in items:
        x, y, w, h = box
        _write_diagnostic(f"  ({x:4},{y:4} {w:3}x{h:3}) {text}\n")


def _read_texts(hwnd: int, roi: _tool_ocr.Box | None = None) -> list[_tool_ocr.OCRItem]:
    frame = _capture_window(hwnd, activate=False)
    items = _tool_ocr.ocr_image(frame, roi)
    _dump_ocr_items(items)
    return items


def _click_box(
    hwnd: int, box: _tool_ocr.Box, *, activate: bool = False, after_sleep: float = 0.3
) -> None:
    """点击 1080p 坐标空间中的一个文字框中心。"""
    with _utils_display.per_monitor_dpi():
        if activate:
            _activate_window(hwnd)
        width, height = _client_size(hwnd)
        x, y, box_width, box_height = box
        client_x = round((x + box_width / 2) * width / _FRAME_WIDTH)
        client_y = round((y + box_height / 2) * height / _FRAME_HEIGHT)
        screen_x, screen_y = win32gui.ClientToScreen(hwnd, (client_x, client_y))

        original_position = pyautogui.position()
        try:
            pyautogui.moveTo(screen_x, screen_y)
            _sleep(0.3)
            pyautogui.click()
            _sleep(after_sleep)
        finally:
            pyautogui.moveTo(*original_position)


def _click_point(hwnd: int, px: int, py: int, *, after_sleep: float = 0.3) -> None:
    _click_box(hwnd, (px, py, 1, 1), after_sleep=after_sleep)


# ── OCR 文本判定辅助 ─────────────────────────────────────────────────────


def _normalize_text(text: str) -> str:
    return "".join(text.split())


def _center_in_bounds(box: _tool_ocr.Box, bounds: tuple[int, int, int, int]) -> bool:
    x, y, width, height = box
    left, top, right, bottom = bounds
    return left <= x + width / 2 <= right and top <= y + height / 2 <= bottom


def _login_panel_evidence(
    items: list[_tool_ocr.OCRItem],
) -> Literal["complete", "partial"] | None:
    texts = [
        _normalize_text(text)
        for text, box in items
        if _center_in_bounds(box, _LOGIN_PANEL_BOUNDS)
    ]
    if any("使用其他方式登录" in text for text in texts):
        return "complete"
    has_studio = any("HOTTASTUDIO" in text.upper() for text in texts)
    has_account = any(_MASKED_ACCOUNT.search(text) for text in texts)
    if has_studio and has_account:
        return "complete"
    if has_studio or has_account:
        return "partial"
    return None


def _has_login_panel(items: list[_tool_ocr.OCRItem]) -> bool:
    return _login_panel_evidence(items) == "complete"


def _has_startup_splash(items: list[_tool_ocr.OCRItem]) -> bool:
    return any(
        marker in _normalize_text(text)
        for text, _ in items
        for marker in _STARTUP_SPLASH_TEXTS
    )


def _has_actionable_title(items: list[_tool_ocr.OCRItem]) -> bool:
    return (
        _login_panel_evidence(items) is None
        and not _has_startup_splash(items)
        and any(
            _normalize_text(text) == "进入游戏"
            and _center_in_bounds(box, _TITLE_BUTTON_BOUNDS)
            for text, box in items
        )
    )


def _on_login_panel(hwnd: int) -> bool:
    return _has_login_panel(_read_texts(hwnd))


def _frame_signature(frame: np.ndarray) -> int:
    """对下采样的帧做哈希，用于判断界面是否仍在变化（有更新/加载进展）。"""
    small = frame[::40, ::40]
    return hash(small.tobytes())


def _reacquire_game_hwnd(on_log: Callable[[str], None]) -> int:
    """窗口句柄在等待期间失效（如游戏内更新触发客户端重启）时重新定位异环窗口。

    重定位成功返回新句柄；等待宽限期内仍找不到则抛出，交由调用方失败处理。
    重定位期间旧进程已退出、新进程尚未拉起属预期，故不走 ``fail_on_exit``
    快速失败，保持宽限轮询等待新窗口。
    """
    on_log("游戏窗口句柄已失效，重新定位异环游戏窗口...")
    return _find_game_hwnd(wait=True)


def _wait_for_actionable_state(
    hwnd: int, on_log: Callable[[str], None]
) -> tuple[int, Literal["title", "login_panel"]]:
    """等待登录面板或连续两帧可操作的标题界面，返回有效窗口及其状态。"""
    last_progress = _monotonic()
    deadline = last_progress + _IN_GAME_UPDATE_TIMEOUT
    last_sig: int | None = None
    last_ocr = last_progress
    title_seen = False
    iter_count = 0
    while _monotonic() < deadline:
        items = None
        try:
            frame = _capture_window(hwnd, activate=False)
            sig = _frame_signature(frame)
            now = _monotonic()
            changed = sig != last_sig
            if changed:
                last_sig = sig
                last_progress = now
            # 标题复核必须重跑 OCR。静止帧也定期复读，避免一次漏识别卡住。
            if changed or title_seen or now - last_ocr >= _STARTUP_OCR_REFRESH_SECONDS:
                items = _tool_ocr.ocr_image(frame)
                last_ocr = _monotonic()
        except (RuntimeError, win32gui.error):
            if win32gui.IsWindow(hwnd):
                raise
            hwnd = _reacquire_game_hwnd(on_log)
            last_progress = _monotonic()
            last_sig = None
            title_seen = False
            continue
        if items is not None:
            if iter_count % _DIAGNOSTIC_DUMP_EVERY_POLLS == 0 or title_seen:
                _dump_ocr_items(items)
            if _has_login_panel(items):
                return hwnd, "login_panel"
            if _has_actionable_title(items):
                if title_seen:
                    return hwnd, "title"
                title_seen = True
                _sleep(_TITLE_VERIFY_INTERVAL)
                continue
            title_seen = False
        if _monotonic() - last_progress >= _IN_GAME_STALL_SECONDS:
            break
        if iter_count % 5 == 0:
            on_log("异环仍在游戏内更新/加载过渡帧中，等待进入标题界面或登录面板...")
        iter_count += 1
        _sleep(_IN_GAME_POLL_INTERVAL)
    raise RuntimeError(
        "等待异环标题界面/登录面板超时：长时间无进展或超过硬上限"
        f"（{_IN_GAME_UPDATE_TIMEOUT:g}s），请人工确认游戏已停在标题界面"
    )


def _has_logout_confirm_dialog(items: list[_tool_ocr.OCRItem]) -> bool:
    return any(
        "退出当前账号" in _normalize_text(text)
        and _center_in_bounds(box, _LOGOUT_DIALOG_BOUNDS)
        for text, box in items
    )


def _find_confirm_box(items: list[_tool_ocr.OCRItem]) -> _tool_ocr.Box | None:
    """弹窗区域同帧出现退出提示时，定位该区域内最靠右的「确认」按钮。"""
    if not _has_logout_confirm_dialog(items):
        return None
    return max(
        (
            box
            for text, box in items
            if _normalize_text(text) == "确认"
            and _center_in_bounds(box, _LOGOUT_DIALOG_BOUNDS)
        ),
        key=lambda box: box[0] + box[2] / 2,
        default=None,
    )


def _find_login_button(items: list[_tool_ocr.OCRItem]) -> _tool_ocr.Box | None:
    """在登录面板内精确匹配「登录」按钮。"""
    for text, box in items:
        if (
            _center_in_bounds(box, _LOGIN_PANEL_BOUNDS)
            and _normalize_text(text) == "登录"
        ):
            logger.info("OK-NTE 登录按钮精确命中「登录」")
            return box
    return None


def _open_account_panel(hwnd: int, on_log: Callable[[str], None]) -> None:
    """点击退出图标，按退出确认弹窗或直接打开的登录面板分流。"""
    on_log("正在点击标题界面右上角退出图标位置")
    retry_at = _monotonic() + _LOGOUT_RETRY_GRACE_SECONDS
    _click_point(hwnd, *_LOGOUT_ICON_POINT, after_sleep=1.5)

    deadline = _monotonic() + _LOGOUT_RESPONSE_TIMEOUT
    title_seen = False
    dialog_seen = False
    retried = False
    while _monotonic() < deadline:
        items = _read_texts(hwnd)
        if _has_login_panel(items):
            on_log("登录面板已打开（当前未登录）")
            return
        confirm = _find_confirm_box(items)
        if confirm is not None:
            break
        dialog_seen = dialog_seen or _has_logout_confirm_dialog(items)
        is_title = _has_actionable_title(items)
        now = _monotonic()
        if (
            not retried
            and not dialog_seen
            and title_seen
            and is_title
            and retry_at <= now < deadline
        ):
            on_log("退出图标首点无响应，标题界面稳定，补点一次")
            _click_point(hwnd, *_LOGOUT_ICON_POINT, after_sleep=0)
            retried = True
        title_seen = is_title
        _sleep(max(0, min(1, deadline - _monotonic())))
    else:
        raise RuntimeError(
            "点击退出图标位置后未出现退出确认或登录面板，请人工确认当前处于标题界面"
        )

    on_log("检测到已登录，点击「确认」退出当前账号")
    _click_box(hwnd, confirm, after_sleep=2)

    deadline = _monotonic() + 30
    while _monotonic() < deadline:
        if _on_login_panel(hwnd):
            on_log("登录面板已打开")
            return
        _sleep(1)
    raise RuntimeError("退出账号后登录面板未打开（30s 未识别到登录面板）")


def _detect_current_account(hwnd: int) -> str | None:
    """从登录面板内最上方的掩码账号卡片识别当前账号后 4 位。"""
    panel_items = (
        (text, box)
        for text, box in _read_texts(hwnd)
        if _center_in_bounds(box, _LOGIN_PANEL_BOUNDS)
    )
    for text, _ in sorted(panel_items, key=lambda item: item[1][1]):
        match = _MASKED_SUFFIX.search(text)
        if match:
            return match.group(1)
    return None


def _expand_account_list(hwnd: int) -> None:
    """点击当前账号卡片直至账号列表展开（出现多个掩码账号）。

    若始终识别不到任何掩码账号，说明无法确认账号列表已打开（OCR 失败或
    面板布局变化）；继续登录可能落在错误账号上，按失败抛出而非静默返回。
    """
    found_masked = False
    for _ in range(3):
        masked = sorted(
            (
                box
                for text, box in _read_texts(hwnd)
                if _center_in_bounds(box, _LOGIN_PANEL_BOUNDS)
                and _MASKED_ACCOUNT.search(text)
            ),
            key=lambda box: box[1],
        )
        if len(masked) >= 2:
            return
        if not masked:
            # 可能为 OCR 瞬时失败，等待后重试
            _sleep(1)
            continue
        found_masked = True
        _click_box(hwnd, masked[0], after_sleep=1)
    if not found_masked:
        raise RuntimeError(
            "未识别到任何掩码账号，无法确认账号列表已打开，请人工检查登录面板"
        )


def _scroll_list(hwnd: int) -> None:
    """在账号列表区域滚轮下翻一页（目标账号不在可见范围时使用）。"""
    with _utils_display.per_monitor_dpi():
        width, height = _client_size(hwnd)
        px, py = _LIST_SCROLL_POINT
        client_x = round(px * width / _FRAME_WIDTH)
        client_y = round(py * height / _FRAME_HEIGHT)
        screen_x, screen_y = win32gui.ClientToScreen(hwnd, (client_x, client_y))
        pyautogui.moveTo(screen_x, screen_y)
        _sleep(0.2)
        pyautogui.scroll(-3)
        _sleep(0.5)


def _click_masked_account(
    hwnd: int, pattern: re.Pattern[str], on_log: Callable[[str], None]
) -> bool:
    """在账号列表中点击目标掩码账号；不在可见范围时滚轮翻页（上限 5 页）。"""
    for page in range(6):
        items = _read_texts(hwnd)
        for text, box in items:
            if _center_in_bounds(box, _LOGIN_PANEL_BOUNDS) and pattern.search(text):
                _click_box(hwnd, box, after_sleep=1)
                return True
        if page < 5:
            on_log(f"目标账号不在当前可见列表，滚轮翻页（{page + 1}/5）")
            _scroll_list(hwnd)
    return False


def _wait_login_success(hwnd: int, *, timeout: int = 120) -> None:
    """点击登录后等待登录面板消失（登录成功进入加载/游戏）。"""
    deadline = _monotonic() + timeout
    absent_count = 0
    while _monotonic() < deadline:
        if _login_panel_evidence(_read_texts(hwnd)) is None:
            absent_count += 1
            if absent_count >= 2:
                return
        else:
            absent_count = 0
        _sleep(1)
    raise RuntimeError("等待登录完成超时（登录面板未消失）")


def _select_and_login(hwnd: int, suffix: str, on_log: Callable[[str], None]) -> None:
    pattern = re.compile(rf"\d+\*+{re.escape(suffix)}")
    max_retries = 3
    for attempt in range(1, max_retries + 1):
        _activate_window(hwnd)
        _sleep(1)
        _expand_account_list(hwnd)
        _sleep(0.5)
        if _click_masked_account(hwnd, pattern, on_log):
            _sleep(1)
            detected = _detect_current_account(hwnd)
            on_log(
                f"已选择账号 ****{suffix}，当前显示 "
                f"****{detected if detected else '未知'}"
            )
            if detected == suffix:
                break
        if attempt < max_retries:
            on_log(f"账号显示不匹配，重试（{attempt}/{max_retries}）")
            _sleep(1)
        else:
            on_log(f"账号选择失败，已重试 {max_retries} 次")
            raise RuntimeError(f"账号选择失败，已重试 {max_retries} 次")
    _sleep(2)
    login_box = _find_login_button(_read_texts(hwnd))
    if login_box is not None:
        _click_box(hwnd, login_box, after_sleep=3)
    else:
        # OCR 失败兜底：登录按钮在面板中线、账号卡片下方约一卡处
        on_log("未识别到「登录」按钮文本，按面板相对位置兜底点击")
        _click_point(hwnd, 960, 660, after_sleep=3)
    _wait_login_success(hwnd)
    on_log(f"登录成功：****{suffix}")


def _save_error_screenshot(hwnd: int) -> None:
    """保存切换失败时的窗口截图，便于排查 OCR 文本漂移。"""
    try:
        _tool_error_screenshot.save_error_screenshot(
            _capture_window_image(hwnd, activate=False),
            "oknte-account-switch",
            "switch-error",
        )
    except Exception as error:
        # 截图是诊断旁路，失败时不能覆盖原始切换异常
        logger.warning(f"账号切换错误截图保存失败: {error}")


# ── 对外入口 ─────────────────────────────────────────────────────────────


def account_switch(
    account_id: str, *, on_log: Callable[[str], None] | None = None
) -> bool:
    """强制切换异环登录账号到 ``account_id``（按手机号后 4 位匹配）。

    Args:
        account_id: 目标账号（手机号），取后 4 位匹配登录面板掩码账号。
        on_log: 流程进度回调（供 MAS 推送调度台日志），默认仅写日志。

    Returns:
        切换成功返回 True；失败抛出带原因描述的 RuntimeError。

    Raises:
        RuntimeError: 未找到游戏窗口 / 画面不在标题界面或登录面板 / 流程失败 / 超时。
    """
    on_log = on_log or (lambda msg: logger.info(msg))
    if not IS_WINDOWS:
        raise RuntimeError("OK-NTE 账号切换仅支持 Windows 平台")
    # 光标停在主屏四角时 pyautogui 全部鼠标/键盘操作都会在真实移动前抛
    # FailSafeException 且重试无法自愈；MAS 属无人值守托管，停用四角 fail-safe
    pyautogui.FAILSAFE = False
    account_id = str(account_id or "").strip()
    if len(account_id) < 4:
        raise RuntimeError("账号不足四位，无法按手机号后 4 位匹配登录账号")
    suffix = account_id[-4:]

    # 开启诊断记录：进度日志与各步骤 OCR 文本写入 debug/oknte-account-switch/，
    # 供登录失败时用户反馈定位（文件随时间戳命名，一次切换一个文件）
    global _DIAGNOSTIC_PATH
    diagnostic_dir = Path.cwd() / "debug" / "oknte-account-switch"
    diagnostic_dir.mkdir(parents=True, exist_ok=True)
    _DIAGNOSTIC_PATH = diagnostic_dir / (
        f"switch-detail-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.log"
    )

    def _on_log(msg: str) -> None:
        _write_diagnostic(f"[{datetime.now():%H:%M:%S}] {msg}\n")
        on_log(msg)

    _on_log(f"开始切换异环账号：****{suffix}")
    # 客户端已在运行时会跳过启动器流程，此处自行退屏保：挂机定时任务几乎必然
    # 带屏保运行，避免截图全黑导致 OCR 找不到标题界面（对齐 ok-nte 上游行为）
    dismiss_screensaver()
    try:
        hwnd = _find_game_hwnd(fail_on_exit=True)
        _activate_window(hwnd)
        # 启动稳定化：等界面进入「标题界面」或「登录面板」之一，再按各自流程分流，
        # 避免在窗口已现但仍在加载过渡帧时立即误判失败；等待期间窗口重启会返回新句柄。
        hwnd, state = _wait_for_actionable_state(hwnd, _on_log)
        if state == "login_panel":
            _on_log("登录面板已打开，直接选择账号")
        else:
            _open_account_panel(hwnd, _on_log)
        _select_and_login(hwnd, suffix, _on_log)
    except Exception:
        try:
            # wait=False：主流程已等待过窗口，此处单次枚举即可，避免失败后再空等宽限期。
            _save_error_screenshot(_find_game_hwnd(wait=False))
        except Exception:
            pass
        raise
    finally:
        _DIAGNOSTIC_PATH = None
    logger.success(f"异环账号切换成功：****{suffix}")
    return True


async def async_switch_account(
    account_id: str, *, on_log: Callable[[str], None] | None = None
) -> bool:
    """async 版本：在后台线程执行完整切换流程，避免阻塞事件循环。"""
    from app.utils.common.process.session import desktop_process_target

    if (desktop := desktop_process_target.get()) is not None:
        from app.task.desktop_session_worker import run_desktop_action

        return await run_desktop_action(
            desktop, "oknte_switch_account", {"account_id": account_id}, on_log
        )

    return await asyncio.to_thread(account_switch, account_id, on_log=on_log)
