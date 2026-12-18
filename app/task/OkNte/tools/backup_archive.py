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
#   You should have received a copy of the GNU Affero General Public
#   License along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

"""OK-NTE 配置备份归档：MAS 账号配置 / 脚本原生配置，两类独立快照。

备份时机（MAS「动手前」，此时 ok-nte 尚未被触碰）：

- 任务 / 配置会话启动（manager ``prepare``）：``native`` 归档脚本原生配置
  当前状态（Folder 整目录 / File 单文件）——原生配置物理上跨账号共享，
  只在任务级归档一次；``set_oknte`` 里按账号/重试归档会把上一轮下发的
  MAS 配置误当原生内容挤进保留池；
- 运行 / 配置会话下发前（AutoProxy / ScriptConfig 的 ``set_oknte``）：
  ``mas`` 归档 MAS 账号 ConfigFile（下发源，运行回写与会话保存会覆盖它，
  按账号各归各的）；
- 编辑界面进入 / 退出（前端 ensure）：进入时归档 ``native``（MAS 触碰前
  原始态）、退出时归档 ``mas``（编辑会话包络的 MAS 侧终态）。

时间戳快照、指纹去重、保留清理与整目录恢复的通用逻辑由公共模块
``app.utils.common.config.archive`` 提供（默认每池保留 10 份），本模块只保留
ok-nte 特有的文件集收集（Folder/File 双模式）、恢复语义（恢复前强制
归档当前）与归档目录布局。
"""

import json
import shutil
from contextlib import suppress
from pathlib import Path
from typing import Any

from app.utils import get_logger
from app.utils import io as _utils_io
from app.utils.common.config import archive as _utils_config_archive

from ..config_schema import (
    _FALLBACK_LABELS,
    CONFIG_DISPLAY_NAMES,
    DAILY_ROUTINE_CONFIGS_FILE,
    DAILY_ROUTINE_ITEMS,
    DAILY_ROUTINE_TASK_FILE,
    ensure_oknte_daily_routine_configs,
)

logger = get_logger("OK-NTE 配置备份")

_SUMMARY_ROW_LIMIT = 8
"""单文件摘要展示的最大字段行数"""

_SUMMARY_VALUE_LIMIT = 50
"""摘要字段值的最大字符数（超出截断）"""


def backup_root(script_id: str) -> Path:
    """某脚本的备份归档根目录（MAS 账号池用）：``data/{script_id}/OkNteBackups``。"""

    return Path.cwd() / "data" / script_id / "OkNteBackups"


def project_backup_root() -> Path:
    """ok-nte 备份的项目级根目录：``data/OkNteBackups``。

    native（脚本原生配置）池挂在这里而不是脚本目录下——物理配置跨脚本共享、
    不随脚本删除（mas 账号池仍按脚本，见 :func:`mas_backup_root`）。
    """

    return Path.cwd() / "data" / "OkNteBackups"


def mas_backup_root(script_id: str, user_id: str) -> Path:
    """MAS 账号配置的归档目录：``data/{script_id}/OkNteBackups/mas/{user_id}``。"""

    return backup_root(script_id) / "mas" / user_id


def native_backup_root(config_path: str | Path) -> Path:
    """ok-nte 原生配置的项目级归档目录：``data/OkNteBackups/native/{key}``。

    ``key`` 是物理配置根的指纹（:func:`config_root_key`）——同一份物理配置
    无论被哪个脚本引用都归同一个池；跨脚本共享、不随脚本删除。
    """

    return (
        project_backup_root()
        / "native"
        / _utils_config_archive.config_root_key(config_path)
    )


def mas_config_dir(script_id: str, user_id: str) -> Path:
    """MAS 账号配置目录：``data/{script_id}/{user_id}/ConfigFile``。"""

    return Path.cwd() / "data" / script_id / user_id / "ConfigFile"


def quick_config_dir(script_id: str, user_id: str) -> Path:
    return mas_config_dir(script_id, user_id).with_name("QuickConfig")


_UNSET: Any = object()


def ensure_quick_config_dir(
    script_id: str,
    user_id: str,
    script_config,
    *,
    native_config_dir: Path | None = _UNSET,
) -> Path:
    """仅首次从旧账号配置或来源初始化面板；后续切来源不覆盖已保存值。

    ``native_config_dir`` 默认未指定（交互面板调用），会按 ``ConfigPath`` 读取原生目录；
    运行时传入 ``Path`` 或显式 ``None``（例如已提交空/无原生快照）时严格遵循入参，绝不回退到可能已被其他账号改写的 ``live``。
    """

    target = quick_config_dir(script_id, user_id)
    if not target.exists() or not any(target.iterdir()):
        from_native = False
        source: Path | None = mas_config_dir(script_id, user_id)
        if not source.is_dir() or not any(source.iterdir()):
            source = mas_config_dir(script_id, "Default")
        if not source.is_dir() or not any(source.iterdir()):
            from_native = True
            if native_config_dir is _UNSET:
                raw_path = str(script_config.Script.ConfigPath or "").strip()
                if not raw_path:
                    raise ValueError("请先设置 OK-NTE 配置路径")
                source = Path(raw_path)
            else:
                source = native_config_dir
        if source is not None and source.is_file():
            raw_cfg = str(script_config.Script.ConfigPath or "").strip()
            target_name = (
                Path(raw_cfg).name
                if script_config.Script.ConfigPathMode == "File" and raw_cfg
                else source.name
            )
            _utils_io.atomic_write(target / target_name, source.read_bytes())
        elif source is not None and source.is_dir():
            if from_native:
                from .native_config import copy_safe_native_config_dir

                copy_safe_native_config_dir(source, target, script_id=script_id)
            else:
                _utils_io.swap_in_dir(source, target)
        else:
            raise FileNotFoundError("请先在 OK-NTE 中保存设置")
    if script_config.Script.ConfigPathMode == "Folder":
        from .native_config import get_snapshot_safe_names

        native_dir: Path | None
        if native_config_dir is _UNSET:
            raw_path = str(script_config.Script.ConfigPath or "").strip()
            native_dir = Path(raw_path) if raw_path else None
        else:
            native_dir = native_config_dir
        allowed_names = (
            get_snapshot_safe_names(native_dir, script_id=script_id)
            if native_dir is not None
            else None
        )
        ensure_oknte_daily_routine_configs(
            target,
            native_config_dir=native_dir,
            allowed_native_names=allowed_names,
        )
    return target


def collect_config_files(config_path: Path, mode: str) -> dict[str, Path] | None:
    """收集当前原生配置文件集；配置不存在（或目录为空）返回 ``None``。

    ``mode`` 为 ``Folder`` 时整目录收集，``File`` 时单文件（相对键为文件名），
    与 ``Script.ConfigPathMode`` 的两种取值对应。
    """

    config_path = Path(config_path)
    if not config_path.name:  # 空配置路径解析为 '.'，绝不整树归档当前目录
        return None
    if mode == "File":
        if not config_path.is_file():
            return None
        return {config_path.name: config_path}
    if not config_path.is_dir() or not any(config_path.iterdir()):
        return None
    return _utils_config_archive.dir_files(config_path)


# ══════════════════ MAS 账号配置 ══════════════════


def collect_mas_files(mas_dir: str | Path) -> dict[str, Path]:
    """收集 MAS 账号配置：ConfigFile 整目录 + 覆写常规配置面板目录（相对键 → 路径）。

    覆写常规配置面板与 ConfigFile 同级分离存放（``<user>/QuickConfig``），是 MAS
    用户配置的一半，恢复时要一并写回，故按 ``QuickConfig/<name>`` 前缀并入
    同一份归档。两者都为空时返回空 dict（无可归档内容）。
    """

    mas_dir = Path(mas_dir)
    files = _utils_config_archive.dir_files(mas_dir) if mas_dir.is_dir() else {}
    quick_dir = mas_dir.with_name("QuickConfig")
    if quick_dir.is_dir():
        files.update(
            {
                f"QuickConfig/{name}": path
                for name, path in _utils_config_archive.dir_files(quick_dir).items()
            }
        )
    return files


def archive_mas_backup(
    script_id: str,
    user_id: str,
    mas_dir: Path,
    force: bool = False,
) -> Path | None:
    """归档 MAS 账号 ConfigFile 整份（指纹去重，无变化跳过）。

    目录不存在或为空时无可恢复内容，返回 ``None``；``force=True`` 恢复前
    存底（不清理历史条目；内容与最新份一致时同样跳过——当前配置已存放在
    该份备份中，误恢复可从它找回）。
    """

    files = collect_mas_files(mas_dir)
    if not files:
        return None
    dest = _utils_config_archive.archive_files(
        files, mas_backup_root(script_id, user_id), force=force
    )
    if dest is None:
        logger.info("账号 MAS 配置无变化，跳过归档")
        return None
    logger.info(f"账号 {user_id} 的 MAS 配置已归档: {dest.name}")
    return dest


def list_mas_backups(script_id: str, user_id: str) -> list[str]:
    """MAS 账号配置全部归档时间戳（倒序，最新在前）。"""

    return _utils_config_archive.list_times(mas_backup_root(script_id, user_id))


def get_mas_backup_dir(script_id: str, user_id: str, ts: str) -> Path | None:
    """取指定时间戳的 MAS 账号归档目录；不存在返回 None。"""

    return _utils_config_archive.get_backup_dir(mas_backup_root(script_id, user_id), ts)


def restore_mas_backup(script_id: str, user_id: str, ts: str, mas_dir: Path) -> None:
    """把归档恢复到 MAS 账号 ConfigFile（恢复前自动归档当前，误恢复可找回）。"""

    mas_dir = Path(mas_dir)
    archive_mas_backup(script_id, user_id, mas_dir, force=True)
    _utils_config_archive.restore_dir(mas_backup_root(script_id, user_id), ts, mas_dir)
    restored_quick = mas_dir / "QuickConfig"
    quick_dir = quick_config_dir(script_id, user_id)
    if restored_quick.is_dir():
        _utils_io.swap_in_dir(restored_quick, quick_dir)
        shutil.rmtree(restored_quick)
    else:
        # 旧备份没有分开的面板目录，以旧配置恢复面板，避免残留较新的覆盖值。
        _utils_io.swap_in_dir(mas_dir, quick_dir)
    logger.info(f"账号 {user_id} 的 MAS 配置已恢复备份 {ts}")


# ══════════════════ 脚本原生配置 ══════════════════


def archive_native_backup(
    config_path: Path,
    mode: str,
    force: bool = False,
) -> Path | None:
    """归档 ok-nte 原生配置当前状态（Folder 整目录 / File 单文件）。

    归档落到该项目级池（按物理配置根指纹分桶），与脚本实例解耦。
    """

    files = collect_config_files(config_path, mode)
    if not files:
        return None
    dest = _utils_config_archive.archive_files(
        files, native_backup_root(config_path), force=force
    )
    if dest is None:
        logger.info("ok-nte 原生配置无变化，跳过归档")
        return None
    logger.info(f"ok-nte 原生配置已归档: {dest.name} ({len(files)} 个文件)")
    return dest


def list_native_backups(config_path: str | Path) -> list[str]:
    """ok-nte 原生配置全部归档时间戳（倒序，最新在前）。"""

    return _utils_config_archive.list_times(native_backup_root(config_path))


def get_native_backup_dir(config_path: str | Path, ts: str) -> Path | None:
    """取指定时间戳的原生配置归档目录；不存在返回 None。"""

    return _utils_config_archive.get_backup_dir(native_backup_root(config_path), ts)


def restore_native_backup(config_path: Path, ts: str, mode: str) -> None:
    """把归档恢复到 ok-nte 原生配置位置（恢复前自动归档当前，误恢复可找回）。

    Folder 模式整目录替换；File 模式把备份内文件写回原文件名。
    """

    backup_dir = get_native_backup_dir(config_path, ts)
    if backup_dir is None:
        raise ValueError(f"备份不存在: {ts}")
    config_path = Path(config_path)
    # 恢复前强制归档当前——「恢复前的配置」在列表里有明确的时间戳条目
    archive_native_backup(config_path, mode, force=True)
    if mode == "File":
        files = _utils_config_archive.dir_files(backup_dir)
        if not files:
            raise ValueError(f"备份内容为空: {ts}")
        src = files.get(config_path.name) or next(iter(files.values()))
        config_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, config_path)
        logger.info(f"ok-nte 原生配置文件已恢复备份 {ts}")
        return
    _utils_config_archive.restore_dir(native_backup_root(config_path), ts, config_path)
    logger.info(f"ok-nte 原生配置已恢复备份 {ts}")


def archive_mas_runtime_backup(script_id: str, user_id: str) -> None:
    """运行 / 配置会话下发前归档 MAS 账号 ConfigFile（下发源）。

    运行回写与会话保存会覆盖它，下发前存底；指纹去重，失败只记日志，
    绝不中止随后的运行或会话（归档是现场保护，不是前置条件）。
    native 池与此处无关：原生配置跨账号共享，由 manager ``prepare`` 在
    任务级一次性归档（见 :func:`archive_native_backup`）。
    """

    with suppress(Exception):
        archive_mas_backup(script_id, user_id, mas_config_dir(script_id, user_id))


# ══════════════════ 备份预览摘要 ══════════════════


def _translate_key(key: str, labels: dict[str, str]) -> str:
    """字段键翻译：ok-nte 安装目录翻译 > 兜底标签 > 原始键。"""

    return labels.get(key) or _FALLBACK_LABELS.get(key, key)


def _summary_value(value) -> str:
    """摘要标量值转展示文本（布尔转是否、超长截断）。"""

    if isinstance(value, bool):
        return "是" if value else "否"
    text = str(value)
    if len(text) > _SUMMARY_VALUE_LIMIT:
        return text[: _SUMMARY_VALUE_LIMIT - 1] + "…"
    return text


def _file_summary_rows(name: str, data: dict, labels: dict[str, str]) -> list[dict]:
    """单个 JSON 配置文件的摘要行（顶层标量字段，Routine Items 特殊展开）。"""

    rows: list[dict] = []

    if name == DAILY_ROUTINE_CONFIGS_FILE:
        # 子任务配置顶层是「任务 id → 子对象」结构，无顶层标量——按任务
        # 展开一层，行键带任务名前缀（如「异象界域·目标消耗体力」）
        label_by_id = {item["id"]: item["label"] for item in DAILY_ROUTINE_ITEMS}
        for task_id, sub in data.items():
            if task_id.startswith("_") or not isinstance(sub, dict):
                continue
            prefix = label_by_id.get(task_id, task_id)
            for key, value in sub.items():
                if key.startswith("_") or isinstance(value, (dict, list)):
                    continue
                rows.append(
                    {
                        "key": f"{prefix}·{_translate_key(key, labels)}",
                        "value": _summary_value(value),
                    }
                )
                if len(rows) >= _SUMMARY_ROW_LIMIT:
                    return rows
        return rows

    for key, value in data.items():
        if key.startswith("_"):  # ok-nte 框架内部字段（_enabled 等）
            continue
        if name == DAILY_ROUTINE_TASK_FILE and key == "Routine Items":
            enabled_ids = {
                item.get("id")
                for item in (value or [])
                if isinstance(item, dict) and item.get("enabled")
            }
            enabled_names = [
                item["label"]
                for item in DAILY_ROUTINE_ITEMS
                if item["id"] in enabled_ids
            ]
            rows.append(
                {"key": "已启用任务", "value": "、".join(enabled_names) or "无"}
            )
            continue
        if isinstance(value, (dict, list)):
            continue  # 子对象/列表不展开，预览保持轻量
        rows.append(
            {"key": _translate_key(key, labels), "value": _summary_value(value)}
        )
        if len(rows) >= _SUMMARY_ROW_LIMIT:
            break
    return rows


def build_backup_file_summary(
    backup_dir: Path,
    option_labels: dict[str, str],
) -> list[dict]:
    """备份目录内 JSON 配置文件的摘要列表（预览用，纯读）。

    每个文件一条 ``{name, label, summary}``：label 用 ok-nte 配置显示名
    （未知文件回退文件名），summary 取顶层标量字段。非 JSON 文件不展示
    （恢复时仍会随备份完整写回）。
    """

    if (backup_dir / "QuickConfig").is_dir():
        backup_dir = backup_dir / "QuickConfig"
    files: list[dict] = []
    for rel in sorted(_utils_config_archive.dir_files(backup_dir)):
        if "/" in rel or not rel.lower().endswith(".json"):
            continue
        try:
            data = json.loads(
                (backup_dir / rel).read_text(encoding="utf-8").removeprefix("\ufeff")
            )
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        rows = _file_summary_rows(rel, data, option_labels)
        if not rows:  # 无可展示字段（如纯嵌套结构）的文件不进预览
            continue
        files.append(
            {
                "name": rel,
                "label": CONFIG_DISPLAY_NAMES.get(rel, rel),
                "summary": rows,
            }
        )
    return files
