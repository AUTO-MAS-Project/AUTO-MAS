"""锁定发行包仍从宿主公开符号导入；删符号前必须核对这些 wheel，不能只扫主仓库引用。"""

import importlib
from pathlib import Path

# auto-mas-hsr-adapter==0.1.0 仍从 auto_mas_core.host.models_schema 导入的符号。
# 以后删宿主公开符号，不能只扫主仓库引用，必须核对锁表已发布 wheel。
_LOCKED_HSR_ADAPTER_MODEL_NAMES = (
    "HSRCapabilitiesData",
    "HSRCloudLoginData",
    "HSRManagedConfigData",
    "HSRSRAProfilesData",
    "HSRStageOptionsData",
    "HSRUpdateData",
)


def test_locked_hsr_adapter_imports_host_models_schema_symbols() -> None:
    """准备好锁定插件后，hsr_adapter.api_service 能导入，且 0.1.0 仍用的 6 个符号可从 models_schema 取到。"""
    test_plugins = Path(__file__).resolve().parents[2] / ".test-plugins"
    assert (test_plugins / "hsr_adapter").is_dir(), (
        "缺少锁定插件目录 .test-plugins/hsr_adapter，"
        "请先运行 uv run --no-sync python scripts/prepare_test_plugins.py"
    )

    api_service = importlib.import_module("hsr_adapter.api_service")
    models_schema = importlib.import_module("auto_mas_core.host.models_schema")
    host_schema = importlib.import_module("app.models.schema")

    for name in _LOCKED_HSR_ADAPTER_MODEL_NAMES:
        exported = getattr(models_schema, name)
        assert exported is getattr(host_schema, name), name
        assert getattr(api_service, name) is exported, name
