"""宿主通知文案，不属于客户端 Vue I18n 词表。"""

from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True, slots=True)
class NotificationText:
    webhook_title: str
    webhook_body: str
    webhook_success: str
    http_error: str
    rejected: str
    connection_failed: str
    invalid_settings: str
    test_title: str
    test_body: str
    test_accepted: str
    test_failed: str
    test_no_target: str
    operation_failed: str
    notice_failed: str
    notice_partial: str
    notice_channels: str
    report_title: str
    report_incomplete: str
    report_complete: str
    report_body: str
    report_counts: str
    stats_title: str
    stats_start: str
    stats_end: str
    stats_result: str
    stats_done: str
    global_scope: str
    account_scope: str
    system: str
    mail: str
    qq: str
    mobile: str
    separator: str


LOCALE_TEXT: Final = {
    "zh-CN": NotificationText(
        webhook_title="AUTO-MAS Webhook测试",
        webhook_body="这是一条测试消息，如果您收到此消息，说明Webhook配置正确！",
        webhook_success="操作成功",
        http_error="发送目标返回 HTTP {status}。",
        rejected="发送目标拒绝了这条消息。",
        connection_failed="无法连接发送目标。",
        invalid_settings="请检查 Webhook URL 和配置。",
        test_title="AUTO-MAS测试通知",
        test_body=(
            "这是 AUTO-MAS 外部通知测试信息。如果你看到了这段内容，说明 AUTO-MAS "
            "的通知功能已经正确配置且可以正常工作！"
        ),
        test_accepted="测试通知已提交至：{channels}",
        test_failed="部分通知发送失败: {channels}",
        test_no_target="没有已启用的通知渠道，请先完成绑定并开启通知",
        operation_failed="通知发送失败，请查看日志。",
        notice_failed="通知发送失败",
        notice_partial="部分通知发送失败",
        notice_channels="发送失败的渠道：{channels}",
        report_title="{script}的自动代理任务报告",
        report_incomplete="{script}的自动代理任务存在异常",
        report_complete="{script}的自动代理任务已完成！",
        report_body=(
            "任务开始时间: {start}, 结束时间: {end}\n"
            "已完成数: {completed}, 未完成数: {incomplete}\n\n{result}"
        ),
        report_counts="已完成账号数: {completed}, 未完成账号数: {incomplete}",
        stats_title="{account} 的自动代理统计报告",
        stats_start="开始时间",
        stats_end="结束时间",
        stats_result="通用脚本执行结果",
        stats_done="代理任务全部完成",
        global_scope="全局",
        account_scope="用户",
        system="系统",
        mail="邮件",
        qq="QQ（官方机器人）",
        mobile="中国移动5G短信",
        separator="、",
    ),
    "en-US": NotificationText(
        webhook_title="AUTO-MAS Webhook Test",
        webhook_body="If you received this message, your Webhook is configured correctly.",
        webhook_success="Webhook test succeeded.",
        http_error="The destination returned HTTP {status}.",
        rejected="The destination rejected the message.",
        connection_failed="Could not connect to the destination.",
        invalid_settings="Check the Webhook URL and settings.",
        test_title="AUTO-MAS Test Notification",
        test_body="If you received this message, AUTO-MAS notifications are configured correctly.",
        test_accepted="Test notification submitted to: {channels}",
        test_failed="Could not send the test notification to: {channels}",
        test_no_target="No notification channels are enabled. Configure and enable a channel first.",
        operation_failed="Could not send the notification. Check the logs for details.",
        notice_failed="Notification delivery failed",
        notice_partial="Some notifications could not be sent",
        notice_channels="Channels that failed: {channels}",
        report_title="Auto-run report for {script}",
        report_incomplete="Auto-run for {script} has unfinished tasks",
        report_complete="Auto-run for {script} completed",
        report_body=(
            "Task start: {start}, end: {end}\n"
            "Completed: {completed}, incomplete: {incomplete}\n\n{result}"
        ),
        report_counts="Completed accounts: {completed}, incomplete accounts: {incomplete}",
        stats_title="Auto-run statistics for {account}",
        stats_start="Start time",
        stats_end="End time",
        stats_result="General script result",
        stats_done="All auto-run tasks completed",
        global_scope="Global",
        account_scope="Account",
        system="System",
        mail="Email",
        qq="QQ (official bot)",
        mobile="China Mobile 5G SMS",
        separator=", ",
    ),
    "ja-JP": NotificationText(
        webhook_title="AUTO-MAS Webhook テスト",
        webhook_body="このメッセージが届いていれば、Webhook は正しく設定されています。",
        webhook_success="Webhook のテストに成功しました。",
        http_error="送信先から HTTP {status} が返されました。",
        rejected="送信先がメッセージを拒否しました。",
        connection_failed="送信先に接続できませんでした。",
        invalid_settings="Webhook の URL と設定を確認してください。",
        test_title="AUTO-MAS テスト通知",
        test_body="このメッセージが届いていれば、AUTO-MAS の通知は正しく設定されています。",
        test_accepted="テスト通知の送信を受け付けました：{channels}",
        test_failed="テスト通知を送信できなかった通知先：{channels}",
        test_no_target="有効な通知先がありません。通知先を設定し、通知を有効にしてください。",
        operation_failed="通知を送信できませんでした。詳細はログを確認してください。",
        notice_failed="通知の送信に失敗しました",
        notice_partial="一部の通知の送信に失敗しました",
        notice_channels="送信に失敗した通知先：{channels}",
        report_title="{script}の自動代行タスクレポート",
        report_incomplete="{script}の自動代行タスクに未完了の項目があります",
        report_complete="{script}の自動代行タスクが完了しました",
        report_body=(
            "タスク開始時刻: {start}, 終了時刻: {end}\n"
            "完了数: {completed}, 未完了数: {incomplete}\n\n{result}"
        ),
        report_counts="完了アカウント数: {completed}, 未完了アカウント数: {incomplete}",
        stats_title="{account}の自動代行統計レポート",
        stats_start="開始時刻",
        stats_end="終了時刻",
        stats_result="汎用スクリプトの実行結果",
        stats_done="すべての代行タスクが完了しました",
        global_scope="全体",
        account_scope="アカウント",
        system="システム",
        mail="メール",
        qq="QQ（公式ボット）",
        mobile="中国移動 5G SMS",
        separator="、",
    ),
}
DEFAULT_TEXT: Final = LOCALE_TEXT["zh-CN"]
