"""使用 MaaEnd 标识，通过宿主主连接复现 T05 的消息转接基线。"""

import os
import sys
from contextlib import chdir
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory


def check_message_relay() -> None:
    from auto_mas_core import PluginWsRelay
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.core import router
    from app.core.ws import MainConnection

    app = FastAPI()
    app.include_router(router)
    app.state.background_status = "ready"
    relay = PluginWsRelay(plugin_id="maaend_adapter", default_project_name="MaaEnd")
    date = datetime(2026, 12, 8, tzinfo=UTC)
    expected = {
        "id": "Plugin",
        "type": "plugin.message",
        "data": {
            "pluginId": "maaend_adapter",
            "projectName": "MaaEnd",
            "kind": "completed",
            "date": date.isoformat(timespec="seconds"),
            "content": "T05 completed",
            "image": None,
        },
    }

    with TestClient(app) as client:
        assert client.portal is not None
        send = client.portal.call
        with client.websocket_connect("/api/core/ws") as socket:
            assert send(partial(relay.send_completed, "T05 completed", date=date))
            assert socket.receive_json() == expected

        assert send(MainConnection.wait_until_disconnected)
        assert (
            send(partial(relay.send_failed, "T05 while disconnected", date=date))
            is False
        )

        with client.websocket_connect("/api/core/ws") as socket:
            assert send(partial(relay.send_error, "T05 after reconnect", date=date))
            assert socket.receive_json() == {
                **expected,
                "data": {
                    **expected["data"],
                    "kind": "error",
                    "content": "T05 after reconnect",
                },
            }

    print(
        "plugin.message: online delivery, offline rejection, reconnect without replay"
    )


if __name__ == "__main__":
    host = Path(__file__).resolve().parents[3]
    sys.path[:0] = [str(host), str(host / "plugins/auto_mas_core/src")]
    # 控制台日志即可，避免 Windows 退出前仍打开临时目录内的日志文件。
    os.environ["AUTO_MAS_LOGFLOW_WORKER"] = "1"
    with TemporaryDirectory(prefix="automas-t05-message-") as workdir, chdir(workdir):
        check_message_relay()
