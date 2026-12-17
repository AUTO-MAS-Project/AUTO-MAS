"""远程网页网关的安全边界：接口裁剪、远程来源标记、出站限制与登录退避。"""

import asyncio
import secrets

import pytest
from fastapi import FastAPI, Request
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.testclient import TestClient

from app.api import background_tasks
from app.api import dispatch as dispatch_api
from app.api import plugin as plugin_api
from app.api import queue as queue_api
from app.config import config_manager
from app.core.background_tasks import BackgroundTaskRegistry
from app.models.config import QueueConfig
from app.models.config.plugin import PluginMeta, PluginRecord
from app.plugin.types import PluginState
from app.services.remote_web import (
    LOGIN_FAILURE_LIMIT,
    RemoteSettings,
    RemoteWeb,
)
from app.utils.contracts.power import PowerSignal
from app.utils.remote_origin import (
    REMOTE_CLIENT_HOST,
    RemoteTargetError,
    ensure_remote_target_allowed,
    is_remote_request,
    remote_request,
)

ORIGIN = "https://mas.example"
SUPERVISED = "app.utils.common.supervision.is_supervised"
HEADERS = {"origin": ORIGIN}


@pytest.fixture
def remote(tmp_path):
    (tmp_path / "index.html").write_text("<h1>AUTO-MAS</h1>", encoding="utf-8")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "page-1a2b3c.js").write_text("export {}\n", encoding="utf-8")
    key = secrets.token_hex(24)
    backend = FastAPI()
    backend.include_router(dispatch_api.router)
    backend.include_router(queue_api.router)

    @backend.post("/api/queue/whoami")
    async def whoami(request: Request):
        return {"client": request.client.host, "remote": is_remote_request()}

    for path in (
        "/api/ocr/screenshot/adb",
        "/api/update/fluxdown/install",
        "/api/setting/backup",
        "/api/setting/backup/directory",
        "/api/setting/virtual-display/check",
        "/api/plugin/issue-report-rules",
        "/api/download/request",
        "/api/plugin/installation/restart",
        "/api/plugin/installation/resume",
        "/api/plugin_catalog/update",
    ):
        backend.add_api_route(
            path,
            lambda: pytest.fail("Blocked endpoints must not reach the backend."),
            methods=["GET", "POST"],
        )

    # 插件自己的路由与查询类接口：网关应照常转发
    for path in (
        "/api/plugin/schedule_planner/apply",
        "/api/plugin/schedule_planner/ui/planner.js",
        "/api/plugin/installation/get",
        "/api/plugin_catalog/get",
        "/api/plugin_catalog/refresh",
        "/api/plugin_registry/get",
        "/api/plugin_config/update",
        "/api/tool_config/update",
    ):
        backend.add_api_route(path, lambda: {"reached": True}, methods=["GET", "POST"])

    backend.include_router(plugin_api.router)
    backend.include_router(background_tasks.router)
    reports: list[str] = []
    gateway = RemoteWeb(
        backend,
        RemoteSettings(ORIGIN, key, tmp_path, 36165),
        is_ready=lambda: True,
        report=reports.append,
    )
    app = Starlette(routes=[Mount("/", gateway)])
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
        yield client, key, reports


def sign_in(client, key):
    assert client.post("/login", headers=HEADERS, data={"key": key}).status_code == 303


@pytest.mark.parametrize(
    "path",
    [
        "/api/ocr/screenshot/adb",
        "/api/update/fluxdown/install",
        "/api/setting/backup",
        "/api/setting/backup/directory",
        "/api/setting/virtual-display/check",
        "/api/plugin/issue-report-rules",
        "/api/setting//backup",
        "/api/queue/../setting/backup",
        "/api/./ocr/screenshot/adb",
        "/api/setting/virtual-display",
        # 通用下载由下载器直接出站，远程网页不需要也不放行
        "/api/download/request",
        # 插件环境只读：安装后的重启交接与目录项写安装触发器不转发
        "/api/plugin/installation/restart",
        "/api/plugin/installation/resume",
        "/api/plugin_catalog/update",
        "/api/plugin/installation/../installation/restart",
    ],
)
def test_desktop_only_and_sensitive_endpoints_are_not_forwarded(remote, path):
    client, key, _ = remote
    sign_in(client, key)
    assert client.post(path, headers=HEADERS).status_code == 404


def test_remote_requests_never_look_local_to_the_backend(remote):
    client, key, _ = remote
    sign_in(client, key)
    body = client.post("/api/queue/whoami", headers=HEADERS).json()
    assert body == {"client": REMOTE_CLIENT_HOST, "remote": True}
    # 标记只在本次请求内有效
    assert not is_remote_request()


def test_api_responses_are_sandboxed_and_304_keeps_asset_cache(remote):
    client, key, _ = remote
    sign_in(client, key)
    api = client.post("/api/queue/whoami", headers=HEADERS)
    assert "sandbox" in api.headers["content-security-policy"]

    asset = client.get("/assets/page-1a2b3c.js")
    assert "content-security-policy" not in asset.headers
    again = client.get(
        "/assets/page-1a2b3c.js", headers={"if-none-match": asset.headers["etag"]}
    )
    assert again.status_code == 304
    assert again.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert client.get("/assets/page-1a2b3c.JS.MAP").status_code == 404


def test_repeated_login_failures_pause_login(remote):
    client, key, reports = remote
    for _ in range(LOGIN_FAILURE_LIMIT):
        bad = client.post("/login", headers=HEADERS, data={"key": "wrong"})
        assert bad.status_code == 401
    # 暂停期间正确密钥也不受理
    locked = client.post("/login", headers=HEADERS, data={"key": key})
    assert locked.status_code == 429
    assert int(locked.headers["retry-after"]) > 0
    assert any("暂停登录" in message for message in reports)
    assert all(key not in message for message in reports)


def test_logout_cookie_matches_login_attributes(remote):
    client, key, _ = remote
    sign_in(client, key)
    cookie = client.post("/logout", headers=HEADERS).headers["set-cookie"]
    assert "SameSite=strict" in cookie and "HttpOnly" in cookie


def test_unsupervised_remote_restart_is_refused(remote, monkeypatch):
    client, key, _ = remote
    sign_in(client, key)
    calls = []

    async def set_signal(signal, overwrite):
        calls.append(signal)
        return True

    monkeypatch.setattr(dispatch_api.Power, "set_signal", set_signal)
    monkeypatch.setattr(SUPERVISED, lambda: False)
    restart = client.post(
        "/api/dispatch/set/power",
        headers=HEADERS,
        json={"signal": PowerSignal.RESTART_SELF.value},
    ).json()
    assert restart["code"] == 409 and calls == []

    monkeypatch.setattr(SUPERVISED, lambda: True)
    client.post(
        "/api/dispatch/set/power",
        headers=HEADERS,
        json={"signal": PowerSignal.RESTART_SELF.value},
    )
    assert calls == [PowerSignal.RESTART_SELF]


def test_unsupervised_remote_queue_cannot_save_restart_after_completion(
    remote, monkeypatch
):
    client, key, _ = remote
    sign_in(client, key)
    saved = []

    async def update_queue(queue_id, data):
        saved.append(data["Info"]["AfterAccomplish"])

    queue = QueueConfig.build()
    monkeypatch.setattr(queue_api.Config, "QueueConfig", {queue.uid: queue})
    monkeypatch.setattr(queue_api.Config, "update_queue", update_queue)
    monkeypatch.setattr(SUPERVISED, lambda: False)

    def save(signal):
        return client.post(
            "/api/queue/update",
            headers=HEADERS,
            json={
                "queueId": str(queue.uid),
                "data": {"Info": {"AfterAccomplish": signal}},
            },
        ).json()

    # 队列跑完后同样会触发重启，未托管时与即时电源设置一并拒绝
    assert save(PowerSignal.RESTART_SELF.value)["code"] == 409
    assert save(PowerSignal.SHUTDOWN.value)["code"] == 200
    monkeypatch.setattr(SUPERVISED, lambda: True)
    assert save(PowerSignal.RESTART_SELF.value)["code"] == 200
    assert saved == [PowerSignal.SHUTDOWN, PowerSignal.RESTART_SELF]


@pytest.mark.asyncio
async def test_background_work_started_by_a_remote_request_is_not_remote_afterwards():
    import asyncio

    started = asyncio.Event()
    release = asyncio.Event()
    seen = []

    async def background():
        seen.append(is_remote_request())
        started.set()
        await release.wait()
        seen.append(is_remote_request())

    with remote_request():
        task = asyncio.create_task(background())
        await started.wait()
    release.set()
    await task
    # 请求期间仍视为远程，请求结束后任务里的通知不再受出站限制
    assert seen == [True, False]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:36163/api/core/close",
        "http://localhost:36163/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://169.254.169.254/latest/meta-data/",
        "http://0.0.0.0:36163/",
        "not a url",
    ],
)
async def test_remote_outbound_rejects_host_addresses(url):
    with remote_request():
        with pytest.raises(RemoteTargetError):
            await ensure_remote_target_allowed(url)
    # 桌面端与后台任务不受影响
    await ensure_remote_target_allowed(url)


@pytest.mark.asyncio
async def test_remote_outbound_keeps_lan_targets():
    with remote_request():
        await ensure_remote_target_allowed("http://192.168.1.20:8123/api/webhook")
        await ensure_remote_target_allowed("https://10.0.0.5/notify")


@pytest.mark.parametrize(
    "path",
    [
        "/api/plugin/schedule_planner/apply",
        "/api/plugin/schedule_planner/ui/planner.js",
        "/api/plugin/installation/get",
        "/api/plugin_catalog/get",
        "/api/plugin_catalog/refresh",
        "/api/plugin_registry/get",
        "/api/plugin_config/update",
        "/api/tool_config/update",
    ],
)
def test_plugin_queries_and_plugin_owned_routes_stay_available(remote, path):
    """插件环境只读不等于插件不可用：工具页里的插件面板仍要能读写自己的数据。"""
    client, key, _ = remote
    sign_in(client, key)
    assert client.post(path, headers=HEADERS).json() == {"reached": True}


@pytest.fixture
def triggers(monkeypatch):
    async def setup():
        record = PluginRecord.build()
        meta = PluginMeta.build()
        await record.activate()
        await meta.activate()
        return record, meta

    record, meta = asyncio.run(setup())
    monkeypatch.setattr(plugin_api.Config, "plugin_registry", {record.uid: record})
    monkeypatch.setattr(plugin_api.Config, "plugin_catalog", {meta.uid: meta})
    monkeypatch.setattr(PluginMeta, "_installed_record", lambda _: None)
    submitted = []

    def handler(field):
        async def run(self):
            submitted.append(field)

        return run

    for field in ("enable", "disable", "reload", "uninstall"):
        monkeypatch.setattr(PluginRecord, "on_" + field, handler(field))
    monkeypatch.setattr(PluginMeta, "on_install", handler("install"))
    background = BackgroundTaskRegistry()
    monkeypatch.setattr(
        config_manager,
        "_trigger_group",
        background.register_group(
            "test-plugins", max_running=1, max_retained=1, public_capacity=1
        ),
    )
    monkeypatch.setattr(background_tasks, "BackgroundTaskManager", background)
    return record, meta, submitted


@pytest.mark.parametrize(
    ("cls", "field"), [(PluginMeta, "install"), (PluginRecord, "uninstall")]
)
def test_trigger_submission_rejects_remote_plugin_changes(cls, field):
    """即使绕过 HTTP 入口，配置触发器受理时仍拒绝远程安装和卸载。"""
    from app.config.core.manager import TriggerUnavailable, config_manager

    entry = object.__new__(cls)
    with remote_request(), pytest.raises(TriggerUnavailable, match="主机桌面"):
        config_manager.submit_trigger(entry, group="info", field=field, value=True)


def write_trigger(client, triggers, field, headers=HEADERS):
    record, meta, _ = triggers
    if field == "install":
        target, ids = "plugin_catalog", {"metaId": str(meta.uid)}
    else:

        async def prepare():
            record.info.state = (
                PluginState.DISABLED if field == "enable" else PluginState.ENABLED
            )
            await record.commit()

        asyncio.run(prepare())
        target, ids = "plugin_registry", {"recordId": str(record.uid)}
    return client.post(
        f"/api/{target}/update",
        headers=headers,
        json={**ids, "data": {"info": {field: True}}},
    ).json()


def test_registry_rejects_writes_to_read_only_state(triggers):
    """写注册表只能提交生命周期命令，不能随命令伪造插件状态。"""
    record, _, submitted = triggers
    desktop = FastAPI()
    desktop.include_router(plugin_api.router)
    with TestClient(desktop) as client:
        response = client.post(
            "/api/plugin_registry/update",
            json={
                "recordId": str(record.uid),
                "data": {"info": {"enabled": True, "enable": True}},
            },
        )
    assert response.status_code == 422
    assert not submitted


def test_remote_cannot_uninstall_plugin(remote, triggers):
    client, key, _ = remote
    sign_in(client, key)
    out = write_trigger(client, triggers, "uninstall")
    assert out["code"] == 409 and "主机桌面" in out["message"]
    assert triggers[2] == []


@pytest.mark.parametrize("field", ["enable", "disable", "reload"])
def test_remote_can_still_switch_installed_plugins(remote, triggers, field):
    client, key, _ = remote
    sign_in(client, key)
    result = write_trigger(client, triggers, field)
    assert result["code"] == 200, result
    task = result["triggerTasks"]["info." + field]
    response = client.post(
        "/api/background_tasks/get", headers=HEADERS, json={"taskId": task}
    )
    assert response.json()["data"]["state"] == "succeeded"
    assert triggers[2] == [field]


@pytest.mark.parametrize("field", ["install", "uninstall"])
def test_desktop_plugin_changes_are_unchanged(triggers, field):
    desktop = FastAPI()
    desktop.include_router(plugin_api.router)
    with TestClient(desktop) as client:
        result = write_trigger(client, triggers, field, headers={})
        assert result["code"] == 200, result
    assert triggers[2] == [field]
