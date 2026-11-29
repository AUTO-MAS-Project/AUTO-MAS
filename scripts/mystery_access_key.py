"""计算 5.10.0-beta.1 神秘入口的限时共用密钥。"""

import argparse
import sys
from datetime import datetime

from app.mystery.temporary_access import (
    BEIJING_TIMEZONE,
    TEMPORARY_ACCESS_END,
    issue_temporary_access_code,
)

_ENDED_MESSAGE = "临时密钥已停止签发"


def show_window() -> None:
    """打开可以生成并复制密钥的小窗口。"""
    from tkinter import StringVar, Tk, ttk

    root = Tk()
    root.title("AUTO-MAS 神秘入口密钥")
    root.resizable(width=False, height=False)

    panel = ttk.Frame(root, padding=18)
    panel.grid(sticky="nsew")
    panel.columnconfigure(0, weight=1)
    panel.columnconfigure(1, weight=1)

    code = StringVar(master=root)
    status = StringVar(master=root)
    expires_at = None

    def generate() -> None:
        nonlocal expires_at
        issued = issue_temporary_access_code(datetime.now(BEIJING_TIMEZONE))
        if issued is None:
            expires_at = None
            code.set("")
            status.set(_ENDED_MESSAGE)
            copy_button.state(["disabled"])
            return
        value, expires_at = issued
        code.set(value)
        status.set(f"北京时间 {expires_at:%m-%d %H:%M:%S} 失效")
        copy_button.state(["!disabled"])

    def copy() -> None:
        if expires_at is None or datetime.now(BEIJING_TIMEZONE) >= expires_at:
            generate()
        if code.get():
            root.clipboard_clear()
            root.clipboard_append(code.get())

    field = ttk.Entry(
        panel,
        textvariable=code,
        state="readonly",
        justify="center",
        width=20,
        font=("Consolas", 21),
    )
    field.grid(row=0, column=0, columnspan=2, sticky="ew")
    ttk.Label(panel, textvariable=status, anchor="center").grid(
        row=1, column=0, columnspan=2, sticky="ew", pady=(8, 14)
    )
    ttk.Button(panel, text="生成", command=generate).grid(
        row=2, column=0, sticky="ew", padx=(0, 4)
    )
    copy_button = ttk.Button(panel, text="复制", command=copy)
    copy_button.grid(row=2, column=1, sticky="ew", padx=(4, 0))

    def expire_display() -> None:
        nonlocal expires_at
        now = datetime.now(BEIJING_TIMEZONE)
        if expires_at is not None and now >= expires_at:
            expires_at = None
            code.set("")
            status.set(
                _ENDED_MESSAGE
                if now >= TEMPORARY_ACCESS_END
                else "密钥已失效，请重新生成"
            )
            copy_button.state(["disabled"])
        root.after(1000, expire_display)

    generate()
    expire_display()
    root.mainloop()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--print", action="store_true", help="在终端输出密钥")
    if parser.parse_args().print:
        issued = issue_temporary_access_code(datetime.now(BEIJING_TIMEZONE))
        if issued is None:
            print(_ENDED_MESSAGE, file=sys.stderr)
            return 1
        print(issued[0])
        return 0

    show_window()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
