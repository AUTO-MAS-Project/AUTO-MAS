"""MaaEnd 新旧日志格式均应进入当前用户的任务报告。"""

import asyncio
from datetime import datetime

import pytest

from app.models.config import MaaEndConfig, MaaEndUserConfig
from app.models.task import LogRecord
from app.services.common.maa_capture import capture_adb, capture_win32
from app.task.MaaEnd.AutoProxy import AutoProxyTask
from tests.runtime_support import RuntimeStub as SimpleNamespace
from tests.runtime_support import create_runtime_tree


@pytest.mark.asyncio
async def test_scheduler_log_keeps_task_progress_without_framework_diagnostics(
    tmp_path,
):
    config = MaaEndConfig(Info={"Path": tmp_path})
    await config.activate()
    uid = config.UserData.add(
        MaaEndUserConfig, payload={"Info": {"IfQuickConfig": False}}
    )
    await config.UserData.commit()
    root, script, user = await create_runtime_tree(
        script_id=str(config.uid), user_id=str(uid)
    )
    script._manager_controls_users = True
    await script.set_current_index(0)
    proxy = AutoProxyTask(
        script_info=script,
        script_config=config,
        user_config=config.UserData,
        emulator_manager=None,
        capture_adb=capture_adb,
        capture_win32=capture_win32,
    )
    await proxy.prepare()
    now = datetime.now().astimezone()
    proxy.cur_user_log = await user.add_log_record(now, LogRecord(phase="Routine"))
    proxy.task_dict = {"日常奖励领取": {"daily": True}, "关闭游戏": {"close": True}}
    progress = [
        "[2026-12-02 06:54:02.000] 任务开始: 日常奖励领取\n",
        "[2026-12-02 06:54:18.000] 任务完成: 日常奖励领取\n",
        "[2026-12-02 06:54:18.001] 任务开始: 关闭游戏\n",
        "[2026-12-02 06:54:20.000] 任务完成: 关闭游戏\n",
    ]
    diagnostic = (
        "[2026-12-02 06:54:03.411][ERR][Px40440][Tx63838][PipelineTask.cpp]"
        "[L362][MaaNS::TaskNS::PipelineTask::recognize_list] get_pipeline_data failed, "
        'node not exist [node={"anchor":true,"jump_back":true,"name":"MouseMoveResetAnchor"}]\n'
    )

    await proxy.check_log([progress[0], diagnostic], now)
    assert root.get_log_snapshot()["log"] == progress[0]

    mixed = [progress[0], diagnostic, *progress[1:]]
    await proxy.check_log(mixed, now, if_stream_end=True)
    assert root.get_log_snapshot()["log"] == "".join(progress)
    assert proxy.cur_user_log.status == "Success!"
    assert proxy.cur_user_log.content == mixed


@pytest.mark.parametrize(
    "detail",
    [
        "线路1：岩天使叶采集失败",
        "路线 2：岩天使叶采集失败",
        "岩天使叶采集失败",
        '<span style="color: red; font-weight: bold;">岩天使叶采集失败</span>',
        "&lt;span style=&quot;color: red; font-weight: bold;&quot;&gt;岩天使叶采集失败&lt;/span&gt;",
    ],
)
@pytest.mark.parametrize("mode", ["逐条", "汇总", "关闭"])
def test_collection_failure_reaches_user_report(tmp_path, detail, mode):
    proxy = AutoProxyTask.__new__(AutoProxyTask)
    proxy.user_state = lambda user: user
    proxy.cur_user_item = SimpleNamespace(push_log=[], push_log_mode=mode)
    proxy.push_log_enabled = mode != "关闭"
    path = tmp_path / "run.log"
    path.write_text(
        "[2026-11-02 10:13:00.000] 任务开始: 🧺自动采集\n"
        f"[2026-11-02 10:14:00.000] {detail}\n"
        "[2026-11-02 10:15:00.000] 血菌、武陵石采集失败\n"
        "[2026-11-02 10:16:00.000] 种植食材箱（路线1）采集失败\n"
        "[2026-11-02 10:17:00.000] 任务失败: 🧺自动采集\n",
        encoding="utf-8",
    )
    asyncio.run(proxy._append_stage_log_details([path]))
    assert [entry[1] for entry in proxy.cur_user_item.push_log] == (
        []
        if mode == "关闭"
        else ["❌ 失败: 自动采集（岩天使叶、血菌、武陵石、种植食材箱（路线1））"]
    )


def test_details_do_not_cross_task_or_retry_boundaries(tmp_path):
    proxy = AutoProxyTask.__new__(AutoProxyTask)
    proxy.user_state = lambda user: user
    proxy.cur_user_item = SimpleNamespace(push_log=[], push_log_mode="汇总")
    proxy.push_log_enabled = True
    path = tmp_path / "run.log"
    messages = [
        "无主采集失败",
        "任务开始: 自动采集",
        "岩天使叶采集失败",
        "任务失败: 自动采集",
        "任务开始: 自动采集",
        "任务完成: 自动采集",
        "迟到采集失败",
        "任务开始: 自动囤货",
        "🚨发生严重错误，已停止任务（商品识别结果不可用）",
        "任务失败: 自动囤货",
        "任务开始: 送礼",
        "⚠️ 寻路或寻找干员失败，尝试重试...",
        "任务失败: 送礼",
        "任务开始: 拜访好友",
        "现在游戏时间是周一，根据执行周期跳过任务",
        "任务完成: 拜访好友",
    ]
    path.write_text(
        "".join(f"[2026-11-02 10:13:00.000] {text}\n" for text in messages),
        encoding="utf-8",
    )
    asyncio.run(proxy._append_stage_log_details([path]))
    assert [entry[1] for entry in proxy.cur_user_item.push_log] == [
        "✅ 成功: 自动采集",
        "❌ 失败: 自动囤货（商品识别结果不可用）",
        "❌ 失败: 送礼（寻路或寻找干员失败）",
        "⏭ 跳过: 拜访好友",
    ]
