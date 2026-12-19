"""通知文案在宿主组装时选择，不改模板、渠道标识或诊断日志。"""

import json
from collections.abc import Sequence

from app.core import Config
from app.core.notify.notification_text import (
    DEFAULT_TEXT,
    LOCALE_TEXT,
    NotificationText,
)
from app.models.notification.channel import NotificationDeliveryError
from app.models.notification.report import TaskResultReport


def read_notification_text() -> NotificationText:
    """只读 Electron 在宿主保存的语言。设置丢失时保持原有简中文案。"""
    # 任务通知没有当前浏览器；不使用客户端请求头或服务进程的系统语言。
    try:
        document = json.loads(
            (Config.config_path / "frontend_config.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError, RecursionError):
        return DEFAULT_TEXT
    language = document.get("language") if isinstance(document, dict) else None
    return (
        LOCALE_TEXT.get(language, DEFAULT_TEXT)
        if isinstance(language, str)
        else DEFAULT_TEXT
    )


def channel_names(labels: Sequence[str], text: NotificationText) -> str:
    """仅本地化内置渠道的显示名称，不修改配置名称或实际投递结果。"""
    if text is DEFAULT_TEXT:
        return "、".join(labels)

    def display(label: str) -> str:
        for prefix, localized in (
            ("全局", text.global_scope),
            ("用户", text.account_scope),
        ):
            if not label.startswith(prefix):
                continue
            name = label.removeprefix(prefix)
            fixed_name = {
                "系统": text.system,
                "邮件": text.mail,
                " QQ（官方机器人）": text.qq,
                " 中国移动5G短信": text.mobile,
                " Koishi": "Koishi",
                " ServerChan": "ServerChan",
            }.get(name)
            if fixed_name is not None:
                return f"{localized} {fixed_name}"
            if name.startswith(" Webhook "):
                return localized + name
        return label

    return text.separator.join(map(display, labels))


def webhook_error(error: Exception, text: NotificationText) -> str:
    """面向用户的说明按错误类别选文案；协议细节和诊断仍在原日志。"""
    if text is DEFAULT_TEXT:
        return f"Webhook测试失败: {error}"
    if isinstance(error, NotificationDeliveryError):
        status = getattr(error, "status_code", None)
        if isinstance(status, int):
            return text.http_error.format(status=status)
        if error.kind == "rejected":
            return text.rejected
        if error.kind == "transport":
            return text.connection_failed
        if error.kind == "configuration":
            return text.invalid_settings
    if isinstance(error, ValueError):
        return text.invalid_settings
    return text.operation_failed


def report_titles(
    title: str, report: TaskResultReport, text: NotificationText
) -> tuple[str, str]:
    """只改匹配内置格式的任务报告标题；账号名、自定义标题和显式摘要不变。"""
    if text is DEFAULT_TEXT:
        return title, report.summary_title or title.replace(
            "报告", "存在异常" if report.uncompleted_count > 0 else "已完成！"
        )

    script = report.template_fields.get("script_name")
    if (
        not isinstance(script, str)
        or report.template_fields.get("title") != "自动代理任务报告"
    ):
        return title, report.summary_title or title
    suffix = DEFAULT_TEXT.report_title.format(script=script)
    if not title.endswith(f" | {suffix}"):
        return title, report.summary_title or title
    prefix = title.removesuffix(suffix)
    summary = (
        text.report_incomplete if report.uncompleted_count else text.report_complete
    )
    return prefix + text.report_title.format(script=script), report.summary_title or (
        prefix + summary.format(script=script)
    )
