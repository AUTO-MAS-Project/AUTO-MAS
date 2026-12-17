"""登录方式、凭据委派和 Windows 空密码政策的回归覆盖。"""

import json
import sys
from datetime import UTC, datetime
from uuid import uuid4

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="需要 Windows")


def test_credentials_accept_legacy_entries_and_clear_only_current_account(tmp_path):
    from app.execution_session.child_session import credentials

    path = credentials.credential_path(tmp_path)
    path.parent.mkdir(parents=True)
    password = credentials.LoginChoice("password", "example-password")
    encoded = credentials.encode(credentials.Credential("local-a", "example-password"))
    path.write_text(json.dumps({"local-a": encoded, "local-b": None}), encoding="utf-8")
    assert credentials.load(path, "local-a") == password
    assert credentials.load(path, "local-b") == credentials.LoginChoice("passwordless")

    credentials.save(path, "local-a", credentials.LoginChoice("credssp"))
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "local-a": {"mode": "credssp"},
        "local-b": None,
    }
    assert credentials.load(path, "local-a") == credentials.LoginChoice("credssp")
    assert credentials.clear(path, "local-a")
    assert not credentials.clear(path, "local-a")
    assert credentials.load(path, "local-b") == credentials.LoginChoice("passwordless")
    with pytest.raises(credentials.CredentialError, match="password_required"):
        credentials.load(path, "local-a")

    credentials.save(path, "local-a", password)
    assert credentials.load(path, "local-a") == password
    credentials.save(path, "local-a", credentials.LoginChoice("passwordless"))
    assert credentials.load(path, "local-a") == credentials.LoginChoice("passwordless")


@pytest.fixture
def policy_key(monkeypatch):
    import winreg

    from app.execution_session.child_session import credssp

    key = rf"SOFTWARE\AUTO-MAS-test-{uuid4().hex}"
    monkeypatch.setattr(credssp, "KEY", key)
    monkeypatch.setattr(credssp.winreg, "HKEY_LOCAL_MACHINE", winreg.HKEY_CURRENT_USER)
    try:
        yield key
    finally:
        for path in [*(key + "\\" + policy for policy, _ in credssp.POLICIES), key]:
            try:
                winreg.DeleteKeyEx(
                    winreg.HKEY_CURRENT_USER, path, winreg.KEY_WOW64_64KEY
                )
            except FileNotFoundError:
                pass


def test_credssp_adds_loopback_for_both_policies_without_overwriting(policy_key):
    import winreg

    from app.execution_session.child_session import credssp

    root = winreg.HKEY_CURRENT_USER
    access = winreg.KEY_ALL_ACCESS | winreg.KEY_WOW64_64KEY
    with winreg.CreateKeyEx(root, policy_key, 0, access) as handle:
        for policy, _ in credssp.POLICIES:
            winreg.SetValueEx(handle, policy.lower(), 0, winreg.REG_DWORD, 1)
            with winreg.CreateKeyEx(handle, policy, 0, access) as entries:
                winreg.SetValueEx(
                    entries, "1", 0, winreg.REG_SZ, "TERMSRV/example.test"
                )
                winreg.SetValueEx(entries, "3", 0, winreg.REG_SZ, "termsrv/localhost")

    assert not credssp.ready()
    for _ in range(2):
        with credssp.configure():
            assert credssp.ready()
    with winreg.OpenKey(root, policy_key, 0, access) as handle:
        for policy, concatenate in credssp.POLICIES:
            assert winreg.QueryValueEx(handle, concatenate) == (1, winreg.REG_DWORD)
            with winreg.OpenKey(handle, policy, 0, access) as entries:
                assert winreg.QueryInfoKey(entries)[1] == 3
                assert winreg.QueryValueEx(entries, "1")[0] == "TERMSRV/example.test"
                assert winreg.QueryValueEx(entries, "2")[0] == "TERMSRV/127.0.0.1"
                assert winreg.QueryValueEx(entries, "3")[0] == "termsrv/localhost"


def test_credssp_respects_explicitly_disabled_policy(policy_key):
    import winreg

    from app.execution_session.child_session import credssp

    policy, _ = credssp.POLICIES[1]
    access = winreg.KEY_ALL_ACCESS | winreg.KEY_WOW64_64KEY
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, policy_key, 0, access) as key:
        winreg.SetValueEx(key, policy, 0, winreg.REG_DWORD, 0)
        with pytest.raises(credssp.PolicyError, match="credssp_policy_blocked"):
            with credssp.configure():
                pytest.fail("Disabled policy was overridden")
        assert winreg.QueryInfoKey(key)[:2] == (0, 1)
    assert not credssp.ready()


def test_credssp_rolls_back_a_cancelled_policy_change(policy_key):
    import winreg

    from app.execution_session.child_session import credssp

    with pytest.raises(RuntimeError, match="cancelled"):
        with credssp.configure():
            assert credssp.ready()
            raise RuntimeError("cancelled")
    assert not credssp.ready()
    with pytest.raises(FileNotFoundError):
        winreg.OpenKey(winreg.HKEY_CURRENT_USER, policy_key)


def test_child_session_ignores_stale_wts_id(monkeypatch):
    from app.execution_session.child_session import native

    def get_child(result):
        result._obj.value = 123
        return True

    def check_session(_):
        raise OSError(0, "WTSConnectState", None, 7022)

    monkeypatch.setattr(native, "bind", lambda *args: get_child)
    monkeypatch.setattr(native, "session_state", check_session)
    assert native.child_session() is None


@pytest.mark.asyncio
async def test_failed_credssp_publishes_local_account_hints_and_allows_password(
    monkeypatch,
):
    from app.core import Publisher
    from app.execution_session import ExecutionSessionSpec
    from app.execution_session.child_session.provider import (
        ChildSessionProvider,
        LoginReply,
    )
    from app.execution_session.errors import SessionUnavailable

    provider = ChildSessionProvider()
    target = ExecutionSessionSpec.resolve("child_session")
    attempts = []
    prompts = []
    checks = [
        {"code": "account_source_microsoft"},
        {"code": "hello_only"},
        {"code": "limit_blank_password", "value": True},
        {"code": "credssp_ready", "ok": True},
    ]

    async def open_host():
        pass

    async def send(action, **options):
        assert action == "connect"
        attempts.append(options)
        provider.events.put_nowait({"event": "diagnostics", "checks": checks})
        provider.events.put_nowait(
            {
                "event": "state",
                "state": "disconnected" if len(attempts) == 1 else "idle",
                "code": "credssp_login_failed"
                if len(attempts) == 1
                else "test_finished",
            }
        )

    async def command(action, expected, **options):
        assert action == "abort"
        return {"event": expected, "state": "idle"}

    async def publish(*, data, **kwargs):
        prompts.append(data)
        if data["state"] == "waiting_auth":
            provider.respond(
                data["id"],
                LoginReply(
                    authMode="password",
                    password="test-input",
                    approveCredssp=False,
                ),
            )

    monkeypatch.setattr(provider, "_open", open_host)
    monkeypatch.setattr(provider, "send", send)
    monkeypatch.setattr(provider, "_command", command)
    monkeypatch.setattr(Publisher, "send", publish)
    with pytest.raises(SessionUnavailable, match="test_finished"):
        await provider.ensure_ready(target)
    assert prompts[0] == {
        "state": "waiting_auth",
        "reason": "credssp_login_failed",
        "accountSource": "microsoft",
        "helloOnly": True,
        "limitBlankPassword": True,
        "credsspReady": True,
        "id": prompts[0]["id"],
        "expiresAt": prompts[0]["expiresAt"],
    }
    assert prompts[1] == {"state": "idle"}
    assert "authMode" not in attempts[0]
    assert attempts[1]["authMode"] == "password"


@pytest.mark.parametrize("limit", [0, 1])
def test_blank_password_diagnostic_is_nonblocking_and_maps_4625(monkeypatch, limit):
    from app.execution_session.child_session import environment, host
    from app.execution_session.child_session.logon_events import matching_failure

    monkeypatch.setattr(
        environment,
        "registry_value",
        lambda key, name: (
            limit if (key, name) == (environment.LSA, "LimitBlankPasswordUse") else None
        ),
    )
    checks, _ = environment.probe(include_account=False)
    row = next(row for row in checks if row["code"] == "limit_blank_password")
    assert row == {
        "code": "limit_blank_password",
        "ok": not limit,
        "value": bool(limit),
        "required": False,
    }
    xml = """<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event">
      <System><TimeCreated SystemTime="2026-11-16T16:20:05Z"/></System>
      <EventData>
        <Data Name="TargetUserSid">S-1-5-21-42</Data>
        <Data Name="LogonType">2</Data>
        <Data Name="IpAddress">-</Data>
        <Data Name="Status">0xc000006e</Data>
        <Data Name="SubStatus">0</Data>
      </EventData></Event>"""
    failure = matching_failure(
        xml,
        datetime(2026, 11, 16, 16, 20, 4, tzinfo=UTC),
        "account",
        "S-1-5-21-42",
        remote=True,
        child_blank_password=True,
    )
    assert failure is not None
    for mode in ("password", "credssp", "passwordless"):
        code = host.authentication_failure(
            failure["status"],
            failure["substatus"],
            mode=mode,
            local_account=True,
            limit_blank_password=bool(limit),
        )
        assert (code == "blank_password_restricted") == bool(
            limit and mode == "passwordless"
        )
