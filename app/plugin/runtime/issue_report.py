"""从插件发现确认的包目录读取静态问题包规则。"""

import json
import math
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from pathlib import Path

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from app.models.config import PluginRecord
from app.plugin.types import PluginCodeDrift
from app.utils import get_logger

logger = get_logger("专项问题包规则")
_MAX_RULE_BYTES = 32 * 1024
_CONFIG_TYPE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,99}")
_ARCHIVE_PREFIX = re.compile(r"[A-Za-z0-9_-]{1,64}")
# 仅用于把有存量安装的专项切到带齐规则的 wheel。新专项由静态声明发现。
_ISSUE_REPORT_CUTOVER = frozenset(
    {
        "bettergi_adapter",
        "hsr_adapter",
        "m9a_adapter",
        "maa_adapter",
        "maaend_adapter",
        "maafw_adapter",
        "mss_adapter",
        "oknte_adapter",
        "okww_adapter",
        "whimbox_adapter",
        "zzzod_adapter",
    }
)


def _read_package_rule(package: Path) -> dict | None:
    rule_file = package / "issue-report.json"
    try:
        resolved = rule_file.resolve(strict=True)
    except FileNotFoundError:
        return None
    if resolved != rule_file or not resolved.is_file():
        raise ValueError("问题包规则必须是包根目录内的普通文件")
    with resolved.open("rb") as stream:
        contents = stream.read(_MAX_RULE_BYTES + 1)
    if len(contents) > _MAX_RULE_BYTES:
        raise ValueError("问题包规则文件过大")
    document = json.loads(
        contents.decode("utf-8"),
        parse_constant=_reject_non_json_number,
        parse_float=_parse_finite_number,
    )
    if (
        not isinstance(document, dict)
        or type(document.get("version")) is not int
        or document["version"] != 1
        or not isinstance(document.get("reports"), list)
        or len(document["reports"]) != 1
    ):
        raise ValueError("须声明一个版本为 1 的专项问题包")
    rule = document["reports"][0]
    config_type = rule.get("configType") if isinstance(rule, dict) else None
    if not isinstance(config_type, str) or not _CONFIG_TYPE.fullmatch(config_type):
        raise ValueError("配置类型无效")
    return rule


def _reject_non_json_number(value: str) -> None:
    raise ValueError(f"不支持的 JSON 数值: {value}")


def _parse_finite_number(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("JSON 数值超出有限范围")
    return number


def report_packages_needing_upgrade(
    records: Iterable[PluginRecord],
    *,
    package_root: Path,
    installed_versions: Mapping[str, str],
) -> dict[str, Version]:
    """列出已安装、未随声明切换的官方专项。用于启动求解和候选目录复核。"""
    pending = {}
    for record in records:
        name = record.info.plugin_name
        package = canonicalize_name(record.info.package_name)
        version = installed_versions.get(package)
        if (
            record.info.source != "installed"
            or name not in _ISSUE_REPORT_CUTOVER
            or package != f"auto-mas-{name.replace('_', '-')}"
            or not version
        ):
            continue
        try:
            current = Version(version)
        except InvalidVersion:
            continue

        try:
            rule = _read_package_rule(package_root.resolve() / record.info.import_name)
        except (OSError, ValueError, RuntimeError) as error:
            logger.debug(f"检查 {name} 的专项问题包规则失败: {error}")
            rule = None
        if rule is not None:
            display_name, prefix = rule.get("displayName"), rule.get("archivePrefix")
            if (
                isinstance(display_name, str)
                and display_name.strip()
                and len(display_name.encode("utf-16-le", errors="surrogatepass")) <= 128
                and all(ord(char) >= 32 and ord(char) != 127 for char in display_name)
                and isinstance(prefix, str)
                and _ARCHIVE_PREFIX.fullmatch(prefix)
            ):
                continue
        pending[package] = current
    return pending


def installed_issue_report_rules(
    records: tuple[PluginRecord, ...], *, registered_types: Mapping[str, str]
) -> dict[str, dict]:
    """索引唯一、归属一致的规则。用已登记类型核对声明，故障包可按安装记录核对。"""
    owners: defaultdict[str, set[str]] = defaultdict(set)
    for record in records:
        script_type = record.info.config_types.get("script")
        if script_type:
            owners[script_type].add(record.info.plugin_name)
    active_by_owner: defaultdict[str, set[str]] = defaultdict(set)
    for config_type, plugin_name in registered_types.items():
        owners[config_type].add(plugin_name)
        active_by_owner[plugin_name].add(config_type)

    claims: defaultdict[str, list[dict]] = defaultdict(list)
    for record in records:
        name = record.info.plugin_name
        script_type = record.info.config_types.get("script")
        try:
            if (
                record._project_dir is None
                or not record.info.import_name
                or record.info.code_drift == PluginCodeDrift.PACKAGE_REMOVED
            ):
                continue
            rule = _read_package_rule(
                record._project_dir.resolve() / record.info.import_name
            )
            if rule is None:
                continue
            config_type = rule["configType"]
            active_types = active_by_owner.get(name)
            if (
                (active_types and config_type not in active_types)
                or (script_type and config_type != script_type)
                or (owners[config_type] and owners[config_type] != {name})
            ):
                raise ValueError("问题包专项与插件配置归属不一致")
            claims[config_type].append({"pluginName": name, "rule": rule})
        except (OSError, ValueError, RuntimeError) as error:
            logger.warning(f"跳过 {name} 的专项问题包规则: {error}")

    return {
        config_type: candidates[0]
        for config_type, candidates in claims.items()
        if len(candidates) == 1
    }
