import json

import pytest

from app.tools.common.community.sign import (
    clear_community_provider_results,
    format_community_sign_results,
    merge_community_sign_results,
)


def test_legacy_snapshot_only_skips_providers_with_completed_results(tmp_path):
    from app.core.config.manager import _load_game_sign_result_snapshot

    path = tmp_path / "GameSignResult.json"
    group = {
        "account_uid": "a",
        "games": [
            {"game": "原神", "status": "成功"},
            {"game": "崩坏：星穹铁道", "status": "失败"},
            {"game": "云原神", "status": "已签到"},
        ],
    }
    result = {"米游社": [group], "未知平台": [group], "森空岛": [{"games": {}}]}
    payload = {"date": "2026-12-02", "result": result}
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert _load_game_sign_result_snapshot(path, result_date=payload["date"]) == (
        result,
        {"a": {"CloudGenshinToken:standalone": True}},
    )
    assert _load_game_sign_result_snapshot(path, result_date="2026-12-03") == ({}, {})
    # 上一版只有平台键；恢复时按当时米游社凭据的可读状态归到对应来源。
    old_attempts = {
        "locked": {"CloudGenshinToken": True, "MiyousheToken": False},
        "readable": {"CloudGenshinToken": True, "MiyousheToken": True},
    }
    path.write_text(json.dumps({**payload, "attempts": old_attempts}), encoding="utf-8")
    _, restored = _load_game_sign_result_snapshot(path, result_date=payload["date"])
    assert restored == {
        "locked": {"CloudGenshinToken:standalone": True, "MiyousheToken": False},
        "readable": {"CloudGenshinToken:MiyousheToken": True, "MiyousheToken": True},
    }
    # 新快照的空映射可能来自用户刚换绑，不能从展示结果反推覆盖。
    path.write_text(json.dumps({**payload, "attempts": {}}), encoding="utf-8")
    assert _load_game_sign_result_snapshot(path, result_date=payload["date"]) == (
        result,
        {},
    )


def test_retry_and_rebind_preserve_other_results_on_shared_platform():
    def result(uid, game, status, field):
        return {
            "account_uid": uid,
            "account": uid,
            "platform": "米游社",
            "game": game,
            "status": status,
            "_provider_field": field,
        }

    def games(snapshot, uid):
        group = next(g for g in snapshot["米游社"] if g["account_uid"] == uid)
        return [(item["game"], item["status"]) for item in group["games"]]

    raw = [
        result("a", "原神", "成功", "MiyousheToken"),
        result("a", "云原神凭据", "失败", "CloudGenshinToken"),
        result("b", "云原神", "成功", "CloudGenshinToken"),
    ]
    # 模拟从磁盘读取旧快照；公开的 JSON 只有账号、游戏和展示状态。
    saved = json.dumps(format_community_sign_results(raw))
    assert "_provider_field" not in saved
    snapshot = json.loads(saved)

    retry = [result("a", "云原神", "成功", "CloudGenshinToken")]
    merge_community_sign_results(
        snapshot, format_community_sign_results(retry), raw_results=retry
    )
    assert games(snapshot, "a") == [("原神", "成功"), ("云原神", "成功")]
    assert games(snapshot, "b") == [("云原神", "成功")]

    # 米游社重跑后只得到通知占位，原神旧记录应消失，云原神仍可见。
    empty = [{**result("a", "", "失败", "MiyousheToken"), "_notification_only": True}]
    merge_community_sign_results(
        snapshot, format_community_sign_results(empty), raw_results=empty
    )
    assert games(snapshot, "a") == [("云原神", "成功")]
    clear_community_provider_results(snapshot, "a", {"CloudGenshinToken"})
    assert [group["account_uid"] for group in snapshot["米游社"]] == ["b"]
    assert "_provider_field" not in json.dumps(snapshot)


@pytest.mark.asyncio
async def test_cloud_sign_retries_with_recovered_cookie(
    tmp_path, monkeypatch, isolated_app_paths
):
    from unittest.mock import AsyncMock

    from app.core import Config, Notify
    from app.core.timer import MainTimer
    from app.models.config import ToolsConfig
    from app.tools.common.community import sign
    from app.tools.common.community.providers import cloud_genshin, miyoushe
    from tests.config_support import activate_config

    tools = ToolsConfig.build(payload={"GameSign": {"Enabled": True}})
    await activate_config(tools, tmp_path / "tools.yaml")
    await activate_config(tools.GameSign_Accounts, tmp_path / "accounts.yaml")
    monkeypatch.setattr(Config, "ToolsConfig", tools)
    monkeypatch.setattr(Config, "_game_sign_result_date", "")
    await Config.add_game_sign_account()
    tokens = {
        "MiyousheToken": None,
        "CloudGenshinToken": "expired-cloud-test-credential",
    }
    monkeypatch.setattr(
        sign, "read_sign_token", lambda account, field: tokens.get(field, "")
    )
    monkeypatch.setattr(sign, "check_community_system_time", AsyncMock())
    monkeypatch.setattr(Notify.community, "submit", AsyncMock(return_value=[]))
    mys = AsyncMock(
        return_value=[{"platform": "米游社", "game": "原神", "status": "成功"}]
    )
    cloud = AsyncMock(
        side_effect=[
            [{"platform": "米游社", "game": "云原神", "status": "失败"}],
            [{"platform": "米游社", "game": "云原神", "status": "成功"}],
        ]
    )
    monkeypatch.setattr(miyoushe, "miyoushe_sign_in", mys)
    monkeypatch.setattr(cloud_genshin, "cloud_genshin_sign_in", cloud)

    async def trigger():
        return await MainTimer.try_community_for_task(source="task_scheduled")

    await trigger()
    cloud.assert_awaited_once()
    mys.assert_not_awaited()
    assert await trigger() == []
    Config._restore_game_sign_results()
    tokens["MiyousheToken"] = "account_id=10001; cookie_token=test"
    recovered = await trigger()
    assert [call.args[0] for call in cloud.await_args_list] == [
        "expired-cloud-test-credential",
        "account_id=10001; cookie_token=test",
    ]
    assert {(row["game"], row["status"]) for row in recovered} == {
        ("原神", "成功"),
        ("云原神", "成功"),
    }
    mys.assert_awaited_once()
    assert await trigger() == []
