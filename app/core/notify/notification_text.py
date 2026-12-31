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
    retry_title: str
    retry_body: str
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
        retry_title="任务重试",
        retry_body="{script} · {account}\n上一轮未完成，开始第 {attempt} 次尝试。",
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
        retry_title="Task retry",
        retry_body="{script} · {account}\nThe previous attempt did not finish; starting attempt {attempt}.",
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
        retry_title="タスク再試行",
        retry_body="{script} · {account}\n前回の実行は完了しなかったため、試行 {attempt} を開始します。",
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
    "zh-TW": NotificationText(
        webhook_title="AUTO-MAS Webhook 測試",
        webhook_body="如果您收到這則訊息，表示 Webhook 已正確設定。",
        webhook_success="Webhook 測試成功。",
        http_error="接收端傳回 HTTP {status}。",
        rejected="接收端拒絕了這則訊息。",
        connection_failed="無法連線到接收端。",
        invalid_settings="請檢查 Webhook 網址與設定。",
        test_title="AUTO-MAS 測試通知",
        test_body="如果您收到這則訊息，表示 AUTO-MAS 通知已正確設定。",
        test_accepted="測試通知已提交至：{channels}",
        test_failed="下列管道的測試通知傳送失敗：{channels}",
        test_no_target="沒有已啟用的通知管道。請先設定並啟用一個通知管道。",
        operation_failed="無法傳送通知，請查看日誌。",
        notice_failed="通知傳送失敗",
        notice_partial="部分通知傳送失敗",
        notice_channels="傳送失敗的通知管道：{channels}",
        report_title="{script}的自動代理任務報告",
        report_incomplete="{script}的自動代理任務有未完成的項目",
        report_complete="{script}的自動代理任務已完成",
        report_body=(
            "任務開始時間：{start}，結束時間：{end}\n"
            "已完成數：{completed}，未完成數：{incomplete}\n\n{result}"
        ),
        report_counts="已完成帳號數：{completed}，未完成帳號數：{incomplete}",
        retry_title="任務重試",
        retry_body="{script} · {account}\n上一輪未完成，開始第 {attempt} 次嘗試。",
        stats_title="{account} 的自動代理統計報告",
        stats_start="開始時間",
        stats_end="結束時間",
        stats_result="通用腳本執行結果",
        stats_done="代理任務已全部完成",
        global_scope="全域",
        account_scope="帳號",
        system="系統",
        mail="電子郵件",
        qq="QQ（官方機器人）",
        mobile="中國移動 5G 簡訊",
        separator="、",
    ),
    "de-DE": NotificationText(
        webhook_title="AUTO-MAS Webhook-Test",
        webhook_body="Wenn Sie diese Nachricht erhalten haben, ist Ihr Webhook richtig eingerichtet.",
        webhook_success="Webhook-Test erfolgreich.",
        http_error="Das Ziel hat HTTP {status} zurückgegeben.",
        rejected="Das Ziel hat die Nachricht abgelehnt.",
        connection_failed="Das Ziel konnte nicht erreicht werden.",
        invalid_settings="Prüfen Sie die Webhook-URL und die Einstellungen.",
        test_title="AUTO-MAS Testbenachrichtigung",
        test_body="Wenn Sie diese Nachricht erhalten haben, sind die AUTO-MAS-Benachrichtigungen richtig eingerichtet.",
        test_accepted="Testbenachrichtigung zur Zustellung übergeben an: {channels}",
        test_failed="Die Testbenachrichtigung konnte nicht gesendet werden an: {channels}",
        test_no_target="Keine Benachrichtigungskanäle aktiv. Richten Sie zuerst einen Kanal ein und aktivieren Sie ihn.",
        operation_failed="Die Benachrichtigung konnte nicht gesendet werden. Details stehen im Protokoll.",
        notice_failed="Zustellung der Benachrichtigung fehlgeschlagen",
        notice_partial="Einige Benachrichtigungen konnten nicht gesendet werden",
        notice_channels="Kanäle mit Zustellfehlern: {channels}",
        report_title="Bericht zur automatischen Ausführung: {script}",
        report_incomplete="Automatische Ausführung von {script}: Aufgaben sind noch offen",
        report_complete="Automatische Ausführung von {script} abgeschlossen",
        report_body=(
            "Aufgabenbeginn: {start}, Ende: {end}\n"
            "Abgeschlossen: {completed}, offen: {incomplete}\n\n{result}"
        ),
        report_counts="Abgeschlossene Konten: {completed}, noch offene Konten: {incomplete}",
        retry_title="Aufgabenwiederholung",
        retry_body="{script} · {account}\nDer vorherige Versuch wurde nicht abgeschlossen. Versuch {attempt} beginnt.",
        stats_title="Statistik zur automatischen Ausführung: {account}",
        stats_start="Startzeit",
        stats_end="Endzeit",
        stats_result="Ergebnis des allgemeinen Skripts",
        stats_done="Alle automatischen Aufgaben wurden abgeschlossen",
        global_scope="Global:",
        account_scope="Konto:",
        system="System",
        mail="E-Mail",
        qq="QQ (offizieller Bot)",
        mobile="China Mobile 5G-SMS",
        separator=", ",
    ),
    "sv-SE": NotificationText(
        webhook_title="AUTO-MAS-webhooktest",
        webhook_body="Om du fick det här meddelandet är din webhook rätt konfigurerad.",
        webhook_success="Webhooktestet lyckades.",
        http_error="Mottagaren svarade med HTTP {status}.",
        rejected="Mottagaren avvisade meddelandet.",
        connection_failed="Kunde inte ansluta till mottagaren.",
        invalid_settings="Kontrollera webhookens webbadress och inställningar.",
        test_title="Testavisering från AUTO-MAS",
        test_body="Om du fick det här meddelandet är aviseringarna från AUTO-MAS rätt konfigurerade.",
        test_accepted="Testaviseringen har lämnats för leverans till: {channels}",
        test_failed="Kunde inte skicka testaviseringen till: {channels}",
        test_no_target="Inga aviseringskanaler är aktiva. Konfigurera och aktivera en kanal först.",
        operation_failed="Kunde inte skicka aviseringen. Se loggen för mer information.",
        notice_failed="Kunde inte leverera aviseringen",
        notice_partial="Några aviseringar kunde inte levereras",
        notice_channels="Kanaler med leveransfel: {channels}",
        report_title="Rapport för automatisk körning: {script}",
        report_incomplete="Den automatiska körningen av {script} har oavslutade uppgifter",
        report_complete="Den automatiska körningen av {script} är klar",
        report_body=(
            "Uppgiften startade: {start}, avslutades: {end}\n"
            "Slutförda: {completed}, ej slutförda: {incomplete}\n\n{result}"
        ),
        report_counts="Slutförda konton: {completed}, ej slutförda konton: {incomplete}",
        retry_title="Nytt försök",
        retry_body="{script} · {account}\nFörra försöket slutfördes inte. Försök {attempt} startar.",
        stats_title="Statistik för automatisk körning: {account}",
        stats_start="Starttid",
        stats_end="Sluttid",
        stats_result="Resultat för det allmänna skriptet",
        stats_done="Alla automatiska uppgifter är slutförda",
        global_scope="Globalt:",
        account_scope="Konto:",
        system="System",
        mail="E-post",
        qq="QQ (officiell bot)",
        mobile="China Mobile 5G-sms",
        separator=", ",
    ),
}
DEFAULT_TEXT: Final = LOCALE_TEXT["zh-CN"]
