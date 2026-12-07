"""安装程序和桌面端在没有业务 HTTP 时可调用的只读发行查询。"""

import argparse
import asyncio
import json
from pathlib import Path

import httpx
from packaging.version import Version

from .runtime.replacement_query import query_replacement
from .runtime.version_plugins import query_version_plugins
from .runtime.yank_query import query_package_yanks, query_yanks


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--proxy", help="用于访问发行源的 HTTP 代理")
    commands = parser.add_subparsers(dest="query", required=True)
    catalog = commands.add_parser("catalog", help="按目标发行标签查询预置及跨版本补装")
    catalog.add_argument("--target", required=True)
    catalog.add_argument("--manifest", type=Path, help="随目标版本交付的本地插件表")
    catalog.add_argument("--origin", help="本次升级最初的已安装版本")
    yanks = commands.add_parser("yanks", help="检查注册表中的已安装发行包")
    scope = yanks.add_mutually_exclusive_group(required=True)
    scope.add_argument("--registry", type=Path)
    scope.add_argument(
        "--package", action="append", help="候选或回退环境的包名==版本，可重复"
    )
    yanks.add_argument(
        "--excluded", default="{}", help="本次操作已确认的包名到版本列表的 JSON 对象"
    )
    replacement = commands.add_parser(
        "replacement", help="核对替换 wheel 的发行源与 SDK"
    )
    replacement.add_argument("--wheel", required=True, help="待核验的完整 wheel 文件名")
    replacement.add_argument(
        "--sdk", required=True, help="从目标版本或暂存提交取得的 SDK 版本"
    )
    args = parser.parse_args()
    try:
        async with httpx.AsyncClient(proxy=args.proxy, follow_redirects=True) as client:
            if args.query == "catalog":
                result = await query_version_plugins(
                    client, args.target, args.origin, manifest=args.manifest
                )
            elif args.query == "replacement":
                result = await query_replacement(client, args.wheel, args.sdk)
            else:
                exclusions = json.loads(args.excluded)
                if not isinstance(exclusions, dict):
                    raise ValueError("无效的撤包排除记录")
                if args.registry is not None:
                    result = await query_yanks(client, args.registry, exclusions)
                else:
                    packages = set()
                    for pin in args.package:
                        name, version = pin.split("==", 1)
                        packages.add((name, Version(version)))
                    result = await query_package_yanks(client, packages, exclusions)
    except (OSError, ValueError, KeyError, TypeError):
        # 输入或原操作记录损坏时，不生成可覆盖原始起点或排除项的空结果。
        result = {"status": "incomplete", "reason": "invalid_input"}
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
