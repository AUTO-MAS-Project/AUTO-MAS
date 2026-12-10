"""桌面常驻提醒窗口（纯 Win32 实现）。

几条约束决定了这里的写法：

- **不能在导入期碰 Win32**：后端可能跑在 Linux/macOS，模块被 `app/api` 顶层导入时
  如果直接 `ctypes.WinDLL('user32')`，路由还没挂载就会崩。所有 Win32 绑定都放进
  :func:`_bindings`，只有真的要弹窗时才调用。
- **拖动要与普通窗口一致**：只依赖 `GetCursorPos` 与 `GetWindowRect` 两个物理坐标
  API，按下时记住光标相对窗口的偏移，移动时保持这个偏移。混用 Tk 的逻辑坐标会让
  窗口瞬移到左上角。
- **要能确认窗口真的出现**：子进程启动成功不代表窗口创建成功，父进程等一个
  ready 文件并校验 HWND 有效，才算“已弹出”。
- **只维护一份提醒**：通过 instance 文件记录 pid，拉起前先收掉上一个。

窗口行为：无边框、置顶、不抢焦点、不进截图；`locked` 时拖不动，只能点 × 关闭；
`auto_close` 大于 0 时到点自动关闭。
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

# ---- 常量（纯数值，不触发任何 DLL 加载）--------------------------------------
WS_POPUP = 0x80000000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOPMOST = 0x00000008
WDA_EXCLUDEFROMCAPTURE = 0x00000011

CS_HREDRAW = 0x0002
CS_VREDRAW = 0x0001
WM_DESTROY = 0x0002
WM_PAINT = 0x000F
WM_CLOSE = 0x0010
WM_TIMER = 0x0113
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_MOUSEMOVE = 0x0200

SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SW_SHOW = 5

DT_LEFT = 0x0000
DT_VCENTER = 0x0004
DT_SINGLELINE = 0x0020
TRANSPARENT_BK = 1
NULL_BRUSH = 5

RIGHT_MARGIN = 24
TOP_MARGIN = 160
BOTTOM_MARGIN = 96
PADDING_X = 16
PADDING_Y = 10
CLOSE_SIZE = 18
CLOSE_MARGIN = 8
FONT_HEIGHT = -21

POSITION_KEYS = ('top_right', 'top_left', 'bottom_right', 'bottom_left', 'cursor')
"""支持的四角与跟随鼠标。"""

READY_TIMEOUT = 3.0
"""父进程等待窗口出现的上限（秒）。"""

_BINDINGS: dict[str, Any] | None = None


def supported() -> bool:
    """当前平台是否支持桌面提醒。"""
    return sys.platform == 'win32'


def _bindings() -> dict[str, Any]:
    """按需加载 Win32 并声明签名，返回调用表。

    没有任何签名声明时 `GetModuleHandleW` 会被当成返回 32 位 int，x64 上句柄会被
    截断，窗口类注册随之失效。
    """
    global _BINDINGS
    if _BINDINGS is not None:
        return _BINDINGS

    user32 = ctypes.WinDLL('user32', use_last_error=True)
    gdi32 = ctypes.WinDLL('gdi32', use_last_error=True)
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)

    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.RegisterClassW.argtypes = [ctypes.c_void_p]
    user32.RegisterClassW.restype = wintypes.ATOM
    user32.DrawTextW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int,
                                 ctypes.POINTER(wintypes.RECT), wintypes.UINT]
    user32.DrawTextW.restype = ctypes.c_int
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
    user32.SetTimer.restype = ctypes.c_size_t
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    user32.UnregisterClassW.restype = wintypes.BOOL
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.BeginPaint.argtypes = [wintypes.HWND, ctypes.c_void_p]
    user32.BeginPaint.restype = wintypes.HDC
    user32.EndPaint.argtypes = [wintypes.HWND, ctypes.c_void_p]
    user32.EndPaint.restype = wintypes.BOOL
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetClientRect.restype = wintypes.BOOL
    user32.SetCapture.argtypes = [wintypes.HWND]
    user32.ReleaseCapture.argtypes = []
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.UpdateWindow.argtypes = [wintypes.HWND]
    user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
    user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    # 这些类型依赖 WINFUNCTYPE / wintypes，只有 Windows 上才存在，
    # 所以放到这里按需构造，模块在其它平台也能安全导入。
    wndproc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                                      wintypes.WPARAM, wintypes.LPARAM)

    class WndClassW(ctypes.Structure):
        """RegisterClass 用的窗口类结构。"""

        _fields_ = [
            ('style', wintypes.UINT),
            ('lpfnWndProc', wndproc_type),
            ('cbClsExtra', ctypes.c_int),
            ('cbWndExtra', ctypes.c_int),
            ('hInstance', wintypes.HINSTANCE),
            ('hIcon', wintypes.HICON),
            ('hCursor', wintypes.HANDLE),
            ('hbrBackground', wintypes.HBRUSH),
            ('lpszMenuName', wintypes.LPCWSTR),
            ('lpszClassName', wintypes.LPCWSTR),
        ]

    class PaintStruct(ctypes.Structure):
        """BeginPaint 用的结构。"""

        _fields_ = [
            ('hdc', wintypes.HDC),
            ('fErase', wintypes.BOOL),
            ('rcPaint', wintypes.RECT),
            ('fRestore', wintypes.BOOL),
            ('fIncUpdate', wintypes.BOOL),
            ('rgbReserved', ctypes.c_byte * 32),
        ]

    _BINDINGS = {
        'user32': user32,
        'gdi32': gdi32,
        'kernel32': kernel32,
        'wndproc': wndproc_type,
        'wndclass': WndClassW,
        'paintstruct': PaintStruct,
    }
    return _BINDINGS


def _dpi_aware() -> None:
    """声明 DPI 感知，保证窗口与光标都用物理像素。"""
    if not supported():
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:  # noqa: BLE001 - 旧系统或已设置过时忽略
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass


def _parse_color(text: str, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    """``#RRGGBB`` → (r, g, b)；格式不对用 fallback。"""
    value = (text or '').strip().lstrip('#')
    if len(value) != 6:
        return fallback
    try:
        return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)
    except ValueError:
        return fallback


def _rgb(r: int, g: int, b: int) -> int:
    """COLORREF 是 BGR。"""
    return b << 16 | g << 8 | r


def _cursor_pos() -> tuple[int, int]:
    """当前光标位置（物理像素）。"""
    point = wintypes.POINT()
    _bindings()['user32'].GetCursorPos(ctypes.byref(point))
    return int(point.x), int(point.y)


def _screen_size() -> tuple[int, int]:
    """主屏尺寸。"""
    user32 = _bindings()['user32']
    return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))


def load_position(pos_file: Path) -> tuple[int, int] | None:
    """读上次拖动后的位置。"""
    try:
        data = json.loads(pos_file.read_text(encoding='utf-8'))
        return int(data['x']), int(data['y'])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_position(pos_file: Path, x: int, y: int) -> None:
    """写回位置；失败不影响显示。"""
    try:
        pos_file.parent.mkdir(parents=True, exist_ok=True)
        pos_file.write_text(json.dumps({'x': int(x), 'y': int(y)}), encoding='utf-8')
    except OSError:
        pass


def _measure(hdc: int, text: str, font: int) -> tuple[int, int]:
    """量文字宽高。"""
    gdi32 = _bindings()['gdi32']
    old = gdi32.SelectObject(wintypes.HDC(hdc), wintypes.HGDIOBJ(font))
    size = wintypes.SIZE()
    gdi32.GetTextExtentPoint32W(wintypes.HDC(hdc), text, len(text), ctypes.byref(size))
    gdi32.SelectObject(wintypes.HDC(hdc), wintypes.HGDIOBJ(old))
    return int(size.cx), int(size.cy)


def _write_ready(ready_file: Path, hwnd: int) -> None:
    """告诉父进程：窗口已经建好。"""
    try:
        ready_file.parent.mkdir(parents=True, exist_ok=True)
        ready_file.write_text(json.dumps({'hwnd': int(hwnd), 'pid': os.getpid()}), encoding='utf-8')
    except OSError:
        pass


def _forget_instance(instance_file: Path | None) -> None:
    """删掉实例记录；窗口已经不在时调用。"""
    if instance_file is None:
        return
    try:
        instance_file.unlink()
    except OSError:
        pass


def close_instance(instance_file: Path | None) -> int:
    """让已登记的提醒窗口自己关闭。

    只认窗口句柄，不按 PID 结束进程：窗口关掉后进程会退出，记录随之失效；
    就算 PID 被系统复用，也不会误伤别的程序。

    Returns:
        1 表示确实发出了关闭请求，0 表示没有可关的窗口。
    """
    if not supported() or instance_file is None or not instance_file.exists():
        return 0
    try:
        data = json.loads(instance_file.read_text(encoding='utf-8'))
        hwnd = int(data.get('hwnd', 0))
    except (OSError, ValueError, TypeError):
        hwnd = 0
    closed = 0
    if hwnd and _bindings()['user32'].IsWindow(wintypes.HWND(hwnd)):
        _bindings()['user32'].PostMessageW(wintypes.HWND(hwnd), WM_CLOSE, 0, 0)
        closed = 1
    _forget_instance(instance_file)
    return closed


def _register_instance(instance_file: Path | None, hwnd: int) -> None:
    """登记窗口句柄，供后续关闭与单实例判断使用。"""
    if instance_file is None:
        return
    try:
        instance_file.parent.mkdir(parents=True, exist_ok=True)
        instance_file.write_text(json.dumps({'hwnd': int(hwnd), 'pid': os.getpid()}),
                                 encoding='utf-8')
    except OSError:
        pass


def run_notice(
    message: str,
    color: str = '#FF6060',
    position: str = 'top_right',
    pos_file: Path | None = None,
    locked: bool = False,
    auto_close: float = 0.0,
    ready_file: Path | None = None,
    instance_file: Path | None = None,
) -> int:
    """显示提醒窗口，返回进程退出码（非 Windows 返回 2）。

    Args:
        message: 要显示的文字。
        color: 文字颜色 ``#RRGGBB``。
        position: 四角之一或 ``cursor``。
        pos_file: 拖动后位置记到哪个文件；None 表示不记。
        locked: 锁定位置，鼠标拖不动，只能点 × 关闭。
        auto_close: 大于 0 时到点自动关闭（秒）。
        ready_file: 窗口建好后写入 HWND 的文件，供父进程确认。
        instance_file: 记录本进程 pid 的文件，用于单实例。
    """
    if not supported():
        print('桌面提醒仅支持 Windows', file=sys.stderr)
        return 2

    _dpi_aware()
    user32 = _bindings()['user32']
    gdi32 = _bindings()['gdi32']
    kernel32 = _bindings()['kernel32']

    close_instance(instance_file)

    hinstance = kernel32.GetModuleHandleW(None)
    class_name = 'MasDesktopNoticeWnd'

    state: dict[str, Any] = {'dragging': False, 'offset': (0, 0), 'rect': (0, 0, 0, 0),
                             'color': _parse_color(color, (255, 96, 96))}

    def wnd_proc(hwnd, msg, wparam, lparam):
        if msg == WM_PAINT:
            ps = _bindings()['paintstruct']()
            hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
            rect = wintypes.RECT()
            user32.GetClientRect(hwnd, ctypes.byref(rect))
            brush = gdi32.CreateSolidBrush(_rgb(16, 16, 18))
            user32.FillRect(hdc, ctypes.byref(rect), brush)
            gdi32.DeleteObject(brush)
            pen = gdi32.CreatePen(0, 1, _rgb(255, 82, 82))
            old_pen = gdi32.SelectObject(hdc, pen)
            old_brush = gdi32.SelectObject(hdc, gdi32.GetStockObject(NULL_BRUSH))
            gdi32.Rectangle(hdc, 0, 0, rect.right, rect.bottom)
            gdi32.SelectObject(hdc, old_pen)
            gdi32.SelectObject(hdc, old_brush)
            gdi32.DeleteObject(pen)

            r, g, b = state['color']
            gdi32.SetTextColor(hdc, _rgb(r, g, b))
            gdi32.SetBkMode(hdc, TRANSPARENT_BK)
            font = gdi32.CreateFontW(FONT_HEIGHT, 0, 0, 0, 700, 0, 0, 0, 134, 0, 0, 0, 0,
                                     'Microsoft YaHei')
            old_font = gdi32.SelectObject(hdc, font)
            text_rect = wintypes.RECT(PADDING_X, 0,
                                      rect.right - CLOSE_SIZE - CLOSE_MARGIN, rect.bottom)
            user32.DrawTextW(hdc, message, len(message), ctypes.byref(text_rect),
                             DT_LEFT | DT_VCENTER | DT_SINGLELINE)
            gdi32.SelectObject(hdc, old_font)
            gdi32.DeleteObject(font)

            gdi32.SetTextColor(hdc, _rgb(200, 200, 200))
            small = gdi32.CreateFontW(-16, 0, 0, 0, 700, 0, 0, 0, 134, 0, 0, 0, 0,
                                      'Microsoft YaHei')
            old_small = gdi32.SelectObject(hdc, small)
            close_rect = wintypes.RECT(rect.right - CLOSE_SIZE - CLOSE_MARGIN, 0,
                                       rect.right - CLOSE_MARGIN, rect.bottom)
            user32.DrawTextW(hdc, 'X', 1, ctypes.byref(close_rect),
                             DT_LEFT | DT_VCENTER | DT_SINGLELINE)
            gdi32.SelectObject(hdc, old_small)
            gdi32.DeleteObject(small)

            user32.EndPaint(hwnd, ctypes.byref(ps))
            return 0

        if msg == WM_TIMER:
            user32.KillTimer(hwnd, 1)
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            return 0

        if msg == WM_LBUTTONDOWN:
            x = ctypes.c_short(lparam & 0xFFFF).value
            rect = wintypes.RECT()
            user32.GetClientRect(hwnd, ctypes.byref(rect))
            if x >= rect.right - CLOSE_SIZE - CLOSE_MARGIN:
                user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
                return 0
            if locked:
                return 0
            wx, wy = state['rect']
            cx, cy = _cursor_pos()
            state['offset'] = (cx - wx, cy - wy)
            state['dragging'] = True
            user32.SetCapture(hwnd)
            return 0

        if msg == WM_MOUSEMOVE and state['dragging']:
            cx, cy = _cursor_pos()
            ox, oy = state['offset']
            nx, ny = cx - ox, cy - oy
            state['rect'] = (nx, ny)
            user32.SetWindowPos(hwnd, None, nx, ny, 0, 0,
                                SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
            return 0

        if msg == WM_LBUTTONUP and state['dragging']:
            state['dragging'] = False
            user32.ReleaseCapture()
            if pos_file is not None:
                x, y = state['rect']
                save_position(pos_file, x, y)
            return 0

        if msg == WM_CLOSE:
            user32.DestroyWindow(hwnd)
            return 0

        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0

        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    bindings = _bindings()
    proc = bindings['wndproc'](wnd_proc)  # 必须保留引用，否则会被回收
    wc = bindings['wndclass']()
    wc.style = CS_HREDRAW | CS_VREDRAW
    wc.lpfnWndProc = proc
    wc.hInstance = hinstance
    wc.lpszClassName = class_name
    user32.RegisterClassW(ctypes.byref(wc))

    hwnd = user32.CreateWindowExW(
        WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST,
        class_name, 'MAS 提醒', WS_POPUP, 0, 0, 10, 10,
        None, None, hinstance, None,
    )
    if not hwnd:
        print('窗口创建失败', file=sys.stderr)
        return 3

    hdc = user32.GetDC(hwnd)
    font = gdi32.CreateFontW(FONT_HEIGHT, 0, 0, 0, 700, 0, 0, 0, 134, 0, 0, 0, 0,
                             'Microsoft YaHei')
    text_w, text_h = _measure(hdc, message, font)
    gdi32.DeleteObject(font)
    user32.ReleaseDC(hwnd, hdc)

    width = text_w + PADDING_X * 2 + CLOSE_SIZE + CLOSE_MARGIN * 2
    height = max(text_h + PADDING_Y * 2, 44)

    origin = load_position(pos_file) if pos_file is not None else None
    if origin is None:
        screen_w, screen_h = _screen_size()
        if position == 'cursor':
            cx, cy = _cursor_pos()
            origin = (max(0, cx - width // 2), max(0, cy - height // 2))
        elif position == 'top_left':
            origin = (RIGHT_MARGIN, TOP_MARGIN)
        elif position == 'bottom_left':
            origin = (RIGHT_MARGIN, screen_h - height - BOTTOM_MARGIN)
        elif position == 'bottom_right':
            origin = (screen_w - width - RIGHT_MARGIN, screen_h - height - BOTTOM_MARGIN)
        else:
            origin = (screen_w - width - RIGHT_MARGIN, TOP_MARGIN)

    state['rect'] = origin
    user32.SetWindowPos(hwnd, None, origin[0], origin[1], width, height,
                        SWP_NOZORDER | SWP_NOACTIVATE)
    user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
    user32.ShowWindow(hwnd, SW_SHOW)
    user32.UpdateWindow(hwnd)
    if auto_close > 0:
        user32.SetTimer(hwnd, 1, int(auto_close * 1000), None)

    if ready_file is not None:
        _write_ready(ready_file, hwnd)
    _register_instance(instance_file, hwnd)

    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))

    user32.UnregisterClassW(class_name, hinstance)
    _forget_instance(instance_file)
    return 0


def show_async(
    message: str,
    color: str = '#FF6060',
    position: str = 'top_right',
    pos_file: Path | None = None,
    locked: bool = False,
    auto_close: float = 0.0,
    instance_file: Path | None = None,
) -> bool:
    """以独立进程弹出提醒，并确认窗口真的出现了。

    Returns:
        True 只在子进程报告窗口已创建、且 HWND 仍然有效时返回。
    """
    if not supported():
        return False

    import subprocess
    import tempfile

    ready = Path(tempfile.gettempdir()) / f'mas-notice-ready-{os.getpid()}.json'
    try:
        ready.unlink()
    except OSError:
        pass

    args = [sys.executable, '-m', 'app.utils.desktop_notice', '--message', message,
            '--color', color, '--position', position, '--ready-file', str(ready)]
    if pos_file is not None:
        args += ['--pos-file', str(pos_file)]
    if instance_file is not None:
        args += ['--instance-file', str(instance_file)]
    if locked:
        args.append('--locked')
    if auto_close > 0:
        args += ['--auto-close', str(auto_close)]

    creationflags = 0x08000000  # CREATE_NO_WINDOW
    try:
        subprocess.Popen(args, creationflags=creationflags, close_fds=True)
    except OSError:
        return False

    # 等子进程报告窗口建好，再校验句柄；超时或句柄无效都算失败
    deadline = time.monotonic() + READY_TIMEOUT
    while time.monotonic() < deadline:
        if ready.exists():
            try:
                data = json.loads(ready.read_text(encoding='utf-8'))
                hwnd = int(data['hwnd'])
            except (OSError, ValueError, KeyError, TypeError):
                return False
            return bool(_bindings()['user32'].IsWindow(wintypes.HWND(hwnd)))
        time.sleep(0.1)
    return False





def days_left(expired_time: int) -> int:
    """到期时间戳换算成剩余整天数（向下取整）。"""
    return int((int(expired_time) - int(time.time())) // 86400)


def parse_args(argv: list[str]) -> argparse.Namespace:
    """解析命令行参数。"""
    parser = argparse.ArgumentParser(description='桌面常驻提醒窗口')
    parser.add_argument('--message', required=True)
    parser.add_argument('--color', default='#FF6060')
    parser.add_argument('--position', default='top_right', choices=list(POSITION_KEYS))
    parser.add_argument('--pos-file', default=None)
    parser.add_argument('--ready-file', default=None)
    parser.add_argument('--instance-file', default=None)
    parser.add_argument('--locked', action='store_true')
    parser.add_argument('--auto-close', type=float, default=0.0)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """命令行入口。"""
    args = parse_args(sys.argv[1:] if argv is None else argv)
    return run_notice(
        args.message,
        color=args.color,
        position=args.position,
        pos_file=Path(args.pos_file) if args.pos_file else None,
        locked=args.locked,
        auto_close=args.auto_close,
        ready_file=Path(args.ready_file) if args.ready_file else None,
        instance_file=Path(args.instance_file) if args.instance_file else None,
    )


if __name__ == '__main__':
    raise SystemExit(main())
