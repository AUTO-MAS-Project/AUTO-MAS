"""从宿主路由和 SDK 验证共享账号，数据中心仅用内存 HTTP 替身。"""

import asyncio
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI

from app.api import share
from app.services.common.config_center import (
    PROJECT_KEY,
    ConfigCenterClient,
    ConfigCenterError,
)


@pytest.mark.asyncio
async def test_login_and_owned_resources_are_shared_across_host_and_plugin(monkeypatch):
    import auto_mas_core as sdk

    from app.services.common.config_center import resources

    data_center = sdk.data_center
    center = ConfigCenterClient()
    monkeypatch.setattr(share, "ConfigCenter", center)
    monkeypatch.setattr(resources, "ConfigCenter", center)
    calls = []
    item = {
        "id": 11,
        "project_key": PROJECT_KEY,
        "category_key": "example",
        "display_name": "Sample",
        "published_version_no": 1,
        "latest_version_no": 2,
        "latest_review_status": "rejected",
    }
    entries = [item]

    def respond(request: httpx.Request):
        path = request.url.path.split("/v1")[-1]
        calls.append((request.method, path))
        if path == f"/projects/{PROJECT_KEY}/categories":
            assert "Authorization" not in request.headers
            data = [{"category_key": "example", "category_name": "Examples"}]
        elif path == "/auth/device/code":
            data = {
                "device_code": "test-private-code",
                "user_code": "DEMO",
                "interval": 1,
            }
        elif path == "/auth/device/token":
            data = {
                "status": "authorized",
                "username": "owner",
                "access_token": "test-private-token",
                "expires_in": 3600,
            }
        else:
            assert request.headers["Authorization"] == "Bearer test-private-token"
            if path == "/user/files":
                assert request.url.params["project_key"] == PROJECT_KEY
                params = request.url.params
                rows = entries
                if "status" in params:
                    assert (
                        params["category_key"] == "example"
                        and params["keyword"] == "Sample"
                    )
                    rows = [
                        row for row in rows if row.get("status") == params["status"]
                    ]
                size = int(params["page_size"])
                start = (int(params["page"]) - 1) * size
                data = {
                    "items": rows[start : start + size],
                    "pagination": {
                        "total": len(rows),
                        "has_next": start + size < len(rows),
                    },
                }
            elif path == "/user/files/11":
                data = {**item, "description": "edited"}
            else:
                assert path == "/user/files/11/versions"
                if request.method == "POST":
                    assert b"v3 changes" in request.content
                    data = {"id": 11, "version": {"version_no": 3}}
                else:
                    data = [
                        {
                            "version_no": 2,
                            "review_comment": "revise",
                            "review_status": "rejected",
                        }
                    ]
        return httpx.Response(200, json={"data": data})

    monkeypatch.setattr(
        center,
        "_client",
        lambda *_: httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    app = FastAPI()
    app.include_router(share.router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://host/api/share/"
    ) as api:
        first, second = await asyncio.gather(
            api.post("auth/start"), api.post("auth/start")
        )
        assert first.json()["userCode"] == second.json()["userCode"] == "DEMO"
        assert "test-private" not in first.text + second.text
        assert calls == [("POST", "/auth/device/code")]
        # 无需任何页面驱动 /poll，授权会在服务端完成。
        async with asyncio.timeout(5):
            while center.get_status()["status"] == "pending":
                await asyncio.sleep(0.02)
        status = await api.post("auth/status")
        assert status.json()["username"] == "owner"
        assert "test-private" not in status.text
        assert calls.count(("POST", "/auth/device/token")) == 1
        categories = (await api.post("files/categories")).json()
        assert categories["categories"] == {"example": "Examples"}
        files = (await api.post("files/mine", json={"categoryKey": "example"})).json()
        assert files["items"][0]["publishedVersionNo"] == 1
        assert files["items"][0]["latestReviewStatus"] == "rejected"
        mine = await data_center.list_my_files(category_key="example")
        assert mine["items"] == files["items"]

        # 服务端先分页，前 20 份都已回收。设置和插件应看到相同的有效总数。
        statuses = (
            ["recycled"] * 20
            + ["archived", "disabled"]
            + ["active"] * 80
            + ["recycled"]
        )
        entries = [
            {**item, "id": index, "status": status}
            for index, status in enumerate(statuses, start=1)
        ]
        first = (
            await api.post(
                "files/mine",
                json={"categoryKey": "example", "keyword": "Sample", "pageSize": 10},
            )
        ).json()
        assert first["total"] == 82 and first["hasNext"]
        assert [row["fileId"] for row in first["items"]] == list(range(21, 31))
        last = await data_center.list_my_files(
            category_key="example", keyword="Sample", page=5
        )
        assert last["total"] == 82 and not last["hasNext"]
        assert [row["fileId"] for row in last["items"]] == [101, 102]
        versions = (await api.post("files/versions", json={"fileId": 11})).json()
        assert versions["items"][0]["reviewComment"] == "revise"
        edited = (
            await api.post(
                "files/description", json={"fileId": 11, "description": "edited"}
            )
        ).json()
        assert edited["data"]["description"] == "edited"
        args = dict(
            file_id=11,
            display_name="test",
            description="",
            filename="demo.json",
            content=b"{}",
            content_type="application/json",
            change_note="v3 changes",
        )
        with pytest.raises(data_center.DataCenterError):
            await data_center.publish_file(
                username="other", category_key="example", **args
            )
        with pytest.raises(data_center.DataCenterError):
            await data_center.publish_file(
                username="owner", category_key="other", **args
            )
        assert ("POST", "/user/files/11/versions") not in calls
        submitted = await data_center.publish_file(
            username="owner", category_key="example", **args
        )
        assert submitted["version"]["version_no"] == 3
        assert (await api.post("auth/logout")).json()["authStatus"] == "idle"
        assert (await api.post("files/mine", json={})).json()["code"] == 401
        with pytest.raises(data_center.DataCenterError):
            await data_center.list_my_files(category_key="example")


@pytest.mark.asyncio
async def test_authorization_can_be_cancelled_and_a_late_rejection_cannot_log_out_another_account(
    monkeypatch,
):
    center = ConfigCenterClient()
    started = asyncio.Event()
    finish = asyncio.Event()

    async def respond(request):
        if request.url.path.endswith("/code"):
            return httpx.Response(
                200, json={"data": {"device_code": "demo", "user_code": "CODE"}}
            )
        started.set()
        await finish.wait()
        return httpx.Response(401, json={})

    monkeypatch.setattr(
        center,
        "_client",
        lambda *_: httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    )
    await center.start_authorization()
    await center.cancel_authorization()
    assert center.get_status()["status"] == "idle"
    center._token_expires_at = datetime.now() + timedelta(hours=1)
    center._token = "test-old"
    request = asyncio.create_task(center.list_my_files())
    await asyncio.wait_for(started.wait(), 2)
    center._token = "test-new"
    center._username = "new-owner"
    finish.set()
    with pytest.raises(ConfigCenterError):
        await request
    assert center.get_status()["username"] == "new-owner"
