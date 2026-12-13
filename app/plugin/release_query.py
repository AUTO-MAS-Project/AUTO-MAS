"""安装程序和桌面端在没有业务 HTTP 时可调用的只读发行查询。"""

import argparse
import asyncio
import json
from pathlib import Path

import httpx
from packaging.version import Version

from .runtime.version_plugins import query_version_plugins
from .runtime.yank_query import query_package_yanks, query_rollback_yanks, query_yanks


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--proxy", help="用于访问发行源的 HTTP 代理")
    commands = parser.add_subparsers(dest="query", required=True)
    catalog = commands.add_parser("catalog", help="按目标发行标签查询预置及跨版本补装")
    catalog.add_argument("--target", required=True)
    catalog.add_argument("--manifest", type=Path, help="随目标版本交付的本地插件表")
    catalog.add_argument("--origin", help="本次升级最初的已安装版本")
    catalog.add_argument(
        "--fallback", action="store_true", help="本地表不可用时查询发行源"
    )
    catalog.add_argument("--prefer", choices=["github", "cnb"], help="优先查询的发行源")
    yanks = commands.add_parser("yanks", help="检查已安装和本次请求安装的发行包")
    yanks.add_argument("--registry", type=Path)
    yanks.add_argument(
        "--package", action="append", help="候选或回退环境的包名==版本，可重复"
    )
    yanks.add_argument(
        "--excluded", default="{}", help="本次操作已确认的包名到版本列表的 JSON 对象"
    )
    yanks.add_argument("--rollback-app-root", type=Path)
    yanks.add_argument("--rollback-data-root", type=Path)
    yanks.add_argument("--rollback-operation-id")
    args = parser.parse_args()
    rollback = False
    if args.query == "yanks":
        rollback_options = (
            args.rollback_app_root,
            args.rollback_data_root,
            args.rollback_operation_id,
        )
        rollback = any(rollback_options)
        if rollback and (
            not all(rollback_options) or args.registry is not None or args.package
        ):
            yanks.error("回退查询需要完整的归档位置和操作编号")
        if not rollback and args.registry is None and not args.package:
            yanks.error("至少指定 --registry 或 --package")
    try:
        async with httpx.AsyncClient(proxy=args.proxy, follow_redirects=True) as client:
            if args.query == "catalog":
                result = await query_version_plugins(
                    client,
                    args.target,
                    args.origin,
                    manifest=args.manifest,
                    preferred_source=args.prefer,
                    fallback=args.fallback,
                )
            else:
                exclusions = json.loads(args.excluded)
                if not isinstance(exclusions, dict):
                    raise ValueError("无效的撤包排除记录")
                if rollback:
                    result = await query_rollback_yanks(
                        client,
                        args.rollback_app_root,
                        args.rollback_data_root,
                        args.rollback_operation_id,
                        exclusions,
                    )
                else:
                    packages = set()
                    for pin in args.package or []:
                        name, version = pin.split("==", 1)
                        packages.add((name, Version(version)))
                    if args.registry is None:
                        result = await query_package_yanks(client, packages, exclusions)
                    else:
                        result = await query_yanks(
                            client, args.registry, exclusions, packages
                        )
    except (OSError, ValueError, KeyError, TypeError):
        # 输入或原操作记录损坏时，不生成可覆盖原始起点或排除项的空结果。
        result = {"status": "incomplete", "reason": "invalid_input"}
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
