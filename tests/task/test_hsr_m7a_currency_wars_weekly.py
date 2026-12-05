"""三月七货币战争走周积分入口（routine --retry-step weekly_currencywars）的回归。

单局命令 currencywars 开打前不看本周积分，MAS 没登记上周常完成时会每天重打一局；
改走三月七自己的周积分步骤，并按分子等于分母判定积分已满。
"""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.task.HSR.tools.log_detect import detect_weekly_completion
from app.task.HSR.tools.m7a_control import (
    M7A_WEEKLY_CURRENCY_WARS_MAX_MATCHES,
    HSRM7AControl,
)
from app.task.HSR.tools.m7a_paths import supports_retry_step
from app.task.HSR.tools.m7a_runtime import M7ARunner


def _install_m7a(root: Path, version: str | None) -> Path:
    if version is not None:
        marker = root / "assets" / "config" / "version.txt"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(version, encoding="utf-8")
    return root


def _control(logs: list[str]) -> HSRM7AControl:
    switcher = SimpleNamespace(
        cloud=False,
        runtime=None,
        wait_before_external_script=AsyncMock(),
    )
    return HSRM7AControl(
        script_config=SimpleNamespace(),
        account_switcher=switcher,
        append_log=logs.append,
        module_timeout_seconds=lambda _key: 3600,
        queue_eow_completion=lambda *args: None,
        queue_weekly_completion=lambda *args: None,
        record_module_result=lambda **kwargs: None,
    )


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("v2026.12.7", True),
        ("v2026.11.28", True),
        ("v2026.11.25-beta", True),
        ("v2026.11.19", False),
        ("not-a-version", False),
        (None, False),
    ],
)
def test_supports_retry_step_by_installed_version(tmp_path, version, expected):
    assert supports_retry_step(_install_m7a(tmp_path, version)) is expected


def test_new_m7a_runs_weekly_step_with_scaled_timeout(tmp_path):
    logs: list[str] = []
    root = _install_m7a(tmp_path, "v2026.12.7")

    plan = _control(logs).plan_currency_wars_commands(str(root), "甲", 3600)

    assert plan == [
        (
            "routine",
            ("--retry-step", "weekly_currencywars"),
            3600 * M7A_WEEKLY_CURRENCY_WARS_MAX_MATCHES,
        )
    ]
    assert logs == []


@pytest.mark.parametrize("version", ["v2026.11.19", None])
def test_old_or_unknown_m7a_falls_back_to_single_match(tmp_path, version):
    logs: list[str] = []
    root = _install_m7a(tmp_path, version)

    plan = _control(logs).plan_currency_wars_commands(str(root), "甲", 3600)

    assert plan == [("currencywars", (), 3600)]
    assert len(logs) == 1 and "请更新三月七" in logs[0]


def test_run_m7a_command_passes_extra_args_to_runner():
    logs: list[str] = []
    runner = SimpleNamespace(
        run_task=AsyncMock(return_value=SimpleNamespace(success=True))
    )

    asyncio.run(
        _control(logs).run_m7a_command(
            runner,
            "甲",
            "货币战争",
            "routine",
            timeout_seconds=10800,
            extra_args=("--retry-step", "weekly_currencywars"),
        )
    )

    runner.run_task.assert_awaited_once_with(
        "routine", timeout=10800, extra_args=("--retry-step", "weekly_currencywars")
    )
    assert "（routine --retry-step weekly_currencywars）" in logs[0]


def test_runner_appends_extra_args_to_command_line(tmp_path):
    (tmp_path / "March7th Assistant.exe").write_bytes(b"")
    runner = M7ARunner(tmp_path)
    opened = AsyncMock(side_effect=RuntimeError("stop before spawn"))
    runner._process_manager.open_process = opened

    result = asyncio.run(
        runner.run_task(
            "routine", timeout=5, extra_args=("--retry-step", "weekly_currencywars")
        )
    )

    assert not result.success
    assert opened.await_args.args == (
        str(tmp_path / "March7th Assistant.exe"),
        "routine",
        "--retry-step",
        "weekly_currencywars",
    )


@pytest.mark.parametrize(
    ("line", "completed"),
    [
        ("货币战争积分 18000/18000，已领取本次奖励", True),
        ("货币战争积分 18000/18000，当前无待领奖励", True),
        # 上限变了也认，只要求分子等于分母。
        ("货币战争积分 20000/20000，当前无待领奖励", True),
        ("货币战争积分 8000/18000，已领取本次奖励", False),
        ("货币战争积分 1800/18000，当前无待领奖励", False),
        ("货币战争已领取本次奖励，仍有可领取档位", False),
    ],
)
def test_currency_wars_full_score_marker(line, completed):
    result = SimpleNamespace(output=f"INFO | {line}", error="")

    done, reason = detect_weekly_completion(result, "M7A", "CurrencyWars")

    assert done is completed
    if completed:
        assert line.split("，")[0] in reason
