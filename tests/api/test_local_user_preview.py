"""验证本机预览路由、宿主租约和原生进程协议的接合处。"""

import asyncio
import json
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api import desktop_session, local_user_preview
from app.execution_session import (
    ExecutionSessionManager,
    ExecutionSessionSpec,
    windows_session,
)
from app.execution_session.errors import SessionConflict
from app.execution_session.local_user_session import preview, preview_diagnostics
from app.execution_session.local_user_session.provider import LocalUserSessionProvider
from app.execution_session.local_user_session.settings import LocalSessionConfig
from app.execution_session.types import CloseResult


class PreviewProcess:
    def __init__(self) -> None:
        self.stdout = asyncio.StreamReader()
        self.stdin = self
        self.returncode = None
        self.input = []
        self.exited = asyncio.Event()

    def write(self, data: bytes) -> None:
        self.input.append(data)
        if data == b"R":
            self.stdout.feed_data(b'{"state":"control","detail":"mas"}\n')
        elif data == b"M":
            self.stdout.feed_data(b'{"state":"control","detail":"manual"}\n')
        elif data.startswith(b"A"):
            self.stdout.feed_data(b'{"state":"view","detail":"attached"}\n')
        elif data == b"D":
            self.stdout.feed_data(b'{"state":"view","detail":"detached"}\n')

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        if not self.exited.is_set():
            self.returncode = 0
            self.stdout.feed_eof()
            self.exited.set()

    async def wait(self):
        await self.exited.wait()
        return self.returncode


@pytest.fixture
def local_api(tmp_path, monkeypatch):
    path = tmp_path / "local-rdp.json"
    path.write_text(
        json.dumps(
            {
                "mode": "local-rdp",
                "channels": [
                    {
                        "id": "one",
                        "username": "Test",
                        "sid": "S-1-5-21",
                        "extra": "private",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    manager = ExecutionSessionManager(local_config=LocalSessionConfig(lambda: path))
    executable = tmp_path / "preview.exe"
    executable.touch()
    service = preview.LocalPreviewService(manager, lambda: executable)
    provider = LocalUserSessionProvider(service)
    monkeypatch.setattr(
        LocalUserSessionProvider,
        "probe_environment",
        lambda _: preview.EnvironmentProbeResult(True),
    )
    manager.register(provider)
    monkeypatch.setattr(windows_session, "verify_local_login", lambda *args: None)
    monkeypatch.setattr(windows_session, "process_session", lambda _: 1)
    monkeypatch.setattr(local_user_preview, "SUPPORTED", True)
    monkeypatch.setattr(local_user_preview, "sessions", manager)
    monkeypatch.setattr(local_user_preview, "service", service)
    monkeypatch.setattr(desktop_session, "sessions", manager)
    monkeypatch.setattr(desktop_session, "authenticated", lambda token: token == "test")
    app = FastAPI()
    desktop_session.install_control(app)
    return app, manager, service


@pytest.mark.skipif(sys.platform != "win32", reason="需要 Windows 登录凭据保护")
@pytest.mark.asyncio
async def test_bind_channel_publishes_only_after_credentials_are_saved(
    local_api, isolated_app_paths, monkeypatch
):
    from app.config import config_manager
    from app.models.config import GlobalConfig
    from app.utils import io
    from app.utils.windows.local_rdp import accounts

    app, manager, _ = local_api
    config = isolated_app_paths
    settings = config.config_path / "setting.yaml"
    monkeypatch.setattr(config, "setting", GlobalConfig.build(file=settings))
    await config.setting.activate()
    monkeypatch.setattr(accounts, "_current_sid", lambda: "host")
    monkeypatch.setattr(
        accounts,
        "_load_account",
        lambda name: {
            "username": name,
            "sid": "S-1-5-22",
            "usable": True,
            "rdpAllowed": True,
        },
    )
    write = io.write_file

    def deny_settings(path, *args, **kwargs):
        if path == settings:
            raise PermissionError("settings are read-only")
        return write(path, *args, **kwargs)

    endpoint = "/internal/execution-session/local-preview/accounts"
    data = {
        "username": "Second",
        "password": "example",
        "create": False,
        "grantAccess": True,
    }
    before = manager.local_settings()
    async with AsyncClient(
        transport=ASGITransport(app, client=("127.0.0.1", 0)),
        base_url="http://test",
        headers={desktop_session.CONTROL_HEADER: "test"},
    ) as client:
        with monkeypatch.context() as blocked:
            blocked.setattr(io, "write_file", deny_settings)
            assert "code" in (await client.post(endpoint, json=data)).json()
            assert manager.local_settings() == before
        saved = (await client.post(endpoint, json=data)).json()
        previous = io.read_dict_file(settings)["WindowsCredentials"]["LocalRdp"]
        assert previous["host/S-1-5-22"]
        with monkeypatch.context() as blocked:
            blocked.setattr(io, "write_file", deny_settings)
            changed = await client.post(endpoint, json={**data, "password": "new"})
            assert "code" in changed.json()

    assert [row["sid"] for row in saved["channels"]] == ["S-1-5-21", "S-1-5-22"]
    assert accounts._load_password("S-1-5-22") == "example"
    await config_manager.flush()
    assert io.read_dict_file(settings)["WindowsCredentials"]["LocalRdp"] == previous


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "finish",
    [
        "detach",
        "cancel",
        "cancel_confirmation",
        "disconnect",
        "owned_transport_eof",
        "slow_login",
        "slow_reconnect",
        "login_timeout",
        "reconnect_timeout",
        "stale_session",
        "ambiguous_session",
        "queue_window",
        "queue_settings",
    ],
)
async def test_local_attach_controls_input_and_releases_only_the_current_preview(
    local_api, monkeypatch, finish
):
    app, manager, service = local_api
    launched = asyncio.Event()
    queried = asyncio.Event()
    loop = asyncio.get_running_loop()
    process = PreviewProcess()

    async def launch(*args, **kwargs):
        launched.set()
        return process

    monkeypatch.setattr(preview.asyncio, "create_subprocess_exec", launch)
    previous = {4: preview.AccountSession(False, True, 17, 17)}
    reconnected = {4: preview.AccountSession(True, True, 19, 17)}
    if finish == "stale_session":
        previous = reconnected
    if finish in {
        "owned_transport_eof",
        "slow_login",
        "login_timeout",
        "cancel_confirmation",
    }:
        previous = {}  # A newly established, not adopted, login.
    snapshots = iter([previous, reconnected])
    # 首次查询尚未看到登录，推进时钟模拟 Windows 准备用户配置或重连。
    elapsed = {
        "slow_login": 119,
        "login_timeout": 121,
        "slow_reconnect": 9,
        "reconnect_timeout": 11,
    }.get(finish)
    handshake = 40 if elapsed else 0
    clock = loop.time
    offset = 0
    if elapsed:
        monkeypatch.setattr(loop, "time", lambda: clock() + offset)

    def query(username):
        nonlocal offset
        if elapsed:
            offset = handshake + elapsed
        if finish == "cancel_confirmation":
            loop.call_soon_threadsafe(queried.set)
            return previous
        if finish == "ambiguous_session":
            return {**reconnected, 5: preview.AccountSession(True, True, 20, 20)}
        return next(snapshots, reconnected)

    monkeypatch.setattr(preview, "_parameters", lambda *args: (b"test\n", previous))
    monkeypatch.setattr(preview, "_account_sessions", query)
    monkeypatch.setattr(preview_diagnostics, "login_diagnostics", lambda *args: {})
    monkeypatch.setattr(preview, "SESSION_POLL_INTERVAL", 0.01)
    if finish in {"stale_session", "ambiguous_session"}:
        monkeypatch.setattr(preview, "SESSION_CONFIRM_TIMEOUT", 0.3)
    base = "/internal/execution-session"
    url = base + "/local-preview"
    current = {"id": "one", "requestId": str(uuid4())}
    async with AsyncClient(
        transport=ASGITransport(app, client=("127.0.0.1", 0)), base_url="http://test"
    ) as client:
        assert (await client.get(url + "/state")).status_code == 403
        client.headers[desktop_session.CONTROL_HEADER] = "test"
        attaching = asyncio.create_task(
            client.post(
                url + "/attach",
                json={
                    **current,
                    "hwnd": "42",
                    "parentPid": 9,
                    "resolution": "1080p",
                },
            )
        )
        await asyncio.wait_for(launched.wait(), 3)
        try:
            state = (await client.get(url + "/state")).json()
            assert state["channels"][0]["phase"] == "connecting"
            assert "extra" not in state["channels"][0]
            with pytest.raises(SessionConflict):
                await manager.acquire_session_lease(
                    ExecutionSessionSpec.resolve("child_session")
                )
            denied = await client.post(
                base + "/local-mode",
                json={"mode": "desktop-session", "expectedMode": "local-rdp"},
            )
            assert denied.json() == {"code": "local_session_mode_busy"}
            if finish != "cancel":
                # 握手也占用申请会话的总时限，不能挤占登录确认时间。
                offset = handshake
                process.stdout.feed_data(b'{"state":"connected"}\n')
            if finish == "cancel_confirmation":
                await asyncio.wait_for(queried.wait(), 3)
            if finish in {"cancel", "cancel_confirmation"}:
                await client.post(url + "/detach", json=current)
                assert (await asyncio.wait_for(attaching, 3)).json() == {
                    "code": "local_preview_cancelled"
                }
                async with asyncio.timeout(3):
                    while not process.exited.is_set() or manager.active:
                        await asyncio.sleep(0.01)
                assert (await client.get(url + "/state")).json()["channels"][0][
                    "phase"
                ] == "idle"
                return
            attached = (await asyncio.wait_for(attaching, (elapsed or 0) + 3)).json()
            if finish in {
                "stale_session",
                "ambiguous_session",
                "login_timeout",
                "reconnect_timeout",
            }:
                assert attached == {"code": "local_preview_session_unverified"}
                assert process.exited.is_set() and not manager.active
                return
            assert attached["channels"][0]["controlMode"] == "manual"
            if finish in {"slow_login", "slow_reconnect"}:
                assert attached["channels"][0]["phase"] == "connected"
                return
            if finish == "owned_transport_eof":
                from unittest.mock import Mock

                target = ExecutionSessionSpec.resolve("local_user:one")
                await manager.set_control_mode(target, "mas")
                logoff = Mock(return_value=CloseResult(True))
                monkeypatch.setattr(windows_session, "logoff_local_login", logoff)
                async with await manager.acquire_session_lease(target):
                    native = service.connections["one"]
                    process.close()
                    await asyncio.wait_for(asyncio.shield(native._reader), 3)
                    assert manager.in_use(target) and manager.cleanup_pending(target)
                await manager.settle_idle()
                assert not manager.active
                logoff.assert_not_called()
                return
            changed = await client.post(
                url + "/control-mode", json={**current, "mode": "mas"}
            )
            assert changed.json() == {"code": "local_session_not_owned"}
            assert process.input == [b"test\n", b"A42,9\n"]
            if finish in {"queue_window", "queue_settings"}:
                target = ExecutionSessionSpec.resolve("local_user:one")
                monkeypatch.setattr(
                    LocalUserSessionProvider,
                    "list_targets",
                    lambda _: [SimpleNamespace(value=target.ref)],
                )
                logged_off = []

                def logoff(session, sid, *, explicit):
                    logged_off.append((session.target, explicit))
                    return CloseResult(True)

                monkeypatch.setattr(windows_session, "logoff_local_login", logoff)
                release = manager.reserve_work([target])
                try:
                    reply = (
                        await client.post(url + "/logoff-target", json={"id": "one"})
                    ).json()
                    assert reply["pendingTasks"] and not reply["activeTasks"]
                    body = (
                        {**current, "mode": "logoff"}
                        if finish == "queue_window"
                        else {"id": "one", "sessionToken": reply["sessionToken"]}
                    )
                    path = url + ("/close" if finish == "queue_window" else "/logoff")
                    async with await manager.acquire_session_lease(
                        target, task_name="B"
                    ):
                        row = (await client.get(url + "/state")).json()["channels"][0]
                        assert row["activeTasks"] and row["activeTaskNames"] == ["B"]
                        assert (await client.post(path, json=body)).json() == {
                            "code": "session_in_use"
                        }
                        assert not logged_off
                    if finish == "queue_settings":
                        await client.post(url + "/detach", json=current)
                        assert (
                            await client.post(
                                path, json={**body, "sessionToken": "0" * 32}
                            )
                        ).json() == {"code": "session_changed"}
                    row = (await client.post(path, json=body)).json()["channels"][0]
                    assert (
                        row["phase"] == "idle"
                        and row["pendingTasks"]
                        and not row["activeTasks"]
                    )
                    assert logged_off == [(target, True)]
                finally:
                    release()
                return
            if finish == "disconnect":
                process.close()
                async with asyncio.timeout(3):
                    while manager.active:
                        await asyncio.sleep(0.01)
                assert (await client.get(url + "/state")).json()["channels"][0][
                    "phase"
                ] == "idle"
                return
            await client.post(
                url + "/detach", json={**current, "requestId": str(uuid4())}
            )
            assert not process.exited.is_set()
            detached = await client.post(url + "/detach", json=current)
            assert detached.json()["channels"][0]["phase"] == "connected"
            assert process.input[-1] == b"D"
            assert not process.exited.is_set()
            assert manager.active and service.connections
            assert detached.json()["detachedRequestId"] == current["requestId"]

            # 同一 HWND 重挂必须换请求号，且不能触发第二次登录。
            resumed = {**current, "requestId": str(uuid4())}
            body = {
                **resumed,
                "hwnd": "42",
                "parentPid": 9,
                "resumeFrom": current["requestId"],
            }

            async def no_new_lease(*args, **kwargs):
                pytest.fail("恢复预览不能申请会重开会话或重置空闲计时的租约")

            monkeypatch.setattr(manager, "acquire_session_lease", no_new_lease)
            stale = await client.post(
                url + "/attach", json={**body, "resumeFrom": str(uuid4())}
            )
            assert stale.json() == {"code": "session_changed"}
            assert process.input[-1] == b"D"
            assert (await client.post(url + "/attach", json=body)).json()["channels"][
                0
            ]["phase"] == "connected"
            await client.post(url + "/detach", json=current)
            assert process.input[-1] == b"A42,9\n"
            await client.post(url + "/detach", json=resumed)
            assert process.input[-1] == b"D"
            process.close()
            async with asyncio.timeout(3):
                while service.connections:
                    await asyncio.sleep(0.01)
            expired = await client.post(
                url + "/attach",
                json={
                    **body,
                    "resumeFrom": resumed["requestId"],
                    "requestId": str(uuid4()),
                },
            )
            assert expired.json() == {"code": "session_changed"}
        finally:
            process.close()
            attaching.cancel()
            await asyncio.gather(attaching, return_exceptions=True)
            await asyncio.wait_for(manager.shutdown(), 3)


@pytest.mark.asyncio
async def test_account_validation_and_binding_keep_secrets_out_of_state(
    local_api, monkeypatch
):
    from types import ModuleType

    app, manager, _ = local_api
    calls = []
    accounts = ModuleType("app.utils.windows.local_rdp.accounts")

    def add(input):
        calls.append(input)
        return {"username": input["username"], "sid": "S-1-5-21"}

    monkeypatch.setattr(accounts, "add", add, raising=False)
    monkeypatch.setitem(sys.modules, accounts.__name__, accounts)
    async with AsyncClient(
        transport=ASGITransport(app, client=("127.0.0.1", 0)),
        base_url="http://test",
        headers={desktop_session.CONTROL_HEADER: "test"},
    ) as client:
        url = "/internal/execution-session/local-preview/accounts"
        payload = {
            "username": "Updated",
            "password": uuid4().hex,
            "create": False,
            "grantAccess": True,
        }
        failure = await client.post(url, json={**payload, "create": "false"})
        assert failure.json() == {"code": "local_account_input_invalid"}
        denied = await client.post(url, json={**payload, "grantAccess": False})
        assert denied.json() == {"code": "local_account_input_invalid"}
        assert not calls
        bound = await client.post(url, json=payload)
        assert bound.json()["channels"] == [
            {
                "id": "one",
                "username": "Updated",
                "sid": "S-1-5-21",
                "phase": "idle",
                "activeTasks": False,
                "pendingTasks": False,
                "activeTaskNames": [],
            }
        ]
        assert calls == [{**payload, "grantAdmin": False}]
        granted = await client.post(url, json={**payload, "grantAdmin": True})
        assert granted.json()["channels"] == [
            {
                "id": "one",
                "username": "Updated",
                "sid": "S-1-5-21",
                "phase": "idle",
                "activeTasks": False,
                "pendingTasks": False,
                "activeTaskNames": [],
            }
        ]
        assert calls[-1] == {**payload, "grantAdmin": True}
        assert payload["password"] not in manager.local_settings().model_dump_json()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 恢复入口")
@pytest.mark.asyncio
async def test_custom_ini_save_requires_auth_and_returns_updated_detection(
    local_api, monkeypatch
):
    from app.utils.windows.local_rdp import bundled, system
    from app.utils.windows.local_rdp.recovery import StepBlocked

    app, manager, _ = local_api
    saved = []
    detection = {"checks": [], "versionUncovered": False}
    monkeypatch.setattr(bundled, "save_custom_ini", saved.append)
    monkeypatch.setattr(system, "detect", lambda: detection)
    url = "/internal/execution-session/local-preview/ini"
    async with AsyncClient(
        transport=ASGITransport(app, client=("127.0.0.1", 0)), base_url="http://test"
    ) as client:
        content = "[10.0.99999.1]\nTest.X64=1\n"
        assert (await client.post(url, json={"content": content})).status_code == 403
        client.headers[desktop_session.CONTROL_HEADER] = "test"
        response = await client.post(url, json={"content": content})
        assert response.json() == detection
        assert saved == [content]
        assert not manager.local_mode_busy()

        def reject(_content: str) -> None:
            raise StepBlocked("rdp_custom_ini_uncovered")

        monkeypatch.setattr(bundled, "save_custom_ini", reject)
        response = await client.post(url, json={"content": content})
        assert response.json() == {"code": "rdp_custom_ini_uncovered"}
        assert not manager.local_mode_busy()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 恢复入口")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ownership", "record_state", "record_matches", "code"),
    [
        ("external", "recovery_required", True, "rdp_recovery_ownership_unverified"),
        ("unknown", "recovery_required", True, "rdp_recovery_ownership_unverified"),
        (
            "auto-mas",
            "recovery_required",
            False,
            "transaction_not_uniquely_recoverable",
        ),
        ("auto-mas", "completed", True, "transaction_not_uniquely_recoverable"),
    ],
)
async def test_rdp_recovery_revalidates_owner_and_record_before_system_changes(
    local_api, monkeypatch, ownership, record_state, record_matches, code
):
    from unittest.mock import Mock

    from app.utils.windows.local_rdp import restore, system

    app, manager, _ = local_api
    transaction = uuid4()
    restore_mock = Mock()
    monkeypatch.setattr(restore, "recover", restore_mock)
    monkeypatch.setattr(
        system,
        "detect",
        lambda: {
            "recoveryOwnership": ownership,
            "pendingRecovery": {
                "state": record_state,
                "transactionId": str(transaction if record_matches else uuid4()),
            },
        },
    )
    async with AsyncClient(
        transport=ASGITransport(app, client=("127.0.0.1", 0)), base_url="http://test"
    ) as client:
        client.headers[desktop_session.CONTROL_HEADER] = "test"
        response = await client.post(
            "/internal/execution-session/local-preview/recover",
            json={"transactionId": str(transaction)},
        )
    assert response.json() == {"code": code}
    restore_mock.assert_not_called()
    assert not manager.local_mode_busy()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows RDP 恢复入口")
@pytest.mark.asyncio
async def test_rdp_recovery_keeps_host_exclusive_until_worker_exits(
    local_api, monkeypatch
):
    from threading import Event

    from app.utils.windows.local_rdp import restore, system

    app, manager, _ = local_api
    entered = asyncio.Event()
    release = Event()
    loop = asyncio.get_running_loop()
    transaction = uuid4()

    def recover(identifier):
        assert identifier == transaction
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        return {"state": "rolled_back"}

    monkeypatch.setattr(restore, "recover", recover)
    monkeypatch.setattr(
        system,
        "detect",
        lambda: {
            "checks": [],
            "recoveryOwnership": "auto-mas",
            "pendingRecovery": {
                "state": "recovery_required",
                "transactionId": str(transaction),
            },
        },
    )
    base = "/internal/execution-session"
    url = base + "/local-preview/recover"
    async with AsyncClient(
        transport=ASGITransport(app, client=("127.0.0.1", 0)), base_url="http://test"
    ) as client:
        body = {"transactionId": str(transaction)}
        assert (await client.post(url, json=body)).status_code == 403
        client.headers[desktop_session.CONTROL_HEADER] = "test"
        assert (
            await client.post(url, json={**body, "path": "arbitrary"})
        ).status_code == 422
        job = asyncio.create_task(client.post(url, json=body))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            assert (await client.get(base + "/local-preview/state")).json()["busy"]
            rejected = await client.post(
                base + "/local-mode",
                json={"mode": "desktop-session", "expectedMode": "local-rdp"},
            )
            assert rejected.json() == {"code": "local_session_mode_busy"}
            assert (await client.post(url, json=body)).json() == {
                "code": "local_session_mode_busy"
            }
            from app.core import ChangeGate

            settled = asyncio.create_task(ChangeGate.wait_session_operations())
            job.cancel()
            with pytest.raises(asyncio.CancelledError):
                await job
            assert manager.local_mode_busy()
            await asyncio.sleep(0.05)
            assert not settled.done()
        finally:
            release.set()
            await asyncio.gather(job, return_exceptions=True)
            async with asyncio.timeout(3):
                await settled
                while manager.local_mode_busy():
                    await asyncio.sleep(0.01)
        assert not manager.local_mode_busy()


@pytest.mark.parametrize(
    ("resolution", "expected"), [("1080p", (1920, 1080)), ("1440p", (2560, 1440))]
)
def test_resolution_size_presets(resolution, expected):
    assert preview.resolution_size(resolution) == expected


def test_resolution_size_primary_reads_primary_display(monkeypatch):
    monkeypatch.setattr(preview, "_primary_size", lambda: (3840, 2160))
    assert preview.resolution_size("primary") == (3840, 2160)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows RDP 恢复入口")
@pytest.mark.asyncio
async def test_rdp_uninstall_requires_auto_mas_ownership_and_returns_detection(
    local_api, monkeypatch
):
    from app.utils.windows.local_rdp import restore, system

    app, manager, _ = local_api
    transaction = uuid4()
    detection = {
        "checks": [],
        "recoveryOwnership": "auto-mas",
        "deployedTransactionId": str(transaction),
    }
    calls = []

    def uninstall():
        calls.append(1)
        return {"state": "rolled_back", "transactionId": str(transaction)}

    monkeypatch.setattr(restore, "uninstall", uninstall)
    monkeypatch.setattr(system, "detect", lambda: detection)
    url = "/internal/execution-session/local-preview/uninstall"
    async with AsyncClient(
        transport=ASGITransport(app, client=("127.0.0.1", 0)), base_url="http://test"
    ) as client:
        assert (await client.post(url)).status_code == 403
        client.headers[desktop_session.CONTROL_HEADER] = "test"
        response = await client.post(url)
        assert response.json() == {
            "state": "rolled_back",
            "transactionId": str(transaction),
            "detection": detection,
        }
        assert calls == [1]
        assert not manager.local_mode_busy()

        for blocked in (
            {
                "checks": [],
                "externallyManaged": True,
                "recoveryOwnership": "external",
                "deployedTransactionId": None,
            },
            {
                "checks": [],
                "recoveryOwnership": "windows",
                "deployedTransactionId": None,
            },
            {
                "checks": [],
                "recoveryOwnership": "auto-mas",
                "deployedTransactionId": None,
            },
        ):
            monkeypatch.setattr(system, "detect", lambda blocked=blocked: blocked)
            assert (await client.post(url)).json() == {
                "code": "rdp_not_managed_by_auto_mas"
            }
        assert calls == [1]
        assert not manager.local_mode_busy()


@pytest.mark.asyncio
async def test_late_native_view_ack_is_drained_before_next_command_and_eof_finishes_waiter(
    tmp_path, monkeypatch
):
    """Real line reader, uncorrelated legacy wire. No Windows accounts/windows."""
    from app.execution_session.errors import SessionUnavailable
    from app.execution_session.local_user_session.settings import LocalChannel

    monkeypatch.setattr(preview, "VIEW_ACK_TIMEOUT", 0.04)
    monkeypatch.setattr(windows_session, "process_session", lambda _: 1)
    proc = PreviewProcess()
    # Unlike the default fixture the native side deliberately withholds all ACKs.
    proc.write = proc.input.append
    finished = asyncio.Event()
    obj = preview.LocalPreview(
        LocalChannel(id="one", username="Test", sid="S-1-5-21"),
        None,
        uuid4(),
        tmp_path / "test.exe",
        lambda p: finished.set(),
        asyncio.Event(),
    )
    obj._process = proc
    reader = asyncio.create_task(obj._read(proc))
    window = preview.PreviewWindow("72", 42, 100, 100)
    try:
        with pytest.raises(SessionUnavailable, match="view_unconfirmed"):
            await obj.set_view(None)
        with pytest.raises(SessionUnavailable, match="view_unconfirmed"):
            await obj.set_view(None)
        assert proc.input == [b"D"]  # timeout/retry didn't make a second D
        attach = asyncio.create_task(obj.set_view(window))
        proc.stdout.feed_data(b'{"state":"view","detail":"detached"}\n')
        async with asyncio.timeout(1):
            while len(proc.input) < 2:
                await asyncio.sleep(0)
        assert proc.input == [b"D", b"A72,42\n"]
        assert not attach.done()  # late D did not acknowledge A
        proc.stdout.feed_data(b'{"state":"view","detail":"attached"}\n')
        await attach
        with pytest.raises(SessionUnavailable, match="view_unconfirmed"):
            await obj.set_view(None)
        again = asyncio.create_task(obj.set_view(None))
        await asyncio.sleep(0)
        proc.close()
        await reader
        with pytest.raises(SessionUnavailable, match="disconnected"):
            await again
        assert finished.is_set()
        assert proc.input == [b"D", b"A72,42\n", b"D"]
    finally:
        proc.close()
        await reader


@pytest.mark.asyncio
async def test_child_detach_cancels_only_the_exact_pending_attach_and_waits_for_settlement(
    monkeypatch,
):
    from unittest.mock import AsyncMock

    token = uuid4().hex
    stop, finished = asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(desktop_session, "_opening_views", {token: (stop, finished)})
    monkeypatch.setattr(desktop_session, "provider", SimpleNamespace(session=None))
    command = desktop_session.ViewUpdate(action="detach", attachmentId=token)
    task = asyncio.create_task(desktop_session.update_view(command))
    await stop.wait()
    assert not task.done()
    other = uuid4().hex
    assert await desktop_session.update_view(
        desktop_session.ViewUpdate(action="detach", attachmentId=other)
    ) == {"outcome": "absent", "attachmentId": other}
    finished.set()
    assert await task == {"outcome": "absent", "attachmentId": token}
    # A late /attach for that retired ID cannot revive the HWND.
    req = desktop_session.View(
        attachmentId=token, owner=7, bounds=(0, 0, 10, 10), resolution="primary"
    )
    assert await desktop_session.attach(req, AsyncMock()) == {"code": "login_cancelled"}
