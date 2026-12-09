"""业务就绪阶段结算：失败阶段归属、错误码与健康响应体量上限。"""

import json

import pytest

from app.core.business_readiness import (
    BUSINESS_FAILURE_MESSAGE_MAX,
    MISSING_PLUGINS_MAX,
    BusinessStartupError,
    MissingPlugin,
    business_stage,
    settle_business_failure,
)

OPERATION_ID = "01K9T1S000B2C3D4E5F6G7H8J9"


def _missing(index: int, *, width: int = 1) -> MissingPlugin:
    return MissingPlugin(
        plugin_name=f"adapter_{index}_" + "x" * width,
        package_name=f"auto-mas-adapter-{index}-" + "y" * width,
        required_version=">=" + "9" * width,
        installed_version="0." + "1" * width,
        reason="version_mismatch",
        source="config",
        error_type="E" * width,
    )


def test_innermost_stage_wins_and_exception_is_unchanged():
    """标记只附加阶段，异常类型和消息原样上抛，供旧调用方继续判断。"""
    error = OSError("installation unavailable")
    with pytest.raises(OSError) as raised:
        with business_stage("config_migration"):
            with business_stage("plugin_load"):
                raise error
    assert raised.value is error
    failure = settle_business_failure(error, operation_id=None)
    assert failure.stage == "plugin_load"
    assert failure.code == "BUSINESS_PLUGIN_LOAD_FAILED"
    assert "installation unavailable" in failure.message


@pytest.mark.parametrize(
    ("stage", "code"),
    [
        ("config_migration", "BUSINESS_MIGRATION_FAILED"),
        ("business_start", "BUSINESS_START_FAILED"),
    ],
)
def test_each_stage_has_its_own_code(stage, code):
    with pytest.raises(ValueError) as raised:
        with business_stage(stage):
            raise ValueError("损坏")
    assert settle_business_failure(raised.value, operation_id=None).code == code


def test_untagged_failure_settles_as_business_start():
    """配置与插件之后的步骤（历史库、主定时器）没有显式阶段时归业务启动。"""
    failure = settle_business_failure(RuntimeError("定时器"), operation_id=None)
    assert failure.stage == "business_start"
    assert failure.code == "BUSINESS_START_FAILED"


def test_required_plugin_error_keeps_its_stage_inside_outer_stage():
    error = BusinessStartupError(
        "plugin_load",
        "缺少必需插件",
        missing=[_missing(1)],
        code="BUSINESS_REQUIRED_PLUGIN_MISSING",
    )
    with pytest.raises(BusinessStartupError):
        with business_stage("config_migration"):
            raise error
    failure = settle_business_failure(error, operation_id=OPERATION_ID)
    assert failure.stage == "plugin_load"
    assert failure.code == "BUSINESS_REQUIRED_PLUGIN_MISSING"
    assert failure.operation_id == OPERATION_ID
    assert [item["pluginName"] for item in failure.to_health()["missingPlugins"]] == [
        "adapter_1_x"
    ]


def test_operation_id_is_only_reported_for_canonical_ulid():
    failure = settle_business_failure(RuntimeError("x"), operation_id="not-a-ulid")
    assert failure.operation_id is None


def test_health_payload_is_bounded_even_for_huge_failures():
    """缺包清单和每个字段都有上限，整份健康响应远低于 Runtime 的 64 KiB 拒收线。"""
    error = BusinessStartupError(
        "plugin_load",
        "m" * 100_000,
        missing=[_missing(index, width=5_000) for index in range(1_000)],
    )
    payload = settle_business_failure(error, operation_id=OPERATION_ID).to_health()
    assert len(payload["missingPlugins"]) == MISSING_PLUGINS_MAX
    assert payload["missingPluginsOmitted"] == 1_000 - MISSING_PLUGINS_MAX
    assert len(payload["message"]) <= BUSINESS_FAILURE_MESSAGE_MAX + 1
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    # 其余健康字段（后台警告最多 20 条、每条约 300 字）另占约 20 KiB。
    assert len(encoded) < 16 * 1024


@pytest.mark.parametrize(
    ("error_type", "expected"),
    [
        ("ImportError", "ImportError"),
        ("PluginPrecheckError", "PluginPrecheckError"),
        (r"ImportError: C:\Users\someone\secret.json", None),
        ("E" * 65, None),
        (None, None),
    ],
)
def test_missing_plugin_reports_only_an_exception_type_name(error_type, expected):
    """缺包项只上报异常类型名；带正文或超长的值不进健康响应。"""
    item = MissingPlugin(
        plugin_name="maa_adapter",
        package_name="auto-mas-maa-adapter",
        required_version=None,
        installed_version="0.1.4",
        reason="load_failed",
        source="config",
        error_type=error_type,
    )
    health = item.to_health()
    assert health["errorType"] == expected
    assert "detail" not in health
