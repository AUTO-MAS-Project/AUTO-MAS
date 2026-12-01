import json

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
        {"a": {"CloudGenshinToken": True}},
    )
    assert _load_game_sign_result_snapshot(path, result_date="2026-12-03") == ({}, {})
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
