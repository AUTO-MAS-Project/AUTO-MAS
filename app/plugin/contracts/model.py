"""插件服务契约的生成模型。

契约只在类型检查期使用：``api.pyi`` 描述 ``provides_services`` 中的每个服务，
``services.json`` 提供机器可读的索引。不导入宿主或插件代码，生成过程零执行。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class ServiceContract:
    """单个服务的公开调用签名。"""

    service: str
    method: str
    protocol: str
    # 已渲染好的 ``__call__`` 定义，每行一个；重载服务会有多条。
    callables: tuple[str, ...]
    is_async: bool
    is_overload: bool
    source_line: int


@dataclass(frozen=True)
class ProviderContract:
    """一个插件包的契约：一个插件类 + 它声明的服务。"""

    package_name: str
    import_name: str
    package_dir: Path
    plugin_id: str
    class_name: str
    class_module: str
    services: tuple[ServiceContract, ...]
    imports: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def aggregate_protocol(self) -> str:
        return f"{_camel(self.import_name)}Services"


@dataclass(frozen=True)
class GeneratedContract:
    """生成结果，含两个输出文件的目标路径与内容。"""

    provider: ProviderContract
    pyi_path: Path
    pyi_text: str
    services_path: Path
    services_text: str
    py_typed_path: Path | None = None


@dataclass
class GenerationResult:
    """一次生成/检查的汇总。"""

    contracts: list[GeneratedContract] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    @property
    def warnings(self) -> list[str]:
        return [
            warning
            for contract in self.contracts
            for warning in contract.provider.warnings
        ]


def _camel(name: str) -> str:
    parts = [part for part in re.split(r"[^0-9A-Za-z]+", name) if part]
    return "".join(part[:1].upper() + part[1:] for part in parts) or "Plugin"
