#!/usr/bin/env python3
"""插件服务契约生成与检查 CLI。

用法示例：
  生成当前插件仓库的类型契约：
    python scripts/plugin_contracts.py generate .
  只检查生成物是否与源码同步（构建/CI 用）：
    python scripts/plugin_contracts.py check .
  列出/查询服务（开发使用）：
    python scripts/plugin_contracts.py list --json
    python scripts/plugin_contracts.py lookup demo.greeter.v1.hello --json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.plugin.contracts import (  # noqa: E402
    check,
    generate_many,
    write,
)
from app.plugin.contracts.model import ProviderContract  # noqa: E402


def _packages(paths: list[Path]) -> list[Path]:
    from app.plugin.contracts import iter_packages

    found: list[Path] = []
    for path in paths:
        for package in iter_packages(path.resolve()):
            if package not in found:
                found.append(package)
    return found


def _scan(paths: list[Path]) -> list[ProviderContract]:
    providers: list[ProviderContract] = []
    for package in _packages(paths):
        from app.plugin.contracts import scan_package

        provider = scan_package(package)
        # 空契约也要参与 check：最后一个服务被删掉时才能发现旧 api.pyi。
        if provider is not None:
            providers.append(provider)
    return providers


def _service_rows(providers: list[ProviderContract]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for provider in providers:
        for service in provider.services:
            rows.append(
                {
                    "service": service.service,
                    "method": service.method,
                    "provider": provider.plugin_id,
                    "package": provider.package_name,
                    "import": provider.import_name,
                    "protocol": service.protocol,
                    "async": service.is_async,
                    "overload": service.is_overload,
                    "signature": list(service.callables),
                    "pyi": str(provider.package_dir / "api.pyi"),
                }
            )
    return rows


def _print_human(rows: list[dict[str, object]]) -> None:
    if not rows:
        print("no services")
        return
    width = max(len(str(row["service"])) for row in rows)
    for row in rows:
        signature = str(row["signature"][0]) if row["signature"] else ""
        print(
            f"{str(row['service']):<{width}}  {row['provider']}  "
            f"{'async' if row['async'] else 'sync ':<5}  {signature}"
        )


def _cmd_generate(args: argparse.Namespace) -> int:
    providers = _scan(args.paths)
    unresolved = [provider for provider in providers if provider.unresolved_export]
    if unresolved:
        print("cannot generate unresolved plugin contracts:")
        for provider in unresolved:
            for warning in provider.warnings:
                print(f"  {provider.package_name}: {warning}")
        return 1
    result = generate_many(providers)
    write(result)
    for contract in result.contracts:
        print(
            f"generated {contract.pyi_path} ({len(contract.provider.services)} services)"
        )
        for warning in contract.provider.warnings:
            print(f"  warning: {warning}")
    if not result.contracts:
        print("no providers with provides_services")
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    providers = _scan(args.paths)
    result = generate_many(providers)
    unresolved = [provider for provider in providers if provider.unresolved_export]
    if unresolved:
        print("contracts cannot be resolved:")
        for provider in unresolved:
            for warning in provider.warnings:
                print(f"  {provider.package_name}: {warning}")
        return 1
    stale = check(result)
    if not providers:
        print("no providers with provides_services")
        return 0
    if stale:
        print("contract files are stale:")
        for path in stale:
            print(f"  {path}")
        return 1
    print(f"contracts up to date ({len(providers)} provider(s))")
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    rows = _service_rows(_scan(args.paths))
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        _print_human(rows)
    return 0


def _cmd_lookup(args: argparse.Namespace) -> int:
    rows = [
        row
        for row in _service_rows(_scan(args.paths))
        if row["service"] == args.service
    ]
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    elif not rows:
        print(f"service not found: {args.service}")
        return 1
    else:
        for row in rows:
            print(f"{row['service']} -> {row['provider']} ({row['package']})")
            print(f"  protocol: {row['protocol']}")
            print(f"  pyi: {row['pyi']}")
            for signature in row["signature"]:
                print(f"  signature: {signature}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("generate", "check", "list"):
        command = sub.add_parser(name)
        command.add_argument("paths", nargs="*", type=Path, default=[Path(".")])
        command.add_argument("--json", action="store_true", help="仅对 list 生效")
        command.set_defaults(func=globals()[f"_cmd_{name}"])
    lookup = sub.add_parser("lookup")
    lookup.add_argument("service")
    lookup.add_argument("paths", nargs="*", type=Path, default=[Path(".")])
    lookup.add_argument("--json", action="store_true")
    lookup.set_defaults(func=_cmd_lookup)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
