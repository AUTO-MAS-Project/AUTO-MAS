"""使用 MaaEnd/MXU 的命令行和本轮 MaaFramework 终态运行 PlayCover 实例。"""

import asyncio
import gzip
import ipaddress
import json
import os
import re
import tempfile
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

import psutil
from auto_mas_core.host.utils_common_process_runner import ProcessRunner

from .agents import agent_environment, check_agent_paths
from .runtime_io import run_workspace_io, save_failure

_MXU_DATA = Path("Library/Application Support/MXU")
_CONFIG = Path("config/mxu-MaaEnd.json")
_JSON_STRING = r'("(?:\\.|[^"\\])*")'
_COMMENTS = re.compile(_JSON_STRING + r"|//[^\r\n]*|/\*[\s\S]*?\*/")
_TRAILING_COMMA = re.compile(_JSON_STRING + r"|,(?=\s*[}\]])")
_EVENT = re.compile(r"\[msg=Tasker\.Task\.(\w+)\] \[details=(\{.*\})\]")
_PRETASK = re.compile(r"\[MAA\] 预任务执行完成, 退出码: (-?\d+)$")


def _read_pi(path: Path) -> dict:
    text = path.read_text(encoding="utf-8-sig")
    # MXU accepts comments and trailing commas in PI documents. Preserve quoted text.
    text = _COMMENTS.sub(lambda match: match[1] or " ", text)
    return json.loads(_TRAILING_COMMA.sub(lambda match: match[1] or "", text))


def saved_config_path() -> Path:
    return Path.home() / _MXU_DATA / _CONFIG


def _saved() -> dict:
    path = saved_config_path()
    if not path.is_file():
        raise ValueError("请先在 MaaEnd 中保存一个 PlayCover 实例。")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _optional_map(record: dict, key: str) -> dict:
    value = record.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"MaaEnd 配置字段 {key} 应为对象，请重新保存配置。")
    return value


def choices(root: Path, *, include_saved: bool = False) -> list[str]:
    if not (root / "MaaEnd").is_file():
        raise ValueError("MaaEnd 运行目录中缺少 MaaEnd 程序。")
    config = _saved()
    candidates = (["@saved"] if include_saved else []) + [
        row["name"]
        for row in config.get("instances") or []
        if row.get("controllerName") == "PlayCover"
    ]
    valid = []
    for name in dict.fromkeys(candidates):
        try:
            _selection(config, name)
        except ValueError:
            continue
        valid.append(name)
    if not valid:
        raise ValueError(
            "请在 MaaEnd 中保存一个名称唯一、已配置本机地址和端口的 PlayCover 实例。"
        )
    return valid


def _selection(config: dict, name: str) -> dict:
    instances = config.get("instances") or []
    if name == "@saved":
        default = _optional_map(config, "settings").get(
            "autoStartInstanceId"
        ) or config.get("lastActiveInstanceId")
        matches = [row for row in instances if default and row["id"] == default]
    else:
        matches = [row for row in instances if row["name"] == name]
    if len(matches) != 1 or matches[0].get("controllerName") != "PlayCover":
        raise ValueError(
            "目标实例不存在、重名或未使用 PlayCover，请选择明确的 PlayCover 实例。"
        )
    instance = matches[0]
    device = _optional_map(instance, "savedDevice").get("playcoverAddress")
    if not isinstance(device, str):
        raise ValueError("请在 MaaEnd 实例中保存本机 PlayCover 的地址和端口。")
    try:
        address = urlsplit("//" + device)
        host = address.hostname or ""
        local = address.port and (
            host == "localhost" or ipaddress.ip_address(host).is_loopback
        )
    except ValueError:
        raise ValueError(
            "请在 MaaEnd 实例中保存本机 PlayCover 的地址和端口。"
        ) from None
    if (
        not local
        or address.username
        or address.path
        or address.query
        or address.fragment
    ):
        raise ValueError("请在 MaaEnd 实例中保存本机 PlayCover 的地址和端口。")
    return instance


def _tasks(root: Path, instance: dict) -> list[tuple[str, str]]:
    project = _read_pi(root / "interface.json")
    if project.get("name") != "MaaEnd" or not any(
        row["name"] == "PlayCover" and row.get("type") == "PlayCover"
        for row in project["controller"]
    ):
        raise ValueError("所选项目没有 MaaEnd PlayCover 控制器。")
    resource = instance.get("resourceName")
    if not any(row["name"] == resource for row in project["resource"]):
        raise ValueError(f"MaaEnd 项目中找不到实例使用的资源：{resource}")
    check_agent_paths(root, project)
    definitions = {}
    translation_file = _optional_map(project, "languages").get("zh_cn")
    labels = _read_pi(root / translation_file) if translation_file else {}
    for doc in [
        project,
        *(_read_pi(root / rel) for rel in (project.get("import") or [])),
    ]:
        for task in doc.get("task") or []:
            definitions[task["name"]] = task
        pretasks = doc.get("pretask") or []
        for item in [pretasks] if isinstance(pretasks, dict) else pretasks:
            definitions["__MXU_PRETASK__" + (item.get("name") or item["exec"])] = item
    entries = []
    for row in instance.get("tasks") or []:
        # MXU 加载配置后按 enabled 启动；将本轮副本同步到 PlayCover 的勾选状态。
        row["enabled"] = _optional_map(row, "enabledByController").get(
            "PlayCover", row["enabled"]
        )
        if not row["enabled"]:
            continue
        name = row["taskName"]
        if name == "__MXU_PRETASK__LaunchGamePlayCover":
            # 原生预任务以自己的 HOME 查找游戏。在私有配置内展开真实路径，
            # 让默认安装位置和 ~/ 路径继续指向用户原先选择的应用。
            options = row["optionValues"] = _optional_map(row, "optionValues")
            option = options["LaunchGamePlayCoverAppPath"] = _optional_map(
                options, "LaunchGamePlayCoverAppPath"
            )
            option.setdefault("type", "input")
            values = option["values"] = _optional_map(option, "values")
            game_path = (values.get("Path") or "").strip() or (
                "~/Library/Containers/io.playcover.PlayCover/Applications/com.hypergryph.endfield.app"
            )
            bundle = (root / Path(game_path).expanduser()).resolve()
            if bundle.suffix.lower() != ".app" or not (bundle / "Info.plist").is_file():
                raise ValueError("MaaEnd 游戏启动预任务中找不到 PlayCover 终末地应用。")
            # 受支持的地区版由当前发行包的启动预任务自行判断。
            values["Path"] = str(bundle)
        task = definitions.get(name)
        if task is None and name in {
            "__MXU_SLEEP__",
            "__MXU_WAITUNTIL__",
            "__MXU_LAUNCH__",
            "__MXU_WEBHOOK__",
            "__MXU_NOTIFY__",
            "__MXU_KILLPROC__",
            "__MXU_POWER__",
        }:
            task = {"entry": name.strip("_")}
        if (
            task is None
            or (task.get("controller") and "PlayCover" not in task["controller"])
            or (task.get("resource") and resource not in task["resource"])
        ):
            raise ValueError(f"MaaEnd 当前 PlayCover 资源无法执行任务：{name}")
        label = task.get("label") or name
        if isinstance(label, str) and label.startswith("$"):
            label = labels.get(label[1:], name)
        # MXU 在连接前单独执行预任务，其回执来自 MXU 日志。
        entry = name if name.startswith("__MXU_PRETASK__") else task["entry"]
        entries.append((row.get("customName") or label or name, entry))
    if not entries:
        raise ValueError("该 PlayCover 实例没有勾选可执行的任务。")
    return entries


def _confirmed(debug: Path, tasks: list[tuple[str, str]]) -> str:
    # 当前 MXU 与它的 Agent 都可能记录同一回调，按 task_id 去重。
    # 日志属于这次独占的临时资料目录，即使 PID 被系统复用也不会引用旧任务。
    done: dict[int, str] = {}
    started = set()
    for path in sorted(debug.glob("maafw*.log*")):
        reader = gzip.open if path.suffix == ".gz" else open
        with reader(path, "rt", encoding="utf-8", errors="replace") as lines:
            for line in lines:
                if "[msg=Tasker.Task." not in line or not (
                    match := _EVENT.search(line)
                ):
                    continue
                details = json.loads(match[2])
                if match[1] == "Starting":
                    started.add(details["task_id"])
                    continue
                entry = details["entry"]
                if match[1] != "Succeeded" or details.get("reason") != "completed":
                    raise ValueError(
                        f"MaaEnd 任务未完成：{entry}（{details.get('reason') or match[1]}）"
                    )
                done[details["task_id"]] = entry
    if started - done.keys():
        raise ValueError("MaaEnd 有已开始但未收到完成回执的任务。")
    expected = Counter(
        entry for _, entry in tasks if not entry.startswith("__MXU_PRETASK__")
    )
    pending = expected - Counter(done.values())
    if pending:
        raise ValueError("MaaEnd 缺少任务完成回执：" + "、".join(pending.elements()))
    if Counter(done.values()) != expected:
        raise ValueError("MaaEnd 完成记录与所选任务不一致。")
    pretask_count = len(tasks) - expected.total()
    if pretask_count:
        codes = []
        for path in debug.glob("????-??-??-*.log"):
            with path.open(encoding="utf-8", errors="replace") as lines:
                codes.extend(
                    int(match[1]) for line in lines if (match := _PRETASK.search(line))
                )
        if codes != [0] * pretask_count:
            raise ValueError("MaaEnd 预任务未全部返回成功回执。")
    return f"MaaEnd 已完成 {len(tasks)} 项：" + "、".join(name for name, _ in tasks)


async def execute(
    root: Path, selection: str, dry_run: bool, timeout: float, *, state: Path
) -> str:
    program = root / "MaaEnd"
    if not program.is_file() or not os.access(program, os.X_OK):
        raise ValueError("MaaEnd 程序不存在或不可执行。")
    config = _saved()
    instance = _selection(config, selection)
    tasks = await asyncio.to_thread(_tasks, root, instance)
    if dry_run:
        return f"MaaEnd · {instance['name']} · 已校验 {len(tasks)} 项：" + "、".join(
            name for name, _ in tasks
        )
    if any(proc.info["name"] == "MaaEnd" for proc in psutil.process_iter(["name"])):
        raise RuntimeError("MaaEnd 正在运行，请先结束当前 MaaEnd 会话。")
    # MXU 的 CLI 依赖当前活动页的设备参数，且实例名称找不到时会回退。
    # 每次给子进程独立的用户目录：保留任务选项，仅提供选中的实例并关闭额外定时触发。
    with (
        tempfile.TemporaryDirectory(prefix="automas-maaend-") as profile,
        agent_environment() as env,
    ):
        data = Path(profile) / _MXU_DATA
        path = data / _CONFIG
        path.parent.mkdir(parents=True)
        config["instances"] = [{**instance, "schedulePolicies": []}]
        config["lastActiveInstanceId"] = instance["id"]
        config["recentlyClosed"] = []
        config["presetInitialized"] = True
        settings = config["settings"] = _optional_map(config, "settings")
        settings.update(
            autoStartInstanceId=instance["id"],
            autoRunOnLaunch=False,
            scheduledUpdateCheckEnabled=False,
            webServerEnabled=False,
        )
        path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        # 成功判据依赖 MaaFramework 回执。日志开关仅对本轮私有目录生效。
        path.with_name("maa_option.json").write_text(
            '{"logging":true}', encoding="utf-8"
        )
        debug = data / "debug"
        result = None
        try:
            result = await ProcessRunner.run_process(
                program,
                "--autostart",
                "--instance",
                instance["name"],
                "--quit-after-run",
                cwd=root,
                timeout=timeout,
                kill_tree_on_cancel=True,
                env={**env, "HOME": profile},
            )
            if result.returncode:
                raise RuntimeError(
                    f"MaaEnd 退出码 {result.returncode}，本次任务未完成。"
                )
            return await run_workspace_io(_confirmed, debug, tasks)
        except (OSError, RuntimeError, ValueError) as exc:
            reason = (
                "MaaEnd 超过运行时限。" if isinstance(exc, TimeoutError) else str(exc)
            )
            try:
                log = await run_workspace_io(
                    save_failure,
                    state,
                    debug,
                    result.stdout if result else "",
                    result.stderr if result else "",
                )
                detail = f"本地诊断日志：{log}"
            except OSError as error:
                detail = f"无法保存本地诊断日志：{error}"
            error_type = ValueError if isinstance(exc, ValueError) else RuntimeError
            raise error_type(f"{reason} {detail}") from exc
