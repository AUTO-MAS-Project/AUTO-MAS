"""锁定发行包仍从宿主公开符号导入；删符号前必须核对这些 wheel，不能只扫主仓库引用。"""

import importlib
from pathlib import Path


def test_locked_hsr_adapter_imports_host_models_schema_symbols() -> None:
    """仍依赖旧宿主公开符号的发行版必须能直接导入。"""
    test_plugins = Path(__file__).resolve().parents[2] / ".test-plugins"
    assert (test_plugins / "hsr_adapter").is_dir(), (
        "缺少锁定插件目录 .test-plugins/hsr_adapter，"
        "请先运行 uv run --no-sync python scripts/prepare_test_plugins.py"
    )

    api_service = importlib.import_module("hsr_adapter.api_service")
    assert Path(api_service.__file__).resolve().is_relative_to(test_plugins.resolve())
