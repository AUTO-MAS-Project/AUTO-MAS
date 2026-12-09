"""跟随模式仅为本轮选中且到期的专项连接分身。"""

import asyncio
from datetime import datetime, timedelta

import pytest

from app.core import Config
from app.core.desktop_session.lifecycle import DesktopSessionDisconnected
from app.models.schema import TaskSelectionNode
from tests.core.test_desktop_account_routing import routing_world as routing_world
from tests.support.scheduler import scheduler as scheduler


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("desktop_today", "selection", "expected_connection"),
    [
        (False, "all", False),
        (False, "both", False),
        (True, "main", False),
        (True, "both", True),
        (True, "all", True),
    ],
)
async def test_follow_connects_only_for_selected_runnable_rows(
    routing_world, monkeypatch, desktop_today, selection, expected_connection
):
    world = routing_world
    desktop_id = await world["add_script"]("desktop", "pc")
    main_id = await world["add_script"]("main", "emulator")
    world["setting"].DesktopSession.Targets = [str(desktop_id)]
    await world["setting"].commit()
    qid = await world["add_queue"]([desktop_id, main_id], mode="follow")
    rows = list(Config.QueueConfig[qid].QueueItem.values())
    rows[0].Schedule.Days = (
        [datetime.now().astimezone().strftime("%A")] if desktop_today else []
    )
    await rows[0].commit()
    children = (
        {}
        if selection == "all"
        else {index: {"uid": str(row.uid)} for index, row in enumerate(rows)}
        if selection == "both"
        else {0: {"uid": str(rows[1].uid)}}
    )
    connected = []
    get_target = world["service"]._connected_target

    def connect():
        connected.append(True)
        return get_target()

    monkeypatch.setattr(world["service"], "_connected_target", connect)
    task_id = await world["service"].start_configured_task(
        TaskSelectionNode.model_validate({"uid": str(qid), "children": children})
    )
    run = world["manager"].task_handler[task_id]
    await asyncio.wait_for(run.accomplish.wait(), 5)

    assert bool(connected) == expected_connection
    assert run.task_info.status == "success", run.task_info.current.log
    expected_names = ["desktop", "main"] if expected_connection else ["main"]
    assert [name for name, _, _, _ in world["seen"]["workers"]] == expected_names
    assert [target for _, _, target, _ in world["seen"]["workers"]] == (
        [7, None] if expected_connection else [None]
    )
    assert [artifact for _, _, _, artifact in world["seen"]["workers"]] == [
        f"https://example.test/{sid}"
        for sid in ([desktop_id, main_id] if expected_connection else [main_id])
    ]
    assert len(world["seen"]["transfers"]) == len(expected_names)
    assert all(target is None for _, target in world["seen"]["transfers"])
    if selection != "main" and not desktop_today:
        assert [script.status for script in run.task_info.script_list] == [
            "跳过",
            "完成",
        ]


@pytest.mark.asyncio
async def test_follow_active_row_still_requires_connected_desktop(
    routing_world, monkeypatch
):
    world = routing_world
    sid = await world["add_script"]("desktop", "pc")
    world["setting"].DesktopSession.Targets = [str(sid)]
    await world["setting"].commit()
    qid = await world["add_queue"]([sid], mode="follow")
    row = next(iter(Config.QueueConfig[qid].QueueItem.values()))
    row.Schedule.Days = [datetime.now().astimezone().strftime("%A")]
    await row.commit()

    def disconnected():
        raise DesktopSessionDisconnected("分身未连接")

    monkeypatch.setattr(world["service"], "_connected_target", disconnected)
    with pytest.raises(DesktopSessionDisconnected):
        await world["service"].start_configured_task(TaskSelectionNode(uid=str(qid)))
    assert not world["manager"].task_info
    assert not world["seen"]["transfers"]


@pytest.mark.asyncio
async def test_follow_execution_and_prefetch_keep_admission_weekday(
    routing_world, monkeypatch
):
    from app.core.desktop_session import lifecycle

    now = datetime.now().astimezone()
    admitted = now - timedelta(days=1)

    class AdmissionClock:
        @staticmethod
        def now():
            return admitted

    monkeypatch.setattr(lifecycle, "datetime", AdmissionClock)
    world = routing_world
    ids = [await world["add_script"](name, "pc") for name in ("first", "next-day")]
    world["setting"].DesktopSession.Targets = list(map(str, ids))
    await world["setting"].commit()
    qid = await world["add_queue"](ids, mode="follow")
    for row, day in zip(
        Config.QueueConfig[qid].QueueItem.values(), (admitted, now), strict=True
    ):
        row.Schedule.Days = [day.strftime("%A")]
        await row.commit()
    uid = await world["service"].start_configured_task(TaskSelectionNode(uid=str(qid)))
    run = world["manager"].task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 3)
    assert [s.status for s in run.task_info.script_list] == ["完成", "跳过"]
    assert world["seen"]["operations"] == [("pc", 7)]
    assert len(world["seen"]["transfers"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["follow", "desktop", "standalone"])
@pytest.mark.parametrize("account_override", [False, True])
@pytest.mark.parametrize("resume_after_login", [False, True])
async def test_main_only_account_selection_skips_desktop_login(
    routing_world, monkeypatch, mode, account_override, resume_after_login
):
    world = routing_world
    sid = await world["add_script"](
        "main-only",
        "pc" if account_override else "emulator",
        account_games=[None, "emulator"] if account_override else None,
    )
    world["setting"].DesktopSession.Targets = [str(sid)]
    await world["setting"].commit()
    user = list(world["scripts"][sid].users.keys())[-1]
    selected = {0: {"uid": str(user)}} if account_override else {}
    if mode == "standalone":
        root = {"uid": "-", "children": {0: {"uid": str(sid), "children": selected}}}
    else:
        qid = await world["add_queue"]([sid], mode=mode)
        row = next(iter(Config.QueueConfig[qid].QueueItem.values()))
        root = {
            "uid": str(qid),
            "children": {0: {"uid": str(row.uid), "children": selected}},
        }

    def unexpected_connection():
        pytest.fail("本轮账号全部走主桌面时应直接受理并预下载")

    monkeypatch.setattr(world["service"], "_connected_target", unexpected_connection)
    task_id = await world["service"].start_configured_task(
        TaskSelectionNode.model_validate(root), require_desktop=resume_after_login
    )
    run = world["manager"].task_handler[task_id]
    await asyncio.wait_for(run.accomplish.wait(), 5)
    assert run.task_info.status == "success", run.task_info.current.log
    assert [target for _, _, target, _ in world["seen"]["workers"]] == [None]
    assert len(world["seen"]["transfers"]) == 1
    assert all(target is None for _, target in world["seen"]["transfers"])


@pytest.mark.asyncio
async def test_disabled_desktop_account_does_not_request_login(
    routing_world, monkeypatch
):
    world = routing_world
    sid = await world["add_script"]("mixed", "pc", account_games=[None, "emulator"])
    pc_user = next(iter(world["scripts"][sid].users.values()))
    pc_user.info.enabled = False
    await pc_user.commit()
    world["setting"].DesktopSession.Targets = [str(sid)]
    await world["setting"].commit()
    qid = await world["add_queue"]([sid], mode="follow")

    def unexpected_connection():
        pytest.fail("已禁用的分身账号不应触发登录")

    monkeypatch.setattr(world["service"], "_connected_target", unexpected_connection)
    run = await world["run_queue"](qid)
    assert run.task_info.status == "success", run.task_info.current.log
    assert [
        (account, target) for _, account, target, _ in world["seen"]["workers"]
    ] == [("account-1", None)]
