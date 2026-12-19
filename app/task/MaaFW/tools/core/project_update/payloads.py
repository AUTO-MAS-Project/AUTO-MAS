"""MFW 项目载荷：按「谱系 + 版本 + 内容哈希」登记的不可变项目树，全局一份。

布局（``root`` 由宿主给出，即 ``data/mfw/.payloads``）::

    <root>/<lineage12>/lineage.json          谱系：名称、rid、github、configClass、
                                             每渠道的 latest、privatePaths、damaged
    <root>/<lineage12>/<版本>-<hash8>/        载荷树（不可变：大文件是 blob 的硬链接，小文件拷贝）
    <root>/<lineage12>/<版本>-<hash8>.json    载荷清单 {version, files: {rel: {sha256, size, origin}} …}

每个托管的视图（``data/mfw/<12hex>``）是一棵完整目录树：清单里的文件从载荷链接 / 拷贝
过去，运行期产物留在视图里私有。视图怎么建、怎么切换是宿主接缝层的事，这里只管载荷。

**写穿防线**：往 staging 写任何文件之前先 ``unlink`` 目标，``os.link`` 失败才退回
``O_EXCL`` 复制（:func:`place_fresh`）——staging 里的文件多数是载荷 / blob 的硬链接，
往已存在的目标里写就等于改载荷。

零宿主耦合：只依赖标准库、``packaging`` 与本包内的模块（worker 导入闭包约束）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import stat
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from packaging.version import InvalidVersion, Version

from .apply import (
    PackagePlan,
    UpdateApplyError,
    _apply_progress_step,
    _import_origin_orphans,
    _validate_plan_base,
    build_package_plan,
)
from .blob_store import (
    RuntimeBlobStore,
    _copy_exclusive,
    place_fresh,
    sha256_file,
    unlink_forced,
)
from .contracts import (
    VIEW_MARKER_FILE_NAME,
    canonical_json,
    project_fingerprint,
    safe_relative_path,
)
from .projection import (
    PROJECTION_REVISION,
    ProjectionPlan,
    abandoned_native_runtime_files,
    build_projection_plan,
    bundled_native_runtime_location,
    is_shared_path,
    materialize_projection,
    read_json_object,
    shell_native_location,
    takeover_orphans,
)
from .state import DurableFileLock

logger = logging.getLogger("automas.maafw.project_update.payloads")

SCHEMA_VERSION = 1
LINEAGE_FILE_NAME = "lineage.json"
LINEAGE_LOCK_NAME = ".lineage.lock"
ORIGIN_IMPORT = "import"
ORIGIN_PACKAGE = "package"
# 登记前从 staging 剔掉的运行期目录（预检 / 准备环境会在 staging 上写这些）。
PAYLOAD_STRIP_ROOT_DIRS = frozenset({"debug", "logs", "temp", ".pycache"})
# 清单里的投影规则版本（没有 = 0，v5.6.0 的旧规则建的，见 ``projection.PROJECTION_REVISION``）
# 与旧载荷按新规则检查过的结果（``projection_heal`` 写，每个载荷只查一次）。
PROJECTION_REVISION_FIELD = "projectionRevision"
PROJECTION_CHECK_FIELD = "projectionCheck"
PROJECTION_CHECK_CLEAN = "clean"
# 载荷与同版本官方发行包核对的结果（``release_check`` 写；导入时与资源加载失败时各查一次）：
# ``result=clean`` 是「核对过、资源目录里没有不属于这一版的文件」——导入时清掉了的、运行时
# 清理后重建的新载荷也记 clean；被清理的旧载荷记 ``stale`` 并指向清理后的那份（``cleanedTo``）。
RELEASE_CHECK_FIELD = "releaseCheck"
RELEASE_CHECK_CLEAN = "clean"
# 脚本私有渠道（开发者模式「跟随来源目录」）：``dev:<视图名>``，组里只有那一个脚本。登记时
# 由调用方显式 ``always_advance``；同版本重定 latest 时不参与、也不参选普通渠道。
PRIVATE_CHANNEL_PREFIX = "dev:"

_LINEAGE_KEY_RE = re.compile(r"^[0-9a-f]{12}$")
_PAYLOAD_ID_RE = re.compile(r"^[0-9A-Za-z._+-]{1,80}-[0-9a-f]{8}$")
_VERSION_UNSAFE_RE = re.compile(r"[^0-9A-Za-z._+-]+")


class PayloadError(RuntimeError):
    """载荷操作失败。"""


class DeltaNativeRelocationError(PayloadError):
    """差量包让 runner 换用了另一处原生库目录，差量包补不全它，要改用全量包。"""


class PayloadCancelled(PayloadError):
    """构建新载荷期间用户停了任务；staging 由调用方丢弃，没有要回滚的东西。"""


@dataclass
class PayloadTarget:
    """一次更新要落到哪：谱系、触发脚本当前挂的载荷、渠道、staging 与共用库。

    宿主（``tools/embedded``）按视图标记组装，核心更新流程据此从当前载荷 + 更新包
    在 staging 里建新载荷、预检、登记。
    """

    root: Path
    lineage: str
    payload_id: str
    channel: str
    by: str
    staging_root: Path
    blob_store: RuntimeBlobStore
    private_paths: tuple[str, ...] = ()
    lineage_info: Mapping[str, Any] = field(default_factory=dict)

    def manifest(self) -> dict[str, Any]:
        value = read_manifest(self.root, self.lineage, self.payload_id)
        if value is None:
            raise PayloadError(f"当前项目版本 {self.payload_id} 的清单不在本机")
        return value

    def directory(self) -> Path:
        return payload_dir(self.root, self.lineage, self.payload_id)


def _clear_readonly_and_retry(func: Callable[[str], Any], path: str, _exc: Any) -> None:
    os.chmod(path, stat.S_IWRITE)
    func(path)


def long_path(path: Path | str) -> str:
    """Windows 上转成 ``\\\\?\\`` 扩展路径：搬进 ``.staging`` 的树比原位置深二三十个字符，
    pyc 镜像树这类本来就贴着 MAX_PATH 的深路径在那里删不掉。其它系统原样返回。"""

    text = os.path.abspath(str(path))
    if os.name != "nt" or text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text[2:]
    return "\\\\?\\" + text


def remove_tree(path: Path) -> None:
    if os.path.lexists(path):
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(long_path(path), onexc=_clear_readonly_and_retry)
        else:
            unlink_forced(path)


# --------------------------------------------------------------------------
# 谱系
# --------------------------------------------------------------------------


def _field(interface: Any, *names: str) -> str:
    for name in names:
        if isinstance(interface, Mapping):
            value = interface.get(name)
        else:
            value = getattr(interface, name, None)
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _normalize_github(raw: str) -> str:
    value = raw.strip().removesuffix(".git")
    for prefix in ("https://github.com/", "http://github.com/", "github.com/"):
        if value.casefold().startswith(prefix):
            value = value[len(prefix) :]
            break
    parts = value.strip("/").split("/")
    if len(parts) < 2 or not parts[0] or not parts[1]:
        return ""
    return f"{parts[0]}/{parts[1]}"


def lineage_identity(interface: Any) -> str:
    """谱系身份原文：``mirrorchyan_rid`` > ``github``（owner/repo）> ``name``，大小写不敏感。"""

    rid = _field(interface, "mirrorchyan_rid", "mirrorchyanRid")
    if rid:
        return f"rid:{rid.casefold()}"
    github = _normalize_github(_field(interface, "github"))
    if github:
        return f"github:{github.casefold()}"
    name = _field(interface, "name")
    if name:
        return f"name:{name.casefold()}"
    raise PayloadError(
        "interface 里没有 mirrorchyan_rid / github / name，无法确定项目谱系"
    )


def lineage_key(interface: Any) -> str:
    """谱系键：身份原文 sha256 取 12 位。``interface`` 可以是原始 dict 或模型对象。"""

    return hashlib.sha256(lineage_identity(interface).encode("utf-8")).hexdigest()[:12]


def read_project_interface(project_dir: Path) -> dict[str, Any]:
    for name in ("interface.json", "interface.jsonc"):
        candidate = Path(project_dir) / name
        if candidate.is_file():
            return read_json_object(candidate, "ProjectInterface")
    raise PayloadError(f"项目目录里没有 interface.json：{project_dir}")


def lineage_key_for_project(project_dir: Path) -> str:
    return lineage_key(read_project_interface(project_dir))


def lineage_info_from_interface(interface: Any) -> dict[str, str]:
    return {
        "name": _field(interface, "name"),
        "mirrorchyanRid": _field(interface, "mirrorchyan_rid", "mirrorchyanRid"),
        "github": _field(interface, "github"),
    }


def _check_lineage_key(key: str) -> str:
    if not _LINEAGE_KEY_RE.fullmatch(str(key or "")):
        raise PayloadError(f"谱系键不合法：{key!r}")
    return key


def _check_payload_id(payload_id: str) -> str:
    if not _PAYLOAD_ID_RE.fullmatch(str(payload_id or "")):
        raise PayloadError(f"载荷 id 不合法：{payload_id!r}")
    return payload_id


def lineage_dir(root: Path, key: str) -> Path:
    return Path(root) / _check_lineage_key(key)


def payload_dir(root: Path, key: str, payload_id: str) -> Path:
    return lineage_dir(root, key) / _check_payload_id(payload_id)


def manifest_path(root: Path, key: str, payload_id: str) -> Path:
    return lineage_dir(root, key) / f"{_check_payload_id(payload_id)}.json"


def payload_ref(key: str, payload_id: str) -> str:
    """回收引用集里的键：``<lineage>/<payload id>``。"""

    return f"{key}/{payload_id}"


def _empty_lineage(key: str) -> dict[str, Any]:
    return {
        "schemaVersion": SCHEMA_VERSION,
        "lineage": key,
        "name": "",
        "mirrorchyanRid": "",
        "github": "",
        "configClass": "",
        "latest": {},
        "privatePaths": [],
        "damaged": [],
        "knownSources": [],
    }


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except OSError:
            pass


def read_lineage(root: Path, key: str) -> dict[str, Any]:
    data = _empty_lineage(key)
    stored = _read_json(lineage_dir(root, key) / LINEAGE_FILE_NAME)
    if stored:
        data.update(stored)
    if not isinstance(data.get("latest"), dict):
        data["latest"] = {}
    for list_key in ("privatePaths", "damaged", "knownSources"):
        if not isinstance(data.get(list_key), list):
            data[list_key] = []
    data["lineage"] = key
    return data


def write_lineage(root: Path, key: str, data: Mapping[str, Any]) -> None:
    write_json_atomic(lineage_dir(root, key) / LINEAGE_FILE_NAME, dict(data))


@contextmanager
def lineage_lock(
    root: Path, key: str, *, timeout: float | None = None
) -> Iterator[None]:
    """``lineage.json`` 读改写的跨进程锁（短锁；与更新流程的谱系锁不是同一把）。"""

    directory = lineage_dir(root, key)
    directory.mkdir(parents=True, exist_ok=True)
    with DurableFileLock(directory / LINEAGE_LOCK_NAME, timeout=timeout):
        yield


def is_private_channel(channel: str) -> bool:
    """``channel`` 是不是脚本私有渠道（开发者模式），见 ``PRIVATE_CHANNEL_PREFIX``。"""

    return str(channel or "").startswith(PRIVATE_CHANNEL_PREFIX)


def version_newer(candidate: str, current: str) -> bool:
    """``candidate`` 是否比 ``current`` 新；与更新器 ``_is_remote_newer`` 同一口径。"""

    remote = str(candidate or "").strip()
    local = str(current or "").strip()
    if not remote:
        return False
    if not local:
        return True
    try:
        return Version(remote.lstrip("vV")) > Version(local.lstrip("vV"))
    except InvalidVersion:
        return remote != local


def _misnumbered_above(latest_version: str, version: str) -> bool:
    """组的 latest 是不是比 ``version`` 主版本号高的正式版（项目发错的高主版本号）。

    与更新器 ``_is_misnumbered_current`` 同一口径：两边都要解析得出版本号，latest 是
    预发布时不算。
    """

    try:
        latest_parsed = Version(str(latest_version or "").strip().lstrip("vV"))
        parsed = Version(str(version or "").strip().lstrip("vV"))
    except InvalidVersion:
        return False
    return not latest_parsed.is_prerelease and latest_parsed.major > parsed.major


_RELEASE_PREFIX_RE = re.compile(r"^[vV]?(\d+(?:\.\d+)*)")


def _version_strictly_newer(candidate: str, current: str) -> bool:
    """``candidate`` 是否**确定**比 ``current`` 新；比不出来就算不新。

    :func:`version_newer` 遇到非 PEP 440 的版本号（``v1.2.3-hotfix``、``v2.0.0_fix``）
    按「不相等即更新」，导入一个更旧的目录也会推进组的 latest、整组降级。这里先按
    PEP 440 比；比不了就比开头的数字段（``1.2.3``），数字段不同按它定，相同（只差后缀）
    或取不出数字段一律不算新——不能比较就不前进。
    """

    remote = str(candidate or "").strip()
    local = str(current or "").strip()
    if not remote:
        return False
    if not local:
        return True
    try:
        return Version(remote.lstrip("vV")) > Version(local.lstrip("vV"))
    except InvalidVersion:
        pass
    remote_match = _RELEASE_PREFIX_RE.match(remote)
    local_match = _RELEASE_PREFIX_RE.match(local)
    if remote_match is None or local_match is None:
        return False
    # 数字段相同（只差后缀）时两者相等，返回 False。
    return Version(remote_match.group(1)) > Version(local_match.group(1))


# --------------------------------------------------------------------------
# 清单
# --------------------------------------------------------------------------


def manifest_files(manifest: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """清单里的 ``files``，统一成 ``{rel: {sha256, size, origin}}``。"""

    raw = (manifest or {}).get("files")
    result: dict[str, dict[str, Any]] = {}
    if not isinstance(raw, Mapping):
        return result
    for rel, entry in raw.items():
        if isinstance(entry, Mapping):
            result[str(rel)] = {
                "sha256": str(entry.get("sha256") or ""),
                "size": int(entry.get("size") or 0),
                "origin": str(entry.get("origin") or ORIGIN_IMPORT),
            }
        else:
            result[str(rel)] = {
                "sha256": str(entry or ""),
                "size": 0,
                "origin": ORIGIN_IMPORT,
            }
    return result


def read_manifest(root: Path, key: str, payload_id: str) -> dict[str, Any] | None:
    return _read_json(manifest_path(root, key, payload_id))


def payload_complete(root: Path, key: str, payload_id: str) -> bool:
    """载荷目录在、清单读得出（是个 JSON 对象）。只剩目录、清单没了或读不出的载荷建不了视图、
    也当不了更新基准（:meth:`PayloadTarget.manifest` 同一判据），与载荷丢了同等对待
    （见 :func:`register`）。清单要整份解析，大项目几 MB、十几毫秒，不要放进逐文件的循环。"""

    try:
        return (
            payload_dir(root, key, payload_id).is_dir()
            and read_manifest(root, key, payload_id) is not None
        )
    except PayloadError:
        return False


def _non_negative_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def projection_revision_of(manifest: Mapping[str, Any] | None) -> int:
    """载荷按哪一版投影规则算是完整的：清单记的 ``projectionRevision``，或旧载荷按某一版
    规则检查过、没缺文件（``projectionCheck.result=clean``）。两者都没有是 0（v5.6.0 旧规则）。
    """

    manifest = manifest or {}
    explicit = _non_negative_int(manifest.get(PROJECTION_REVISION_FIELD))
    check = manifest.get(PROJECTION_CHECK_FIELD)
    checked = (
        _non_negative_int(check.get("revision"))
        if isinstance(check, Mapping)
        and str(check.get("result") or "") == PROJECTION_CHECK_CLEAN
        else 0
    )
    return max(explicit, checked)


def release_verified(manifest: Mapping[str, Any] | None) -> bool:
    """这份载荷已与同版本的官方发行包核对过、资源目录里没有多余的文件（``releaseCheck``）。

    记录里的版本与清单版本不同的不算（记录只对它核对的那一版有效）。
    """

    manifest = manifest or {}
    record = manifest.get(RELEASE_CHECK_FIELD)
    if not isinstance(record, Mapping):
        return False
    if str(record.get("result") or "") != RELEASE_CHECK_CLEAN:
        return False
    recorded = str(record.get("version") or "").strip().lstrip("vV")
    return recorded == str(manifest.get("version") or "").strip().lstrip("vV")


def release_settled(manifest: Mapping[str, Any] | None) -> bool:
    """这份载荷的文件集合可以当成官方发行包的：核对过（:func:`release_verified`），或本来就是
    更新得来的（``source.kind=update``，含区间差量 ``mode=range``——整包 / 差量 / 区间都按发行包
    精确投影，没有导入目录带进来的东西）。

    同版本例外三与 :func:`_same_version_rank` 都按它判 latest：更新得来的原版不能被一份「核对
    过」的导入顶掉——核对只比多余的文件、不比内容，本地改过的导入照样核对得过。
    """

    if release_verified(manifest):
        return True
    return str(((manifest or {}).get("source") or {}).get("kind") or "") == "update"


def inherited_projection_revision(
    old_manifest: Mapping[str, Any] | None, package_type: str
) -> int:
    """更新建出的新载荷记哪版规则：全量包里的条目全部按当前规则投影，记当前版本；差量包
    只动了包里那几个文件，其余从旧载荷原样继承，完整程度与旧载荷相同。"""

    if package_type == "full":
        return PROJECTION_REVISION
    return projection_revision_of(old_manifest)


def latest(root: Path, key: str, channel: str) -> dict[str, Any] | None:
    entry = read_lineage(root, key)["latest"].get(str(channel or ""))
    return dict(entry) if isinstance(entry, Mapping) and entry.get("id") else None


def list_ids(root: Path, key: str) -> list[str]:
    """谱系下完整登记的载荷（目录与清单都在）。"""

    directory = lineage_dir(root, key)
    if not directory.is_dir():
        return []
    ids = []
    for entry in directory.iterdir():
        if entry.is_dir() and _PAYLOAD_ID_RE.fullmatch(entry.name):
            if (directory / f"{entry.name}.json").is_file():
                ids.append(entry.name)
    return sorted(ids)


def list_lineages(root: Path) -> list[str]:
    base = Path(root)
    if not base.is_dir():
        return []
    return sorted(
        entry.name
        for entry in base.iterdir()
        if entry.is_dir() and _LINEAGE_KEY_RE.fullmatch(entry.name)
    )


def mark_damaged(root: Path, key: str, payload_id: str) -> None:
    _check_payload_id(payload_id)
    with lineage_lock(root, key):
        data = read_lineage(root, key)
        if payload_id not in data["damaged"]:
            data["damaged"].append(payload_id)
            write_lineage(root, key, data)


def add_private_path(root: Path, key: str, relative: str) -> None:
    rel = safe_relative_path(relative)
    with lineage_lock(root, key):
        data = read_lineage(root, key)
        if rel.casefold() not in {
            str(item).casefold() for item in data["privatePaths"]
        }:
            data["privatePaths"].append(rel)
            write_lineage(root, key, data)


def private_paths(root: Path, key: str) -> list[str]:
    return [str(item) for item in read_lineage(root, key)["privatePaths"]]


def _normalize_source(source: str) -> str:
    text = str(source or "").strip()
    if not text:
        return ""
    return os.path.normcase(os.path.normpath(os.path.abspath(text)))


def add_known_source(root: Path, key: str, source: str) -> None:
    """记下「这个谱系的项目曾从 ``source`` 目录导入 / 采纳」（``lineage.json.knownSources``）。

    与载荷清单的 ``source.ref`` 不同：更新得来的载荷没有导入目录，但脚本配置里仍记着
    ``Info.Path``——视图丢了要靠它反查谱系重建，整谱系回收也要靠它认出「脚本还在」。
    """

    normalized = _normalize_source(source)
    if not normalized:
        return
    with lineage_lock(root, key):
        data = read_lineage(root, key)
        known = [str(item) for item in data.get("knownSources") or []]
        if normalized not in known:
            known.append(normalized)
            data["knownSources"] = known
            write_lineage(root, key, data)


def lineage_by_known_source(root: Path, source: str) -> str | None:
    """``source`` 目录属于哪个谱系（查各谱系的 ``knownSources``）；没有返回 None。"""

    normalized = _normalize_source(source)
    if not normalized:
        return None
    for key in list_lineages(root):
        known = read_lineage(root, key).get("knownSources") or []
        if normalized in {str(item) for item in known}:
            return key
    return None


# --------------------------------------------------------------------------
# 构建（产物都在 staging；登记前不碰任何载荷与视图）
# --------------------------------------------------------------------------


@dataclass
class SourceBuild:
    plan: ProjectionPlan
    shared_files: int
    shared_bytes: int


def build_from_source(
    source_dir: Path,
    staging: Path,
    *,
    blob_store: RuntimeBlobStore | None = None,
    private: Iterable[str] = (),
    progress: Callable[[int, int], None] | None = None,
    plan: ProjectionPlan | None = None,
) -> SourceBuild:
    """来源目录 → staging 里的投影树（即 ``import_embedded_project`` 的投影部分）。

    产物文件的 ``origin`` 全部是 ``import``（登记时的默认值）。调用方已经为了算谱系
    建过投影计划时可以传 ``plan``，省一次整树扫描。
    """

    if plan is None:
        plan = build_projection_plan(Path(source_dir))
    shared = materialize_projection(
        plan,
        staging,
        progress=progress,
        blob_store=blob_store,
        private_paths=private,
    )
    return SourceBuild(
        plan=plan,
        shared_files=int(shared["sharedFiles"]),
        shared_bytes=int(shared["sharedBytes"]),
    )


@dataclass
class PackageBuild:
    plan: PackagePlan
    stale: set[str]
    origins: dict[str, str]
    applied_files: int = 0


def clone_payload_into(
    payload_root: Path,
    files: Iterable[str],
    staging: Path,
    *,
    check_cancel: Callable[[], None] | None = None,
) -> None:
    """把载荷里的 ``files`` 摆进 staging：多链接的（blob）挂硬链接，其余复制。

    ``check_cancel`` 每 200 个文件调一次，由它抛调用方的取消异常。
    """

    for index, rel in enumerate(files):
        if check_cancel is not None and index % 200 == 0:
            check_cancel()
        source = payload_root / rel
        place_fresh(source, staging / rel, link=source.stat().st_nlink > 1)


def build_from_package(
    old_manifest: Mapping[str, Any],
    old_payload_dir: Path,
    package_root: Path,
    extract_dir: Path,
    staging: Path,
    *,
    blob_store: RuntimeBlobStore | None = None,
    private: Iterable[str] = (),
    send_log: Callable[[str], None] | None = None,
    progress: Callable[[int, int], None] | None = None,
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
    expected_package_type: str | None = None,
    target_version: str | None = None,
    cancelled: Callable[[], bool] | None = None,
    package_entries: Mapping[str, Path] | None = None,
    takeover_dirs: Iterable[str] = (),
) -> PackageBuild:
    """旧载荷 + 更新包 → staging 里的新载荷树（§3.1 第 4 步）。

    - 全量包：stale = 旧载荷里 ``origin=package`` 且不在包内的 ∪ ``origin=import``、位于
      新 interface 声明的资源目录内、且不在包内的 ∪ ``origin=import``、在被新包淘汰的外壳
      原生库位置上、且不在包内的（``projection.abandoned_native_runtime_files``）∪
      ``origin=import``、位于新包整体接管的目录（自带解释器、原生库目录、``MaaAgentBinary``）
      里、且不在包内的（``projection.takeover_orphans``）；其余 ``import`` 文件带进新载荷。
    - 差量包：以旧载荷清单为基线校验（载荷不可变，清单记的指纹就是它当前的指纹），
      stale = 包声明的删除表。
    包内条目一律 ``origin=package``。失败时调用方直接丢掉 staging。

    ``on_event(stage, payload)`` 按更新进度的阶段词发：``plan_validated``（计划校验完，带
    包内条目数 ``packageFiles`` 与要删的旧文件数 ``staleFiles``）→ ``staged``（旧载荷已复制
    成新版本骨架，带 ``stagedFiles``）→ ``applying``（逐文件套包，带
    ``appliedFiles`` / ``totalFiles``）。``cancelled()`` 为真时在两步之间抛
    :class:`PayloadCancelled`，staging 由调用方丢弃。

    ``package_entries``：GitHub 源的区间差量（``range_delta.py``）已经按整包的投影白名单
    定好的条目表（包内相对路径 → ``package_root`` 下的文件）。给了就当全量包用，不再枚举
    ``package_root``、不再投影第二遍——那棵树只是「旧载荷里没变的 + 按区间取回的」，缺着
    外壳文件，在它上面重算白名单与整包下载的未必是同一张。``takeover_dirs`` 随它一起给：
    区间那一路按同一套投影规则算好的整体接管目录（整包这一路由 ``build_package_plan`` 算）。
    """

    def emit(stage: str, **payload: Any) -> None:
        if on_event is not None:
            try:
                on_event(stage, payload)
            except Exception:  # noqa: BLE001 - 进度只是旁观
                pass

    def check_cancel() -> None:
        if cancelled is not None and cancelled():
            raise PayloadCancelled("update cancelled")

    staging = Path(staging)
    staging.mkdir(parents=True, exist_ok=True)
    staging = staging.resolve()
    old_root = Path(old_payload_dir).resolve()
    old_files = manifest_files(old_manifest)
    private_list = tuple(private)
    compat_manifest = {
        "files": {rel: entry["sha256"] for rel, entry in old_files.items()},
        "projectFingerprint": str(old_manifest.get("fingerprint") or ""),
    }
    # 计划只读旧载荷（投影白名单的叠加视图、差量基线版本），不碰 staging。
    try:
        if package_entries is not None:
            plan = PackagePlan(
                package_type="full",
                package_root=Path(package_root),
                files={rel: Path(path) for rel, path in package_entries.items()},
                hashes={},
                deleted=(),
                target_version=target_version,
                takeover_dirs=frozenset(takeover_dirs),
            )
        else:
            plan = build_package_plan(
                package_root,
                extract_dir,
                old_root,
                old_manifest=compat_manifest,
                expected_package_type=expected_package_type,  # type: ignore[arg-type]
                target_version=target_version,
                projection=True,
                send_log=send_log,
                check_cancel=check_cancel,
            )
        _validate_plan_base(
            old_root,
            plan,
            compat_manifest,
            str(old_manifest.get("fingerprint") or "").strip().lower(),
        )
    except UpdateApplyError as exc:
        raise PayloadError(str(exc)) from exc

    if plan.package_type == "full":
        stale = {
            rel
            for rel, entry in old_files.items()
            if entry["origin"] == ORIGIN_PACKAGE and rel not in plan.files
        }
        import_files = {
            rel for rel, entry in old_files.items() if entry["origin"] != ORIGIN_PACKAGE
        }
        stale |= _import_origin_orphans(old_root, plan, send_log) & import_files
        # 换过外壳的导入目录里留着的旧布局原生库（maafw/ 与 runtimes/<rid>/native 并存）：
        # 新包在别处带着 MaaFramework 时清掉，否则 runner 与 agent 会各挑一份。
        abandoned = abandoned_native_runtime_files(import_files, plan.files)
        if abandoned and send_log is not None:
            locations = sorted({shell_native_location(rel) or "" for rel in abandoned})
            send_log(
                "清掉新包不再使用的旧布局原生库："
                + "、".join(f"{item}/" if item else "根目录" for item in locations)
                + f"，共 {len(abandoned)} 个文件"
            )
        stale |= abandoned
        # 新包整体接管的目录（自带解释器、MaaFramework 原生库、MaaAgentBinary）：导入来的、
        # 新包里没有的旧文件也清掉，否则新旧两版混在一起（两份 maafw dist-info）。导入来的文件
        # 一直是 origin=import，上面第一条永远清不到它们，所以这里在第一次全量包就清；用户手装
        # 进自带解释器的包也在其中，MAS 不负责重装（看项目自己的部署脚本）。
        taken = takeover_orphans(import_files, plan.files, plan.takeover_dirs) - stale
        # 新包里一个文件都没有的接管目录：agent 声明的自带解释器，新版本不再带了
        # （projection.abandoned_interpreter_dirs），导入时带来的那份整个去掉，改用隔离环境。
        package_folded = [rel.casefold() for rel in plan.files]
        dropped_interpreters = sorted(
            directory
            for directory in plan.takeover_dirs
            if not any(
                rel.startswith(f"{directory.casefold().rstrip('/')}/")
                for rel in package_folded
            )
        )
        dropped_prefixes = tuple(
            f"{item.casefold().rstrip('/')}/" for item in dropped_interpreters
        )
        reported = (
            {rel for rel in taken if rel.casefold().startswith(dropped_prefixes)}
            if dropped_prefixes
            else set()
        )
        # 只在真有导入来的旧解释器被清时说；package 来源的那份由上面「不在包里就删」清。
        if reported and send_log is not None:
            send_log(
                "新版本不再自带 Python 解释器，去掉导入时带来的旧解释器："
                + "、".join(f"{item}/" for item in dropped_interpreters)
                + f"（{len(reported)} 个文件）；Agent 改用按 requirements 准备的隔离运行环境"
            )
        remaining = taken - reported
        if remaining and send_log is not None:
            dirs = sorted(
                {
                    next(
                        directory
                        for directory in plan.takeover_dirs
                        if rel.casefold().startswith(f"{directory.casefold()}/")
                    )
                    for rel in remaining
                }
            )
            send_log(
                "清掉新包整体接管的目录里导入时带来、新版本已没有的旧文件："
                + "、".join(f"{item}/" for item in dirs)
                + f"，共 {len(remaining)} 个文件"
            )
        stale |= taken
    else:
        # 删除表里可能是目录（``deleted_dir``）：目录下的旧文件一起清。
        deleted = [item.rstrip("/") for item in plan.deleted if item]
        stale = {
            rel
            for rel in old_files
            if any(rel == item or rel.startswith(f"{item}/") for item in deleted)
        }
    emit(
        "plan_validated",
        packageType=plan.package_type,
        packageFiles=len(plan.files),
        staleFiles=len(stale),
    )
    check_cancel()

    kept = [rel for rel in old_files if rel not in stale]
    clone_payload_into(old_root, kept, staging, check_cancel=check_cancel)
    emit("staged", stagedFiles=len(kept))
    check_cancel()

    total = len(plan.files)
    applied = 0
    step = _apply_progress_step(total)
    next_report = step
    emit("applying", appliedFiles=0, totalFiles=total)
    for rel, source in plan.files.items():
        target = staging / rel
        size = source.stat().st_size
        if (
            package_entries is not None
            and os.path.lexists(target)
            and os.path.samefile(source, target)
        ):
            # 区间差量里没变的文件：包里那份就是从旧载荷链过来的，骨架里已是同一个
            # inode，不用再算一遍哈希、也不用动它。整包与差量包路径不做这个判断。
            pass
        elif blob_store is not None and is_shared_path(rel, size, private_list):
            blob_store.place(source, target)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            if os.path.lexists(target):
                # 老载荷里可能留着来源带来的只读位（硬链接共用属性）：被拒就清掉再删。
                unlink_forced(target)
            try:
                os.replace(source, target)
            except OSError:
                _copy_exclusive(source, target)
        applied += 1
        if progress is not None:
            progress(applied, total)
        if applied >= next_report or applied == total:
            next_report = applied + step
            emit("applying", appliedFiles=applied, totalFiles=total)
            check_cancel()

    if plan.package_type != "full":
        _reject_delta_native_relocation(old_root, staging)

    origins = {
        rel: entry["origin"] for rel, entry in old_files.items() if rel not in stale
    }
    for rel in plan.files:
        origins[rel] = ORIGIN_PACKAGE
    return PackageBuild(plan=plan, stale=stale, origins=origins, applied_files=applied)


def _reject_delta_native_relocation(old_root: Path, staging: Path) -> None:
    """差量包套完后，runner 要用的 MaaFramework 原生库目录换了地方就拒收。

    差量包只带改过的文件。新版本若改用另一处原生库（发行包同时带 ``maafw/`` 与
    ``runtimes/win-x64/``，新版只升级了后者，按版本取高就换到它），而旧载荷里没有那个目录
    （导入时它被当成外壳副本剔掉了），新目录里就只有包里改过的那几个 DLL，没改过的依赖
    （``opencv_world4_maa.dll``、``onnxruntime_maa.dll`` …）一个都没有，运行时
    ``MaaFramework.dll`` 必然加载失败。MAA_bbb v1.13.18 → v1.13.20 的 Mirror 酱差量包实测如此。

    换布局本来就该走全量包（旧位置的残留也只在全量包里清），所以这里抛
    :class:`DeltaNativeRelocationError`（原因链上是 ``UpdateApplyError``）：更新流程在
    登记前据此改要全量包。
    """

    before = bundled_native_runtime_location(old_root)
    after = bundled_native_runtime_location(staging)
    if after is None or after == before:
        return
    message = (
        f"差量包让 MaaFramework 原生库从 {before or '（无）'}/ 换到了 {after}/，"
        "差量包只带改过的文件，这个目录不全，需要全量包"
    )
    raise DeltaNativeRelocationError(message) from UpdateApplyError(message)


def linked_hashes(
    old_manifest: Mapping[str, Any], old_payload_dir: Path, staging: Path
) -> dict[str, str]:
    """staging 里与旧载荷**同一 inode** 的文件 → 旧清单记的 sha256。

    更新时没变的大文件是从旧载荷硬链接进 staging 的（``clone_payload_into``），内容就是
    旧清单记的那份，登记时不必再整读一遍算哈希。只认同一 inode：复制来的、被包覆盖的、
    预检时被重写的都是新 inode，照常重算。被写穿过（``damaged``）的载荷由调用方不传。
    """

    result: dict[str, str] = {}
    old_root = Path(old_payload_dir)
    staging = Path(staging)
    for rel, entry in manifest_files(old_manifest).items():
        digest = entry.get("sha256")
        if not digest:
            continue
        try:
            current = os.stat(staging / rel)
            if current.st_nlink < 2:
                continue
            previous = os.stat(old_root / rel)
        except OSError:
            continue
        if (current.st_ino, current.st_dev) == (previous.st_ino, previous.st_dev):
            result[rel] = str(digest)
    return result


@dataclass
class FinalizeResult:
    hashes: dict[str, str] = field(default_factory=dict)
    ingested_files: int = 0
    ingested_bytes: int = 0


def _iter_files(root: Path) -> Iterator[tuple[str, Path]]:
    def _error(exc: OSError) -> None:
        raise PayloadError(f"读不了目录：{exc.filename}: {exc}") from exc

    for current, dir_names, file_names in os.walk(root, onerror=_error):
        dir_names.sort()
        base = Path(current)
        # 相对路径每个目录只算一次、文件名直接拼：以前每个文件一次 relative_to，
        # MaaFgo 这类上万文件的载荷登记时是个大头。os.walk 给的 current 就是 root 拼出来的，
        # 与 relative_to(root).as_posix() 结果相同。
        rel_dir = os.path.relpath(current, root).replace(os.sep, "/")
        prefix = "" if rel_dir == "." else f"{rel_dir}/"
        for name in sorted(file_names):
            path = base / name
            if path.is_symlink():
                raise PayloadError(f"载荷里不允许符号链接：{path}")
            yield f"{prefix}{name}", path


def finalize(
    staging: Path,
    *,
    blob_store: RuntimeBlobStore | None = None,
    private: Iterable[str] = (),
    check_cancel: Callable[[], None] | None = None,
) -> FinalizeResult:
    """登记前的收尾：剔掉运行期目录与视图标记，把还私有的共用候选就地入库。

    ``check_cancel`` 在每个文件之前调一次（由它抛调用方的取消异常）。停在两个文件之间是
    安全的：:meth:`RuntimeBlobStore.ingest_in_place` 每个文件要么整个入库（库里的名字与
    staging 里的是同一 inode，内容一个字节不写），要么原样不动；临时名带
    ``_TEMP_SUFFIX``。staging 随后被丢掉，已入库的 blob 只剩库里一个链接（``st_nlink == 1``），
    与临时名一起由启动期的 ``collect_garbage`` 收走——与「finalize 做完后再取消」留下的状态
    是同一种，只是少一些。
    """

    staging = Path(staging)
    for entry in list(staging.iterdir()):
        if entry.is_dir() and entry.name.casefold() in PAYLOAD_STRIP_ROOT_DIRS:
            remove_tree(entry)
    marker = staging / VIEW_MARKER_FILE_NAME
    if os.path.lexists(marker):
        marker.unlink()

    result = FinalizeResult()
    if blob_store is None:
        return result
    private_list = tuple(private)
    for rel, path in _iter_files(staging):
        if check_cancel is not None:
            check_cancel()
        info = path.stat()
        if info.st_nlink != 1 or not is_shared_path(rel, info.st_size, private_list):
            continue
        placed = blob_store.ingest_in_place(path)
        if placed.digest:
            result.hashes[rel] = placed.digest
        if placed.action == "linked":
            result.ingested_files += 1
            result.ingested_bytes += placed.size
    return result


# --------------------------------------------------------------------------
# 登记
# --------------------------------------------------------------------------


@dataclass
class RegisterResult:
    payload_id: str
    latest_id: str
    created: bool
    advanced: bool
    manifest: dict[str, Any]
    # latest 指的载荷在不在本机；不在时调用方先切到这次登记的那份。
    latest_available: bool = True

    @property
    def target_id(self) -> str:
        """视图该切到的载荷：组的 latest；它丢了就先用这次登记的。"""

        return self.latest_id if self.latest_available else self.payload_id


def _safe_version(version: str) -> str:
    text = _VERSION_UNSAFE_RE.sub("_", str(version or "").strip()).strip("._-")
    return text[:64] or "0"


def content_id(version: str, files: Mapping[str, Mapping[str, Any]]) -> str:
    """载荷 id：只由 version 与 ``files{rel: (sha256, size)}`` 决定。"""

    canonical = canonical_json(
        {
            "version": str(version or ""),
            "files": {
                rel: {"sha256": entry["sha256"], "size": int(entry["size"])}
                for rel, entry in files.items()
            },
        }
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:8]
    return f"{_safe_version(version)}-{digest}"


def _now_text() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _merge_existing_manifest(
    existing: Mapping[str, Any],
    files: Mapping[str, Mapping[str, Any]],
    *,
    source: Mapping[str, Any],
    version: str,
    projection_revision: int,
    release_check: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], bool]:
    """同 id 的载荷已在（内容相同、目录不动）：只把这次登记带来的事实并进既有清单。

    返回 (合并后的清单, 有没有改动)；没有改动时 ``files`` 不重写，与既有清单相同。
    """

    merged = dict(existing)
    merged_files = manifest_files(existing)
    changed = False
    for rel, entry in files.items():
        current = merged_files.get(rel)
        if (
            current is not None
            and entry["origin"] == ORIGIN_PACKAGE
            and current["origin"] != ORIGIN_PACKAGE
        ):
            current["origin"] = ORIGIN_PACKAGE
            changed = True
    if (
        str(source.get("kind") or "") == "update"
        and str((existing.get("source") or {}).get("kind") or "") != "update"
    ):
        # 同一份内容这次有更新器清单背书：来源升成 update（下次更新可要差量包）。
        # 与 origin 合并同一口径，结果不取决于谁先登记。
        merged["source"] = dict(source)
        changed = True
    if projection_revision > _non_negative_int(existing.get(PROJECTION_REVISION_FIELD)):
        # 同一份内容按新规则又建出了一遍：它本来就是完整的，记上。
        merged[PROJECTION_REVISION_FIELD] = int(projection_revision)
        changed = True
    if (
        release_check
        and release_verified({"version": version, RELEASE_CHECK_FIELD: release_check})
        and not release_verified(existing)
    ):
        # 同一份内容这次核对过发行包：记上（同版本例外三据此判断）。
        merged[RELEASE_CHECK_FIELD] = dict(release_check)
        changed = True
    if changed:
        merged["files"] = merged_files
    return merged, changed


def register(
    root: Path,
    staging: Path,
    *,
    lineage: str,
    channel: str,
    source: Mapping[str, Any],
    by: str,
    version: str | None = None,
    lineage_info: Mapping[str, Any] | None = None,
    known_hashes: Mapping[str, str] | None = None,
    origins: Mapping[str, str] | None = None,
    bundled: Mapping[str, Any] | None = None,
    projection_revision: int = 0,
    always_advance: bool = False,
    version_checked: bool = False,
    misnumbered_rollback: bool = False,
    release_check: Mapping[str, Any] | None = None,
) -> RegisterResult:
    """把 staging 登记成载荷并推进 ``latest[channel]``。

    - 同 id 已存在：丢弃 staging、既有目录不动，只把清单里的 ``origin`` 合并（``package``
      胜过 ``import``）。
    - 换不换 ``latest[channel]`` 只由 :func:`decide_latest` 按有序规则表 :data:`LATEST_RULES`
      判定（下面几条是它的摘要，细节以规则函数的说明为准）。
    - ``latest[channel]`` **只在版本严格更高时前进**；版本相同而 id 不同时保留既有 id
      （新建的这份不登记为 latest，等启动期回收）。返回的 ``latest_id`` 就是调用方该把
      视图切到的那个。``latest`` 指向的载荷不完整（目录丢了，或清单没了 / 读不出，见
      :func:`payload_complete`）时，这份不比它旧就换成这份。
    - 同版本例外一：既有 latest 自带的 MaaFramework 在本机加载不了、这份能加载
      （见 :func:`_replaces_unloadable_latest`），换成这份。
    - 同版本例外二：这份按更新的投影规则建（``projection_revision`` 比 latest 的有效规则
      版本高，见 :func:`_replaces_older_projection_latest`），换成这份。
    - 同版本例外三：这份已与官方发行包核对过、latest 是导入来的又没核对过（见
      :func:`_replaces_unverified_latest`；更新得来的 latest 视同核对过），换成这份——资源
      目录里留着旧版本文件的 latest 靠它被同版本的重新导入或运行时清理顶掉。

    ``release_check``：这份载荷与官方发行包的核对记录，写进清单的 ``releaseCheck``（同 id
    已存在时，这份核对过而既有的没有才补上）。

    ``projection_revision``：这份载荷按哪版投影规则算完整，记进清单；0 不记（旧规则）。

    ``always_advance``：不比版本，这次登记的就是 ``latest[channel]``。只给开发者模式的脚本
    私有渠道用（宿主侧 ``dev:<视图名>``，组里只有那一个脚本、来源目录就是真相，版本号
    不变的本地修改也要换上去）；其余渠道一律不传，上面几条语义不变。

    ``misnumbered_rollback``：手动更新把项目发错的高主版本号拉回权威源的版本（更新器的
    ``misnumbered_rollback`` 候选包）。这份比组版本旧，按版本比推不动 latest；只在 latest
    正是那种发错的版本——主版本号比这份高、且不是预发布——时顶替它。下载期间别人登记了
    同一主版本里更新的版本，照常不倒退。

    「版本更高」的比法：``version_checked``（更新器传：它已按 ``_is_remote_newer`` 确认
    目标比组版本新）沿用 :func:`version_newer`；其余（导入、采纳、补齐）用
    :func:`_version_strictly_newer`——非 PEP 440 的版本号比不出先后时不前进，免得导入
    一个更旧的目录把整组降级。
    """

    staging = Path(staging)
    channel = str(channel or "").strip()
    if not channel:
        raise PayloadError("登记载荷需要渠道")
    if version is None:
        version = str(read_project_interface(staging).get("version") or "")
    default_origin = (
        ORIGIN_PACKAGE if str(source.get("kind") or "") == "update" else ORIGIN_IMPORT
    )
    hashes = dict(known_hashes or {})
    files: dict[str, dict[str, Any]] = {}
    for rel, path in _iter_files(staging):
        digest = hashes.get(rel) or sha256_file(path)
        files[rel] = {
            "sha256": digest,
            "size": path.stat().st_size,
            "origin": str((origins or {}).get(rel) or default_origin),
        }
    payload_id = content_id(version, files)
    fingerprint = project_fingerprint(staging)
    if fingerprint is None:
        raise PayloadError(f"算不出载荷指纹：{staging}")
    manifest: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "id": payload_id,
        "lineage": lineage,
        "version": version,
        "channel": channel,
        "source": dict(source),
        "builtAt": _now_text(),
        "fingerprint": fingerprint,
        "bundledMaaFW": str((bundled or {}).get("maafw") or ""),
        "bundledPython": str((bundled or {}).get("python") or ""),
        "files": files,
    }
    if projection_revision:
        manifest[PROJECTION_REVISION_FIELD] = int(projection_revision)
    if release_check:
        manifest[RELEASE_CHECK_FIELD] = dict(release_check)

    target = payload_dir(root, lineage, payload_id)
    manifest_file = manifest_path(root, lineage, payload_id)
    with lineage_lock(root, lineage):
        existing = _read_json(manifest_file) if target.is_dir() else None
        if existing is not None:
            created = False
            manifest, changed = _merge_existing_manifest(
                existing,
                files,
                source=source,
                version=version,
                projection_revision=projection_revision,
                release_check=release_check,
            )
            if changed:
                write_json_atomic(manifest_file, manifest)
            remove_tree(staging)
        else:
            created = True
            if target.exists():
                # 目录在、清单没了：不可信的半成品，换掉。
                remove_tree(target)
            write_json_atomic(manifest_file, manifest)
            try:
                os.rename(staging, target)
            except OSError:
                try:
                    manifest_file.unlink()
                except OSError:
                    pass
                raise

        data = read_lineage(root, lineage)
        for info_key, info_value in (lineage_info or {}).items():
            if str(info_value or "").strip():
                data[info_key] = str(info_value)
        current_latest = data["latest"].get(channel)
        if always_advance and not is_private_channel(channel):
            # 不变量（AGENTS.md「跟随来源目录」）：always_advance 只给开发者模式的私有渠道用。
            # 违反时照旧前进（不改行为），只留一行告警，免得普通渠道被一份不比版本的登记推着走
            # 而没人察觉。
            logger.warning(
                "谱系 %s 渠道 %s 不是私有渠道却按 always_advance 登记 %s（应只给开发者模式用）",
                lineage,
                channel,
                payload_id,
            )
        facts = _latest_facts(
            root,
            lineage,
            current_latest,
            payload_id=payload_id,
            version=version,
            manifest=manifest,
            candidate_dir=target,
            always_advance=always_advance,
            version_checked=version_checked,
            misnumbered_rollback=misnumbered_rollback,
        )
        decision = decide_latest(facts)
        advanced = decision.advance
        logger.debug(
            "谱系 %s 渠道 %s 登记 %s：%s latest（规则 %s，原 latest %s）",
            lineage,
            channel,
            payload_id,
            "推进" if advanced else "保留",
            decision.rule,
            facts.latest_id or "无",
        )
        if decision.rule == RULE_LATEST_INCOMPLETE and not advanced:
            logger.warning(
                "谱系 %s 渠道 %s 的 latest 载荷 %s 不在本机或不完整，新登记的 %s 更旧，"
                "保留原 latest",
                lineage,
                channel,
                facts.latest_id,
                payload_id,
            )
        if advanced:
            data["latest"][channel] = {
                "id": payload_id,
                "version": version,
                "source": dict(source),
                "by": by,
                "at": _now_text(),
            }
        elif (
            isinstance(current_latest, Mapping)
            and str(current_latest.get("id") or "") == payload_id
            and str(manifest.get("source", {}).get("kind") or "") == "update"
        ):
            # 同一份内容的来源刚升成 update：latest 记的来源跟着清单走。
            data["latest"][channel] = {
                **dict(current_latest),
                "source": dict(manifest["source"]),
            }
        write_lineage(root, lineage, data)
        latest_id = str(data["latest"][channel]["id"])
        latest_available = payload_complete(root, lineage, latest_id)
    return RegisterResult(
        payload_id=payload_id,
        latest_id=latest_id,
        created=created,
        advanced=bool(advanced),
        manifest=manifest,
        latest_available=latest_available,
    )


# --------------------------------------------------------------------------
# 组 latest 换不换：有序规则表（纯判定）
# --------------------------------------------------------------------------
#
# 「只前进」与它的全部例外都在这一处：:func:`register` 把比较双方的事实收进
# :class:`LatestFacts`，:func:`decide_latest` 按 :data:`LATEST_RULES` 的顺序逐条看，第一条
# 给出结论的规则说了算，都不管就保留原 latest（``keep``）。迁移时「同版本多份挑一份」
# （:func:`settle_same_version_latest`）的排序键 :func:`same_version_sort_key` 也在这里，
# 与登记时的同版本例外同一口径。规则本身不碰盘：加载性由调用方以按需探测的函数传进来，
# 走到要看它的规则才调用（与短路求值的顺序一致）。

LoadableProbe = Callable[[], "bool | None"]

RULE_ALWAYS_ADVANCE = "always-advance"
RULE_NO_LATEST = "no-latest"
RULE_LATEST_INCOMPLETE = "latest-incomplete"
RULE_NEWER = "newer"
RULE_MISNUMBERED_ROLLBACK = "misnumbered-rollback"
RULE_UNLOADABLE_LATEST = "unloadable-latest"
RULE_OLDER_PROJECTION = "older-projection"
RULE_UNVERIFIED_LATEST = "unverified-latest"
RULE_KEEP = "keep"


def _loadability_unknown() -> bool | None:
    return None


@dataclass(frozen=True)
class LatestFacts:
    """登记时比较「这份」（candidate）与组 ``latest[channel]`` 的全部事实。

    ``latest_id`` 为空表示组里还没有 latest（这时其余 ``latest_*`` 不看）。
    ``latest_complete``：latest 指的载荷在本机完整（:func:`payload_complete`）。
    ``*_loadable``：自带的 MaaFramework 在本机能不能加载（True / False / None 读不出），
    零参函数，按需调用。
    """

    version: str
    payload_id: str
    manifest: Mapping[str, Any]
    latest_id: str = ""
    latest_version: str = ""
    latest_manifest: Mapping[str, Any] | None = None
    latest_complete: bool = True
    always_advance: bool = False
    version_checked: bool = False
    misnumbered_rollback: bool = False
    candidate_loadable: LoadableProbe = _loadability_unknown
    latest_loadable: LoadableProbe = _loadability_unknown

    @property
    def same_id(self) -> bool:
        return self.latest_id == self.payload_id

    @property
    def same_version(self) -> bool:
        """latest 不比这份新（:func:`version_newer` 口径）。同版本例外只在这时才看；这份
        确实更新的情况在前面的 ``newer`` 规则就定了。"""

        return not version_newer(self.latest_version, self.version)


@dataclass(frozen=True)
class LatestDecision:
    advance: bool
    # 定下结论的规则（``LATEST_RULES`` 里的名字，都不管时是 ``keep``）
    rule: str


# 一条规则：返回 True（前进）/ False（保留）即为结论，None 表示不管、交给下一条。
LatestRule = Callable[[LatestFacts], "bool | None"]


def _misnumbered_rollback_applies(facts: LatestFacts) -> bool:
    """手动更新的回退候选，且 latest 正是发错的高主版本号（:func:`_misnumbered_above`）。
    自动更新不传 ``misnumbered_rollback``，所以从不回退。"""

    return facts.misnumbered_rollback and _misnumbered_above(
        facts.latest_version, facts.version
    )


def _swaps_loadable_for_unloadable(facts: LatestFacts) -> bool:
    """这份自带的 MaaFramework 在本机加载不了、而 latest 的能加载（或读不出）。同版本例外
    二、三里的「例外中的例外」：重新导入一份别的架构的包不该把组换坏。"""

    return facts.candidate_loadable() is False and facts.latest_loadable() is not False


def _rule_always_advance(facts: LatestFacts) -> bool | None:
    """开发者模式的私有渠道：不比版本，这次登记的就是 latest（AGENTS.md「跟随来源目录」）。"""

    return True if facts.always_advance else None


def _rule_no_latest(facts: LatestFacts) -> bool | None:
    """组里还没有 latest：这份就是。"""

    return None if facts.latest_id else True


def _rule_latest_incomplete(facts: LatestFacts) -> bool | None:
    """latest 指的目录丢了（或只剩目录、清单没了 / 读不出——同样建不了视图、当不了更新
    基准）：只有这份不比它旧（或正是发错版本号的回退）才顶上去，否则组会后退；保留原
    latest，缺失的载荷由自愈 / 迁移处理。这条给出终局结论，后面的规则不再看。"""

    if facts.latest_complete:
        return None
    return not version_newer(
        facts.latest_version, facts.version
    ) or _misnumbered_rollback_applies(facts)


def _rule_newer(facts: LatestFacts) -> bool | None:
    """「只前进」本身：这份版本更高才前进。``version_checked``（更新器已按
    ``_is_remote_newer`` 确认过）沿用 :func:`version_newer`；其余（导入、采纳、补齐）用
    :func:`_version_strictly_newer`——非 PEP 440 的版本号比不出先后时不前进。"""

    newer = (
        version_newer(facts.version, facts.latest_version)
        if facts.version_checked
        else _version_strictly_newer(facts.version, facts.latest_version)
    )
    return True if newer else None


def _rule_misnumbered_rollback(facts: LatestFacts) -> bool | None:
    """「只前进」的例外：手动更新把项目发错的高主版本号拉回权威源的版本，只在 latest 是
    主版本号更高的正式版时顶替它（判定见 ``updater._is_misnumbered_current``）。"""

    return True if _misnumbered_rollback_applies(facts) else None


def _replaces_unloadable_latest(facts: LatestFacts) -> bool:
    """同版本例外一：latest 自带的 MaaFramework 在本机加载不了，这份能加载。

    PE 架构不符——旧版在来源 ``runtimes/`` 同时带 win-arm64 与 win-x64 时按名字选中了
    arm64，x64 机器上副本只剩 arm64。不开这个口子，「在托管页重新导入」永远换不掉坏的那份，
    只能等项目出新版本。两边都读不出架构、或都能 / 都不能加载时照旧不换。

    依赖不齐同样算加载不了：差量更新让 runner 换到只有几个 DLL 的目录（MAA_bbb v1.13.20
    的 ``runtimes/win-x64``），更新器按全量包重装同一版本时靠这条顶替坏的那份。
    """

    if facts.same_id or not facts.same_version:
        return False
    if facts.latest_loadable() is not False:
        return False
    return facts.candidate_loadable() is True


def _replaces_older_projection_latest(facts: LatestFacts) -> bool:
    """同版本例外二：这份按更新的投影规则建。

    旧规则漏装了文件的载荷（MaaFgo v2.0.03 的 ``agent/battle/runtime/``）按同一版本补齐后
    重新登记、或用户按新规则重新导入同一版本：不开这个口子，同版本永远换不掉，运行前
    检查还会说「已是最新」。看规则版本：这份清单记的 ``projectionRevision`` 比 latest
    的有效规则版本（:func:`projection_revision_of`，含「按新规则查过没缺文件」）高才换；
    但这份自带的 MaaFramework 在本机加载不了、latest 的能加载时不换
    （:func:`_swaps_loadable_for_unloadable`）。
    """

    if facts.same_id or not facts.same_version or facts.latest_manifest is None:
        return False
    candidate = _non_negative_int(facts.manifest.get(PROJECTION_REVISION_FIELD))
    if candidate <= projection_revision_of(facts.latest_manifest):
        return False
    return not _swaps_loadable_for_unloadable(facts)


def _replaces_unverified_latest(facts: LatestFacts) -> bool:
    """同版本例外三：这份核对过官方发行包，latest 是没核对过的导入。

    导入目录里留着旧版本文件（被新包覆盖过的解压目录）时，登记出的载荷资源目录里多了
    新版本已删掉的 pipeline，节点重名让 MaaFramework 整包拒收；同版本重新导入以前顶不掉
    它，只能等项目出下一版。核对过（:func:`release_verified`：清掉了残留，或核对后本来就没有）
    而 latest 是导入来的、又没核对过（:func:`release_settled` 为假）才换。例外中的例外：
    更新得来的 latest 就是发行包的精确投影，视同核对过——核对不比内容，本地改过的导入不能
    顶掉原版；规则版本不能比 latest 低（否则迁移时会按 :func:`same_version_sort_key` 又换
    回去）；也不能是「本机加载不了换掉能加载的」。
    """

    if facts.same_id or not facts.same_version or facts.latest_manifest is None:
        return False
    if not release_verified(facts.manifest) or release_settled(facts.latest_manifest):
        return False
    if projection_revision_of(facts.manifest) < projection_revision_of(
        facts.latest_manifest
    ):
        return False
    return not _swaps_loadable_for_unloadable(facts)


def _advance_if(predicate: Callable[[LatestFacts], bool]) -> LatestRule:
    def rule(facts: LatestFacts) -> bool | None:
        return True if predicate(facts) else None

    rule.__doc__ = predicate.__doc__
    return rule


# 顺序就是优先级：规则返回 True / False 即为结论，None 交给下一条；都不管时保留（``keep``）。
LATEST_RULES: tuple[tuple[str, LatestRule], ...] = (
    (RULE_ALWAYS_ADVANCE, _rule_always_advance),
    (RULE_NO_LATEST, _rule_no_latest),
    (RULE_LATEST_INCOMPLETE, _rule_latest_incomplete),
    (RULE_NEWER, _rule_newer),
    (RULE_MISNUMBERED_ROLLBACK, _rule_misnumbered_rollback),
    (RULE_UNLOADABLE_LATEST, _advance_if(_replaces_unloadable_latest)),
    (RULE_OLDER_PROJECTION, _advance_if(_replaces_older_projection_latest)),
    (RULE_UNVERIFIED_LATEST, _advance_if(_replaces_unverified_latest)),
)


def decide_latest(facts: LatestFacts) -> LatestDecision:
    """组 latest 换不换成这次登记的这份：按 :data:`LATEST_RULES` 逐条看，第一条给出结论的
    说了算；都不管就保留原 latest。只看 ``facts``，不碰盘（加载性经传入的探测函数取）。"""

    for name, rule in LATEST_RULES:
        verdict = rule(facts)
        if verdict is not None:
            return LatestDecision(advance=bool(verdict), rule=name)
    return LatestDecision(advance=False, rule=RULE_KEEP)


def _loadable_probe(directory: Path) -> LoadableProbe:
    """``directory`` 自带的 MaaFramework 在本机能不能用，调用时才探测（读 PE 头与导入表：
    架构对不上、或依赖的 DLL 不在都算不能用）。"""

    def probe() -> bool | None:
        from app.task.MaaFW.tools.core.runner.environment import (
            project_runtime_usable_on_host,
        )

        return project_runtime_usable_on_host(directory)

    return probe


def _latest_facts(
    root: Path,
    lineage: str,
    current_latest: Any,
    *,
    payload_id: str,
    version: str,
    manifest: Mapping[str, Any],
    candidate_dir: Path,
    always_advance: bool,
    version_checked: bool,
    misnumbered_rollback: bool,
) -> LatestFacts:
    """:func:`register` 在谱系锁内收集比较事实。``always_advance`` 或组里还没有 latest 时
    不读 latest 的任何东西（与改造前相同）。"""

    latest_id = (
        str(current_latest.get("id") or "")
        if isinstance(current_latest, Mapping)
        else ""
    )
    facts = LatestFacts(
        version=version,
        payload_id=payload_id,
        manifest=manifest,
        latest_id=latest_id,
        always_advance=always_advance,
        version_checked=version_checked,
        misnumbered_rollback=misnumbered_rollback,
        candidate_loadable=_loadable_probe(candidate_dir),
    )
    if always_advance or not latest_id:
        return facts
    latest_dir = lineage_dir(root, lineage) / latest_id
    complete = payload_complete(root, lineage, latest_id)
    return replace(
        facts,
        latest_version=str(current_latest.get("version") or ""),
        latest_complete=complete,
        latest_manifest=(
            _read_json(manifest_path(root, lineage, latest_id)) if complete else None
        ),
        latest_loadable=_loadable_probe(latest_dir),
    )


def _same_version_rank(
    candidate: str, manifests: Mapping[str, Mapping[str, Any]]
) -> tuple[int, int, int, int, int, int]:
    """同版本多份载荷里挑谁当 latest 的排序键（越大越好；最后按 id 字典序兜底）。

    1. 按更新的投影规则建的优先（:func:`projection_revision_of`，与登记时的同版本例外
       同一口径，免得迁移又把补齐过的换回旧的）；
    2. 文件集合可以当成发行包的优先（:func:`release_settled`：核对过，或更新得来的；与登记
       时的同版本例外三同一口径：清掉残留的那份文件更少、又是被清理那份的子集，排在下面
       几条之前才不会被换回去）；
    3. ``source.kind=update``（有更新器清单背书）优先——核对过的导入与更新得来的原版并列
       第 2 条时由这一条定，原版不会被可能本地改过的导入换掉；
    4. 文件集合是其它几份的超集的优先（超过几份就记几分）；
    5. 文件数多、总字节大的优先。
    与登记顺序无关——迁移时登记顺序就是托管列表顺序，用户拖一下就会变。
    """

    manifest = manifests[candidate]
    files = manifest_files(manifest)
    keys = {rel.casefold() for rel in files}
    supersets = 0
    for other, other_manifest in manifests.items():
        if other == candidate:
            continue
        other_keys = {rel.casefold() for rel in manifest_files(other_manifest)}
        if other_keys < keys:
            supersets += 1
    is_update = int(str((manifest.get("source") or {}).get("kind") or "") == "update")
    total = sum(int(entry.get("size") or 0) for entry in files.values())
    return (
        projection_revision_of(manifest),
        int(release_settled(manifest)),
        is_update,
        supersets,
        len(files),
        total,
    )


def same_version_sort_key(
    candidate: str,
    manifests: Mapping[str, Mapping[str, Any]],
    loadable: Mapping[str, int],
) -> tuple[int, tuple[int, int, int, int, int, int], tuple[int, ...]]:
    """:func:`settle_same_version_latest` 挑同版本 latest 的排序键（降序取第一个）。

    最先看自带的 MaaFramework 在本机能不能加载（``loadable``：能或读不出记 1；与
    :func:`_replaces_unloadable_latest` 同一判据）——更新得来的坏 arm64 载荷不能因为
    「有清单背书」压过导入的好载荷；其次 :func:`_same_version_rank`；全部打平时按 id 升序。
    """

    return (
        loadable[candidate],
        _same_version_rank(candidate, manifests),
        _reverse_text(candidate),
    )


def settle_same_version_latest(
    root: Path,
    key: str,
    channel: str,
    *,
    candidate_ids: Iterable[str] | None = None,
) -> str | None:
    """``latest[channel]`` 所在版本有多份载荷时，确定地挑一份：本机能加载自带 MaaFramework
    的优先，其次按 :func:`_same_version_rank`。

    迁移先把全部副本登记完再调它（登记是「同版本保留先来的」，先来的可能是残缺的那份），
    然后才统一切换。返回换成的 id；没变返回 None。损坏（``damaged``）或目录不在的不参选。

    ``candidate_ids``：宿主已知属于本组的候选；给了则只在它们与当前 latest 中排名。
    不以清单的初次登记渠道推断共享载荷的组归属（同内容可被多个渠道复用）。
    """

    if is_private_channel(channel):
        # 私有渠道（开发者模式）每次导入的就是 latest，没有「同版本挑一份」这回事。
        return None
    with lineage_lock(root, key):
        data = read_lineage(root, key)
        entry = data["latest"].get(channel)
        if not isinstance(entry, Mapping) or not entry.get("id"):
            return None
        version = str(entry.get("version") or "").strip().lstrip("vV")
        if not version:
            return None
        damaged = {str(item) for item in data.get("damaged") or []}
        candidates = (
            None
            if candidate_ids is None
            else {str(item) for item in candidate_ids} | {str(entry["id"])}
        )
        manifests: dict[str, dict[str, Any]] = {}
        for payload_id in list_ids(root, key):
            if candidates is not None and payload_id not in candidates:
                continue
            if payload_id in damaged or not payload_dir(root, key, payload_id).is_dir():
                continue
            manifest = read_manifest(root, key, payload_id)
            if manifest is None:
                continue
            if str(manifest.get("version") or "").strip().lstrip("vV") != version:
                continue
            if (
                candidates is None
                and payload_id != str(entry["id"])
                and is_private_channel(str(manifest.get("channel") or ""))
            ):
                # 开发者模式导入建出来的载荷（来源目录里本地改过、版本号没变）不参选普通
                # 渠道的 latest：否则「文件多 / 规则新」会把同组的正式版换成某人的本地修改。
                # 显式候选已有宿主的组归属证明，不再按初次登记渠道排除共享载荷。
                continue
            manifests[payload_id] = manifest
        if len(manifests) < 2:
            return None
        from app.task.MaaFW.tools.core.runner.environment import (
            project_runtime_usable_on_host,
        )

        # 最先看自带的 MaaFramework 在本机能不能加载（与 _replaces_unloadable_latest 同一
        # 判据）：更新得来的坏 arm64 载荷不能因为「有清单背书」压过导入的好载荷。
        loadable = {
            pid: int(
                project_runtime_usable_on_host(payload_dir(root, key, pid)) is not False
            )
            for pid in manifests
        }
        chosen = sorted(
            manifests,
            key=lambda pid: same_version_sort_key(pid, manifests, loadable),
            reverse=True,
        )[0]
        if chosen == str(entry["id"]):
            return None
        data["latest"][channel] = {
            **dict(entry),
            "id": chosen,
            "version": str(manifests[chosen].get("version") or entry.get("version")),
            "source": dict(manifests[chosen].get("source") or {}),
            "at": _now_text(),
        }
        write_lineage(root, key, data)
        return chosen


def _reverse_text(text: str) -> tuple[int, ...]:
    """让 ``sorted(..., reverse=True)`` 在排序键打平时按 id **升序**取第一个。"""

    return tuple(-ord(char) for char in text)


# --------------------------------------------------------------------------
# 回收判定（删除由宿主做）
# --------------------------------------------------------------------------


def collect_unreferenced(
    root: Path,
    referenced: set[str],
    started_at: float,
    *,
    live_lineages: set[str] | None = None,
) -> list[Path]:
    """列出可以删的载荷目录与清单文件（以及整个谱系目录）。

    ``referenced`` 由宿主按引用集算：所有视图标记的 ``payload`` ∪ 未完成 journal 的
    ``to``，元素写 ``<lineage>/<id>``（:func:`payload_ref`）或裸 id。

    ``live_lineages``：还有视图（或未完成 journal）的谱系。给了的话，不在其中的谱系
    整个目录（全部载荷、``lineage.json``、预检备忘）都可回收；``latest[*]`` 只在谱系仍
    有视图时才算引用——没有脚本再用的项目不该因为「它是最新版」永远占着盘。不给则
    沿用旧口径：每个谱系的 ``latest[*]`` 都算引用。

    mtime 不早于 ``started_at`` 的（本进程起来之后才建 / 才登记过的）一律不收。
    """

    candidates: list[Path] = []
    for key in list_lineages(root):
        directory = lineage_dir(root, key)
        if live_lineages is not None and key not in live_lineages:
            # 只看谱系里的内容：锁文件每次加锁都会写 owner 信息（回收自己在锁内复核时也会），
            # 目录本身的修改时间随锁文件的创建变化；新登记的清单 / 载荷目录 / lineage.json
            # 自己就带着新的修改时间。
            try:
                newest = max(
                    [
                        entry.stat().st_mtime
                        for entry in directory.iterdir()
                        if entry.name != LINEAGE_LOCK_NAME
                    ]
                    or [0.0]
                )
            except (OSError, ValueError):
                continue
            if newest < started_at:
                candidates.append(directory)
            continue
        keep = set(referenced)
        for entry in read_lineage(root, key)["latest"].values():
            if isinstance(entry, Mapping) and entry.get("id"):
                keep.add(str(entry["id"]))
        names: set[str] = set()
        for entry in directory.iterdir():
            name = entry.name
            if entry.is_dir() and _PAYLOAD_ID_RE.fullmatch(name):
                names.add(name)
            elif entry.is_file() and name.endswith(".json"):
                stem = name[: -len(".json")]
                if _PAYLOAD_ID_RE.fullmatch(stem):
                    names.add(stem)
        for payload_id in sorted(names):
            if payload_id in keep or payload_ref(key, payload_id) in keep:
                continue
            paths = [directory / payload_id, directory / f"{payload_id}.json"]
            try:
                newest = max(
                    path.stat().st_mtime for path in paths if os.path.lexists(path)
                )
            except (OSError, ValueError):
                continue
            if newest >= started_at:
                continue
            candidates.extend(path for path in paths if os.path.lexists(path))
    return candidates


__all__ = [
    "LATEST_RULES",
    "LINEAGE_FILE_NAME",
    "ORIGIN_IMPORT",
    "ORIGIN_PACKAGE",
    "PAYLOAD_STRIP_ROOT_DIRS",
    "PRIVATE_CHANNEL_PREFIX",
    "PROJECTION_CHECK_CLEAN",
    "PROJECTION_CHECK_FIELD",
    "PROJECTION_REVISION_FIELD",
    "RELEASE_CHECK_CLEAN",
    "RELEASE_CHECK_FIELD",
    "FinalizeResult",
    "LatestDecision",
    "LatestFacts",
    "PackageBuild",
    "PayloadError",
    "RegisterResult",
    "SourceBuild",
    "add_private_path",
    "build_from_package",
    "build_from_source",
    "clone_payload_into",
    "collect_unreferenced",
    "content_id",
    "decide_latest",
    "finalize",
    "inherited_projection_revision",
    "is_private_channel",
    "latest",
    "lineage_dir",
    "lineage_identity",
    "lineage_info_from_interface",
    "lineage_key",
    "lineage_key_for_project",
    "lineage_lock",
    "linked_hashes",
    "list_ids",
    "list_lineages",
    "manifest_files",
    "manifest_path",
    "mark_damaged",
    "add_known_source",
    "lineage_by_known_source",
    "settle_same_version_latest",
    "payload_complete",
    "payload_dir",
    "payload_ref",
    "place_fresh",
    "private_paths",
    "projection_revision_of",
    "read_lineage",
    "read_manifest",
    "read_project_interface",
    "register",
    "release_settled",
    "release_verified",
    "remove_tree",
    "same_version_sort_key",
    "version_newer",
    "write_json_atomic",
    "write_lineage",
]
