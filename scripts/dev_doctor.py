#!/usr/bin/env python3
"""AUTO-MAS 本地开发环境诊断、开发后端清理与可选 VS Code 启动配置生成。

生产端（36163）与开发端（默认 36164）严格隔离；清理仅作用于当前仓库根目录的 main.py。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = REPO_ROOT / "frontend"
PROD_HTTP_PORT = 36163
DEFAULT_DEV_HTTP_PORT = 36164
DEFAULT_VITE_PORT = 5173


def resolve_dev_port(explicit: int | None = None) -> int:
    port = (
        explicit
        if explicit is not None
        else int(os.getenv("AUTO_MAS_HTTP_PORT") or DEFAULT_DEV_HTTP_PORT)
    )
    if not (1 <= port <= 65535):
        raise ValueError(f"端口必须在 1–65535 之间：{port}")
    return port


def is_port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _matches_repo_main_py(cmdline: str, repo_root: Path) -> bool:
    target = str((repo_root.resolve() / "main.py")).lower().replace("/", "\\")
    normalized = cmdline.lower().replace("/", "\\")
    return (
        re.search(rf'(?:^|[\s"\']){re.escape(target)}(?:[\s"\']|$)', normalized)
        is not None
    )


def find_repo_dev_backends(repo_root: Path = REPO_ROOT) -> list[tuple[int, str]]:
    if os.name != "nt":
        return []
    ps_script = (
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.Name -match '^python' -and $_.CommandLine -match 'main\\.py' } | "
        "Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress"
    )
    proc = subprocess.run(
        ["pwsh", "-NoProfile", "-Command", ps_script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return []
    raw = json.loads(proc.stdout)
    items = raw if isinstance(raw, list) else [raw]
    return [
        (item["ProcessId"], item["CommandLine"])
        for item in items
        if _matches_repo_main_py(str(item.get("CommandLine") or ""), repo_root)
    ]


def registered_windows_pool() -> bool:
    """发现当前终端尚未继承的共享池，避免回退成工作树 .venv。"""
    if os.name != "nt":
        return False
    import winreg

    locations = (
        (winreg.HKEY_CURRENT_USER, r"Environment"),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
        ),
    )
    for hive, location in locations:
        try:
            with winreg.OpenKey(hive, location) as key:
                value, _ = winreg.QueryValueEx(key, "AUTO_MAS_DEV_ENV_ROOT")
        except FileNotFoundError:
            continue
        except OSError as error:
            raise ValueError(f"无法检查 Windows 共享池登记：{error}") from error
        if str(value).strip():
            return True
    return False


def verified_shared_python() -> Path | None:
    """按共享池的同一预检入口解析已验证的解释器，不安装或回退。"""
    if not os.getenv("AUTO_MAS_DEV_ENV_ROOT", "").strip():
        if registered_windows_pool():
            raise ValueError(
                "Windows 已登记 AUTO_MAS_DEV_ENV_ROOT，但当前终端未继承；"
                "请核对用户与系统设置，再在新终端或本次进程中选定共享池。"
            )
        return None
    pwsh = shutil.which("pwsh")
    if not pwsh:
        raise ValueError("共享测试环境需要 PowerShell 7（pwsh）。")
    try:
        result = subprocess.run(
            [
                pwsh,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(REPO_ROOT / "scripts/dev-backend.ps1"),
                "Check",
                "-Target",
                "Test",
                "-PythonPathOnly",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            check=False,
        )
    except OSError as error:
        raise ValueError(f"无法启动共享环境预检：{error}") from error
    if result.returncode:
        # 诊断可能混有原生工具的本地编码；替换只用于渲染，不用于路径。
        detail = (result.stderr.strip() or result.stdout.strip()).decode(
            "utf-8", errors="replace"
        )
        raise ValueError(detail or f"共享环境预检退出码为 {result.returncode}。")
    try:
        output = result.stdout.decode("utf-8").rstrip("\r\n")
    except UnicodeDecodeError as error:
        raise ValueError("共享环境预检返回的解释器路径不是有效的 UTF-8。") from error
    python = Path(output)
    if not python.is_absolute() or not python.is_file():
        raise ValueError("共享环境预检未返回可用的 Python 解释器路径。")
    return python


def build_vscode_launch_config(
    dev_port: int, *, shared_python: Path | None = None
) -> dict[str, object]:
    port = str(dev_port)
    python_path = (
        str(shared_python)
        if shared_python
        else (
            "${workspaceFolder}/.venv/Scripts/python.exe"
            if os.name == "nt"
            else "${workspaceFolder}/.venv/bin/python"
        )
    )
    configurations = []
    compounds = []
    # 源码 Electron 入口可能为独立模式准备 .venv，不能用于承诺只复用共享池的配置。
    if shared_python is None:
        configurations.append(
            {
                "name": "Electron + Runtime",
                "type": "node-terminal",
                "request": "launch",
                "command": "vp run dev",
                "cwd": "${workspaceFolder}/frontend",
                "env": {
                    "AUTO_MAS_HTTP_PORT": port,
                },
                "autoAttachChildProcesses": False,
            }
        )
    configurations.append(
        {
            "name": "Python (debugpy)",
            "type": "debugpy",
            "request": "launch",
            "program": "${workspaceFolder}/main.py",
            "python": python_path,
            "console": "integratedTerminal",
            "cwd": "${workspaceFolder}",
            "env": {
                "AUTO_MAS_ENV": "development",
                "AUTO_MAS_HTTP_PORT": port,
                "PYTHONIOENCODING": "utf-8",
                "PYTHONUNBUFFERED": "1",
            },
        }
    )
    if shared_python is None:
        configurations.append(
            {
                "name": "Frontend (dev)",
                "type": "node-terminal",
                "request": "launch",
                "command": "vp run dev:frontend",
                "cwd": "${workspaceFolder}/frontend",
                "env": {
                    "AUTO_MAS_HTTP_PORT": port,
                },
                "autoAttachChildProcesses": False,
            }
        )
        compounds.append(
            {
                "name": "Fullstack (debugpy)",
                "configurations": [
                    "Python (debugpy)",
                    "Frontend (dev)",
                ],
                "stopAll": True,
            }
        )
    config: dict[str, object] = {"version": "0.2.0", "configurations": configurations}
    if compounds:
        config["compounds"] = compounds
    return config


def run_doctor(dev_port: int) -> int:
    print(f"[dev-doctor] 仓库根目录: {REPO_ROOT}")
    shared = True
    try:
        python = verified_shared_python()
    except ValueError as error:
        python_check = ("共享测试 Python", False, str(error))
    else:
        shared = python is not None
        python_check = (
            (f"共享测试 Python：{python}", True, "")
            if shared
            else (
                "Python .venv",
                (REPO_ROOT / ".venv").exists(),
                "独立开发：uv sync --locked --group dev；worktree：先核对共享测试池",
            )
        )
    checks = [
        ("uv", shutil.which("uv") is not None, "安装 uv 或确认其在 PATH 中"),
        (
            "vp (Vite+)",
            shutil.which("vp") is not None,
            "安装 Vite+（https://viteplus.dev/）并重新打开终端",
        ),
        python_check,
        (
            "frontend/node_modules",
            (FRONTEND_DIR / "node_modules").exists(),
            "cd frontend && vp install --frozen-lockfile",
        ),
    ]
    runtime_version_file = REPO_ROOT / "res" / "runtime-version.txt"
    if runtime_version_file.is_file():
        runtime_version = runtime_version_file.read_text(encoding="utf-8").strip()
        runtime_exe = (
            FRONTEND_DIR
            / "node_modules"
            / ".cache"
            / "auto-mas-runtime"
            / runtime_version
            / "auto-mas-runtime.exe"
        )
        runtime_override = os.getenv("AUTO_MAS_RUNTIME_EXE", "").strip()
        if os.name == "nt" and not shared:
            checks.append(
                (
                    f"Runtime 缓存 ({runtime_version})",
                    bool(runtime_override) or runtime_exe.is_file(),
                    "首次运行 vp run dev 会从 GitHub Releases 自动下载；若超时可手动下载后设置 AUTO_MAS_RUNTIME_EXE",
                )
            )
    if (REPO_ROOT / ".env").is_file():
        print("  [NOTE] 检测到根目录 .env（当前版本不再读取 .env，可按需清理）")
    missing = 0
    for name, ok, hint in checks:
        print(f"  [{'OK  ' if ok else 'WARN'}] {name}" + ("" if ok else f" — {hint}"))
        if not ok:
            missing += 1

    print("\n[dev-doctor] 端口隔离状态:")
    if shared:
        print(f"  正式版 {PROD_HTTP_PORT}: 保留，不探测")
    else:
        active = is_port_open(PROD_HTTP_PORT)
        print(
            f"  正式版 {PROD_HTTP_PORT}: {'运行中（与开发端隔离）' if active else '未监听'}"
        )
    print(f"  开发端 {dev_port}: {'已监听' if is_port_open(dev_port) else '空闲'}")
    print(
        f"  Vite   {DEFAULT_VITE_PORT}: {'已监听' if is_port_open(DEFAULT_VITE_PORT) else '空闲'}"
    )

    procs = find_repo_dev_backends()
    print(f"\n[dev-doctor] 当前仓库的开发后端进程 ({len(procs)} 个):")
    for pid, cmdline in procs:
        print(f"  PID {pid}: {cmdline[:120]}")
    if procs:
        print("  清理命令: python scripts/dev_doctor.py --kill-dev")

    compliance_script = REPO_ROOT / "scripts" / "plugin_compliance_check.py"
    if compliance_script.is_file():
        print("\n[dev-doctor] 本地插件合规预检（静态零执行）:")
        comp = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-X",
                "utf8",
                str(compliance_script),
                "--dev",
                "--mode",
                "dev-preflight",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        comp_lines = (comp.stdout or "").strip().splitlines()
        for line in comp_lines[-10:]:
            print(f"  {line}")
        if comp.returncode != 0:
            if any("BASE-S03/CORE_VERSION_MISMATCH" in line for line in comp_lines):
                print(
                    "  [HINT] 检测到本地插件 SDK 版本与当前宿主不一致（BASE-S03）。"
                    "只改主仓源码时可临时设置 AUTO_MAS_PLUGIN_DEV_COMPLIANCE=0 启动，"
                    "或更新 plugins/ 下对应插件仓库；排查步骤见 CONTRIBUTING.md。"
                )
            missing += 1
    return 1 if missing else 0


def kill_repo_dev_backends() -> int:
    procs = find_repo_dev_backends()
    if not procs:
        print("[dev-doctor] 未发现当前仓库的开发后端进程。")
        return 0
    failed = 0
    for pid, _ in procs:
        res = subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0:
            print(f"[dev-doctor] 已清理 PID={pid}")
        else:
            print(f"[dev-doctor] 清理 PID={pid} 失败", file=sys.stderr)
            failed += 1
    return 1 if failed else 0


def init_vscode_launch(dev_port: int, *, force: bool) -> int:
    if dev_port == PROD_HTTP_PORT:
        print(
            f"[dev-doctor] 开发端口不能使用正式版端口 {PROD_HTTP_PORT}", file=sys.stderr
        )
        return 1
    target = REPO_ROOT / ".vscode" / "launch.json"
    if target.exists() and not force:
        print(f"[dev-doctor] {target} 已存在，未覆盖（追加 --force 覆盖）。")
        return 0
    if not target.resolve().is_relative_to(REPO_ROOT.resolve()):
        print("[dev-doctor] VS Code 配置指向工作树之外，拒绝写入。", file=sys.stderr)
        return 1
    try:
        shared_python = verified_shared_python()
    except ValueError as error:
        print(
            f"[dev-doctor] 共享环境预检失败，未写入启动配置：{error}", file=sys.stderr
        )
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            build_vscode_launch_config(dev_port, shared_python=shared_python),
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"[dev-doctor] 已生成 {target}（开发端口：{dev_port}）")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AUTO-MAS 本地开发环境诊断与辅助工具")
    parser.add_argument(
        "--port", type=int, default=None, help="开发后端端口（默认 36164）"
    )
    parser.add_argument(
        "--kill-dev", action="store_true", help="仅清理当前仓库的 main.py 开发后端"
    )
    parser.add_argument(
        "--init-vscode", action="store_true", help="生成极简 .vscode/launch.json"
    )
    parser.add_argument(
        "--force", action="store_true", help="配合 --init-vscode 覆盖已有文件"
    )
    args = parser.parse_args(argv)
    dev_port = resolve_dev_port(args.port)
    if dev_port == PROD_HTTP_PORT:
        parser.error(f"开发端口不能使用正式版端口 {PROD_HTTP_PORT}")
    if args.kill_dev:
        return kill_repo_dev_backends()
    if args.init_vscode:
        return init_vscode_launch(dev_port, force=args.force)
    return run_doctor(dev_port)


if __name__ == "__main__":
    raise SystemExit(main())
