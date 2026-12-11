"""从插件发现确认的包目录读取静态问题包规则。"""

import json
import math
import re
from collections import defaultdict
from collections.abc import Mapping

from app.models.config import PluginRecord
from app.plugin.types import PluginCodeDrift
from app.utils import get_logger

logger = get_logger("专项问题包规则")
_MAX_RULE_BYTES = 32 * 1024
_CONFIG_TYPE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,99}")


def _read_package_rules(record: PluginRecord) -> str | None:
    if (
        record._project_dir is None
        or not record.info.import_name
        or record.info.code_drift == PluginCodeDrift.PACKAGE_REMOVED
    ):
        return None
    package = record._project_dir.resolve() / record.info.import_name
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
    return contents.decode("utf-8")


def _reject_non_json_number(value: str) -> None:
    raise ValueError(f"不支持的 JSON 数值: {value}")


def _parse_finite_number(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("JSON 数值超出有限范围")
    return number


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
            raw = _read_package_rules(record)
            if raw is None:
                continue
            document = json.loads(
                raw,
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
            if not isinstance(config_type, str) or not _CONFIG_TYPE.fullmatch(
                config_type
            ):
                raise ValueError("配置类型无效")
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
