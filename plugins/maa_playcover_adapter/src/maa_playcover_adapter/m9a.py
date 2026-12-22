"""使用发行包自己的 PiCLI 和 Agent，根据本轮 MaaFramework 事件返回运行结果。"""

import asyncio
import gzip
import json
import os
import re
import shutil
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from auto_mas_core.host.utils_common_process_runner import ProcessRunner

from .agents import agent_environment, check_agent_paths
from .runtime_io import run_workspace_io, save_failure

_event = re.compile(r"\[msg=Tasker\.Task\.(\w+)\].*?\[details=(\{.*\})\]")
_native_errors = {
    "failed to start agent process": "Agent 进程启动失败",
    "failed to connect agent": "Agent 连接失败",
    "failed to connect controller": "PlayCover 控制器连接失败",
    "failed to create controller": "PlayCover 控制器创建失败",
    "failed to load resource": "原生资源加载失败",
    "failed to post task": "原生任务提交失败",
}


def _diagnostic(output: str) -> str:
    lowered = output.lower()
    return next(
        (label for phrase, label in _native_errors.items() if phrase in lowered), ""
    )


def _read(path: Path) -> dict:
    document = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(document, dict):
        raise ValueError(f"M9A 配置文件需要 JSON 对象：{path.name}")
    return document


def _interface(root: Path) -> tuple[dict, dict, dict[str, str]]:
    project = _read(root / "interface.json")
    config_file = root / "config/maa_pi_config.json"
    if not config_file.is_file():
        raise ValueError("请先在 M9A PiCLI 中配置 PlayCover、资源和任务并保存。")
    config = _read(config_file)
    saved_controller = config.get("controller")
    controller = (
        saved_controller.get("name") if isinstance(saved_controller, dict) else None
    )
    if not controller or not any(
        c["name"] == controller and c["type"].lower() == "playcover"
        for c in project["controller"]
    ):
        raise ValueError(
            "M9A 已保存的控制器不是 PlayCover，请在 PiCLI 中选择 PlayCover。"
        )
    resource = config.get("resource")
    if not any(item["name"] == resource for item in project["resource"]):
        raise ValueError("M9A 保存的资源未在当前发行包中找到。")
    playcover = config.get("playcover")
    if (
        not isinstance(playcover, dict)
        or not playcover.get("address")
        or not playcover.get("uuid")
    ):
        raise ValueError("M9A 的 PlayCover 地址或客户端标识尚未配置。")
    if config.get("task") is None:
        config["task"] = []
    if not isinstance(config["task"], list):
        raise ValueError("M9A 已保存的任务列表格式有误，请在 PiCLI 中重新保存。")
    entries = {}
    documents = [project, *(_read(root / path) for path in project.get("import", []))]
    for document in documents:
        for task in document.get("task", []):
            if (not task.get("controller") or controller in task["controller"]) and (
                not task.get("resource") or resource in task["resource"]
            ):
                entries[task["name"]] = task["entry"]
    return project, config, entries


def choices(root: Path, *, include_saved: bool = False) -> list[str]:
    _, config, entries = _interface(root)
    saved = [row["name"] for row in config.get("task", []) if row.get("enabled", True)]
    defaults = (
        ["@saved"]
        if include_saved and saved and all(name in entries for name in saved)
        else []
    )
    return [*defaults, *entries]


def _remove_staging(state: Path, staging: Path) -> None:
    """仅清除该次运行登记的链接；硬退出也能从登记表恢复。"""
    if staging.is_symlink():
        raise ValueError("M9A 临时目录不能是符号链接。")
    if staging.exists():
        mounts = staging / ".mounts"
        if mounts.is_dir() and not mounts.is_symlink():
            for marker in mounts.iterdir():
                (state / marker.name).unlink(missing_ok=True)
        shutil.rmtree(staging)


@contextmanager
def _workspace(root: Path, state: Path, config: dict, version: str) -> Iterator[Path]:
    import fcntl

    state.mkdir(parents=True, exist_ok=True)
    with (state / ".run.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError("该 M9A 账号正在运行。") from error
        staging = state / ".m9a-run"
        _remove_staging(state, staging)
        staging.mkdir()
        try:
            mounts = staging / ".mounts"
            mounts.mkdir()
            # Agent 热更新会检查解析后的文件路径位于其工作根。账号资料与版本
            # 清单必须是真实子目录。发行包升级时重建资源，账号记录保存在 config 中。
            writable = {"config", "data", "version"}
            release = {"root": str(root.resolve()), "version": version}
            stamp = state / ".release.json"
            changed = not stamp.is_file() or _read(stamp) != release
            if changed:
                # 两个资源目录都换好才登记版本，中断后切回旧发行包也会重新铺齐。
                stamp.unlink(missing_ok=True)
            for folder in sorted(writable):
                target = state / folder
                if target.is_symlink() or (target.exists() and not target.is_dir()):
                    raise ValueError(f"M9A 私有目录格式有误：{folder}")
                if target.is_dir() and (folder == "config" or not changed):
                    continue
                new = staging / folder
                if (root / folder).is_dir():
                    shutil.copytree(root / folder, new)
                else:
                    new.mkdir()
                if target.is_dir():
                    target.rename(staging / (".old-" + folder))
                new.rename(target)
            if changed:
                new_stamp = staging / ".release.json"
                new_stamp.write_text(json.dumps(release), encoding="utf-8")
                new_stamp.replace(stamp)

            # PiCLI 以动态库所在目录定位项目。每轮从当前发行包挂入程序、
            # 库和资源，运行期间原生 Agent 的 cwd 与私有账号根保持一致。
            for source in root.iterdir():
                if (
                    source.name.startswith(".")
                    or source.name in writable
                    or source.name == "debug"
                ):
                    continue
                new = staging / source.name
                if source.is_file() and (
                    source.name == "M9A" or source.suffix == ".dylib"
                ):
                    try:
                        os.link(source, new)
                    except OSError:
                        shutil.copy2(source, new)
                else:
                    new.symlink_to(source, target_is_directory=source.is_dir())
                target = state / source.name
                if target.exists() or target.is_symlink():
                    raise ValueError(f"M9A 账号工作目录已有同名文件：{source.name}")
                # 先记账再创建链接，即使在两步间退出也不会遗留上版程序或库。
                (mounts / source.name).touch()
                new.replace(target)

            private_config = state / "config"
            option_file = private_config / "maa_option.json"
            options = _read(option_file) if option_file.is_file() else {}
            for name, contents in (
                ("maa_pi_config.json", config),
                ("maa_option.json", {**options, "logging": True}),
            ):
                private = staging / name
                private.write_text(
                    json.dumps(contents, ensure_ascii=False), encoding="utf-8"
                )
                private.replace(private_config / name)
            debug = state / "debug"
            if debug.exists() or debug.is_symlink():
                debug.rename(staging / ".previous-debug")
            try:
                yield state
            finally:
                if debug.exists() or debug.is_symlink():
                    debug.rename(staging / ".current-debug")
        finally:
            _remove_staging(state, staging)


def _log_order(path: Path) -> tuple[int, int, str]:
    # 日期备份按名称从旧到新；数字轮转里 .10 比 .2 旧。当前日志最后处理。
    if path.name == "maafw.log":
        return (2, 0, "")
    number = re.fullmatch(r"maafw\.log\.(\d+)(?:\.gz)?", path.name)
    if number:
        return (1, -int(number[1]), "")
    return (0, 0, path.name)


def _outcome(run: Path, entries: list[str], diagnostic: str = "") -> None:
    debug = run / "debug"
    files = sorted(debug.glob("maafw*.log*"), key=_log_order)
    outcomes: list[str] = []
    done: dict[int, str] = {}
    started: set[int] = set()
    for logfile in files:
        if not logfile.is_file():
            continue
        reader = gzip.open if logfile.suffix == ".gz" else open
        with reader(logfile, "rt", encoding="utf-8", errors="replace") as lines:
            for line in lines:
                if "[msg=Tasker.Task." not in line or not (
                    match := _event.search(line)
                ):
                    if "[ERR]" in line:
                        diagnostic = _diagnostic(line) or diagnostic
                    continue
                details = json.loads(match[2])
                task_id = details.get("task_id")
                if match[1] == "Starting":
                    if task_id is not None:
                        started.add(task_id)
                    continue
                entry = details["entry"]
                # Older runtimes omit reason; newer ones can report Succeeded on cancellation.
                reason = details.get("reason", "completed")
                if match[1] != "Succeeded" or reason != "completed":
                    raise RuntimeError(
                        f"M9A 任务未完成：{entry}（{details.get('reason') or match[1]}）"
                    )
                if task_id is not None:
                    if task_id in done:
                        if done[task_id] != entry:
                            raise RuntimeError(
                                f"M9A 同一任务编号返回了不同入口：{task_id}"
                            )
                        continue
                    done[task_id] = entry
                outcomes.append(entry)
    if started - done.keys():
        raise RuntimeError("M9A 有已开始但未收到完成回执的任务。")
    if outcomes != entries:
        detail = "；" + diagnostic if diagnostic else ""
        raise RuntimeError(
            f"M9A 未确认全部任务成功：{outcomes or '没有本次任务完成记录'}{detail}"
        )


async def execute(
    root: Path, selection: str, dry_run: bool, timeout: float, *, state: Path
) -> str:
    project, config, entries = await asyncio.to_thread(_interface, root)
    saved = config["task"]
    if selection == "@saved":
        config["task"] = [task for task in saved if task.get("enabled", True)]
    else:
        if selection not in entries:
            raise ValueError("所选任务不适用于当前 M9A 资源或 PlayCover。")
        selected = next(
            (task for task in saved if task["name"] == selection),
            {"name": selection, "option": []},
        )
        config["task"] = [{**selected, "enabled": True}]
    names = [task["name"] for task in config["task"]]
    if not names or any(name not in entries for name in names):
        raise ValueError("M9A 配置没有可运行的任务，或包含不适用于 PlayCover 的任务。")
    program = root / "M9A"
    if not program.is_file() or not os.access(program, os.X_OK):
        raise ValueError("M9A 程序不存在或无法执行。")
    check_agent_paths(root, project)
    summary = "、".join(names)
    if dry_run:
        return f"M9A 配置校验通过：{summary}"
    stack = ExitStack()
    try:
        # 先把退出回调登记在线程使用的 ExitStack 中，取消也能关掉已获得的锁。
        run = await run_workspace_io(
            stack.enter_context,
            _workspace(root, state, config, project.get("version", "")),
        )
        env = await run_workspace_io(stack.enter_context, agent_environment())
        stdout = stderr = ""
        try:
            result = await ProcessRunner.run_process(
                run / "M9A",
                "-d",
                cwd=run,
                timeout=timeout,
                kill_tree_on_cancel=True,
                env={
                    **env,
                    "MAAFW_BINARY_PATH": str(run),
                    "PYTHONDONTWRITEBYTECODE": "1",
                },
            )
            stdout, stderr = result.stdout, result.stderr
            diagnostic = _diagnostic(stderr[-32768:] + "\n" + stdout[-32768:])
            if result.returncode:
                detail = "：" + diagnostic if diagnostic else ""
                raise RuntimeError(f"M9A 退出码 {result.returncode}{detail}")
            await run_workspace_io(
                _outcome, run, [entries[name] for name in names], diagnostic
            )
        except (OSError, ValueError, RuntimeError, EOFError) as error:
            message = (
                "M9A 超过运行时限"
                if isinstance(error, TimeoutError)
                else str(error).rstrip("。")
            )
            try:
                report = await run_workspace_io(
                    save_failure, state, run / "debug", stdout, stderr
                )
            except OSError:
                raise RuntimeError(f"{message}；无法保存本次运行日志。") from error
            raise RuntimeError(f"{message}；本次运行日志：{report}") from error
    finally:
        await run_workspace_io(stack.close)
    return f"M9A 已完成：{summary}"
