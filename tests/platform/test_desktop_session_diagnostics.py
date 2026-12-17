"""桌面分身导出包只包含可核对的系统事件字段。"""

import os

import pytest


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows 事件日志")
def test_logon_summary_excludes_other_accounts_and_private_event_data():
    from app.execution_session.child_session.system_diagnostics import event_summary

    xml = """<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event">
      <System><EventID>4625</EventID><Level>0</Level><EventRecordID>123</EventRecordID>
        <TimeCreated SystemTime="2026-12-08T11:23:11Z"/><Computer>private-pc</Computer>
      </System>
      <EventData>
        <Data Name="TargetUserSid">S-1-0-0</Data><Data Name="TargetUserName">private-user</Data>
        <Data Name="LogonType">10</Data><Data Name="Status">0xc000006d</Data>
        <Data Name="IpAddress">127.0.0.1</Data><Data Name="Result">private-message</Data>
      </EventData>
    </Event>"""
    assert event_summary(xml, ("another-user", "S-1-123")) is None
    assert event_summary(xml, ("private-user", "S-1-123")) == {
        "id": 4625,
        "record": 123,
        "level": 0,
        "time": "2026-12-08T11:23:11+00:00",
        "LogonType": 10,
        "Status": "0xC000006D",
    }
