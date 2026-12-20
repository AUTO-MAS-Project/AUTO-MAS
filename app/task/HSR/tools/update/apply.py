"""就地更新的事务应用与回滚。

**为什么不复制备份**：更新包解压后 400–570MB，复制一份做备份既占盘又把
「提交窗口」拉长到几百 MB 的 IO。改成把 stage 目录放在安装目录内（同卷），
备份和就位都用改名完成——改名只动元数据，提交窗口缩到几百次原子操作。

**为什么 journal 只写一次**：回滚规则完全由 backup 目录的现状决定，不需要
知道崩在第几个文件——

* ``replace`` 条目：``backup/<rel>`` 存在就把它移回去。崩在改名前（backup 无
  此项）、崩在两次改名之间（install 缺、backup 有）、崩在改名后（install 是
  新的、backup 有旧的），这一条规则三种情况都正确。
* ``create`` 条目：原本就没有该文件，``install/<rel>`` 存在就删掉；崩在创建前
  时删除是空操作。

所以计划写一次即可，逐文件刷盘反而会拖慢提交。

**从不删除包外的文件**：与 M7A、SRA 自己的更新器行为一致。用户放在
``tasks/currency_wars/strategies/`` 下的自定义策略因此得以保留（同名的上游
模板会被覆盖，这一点与上游一致）。
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import zipfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.utils import get_logger, update_files
from app.utils.common.process.runner import run_process_sync

from ...task_mapping import engine_label
from .discover import HSRUpdateError
from .engines import get_spec, read_installed_version

logger = get_logger("HSR 更新应用")

_WORK_DIRNAME = ".automas_update"
_JOURNAL_NAME = "journal.json"
_JOURNAL_SCHEMA = 1
_HASH_CHUNK = 256 * 1024

#: zip 展开上限，防炸弹包。M7A 全量包解压 565MB，留足余量。
_MAX_EXPANDED_BYTES = 8 * 1024**3
_MAX_ENTRIES = 100_000


@dataclass(frozen=True)
class ApplyResult:
    engine: str
    from_version: str | None
    to_version: str
    changed_files: int


class HSRUpdateApplyError(HSRUpdateError):
    """应用阶段失败。``rolled_back`` 为假表示目录可能处于中间状态。"""

    def __init__(self, message: str, *, rolled_back: bool) -> None:
        super().__init__(message)
        self.rolled_back = rolled_back


def work_dir(install_root: Path) -> Path:
    return install_root / _WORK_DIRNAME


def journal_path(install_root: Path) -> Path:
    return work_dir(install_root) / _JOURNAL_NAME


def apply_package(
    package: Path,
    install_root: Path,
    *,
    engine: str,
    from_version: str | None,
    to_version: str,
    seven_zip: Path | None,
    incremental: bool = False,
) -> ApplyResult:
    """解包并就地更新。抛 :class:`HSRUpdateApplyError` 时已尽力回滚。"""

    # 版本发现接受无 v 前缀的发布版本，安装标记统一带 v。
    expected_version = f"v{to_version.removeprefix('v')}"
    work = work_dir(install_root)
    stage = work / "stage"
    backup = work / "backup"

    # 上一轮崩在中途时，backup 里存着唯一一份旧文件。下面的 _reset_dir 会把它
    # 清掉，所以**必须**先回滚——否则「崩溃后用户点一次手动更新」就会永久丢掉
    # 那些文件。调用方各自记得先回滚是靠不住的（API 入口就没有），把它做成这里
    # 的前置不变量。回滚没做成就拒绝继续：宁可不更新，也不能把旧文件冲掉。
    # rollback() 对损坏或不认识的 journal 是返回 False 而不是抛，所以返回值也要查。
    if has_pending_journal(install_root):
        logger.warning(f"HSR 更新：{install_root} 存在未完成的更新，先回滚再继续")
        if not rollback(install_root):
            raise HSRUpdateError(
                f"{install_root} 有无法识别的未完成更新记录，为保住备份已拒绝继续；"
                f"请检查 {journal_path(install_root)}"
            )

    _reject_managed_links(install_root)
    _reject_managed_links(work)
    try:
        _reset_dir(stage)
        _reset_dir(backup)
    except OSError as exc:
        _cleanup(work)
        raise HSRUpdateError(f"准备更新工作目录失败：{exc}") from exc

    try:
        _extract(package, stage, seven_zip=seven_zip)
        spec = get_spec(engine)
        before: list[tuple[str, str]] = []
        after: list[tuple[str, str]] = []
        if incremental:
            if (
                engine != "M7A"
                or package.suffix.lower() != ".zip"
                or not from_version
                or read_installed_version(spec, install_root) != from_version
            ):
                raise HSRUpdateError("增量包与当前安装版本不匹配，请重新检查更新")
            source_root, before, after = _mirror_delta(
                stage, install_root, spec.executable
            )
        else:
            source_root = _strip_single_root(stage, spec.executable, engine=engine)
        if engine == "M7A":
            # M7A 的发布包必须有可识别的安装根。单层目录之外
            # 混入附加文件时，旧算法会把整个同名文件夹复制进安装目录。
            # 先拒绝不明确的布局，绝不执行深一层的误安装。
            if not incremental and not (source_root / spec.executable).is_file():
                raise HSRUpdateError(
                    "三月七更新包的安装根目录不明确（未找到顶层可执行文件），"
                    "已拒绝将嵌套目录写入现有安装位置"
                )
            # 完整 ZIP 应具备 CLI 与桌面入口。update.7z 为增量发布，
            # 不要求增量包列出完整安装所需的全部文件。
            if (
                not incremental
                and package.suffix.casefold() == ".zip"
                and not (source_root / "m7a.exe").is_file()
            ):
                raise HSRUpdateError(
                    "三月七完整 ZIP 缺少必要程序文件 m7a.exe，"
                    "已拒绝安装可能不完整的更新包"
                )
            # 预检来源包的版本标记，避免错误目录层级或缺失文件被当作成功。
            packaged_version = read_installed_version(spec, source_root)
            if packaged_version != expected_version:
                raise HSRUpdateError(
                    f"三月七更新包版本标记不匹配：期望 {to_version}，"
                    f"实际 {packaged_version or '缺失'}"
                )
        plan = before + _build_plan(source_root, install_root) + after
    except HSRUpdateError:
        _cleanup(work)
        raise
    except Exception as exc:  # noqa: BLE001 - 解包失败形态多，统一成可预期错误
        _cleanup(work)
        raise HSRUpdateError(f"解包失败：{exc}") from exc

    if not plan:
        if engine == "M7A":
            installed_version = read_installed_version(spec, install_root)
            if installed_version != expected_version:
                _cleanup(work)
                raise HSRUpdateError(
                    f"更新包未产生文件变更，但安装版本仍是 "
                    f"{installed_version or '未知'}（期望 {to_version}）"
                )
        _cleanup(work)
        return ApplyResult(engine, from_version, to_version, 0)

    journal = {
        "schema": _JOURNAL_SCHEMA,
        "engine": engine,
        "from_version": from_version,
        "to_version": to_version,
        "entries": [{"rel": rel, "action": action} for rel, action in plan],
    }
    try:
        _write_journal(install_root, journal)
    except OSError as exc:
        # 还没动安装目录，直接清掉 stage 走人，别把几百 MB 留在人家目录里。
        _cleanup(work)
        raise HSRUpdateError(f"写入更新记录失败：{exc}") from exc

    try:
        _commit(plan, source_root, install_root, backup)
        # 在删除备份前回读真实安装版本，失败可使用 journal 事务回滚。
        if engine == "M7A":
            installed_version = read_installed_version(spec, install_root)
            if installed_version != expected_version:
                raise RuntimeError(
                    f"版本校验失败：期望 {to_version}，"
                    f"安装目录实际 {installed_version or '未知'}"
                )
    except Exception as exc:  # noqa: BLE001 - 任何失败都要尝试回滚
        logger.opt(exception=True).error(
            f"HSR 更新：应用{engine_label(engine)}更新失败，开始回滚"
        )
        try:
            if not rollback(install_root):
                raise HSRUpdateError("安装回滚未完成")
        except Exception as rollback_exc:  # noqa: BLE001
            logger.opt(exception=True).error(f"HSR 更新：回滚同样失败：{rollback_exc}")
            raise HSRUpdateApplyError(
                f"更新失败且回滚未完成，{install_root} 可能处于中间状态："
                f"{exc}；回滚错误：{rollback_exc}",
                rolled_back=False,
            ) from exc
        raise HSRUpdateApplyError(
            f"更新失败，已回滚到原版本：{exc}", rolled_back=True
        ) from exc

    _cleanup(work)
    return ApplyResult(engine, from_version, to_version, len(plan))


def _is_link_or_reparse_if_exists(path: Path) -> bool:
    try:
        return update_files.is_link_or_reparse(path)
    except FileNotFoundError:
        return False


def _reject_managed_links(base: Path, rel_parts: tuple[str, ...] = ()) -> None:
    """拒绝受管根及其各级子组件上的符号链接、Windows Junction 与其他重解析点。"""
    if _is_link_or_reparse_if_exists(base):
        raise HSRUpdateError(f"受管路径包含链接或重解析点，拒绝继续：{base}")
    cursor = base
    for part in rel_parts:
        cursor = cursor / part
        try:
            if update_files.is_link_or_reparse(cursor):
                raise HSRUpdateError(f"受管路径包含链接或重解析点，拒绝继续：{cursor}")
        except FileNotFoundError:
            break


def _unlink_with_readonly(path: Path) -> None:
    native = update_files.native_path(path, force=True)
    try:
        os.unlink(native)
    except PermissionError:
        if os.name != "nt":
            raise
        info = update_files.lstat_path(native)
        if not (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY
            and info.st_nlink <= 1
        ):
            raise
        os.chmod(native, info.st_mode | stat.S_IWRITE)
        os.unlink(native)


def rollback(install_root: Path) -> bool:
    """按 journal 回滚。返回是否真的做了事（无 journal 时返回 ``False``）。"""

    journal_file = journal_path(install_root)
    work = work_dir(install_root)
    backup = work / "backup"
    try:
        for managed in (install_root, work, backup, journal_file):
            if _is_link_or_reparse_if_exists(managed):
                logger.warning(
                    "HSR 更新：回滚目录或 journal 是链接或重解析点，保留现场"
                )
                return False
        with open(
            update_files.native_path(journal_file, force=True), encoding="utf-8"
        ) as handle:
            journal = json.load(handle)
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return False
    if not isinstance(journal, dict) or journal.get("schema") != _JOURNAL_SCHEMA:
        logger.warning(f"HSR 更新：无法识别的 journal 版本，跳过回滚：{journal_file}")
        return False

    entries = journal.get("entries")
    if not isinstance(entries, list) or not 0 < len(entries) <= _MAX_ENTRIES:
        logger.warning("HSR 更新：恢复记录条目格式或数量无效，已保留现场")
        return False

    # 一次性核对整份事务记录，防止先移动正常文件，再遇到恶意路径或重解析点。
    checked: list[tuple[Path, Path, str]] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("action") not in (
            "create",
            "replace",
            "delete",
            "mkdir",
            "rmdir",
        ):
            return False
        rel = entry.get("rel")
        if not isinstance(rel, str) or not rel:
            return False
        parts = tuple(rel.split("/"))
        if (
            any(
                part in ("", ".", "..") or ":" in part or "\\" in part for part in parts
            )
            or rel.startswith("/")
            or rel.casefold() in seen
        ):
            logger.warning("HSR 更新：恢复记录含不安全路径，已保留现场")
            return False
        seen.add(rel.casefold())
        try:
            for base in (install_root, backup):
                _reject_managed_links(base, parts)
        except (HSRUpdateError, OSError):
            logger.warning("HSR 更新：恢复记录路径经过链接或重解析点，已保留现场")
            return False
        checked.append(
            (install_root.joinpath(*parts), backup.joinpath(*parts), entry["action"])
        )

    failures: list[str] = []
    # 按提交的逆序先恢复已移除的目录，再恢复文件，最后清理新增空目录。
    for target, saved, action in reversed(checked):
        rel = str(target.relative_to(install_root))
        try:
            saved_native = update_files.native_path(saved, force=True)
            target_native = update_files.native_path(target, force=True)
            if action == "mkdir":
                _remove_empty(target)
            elif action == "rmdir":
                target.mkdir(parents=True, exist_ok=True)
            elif os.path.lexists(saved_native):
                update_files.replace_file(saved, target, clear_readonly=True)
            elif action == "create" and os.path.lexists(target_native):
                _unlink_with_readonly(target)
        except OSError as exc:
            failures.append(f"{rel}: {exc}")

    if failures:
        preview = "；".join(failures[:5])
        raise HSRUpdateError(f"回滚未能完成（{len(failures)} 项失败）：{preview}")

    logger.info(f"HSR 更新：已回滚 {install_root} 的未完成更新")
    _cleanup(work)
    return True


def has_pending_journal(install_root: Path) -> bool:
    path = journal_path(install_root)
    try:
        info = update_files.lstat_path(path)
    except FileNotFoundError:
        return False
    return stat.S_ISREG(info.st_mode) or update_files.is_link_or_reparse(path)


# ── 内部实现 ──────────────────────────────────────────────────────────


def _commit(
    plan: list[tuple[str, str]],
    source_root: Path,
    install_root: Path,
    backup: Path,
) -> None:
    _reject_managed_links(install_root)
    _reject_managed_links(backup)
    _reject_managed_links(source_root)
    for rel, _ in plan:
        parts = tuple(rel.split("/"))
        _reject_managed_links(install_root, parts)
        _reject_managed_links(backup, parts)
        _reject_managed_links(source_root, parts)
    for rel, action in plan:
        target = install_root / rel
        staged = source_root / rel
        if action == "mkdir":
            target.mkdir(parents=True, exist_ok=True)
            continue
        if action == "rmdir":
            _remove_empty(target)
            continue
        if action in ("replace", "delete"):
            saved = backup / rel
            update_files.replace_file(target, saved, clear_readonly=True)
        if action != "delete":
            update_files.replace_file(staged, target, clear_readonly=True)


def _remove_empty(path: Path) -> None:
    # 目录中可能留有用户配置，绝不递归删除。
    if path.is_dir() and not any(path.iterdir()):
        path.rmdir()


def _mirror_delta(
    stage: Path, root: Path, executable: str
) -> tuple[Path, list[tuple[str, str]], list[tuple[str, str]]]:
    folder = "March7thAssistant_full"
    source = stage / folder
    if {p.name for p in stage.iterdir()} != {
        folder,
        "changes.json",
    } or not source.is_dir():
        raise HSRUpdateError("三月七增量包目录结构不正确")
    changes = stage / "changes.json"
    if changes.stat().st_size > 32 * 1024 * 1024:
        raise HSRUpdateError("三月七增量清单过大")
    manifest = json.loads(changes.read_text(encoding="utf-8-sig"))
    if not isinstance(manifest, dict):
        raise HSRUpdateError("三月七增量清单格式错误")
    paths: dict[str, set[str]] = {}
    seen: set[str] = set()
    for kind in ("added", "modified", "deleted", "added_dir", "deleted_dir"):
        items = manifest.get(kind, [])
        if not isinstance(items, list):
            raise HSRUpdateError("三月七增量清单字段格式错误")
        paths[kind] = set()
        if len(seen) + len(items) > _MAX_ENTRIES:
            raise HSRUpdateError("三月七增量清单条目过多，无法保证回滚")
        for item in items:
            if not isinstance(item, str) or not item.startswith(folder + "/"):
                raise HSRUpdateError("三月七增量清单路径错误")
            rel = item[len(folder) + 1 :]
            if kind.endswith("_dir"):
                rel = rel.removesuffix("/")
            parts = tuple(rel.split("/"))
            if (
                any(
                    not p or p.endswith((" ", ".")) or ":" in p or "\\" in p
                    for p in parts
                )
                or parts[0].casefold() in {_WORK_DIRNAME, folder.casefold()}
                or rel.casefold() in seen
            ):
                raise HSRUpdateError("三月七增量清单路径不安全或重复")
            update_files.resolve_within(root, rel, reject_links=True)
            _reject_managed_links(root, parts)
            seen.add(rel.casefold())
            paths[kind].add(rel)

    actual = {
        p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file()
    }
    if actual != paths["added"] | paths["modified"]:
        raise HSRUpdateError("三月七增量包文件与清单不一致")
    for name in (executable, "m7a.exe"):
        _reject_managed_links(root, (name,))
        if name.casefold() in {p.casefold() for p in paths["deleted"]} or not (
            (source / name).is_file() or (root / name).is_file()
        ):
            raise HSRUpdateError("三月七增量更新缺少必要启动文件")
    before = []
    after = []
    for rel in sorted(paths["added_dir"], key=lambda p: p.count("/")):
        if not (root / rel).exists():
            before.append((rel, "mkdir"))
    for rel in sorted(paths["deleted"]):
        if (root / rel).is_file():
            before.append((rel, "delete"))
    for rel in sorted(paths["deleted_dir"], key=lambda p: -p.count("/")):
        if (root / rel).is_dir():
            after.append((rel, "rmdir"))
    return source, before, after


def _build_plan(source_root: Path, install_root: Path) -> list[tuple[str, str]]:
    """比出需要写入的文件。只看包内文件，包外的一律不动。"""

    _reject_managed_links(install_root)
    plan: list[tuple[str, str]] = []
    for relative, info in update_files.iter_tree(source_root):
        staged = source_root / relative
        if update_files.is_link_or_reparse(staged):
            raise HSRUpdateError(f"解包结果中存在链接或重解析点，拒绝继续：{relative}")
        if not stat.S_ISREG(info.st_mode):
            continue
        rel = relative.as_posix()
        _reject_managed_links(install_root, relative.parts)
        target = install_root / relative
        target_native = update_files.native_path(target, force=True)
        if not os.path.lexists(target_native):
            plan.append((rel, "create"))
        elif _differs(staged, target):
            plan.append((rel, "replace"))
    return plan


def _differs(staged: Path, target: Path) -> bool:
    try:
        staged_size = update_files.lstat_path(staged).st_size
        target_size = update_files.lstat_path(target).st_size
    except OSError:
        return True
    if staged_size != target_size:
        return True
    return _sha256(staged) != _sha256(target)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(update_files.native_path(path, force=True), "rb") as handle:
        while chunk := handle.read(_HASH_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _extract(package: Path, stage: Path, *, seven_zip: Path | None) -> None:
    if package.suffix.casefold() == ".7z":
        if seven_zip is None:
            raise HSRUpdateError("需要 7z 解包器但未找到，请改用完整包更新")
        _extract_7z(package, stage, seven_zip)
        return
    _extract_zip(package, stage)


def _extract_7z(package: Path, stage: Path, seven_zip: Path) -> None:
    # 解包前先列一遍：和 zip 路径同一套上限，外加拒绝符号链接。7za 只读头部，
    # 170MB 的包实测 0.03 秒。
    _inspect_7z(package, seven_zip)
    completed = run_process_sync(
        [str(seven_zip), "x", "-aoa", f"-o{stage}", str(package)],
        capture_output=True,
        text=True,
        timeout=1800,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode != 0:
        tail = (completed.stdout or completed.stderr or "").strip()[-500:]
        raise HSRUpdateError(f"7z 解包失败（退出码 {completed.returncode}）：{tail}")
    _reject_symlinks(stage)


def _inspect_7z(package: Path, seven_zip: Path) -> None:
    """按 ``7za l -slt`` 的技术列表做解包前检查。

    正式版后端是提权跑的，7za 遇到符号链接条目**会真的建出链接**（未提权时
    只会报"privilege not held"），随后被 ``os.replace`` 搬进安装目录——所以
    符号链接必须在解包前就拒掉，不能指望之后再清。
    """

    completed = run_process_sync(
        [str(seven_zip), "l", "-slt", "-sccUTF-8", str(package)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode != 0:
        tail = (completed.stdout or completed.stderr or "").strip()[-500:]
        raise HSRUpdateError(f"7z 包无法读取（退出码 {completed.returncode}）：{tail}")

    # 输出格式：档案头 → "----------" → 每个条目一块，块间空行，块内 "键 = 值"。
    _, _, listing = completed.stdout.partition("----------")
    entries = 0
    total = 0
    for block in listing.split("\n\n"):
        fields: dict[str, str] = {}
        for line in block.splitlines():
            key, sep, value = line.partition(" = ")
            if sep:
                fields[key.strip()] = value.strip()
        name = fields.get("Path")
        if not name:
            continue
        entries += 1
        if entries > _MAX_ENTRIES:
            raise HSRUpdateError(f"更新包条目过多（超过 {_MAX_ENTRIES}），拒绝解包")
        total += int(fields.get("Size") or 0)
        if total > _MAX_EXPANDED_BYTES:
            raise HSRUpdateError(f"更新包展开体积异常（超过 {total} 字节），拒绝解包")
        if fields.get("Symbolic Link"):
            raise HSRUpdateError(f"更新包中存在符号链接，拒绝解包：{name}")
        if _escapes_stage(name):
            raise HSRUpdateError(f"更新包中存在越界路径：{name}")


def _escapes_stage(name: str) -> bool:
    """包内路径是否可能逃出 stage：绝对路径、盘符、或任一段是 ``..``。"""

    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or (len(normalized) > 1 and normalized[1] == ":"):
        return True
    return ".." in normalized.split("/")


def _reject_symlinks(stage: Path) -> None:
    """解包后的兜底：stage 里不允许有任何链接或重解析点，不管是谁解出来的。"""

    try:
        for relative, _ in update_files.iter_tree(stage):
            if update_files.is_link_or_reparse(stage / relative):
                raise HSRUpdateError(
                    f"解包结果中存在链接或重解析点，拒绝继续：{relative}"
                )
    except update_files.UnsafeLinkError as error:
        raise HSRUpdateError("解包结果中存在链接或重解析点，拒绝继续") from error


def _extract_zip(package: Path, stage: Path) -> None:
    with zipfile.ZipFile(update_files.native_path(package, force=True)) as archive:
        infos = archive.infolist()
        if len(infos) > _MAX_ENTRIES:
            raise HSRUpdateError(f"更新包条目过多（{len(infos)}），拒绝解包")
        total = sum(item.file_size for item in infos)
        if total > _MAX_EXPANDED_BYTES:
            raise HSRUpdateError(f"更新包展开体积异常（{total} 字节），拒绝解包")
        for item in infos:
            mode = (item.external_attr >> 16) & 0o170000
            if mode not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise HSRUpdateError(
                    f"更新包中存在链接或特殊文件，拒绝解包：{item.filename}"
                )
            if _escapes_stage(item.filename):
                raise HSRUpdateError(f"更新包中存在越界路径：{item.filename}")
            try:
                destination = update_files.resolve_within(
                    stage, item.filename, reject_links=True
                )
            except ValueError as error:
                raise HSRUpdateError(
                    f"更新包中存在越界路径：{item.filename}"
                ) from error
            destination_native = update_files.native_path(destination, force=True)
            if item.is_dir():
                os.makedirs(destination_native, exist_ok=True)
                continue
            os.makedirs(
                update_files.native_path(destination.parent, force=True), exist_ok=True
            )
            with archive.open(item) as source, open(destination_native, "wb") as output:
                while chunk := source.read(_HASH_CHUNK):
                    output.write(chunk)
    _reject_symlinks(stage)


def _strip_single_root(stage: Path, executable: str, *, engine: str = "") -> Path:
    """Resolve the release's single installation root, not its archive name.

    GitHub update.7z uses update/, while MirrorChyan and full.zip may use
    March7thAssistant_full/. Keep flat archives unchanged. A directory that
    cannot be uniquely identified must never be copied into the install root.
    """
    if (stage / executable).is_file():
        return stage

    entries = list(stage.iterdir())
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]

    if engine != "M7A":
        return stage

    # Some distributors include release notes alongside the complete build.
    # Only ignore a tightly bounded set of harmless top-level metadata;
    # never silently discard an unknown payload or select between two builds.
    ignored = {"readme.md", "license", "license.txt", "sha256sums.txt"}
    directories = [entry for entry in entries if entry.is_dir()]
    extra = [
        entry
        for entry in entries
        if not entry.is_dir() and entry.name.casefold() not in ignored
    ]
    candidates = [
        directory
        for directory in directories
        if directory.name.casefold() in {"update", "march7thassistant_full"}
        and (directory / executable).is_file()
    ]
    if len(candidates) == 1 and len(directories) == 1 and not extra:
        logger.info(
            f"HSR 更新：识别三月七完整包目录 {candidates[0].name}，"
            "仅安装该目录下的程序文件"
        )
        return candidates[0]
    raise HSRUpdateError("三月七更新包存在无法确定的安装根目录或未知顶层文件，拒绝安装")


def _write_journal(install_root: Path, journal: dict[str, Any]) -> None:
    path = journal_path(install_root)
    os.makedirs(update_files.native_path(path.parent, force=True), exist_ok=True)
    temp = path.with_suffix(".tmp")
    with open(
        update_files.native_path(temp, force=True), "w", encoding="utf-8"
    ) as handle:
        json.dump(journal, handle, ensure_ascii=False)
    update_files.replace_path(temp, path)


def _reset_dir(path: Path) -> None:
    update_files.remove_tree(path, missing_ok=True)
    os.makedirs(update_files.native_path(path, force=True), exist_ok=True)


def _cleanup(work: Path) -> None:
    with suppress(OSError):
        update_files.remove_tree(work, missing_ok=True)


__all__ = [
    "ApplyResult",
    "HSRUpdateApplyError",
    "apply_package",
    "has_pending_journal",
    "journal_path",
    "rollback",
    "work_dir",
]
