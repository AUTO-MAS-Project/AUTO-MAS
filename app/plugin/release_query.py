"""无需业务后端的只读发行查询。撤包与 snapshot 共用 Runtime 注入的 HTTPS 上游顺序。"""

import argparse
import asyncio
import json
from pathlib import Path

import httpx
from packaging.version import Version

from .runtime.yank_query import query_package_yanks, query_yanks


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--proxy", help="用于访问发行源的 HTTP 代理")
    commands = parser.add_subparsers(dest="query", required=True)
    catalog = commands.add_parser("catalog", help="按目标发行标签查询预置及跨版本补装")
    catalog.add_argument("--target", required=True)
    catalog.add_argument("--manifest", type=Path, help="随目标版本交付的本地插件表")
    catalog.add_argument("--origin", help="本次升级最初的已安装版本")
    catalog.add_argument(
        "--fallback", action="store_true", help="先查数据站，无法连接时使用本地表"
    )
    catalog.add_argument(
        "--prefer", choices=["github", "cnb"], help="兼容旧参数，字典统一读取数据站"
    )
    yanks = commands.add_parser("yanks", help="检查已安装和本次请求安装的发行包")
    yanks.add_argument("--registry", type=Path)
    yanks.add_argument(
        "--package", action="append", help="候选或回退环境的包名==版本，可重复"
    )
    yanks.add_argument(
        "--excluded", default="{}", help="本次操作已确认的包名到版本列表的 JSON 对象"
    )
    snapshot = commands.add_parser(
        "snapshot", help="启动时并发查询目录和已安装包撤包状态"
    )
    snapshot.add_argument("--target", required=True)
    snapshot.add_argument("--origin")
    snapshot.add_argument("--prefer", choices=["github", "cnb"])
    snapshot.add_argument("--registry", type=Path, required=True)
    snapshot.add_argument("--excluded", default="{}")
    args = parser.parse_args()
    if args.query == "yanks" and args.registry is None and not args.package:
        yanks.error("至少指定 --registry 或 --package")
    try:
        async with httpx.AsyncClient(proxy=args.proxy, follow_redirects=True) as client:
            if args.query == "snapshot":
                from .runtime.version_plugins import query_version_plugins

                excluded = json.loads(args.excluded)
                if not isinstance(excluded, dict):
                    raise ValueError("无效的撤包排除记录")
                table, checked = await asyncio.gather(
                    query_version_plugins(
                        client, args.target, args.origin, preferred_source=args.prefer
                    ),
                    query_yanks(client, args.registry, excluded, set()),
                )
                # 与桌面端的诊断优先级一致。清单失败也保留已查明的撤包排除项。
                status = (
                    table["status"] if table["status"] != "ok" else checked["status"]
                )
                result = {"status": status, "catalog": table, "yanks": checked}
            elif args.query == "catalog":
                from .runtime.version_plugins import query_version_plugins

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
