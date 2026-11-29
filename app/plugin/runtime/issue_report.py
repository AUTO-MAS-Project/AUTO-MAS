"""从插件发现确认的包目录读取静态问题包规则。"""

from app.core import Config
from app.plugin.types import PluginCodeDrift

_MAX_RULE_BYTES = 32 * 1024


def read_package_issue_report_rules(plugin_name: str) -> str | None:
    """读取包根规则，插件禁用或导入失败时仍可读取。"""
    record = Config.plugin_registry.by_name(plugin_name)
    if (
        record is None
        or record._project_dir is None
        or not record.info.import_name
        or record.info.code_drift == PluginCodeDrift.PACKAGE_REMOVED
    ):
        return None
    package = (record._project_dir / record.info.import_name).resolve()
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
