"""插件服务契约生成器：服务声明 → ``api.pyi`` + ``services.json``。

生成过程只读源码 AST，不导入插件，因此可以在不可信候选的静态阶段运行。
"""

from __future__ import annotations

from pathlib import Path

from .emitter import (
    check,
    generate,
    generate_many,
    render_pyi,
    render_services_json,
    write,
)
from .model import (
    GeneratedContract,
    GenerationResult,
    ProviderContract,
    ServiceContract,
)
from .scanner import iter_packages, scan_package

__all__ = [
    "GeneratedContract",
    "GenerationResult",
    "ProviderContract",
    "ServiceContract",
    "check",
    "discover_providers",
    "generate",
    "generate_contracts",
    "generate_many",
    "iter_packages",
    "lookup_service",
    "render_pyi",
    "render_services_json",
    "scan_package",
    "write",
]


def discover_providers(root: Path) -> list[ProviderContract]:
    """扫描 root 下所有提供服务的包。"""
    providers: list[ProviderContract] = []
    for package_dir in iter_packages(root):
        provider = scan_package(package_dir)
        # 空契约也保留：服务被删空时要能和 CLI 一样检查旧生成物。
        if provider is not None:
            providers.append(provider)
    return providers


def generate_contracts(root: Path) -> GenerationResult:
    return generate_many(discover_providers(root))


def lookup_service(
    root: Path, service: str
) -> list[tuple[ProviderContract, ServiceContract]]:
    matches: list[tuple[ProviderContract, ServiceContract]] = []
    for provider in discover_providers(root):
        for contract in provider.services:
            if contract.service == service:
                matches.append((provider, contract))
    return matches
