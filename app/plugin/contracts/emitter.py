"""把契约模型渲染为 ``api.pyi`` 与 ``services.json``。"""

from __future__ import annotations

import json
from pathlib import Path

from .model import (
    CONTRACT_HEADER,
    GeneratedContract,
    GenerationResult,
    ProviderContract,
)


def generate(
    provider: ProviderContract, package_dir: Path | None = None
) -> GeneratedContract:
    directory = package_dir or provider.package_dir
    pyi_path = directory / "api.pyi"
    services_path = directory / "services.json"
    py_typed_path = directory / "py.typed"
    return GeneratedContract(
        provider=provider,
        pyi_path=pyi_path,
        pyi_text=render_pyi(provider),
        services_path=services_path,
        services_text=render_services_json(provider),
        py_typed_path=py_typed_path,
    )


def generate_many(providers: list[ProviderContract]) -> GenerationResult:
    return GenerationResult(contracts=[generate(provider) for provider in providers])


def write(result: GenerationResult, *, write_py_typed: bool = True) -> None:
    unresolved = [
        contract.provider
        for contract in result.contracts
        if contract.provider.unresolved_export
    ]
    if unresolved:
        names = ", ".join(provider.import_name for provider in unresolved)
        raise ValueError(f"cannot write unresolved plugin contracts: {names}")
    for contract in result.contracts:
        contract.pyi_path.parent.mkdir(parents=True, exist_ok=True)
        contract.pyi_path.write_text(contract.pyi_text, encoding="utf-8")
        contract.services_path.write_text(contract.services_text, encoding="utf-8")
        if write_py_typed and contract.py_typed_path is not None:
            contract.py_typed_path.write_text("", encoding="utf-8")


def check(result: GenerationResult) -> list[str]:
    """返回与现有文件不一致的路径；空列表表示契约已同步。"""
    stale: list[str] = []
    for contract in result.contracts:
        if (
            not contract.pyi_path.is_file()
            or contract.pyi_path.read_text(encoding="utf-8") != contract.pyi_text
        ):
            stale.append(str(contract.pyi_path))
        if (
            not contract.services_path.is_file()
            or contract.services_path.read_text(encoding="utf-8")
            != contract.services_text
        ):
            stale.append(str(contract.services_path))
        if contract.py_typed_path is not None and not contract.py_typed_path.is_file():
            stale.append(str(contract.py_typed_path))
    return stale


def render_pyi(provider: ProviderContract) -> str:
    lines: list[str] = [
        CONTRACT_HEADER,
        f"# provider: {provider.plugin_id}",
        f"# package: {provider.package_name}",
        f"# class: {provider.class_name} ({provider.class_module})",
        f"# services: {len(provider.services)}",
        "",
        "from typing import Any, Literal, Protocol, overload",
    ]
    for line in provider.imports:
        # 不能按 typing 前缀丢弃：Mapping/Callable 等注解依赖这些导入。
        lines.append(line)
    lines.append("")
    for service in provider.services:
        lines.append(f"class {service.protocol}(Protocol):")
        for index, callable_line in enumerate(service.callables):
            if service.is_overload:
                lines.append("    @overload")
            lines.extend(
                _render_member(callable_line, service.doc if index == 0 else "")
            )
        lines.append("")
    lines.append(f"class {provider.aggregate_protocol}(Protocol):")
    if not provider.services:
        # 服务删空后仍可能保留旧生成物；空协议也必须是合法 Python 类体。
        lines.append("    ...")
    elif len(provider.services) == 1:
        service = provider.services[0]
        lines.append(
            f"    def require(self, name: Literal[{service.service!r}], /) "
            f"-> {service.protocol}: ..."
        )
    else:
        for service in provider.services:
            lines.append("    @overload")
            lines.append(
                f"    def require(self, name: Literal[{service.service!r}], /) "
                f"-> {service.protocol}: ..."
            )
    lines.append("")
    return "\n".join(lines)


def _render_member(line: str, doc: str) -> list[str]:
    """渲染一个协议成员；有 docstring 时保留为真实的 stub 文档。"""
    if not doc:
        return [f"    {line}"]
    head = f"{line[:-5]}:" if line.endswith(": ...") else line
    return [
        f"    {head}",
        f"        {json.dumps(doc, ensure_ascii=False)}",
        "        ...",
    ]


def render_services_json(provider: ProviderContract) -> str:
    payload = {
        "schema": "auto-mas.plugin-services/v1",
        "provider": {
            "id": provider.plugin_id,
            "package": provider.package_name,
            "import": provider.import_name,
            "class": provider.class_name,
            "module": provider.class_module,
        },
        "services": [
            {
                "service": service.service,
                "method": service.method,
                "protocol": service.protocol,
                "async": service.is_async,
                "overload": service.is_overload,
                "signature": list(service.callables),
                "line": service.source_line,
                "doc": service.doc,
            }
            for service in provider.services
        ],
        "warnings": list(provider.warnings),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
