"""从验收批次直接导入星穹铁道的两个独立专项，核对各自接管的托管类型。"""

import importlib
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("package", "config_type"),
    [("sra_adapter", "SRAConfig"), ("m7a_adapter", "M7AConfig")],
)
def test_installed_star_rail_adapter_declares_script_type(
    package: str, config_type: str
) -> None:
    """确认发行包可以独立导入，且声明的配置类型与补装清单一致。"""
    test_plugins = Path(__file__).resolve().parents[2] / ".test-plugins"
    module = importlib.import_module(package)
    assert Path(module.__file__).resolve().is_relative_to(test_plugins.resolve())
    assert module.PLUGIN.decl.script_type.__name__ == config_type
