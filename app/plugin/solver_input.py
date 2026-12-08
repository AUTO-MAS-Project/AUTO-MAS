"""业务后端停机后可供 Electron、安装程序与启动修复调用的只读求解输入构造 CLI。

运行示例：
    python -m app.plugin.solver_input --data-root <数据目录> --repo-root <源码目录> --request <请求.json>

严格只读，不导入 ``app.core``，不加载任何业务插件，不修改配置、插件目录或任务数据。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .runtime.solver_input import (
    SolverInputError,
    SolverInputRequest,
    build_offline_solver_input,
)


def _load_json_arg(raw: str) -> Any:
    if raw == "-":
        return json.loads(sys.stdin.read())
    candidate = Path(raw)
    if candidate.is_file():
        return json.loads(candidate.read_text(encoding="utf-8-sig"))
    return json.loads(raw)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-root",
        type=Path,
        required=True,
        help="用户数据根目录（包含 config/、plugins/、data/、history/）",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help="宿主源码或安装源码根目录（可选，默认取当前模块所属仓库根）",
    )
    parser.add_argument(
        "--staged-source",
        type=Path,
        default=None,
        help="热更或升级暂存的目标源码根目录",
    )
    parser.add_argument(
        "--target-core-site",
        type=Path,
        default=None,
        help="目标环境的 site-packages（用于读取实际 auto-mas-core dist-info）",
    )
    parser.add_argument(
        "--plugins-site",
        type=Path,
        default=None,
        help="已安装插件的 site-packages（默认 <data-root>/plugins/pypi/site-packages）",
    )
    parser.add_argument(
        "--host-site",
        action="append",
        type=Path,
        default=None,
        help="宿主 Python site-packages 目录，可重复传入",
    )
    parser.add_argument(
        "--request",
        default=None,
        help="完整 SolverInputRequest JSON 文件路径、JSON 文本，或 '-' 从标准输入读取",
    )
    parser.add_argument(
        "--catalog",
        default=None,
        help="T02 catalog JSON 文件路径或 JSON 文本（覆盖请求中的 catalog）",
    )
    parser.add_argument(
        "--excluded",
        default=None,
        help="T02 撤包排除字典 JSON 文件路径或 JSON 文本（覆盖请求中的 excludedVersions）",
    )
    parser.add_argument(
        "--operation-kind",
        default=None,
        help="操作类型（first_run / existing_install_repair / full_upgrade / same_sdk_hot_update / online_plugin_batch）",
    )
    parser.add_argument("--operation-id", default=None, help="26 位 ULID 操作编号")
    parser.add_argument("--target-app-version", default=None, help="目标主程序发行标签")
    parser.add_argument("--origin-app-version", default=None, help="原升级起点发行标签")
    parser.add_argument(
        "--target-source-commit", default=None, help="目标暂存源码 40 位提交 SHA"
    )
    parser.add_argument(
        "--target-sdk", default=None, help="显式目标 auto-mas-core PEP 440 版本"
    )
    parser.add_argument(
        "--python-version", default=None, help="目标 Python 版本（X.Y.Z）"
    )
    parser.add_argument("--platform", default=None, help="目标平台标识（如 win32-x64）")
    parser.add_argument(
        "--source",
        action="append",
        default=None,
        help="发行源 simple 索引地址，可重复传入（按优先级顺序）",
    )
    parser.add_argument(
        "--uninstall",
        action="append",
        default=None,
        help="用户明确选择的卸载项（插件 ID 或包名），可重复传入",
    )
    parser.add_argument(
        "--migration-selection",
        choices=("referenced", "all"),
        default=None,
        help="跨版本补装筛选方式（默认 referenced）",
    )
    parser.add_argument("--locale", default=None, help="展示文案语言（默认 zh-CN）")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        payload: dict[str, Any] = {}
        if args.request is not None:
            loaded = _load_json_arg(args.request)
            if not isinstance(loaded, dict):
                raise SolverInputError("INVALID_REQUEST", "请求 JSON 必须为对象")
            payload.update(loaded)

        if args.operation_kind is not None:
            payload["operationKind"] = args.operation_kind
        if args.operation_id is not None:
            payload["operationId"] = args.operation_id
        if args.catalog is not None:
            payload["catalog"] = _load_json_arg(args.catalog)
        if args.excluded is not None:
            payload["excludedVersions"] = _load_json_arg(args.excluded)
        if args.source is not None:
            payload["sources"] = list(args.source)
        if args.uninstall is not None:
            existing = list(payload.get("confirmedUninstalls") or [])
            existing.extend(args.uninstall)
            payload["confirmedUninstalls"] = existing
        if args.migration_selection is not None:
            payload["migrationSelection"] = args.migration_selection
        if args.locale is not None:
            payload["locale"] = args.locale

        target = dict(payload.get("target") or {})
        if args.target_app_version is not None:
            target["appVersion"] = args.target_app_version
        if args.origin_app_version is not None:
            target["originAppVersion"] = args.origin_app_version
        if args.target_source_commit is not None:
            target["targetSourceCommit"] = args.target_source_commit
        if args.target_sdk is not None:
            target["sdkVersion"] = args.target_sdk
        if args.python_version is not None:
            target["pythonVersion"] = args.python_version
        if args.platform is not None:
            target["platform"] = args.platform
        if target:
            payload["target"] = target

        request = SolverInputRequest.model_validate(payload)
        repo_root = (
            args.repo_root
            if args.repo_root is not None
            else Path(__file__).resolve().parents[2]
        )
        result = build_offline_solver_input(
            request,
            data_root=args.data_root,
            repo_root=repo_root,
            staged_source_root=args.staged_source,
            target_core_site=args.target_core_site,
            plugins_site_dir=args.plugins_site,
            host_site_dirs=args.host_site,
        )
    except SolverInputError as exc:
        result = {"status": "error", "code": exc.code, "message": exc.message}
    except (
        ValidationError,
        json.JSONDecodeError,
        OSError,
        ValueError,
        TypeError,
    ) as exc:
        result = {
            "status": "error",
            "code": "INVALID_INPUT",
            "message": str(exc),
        }

    print(json.dumps(result, ensure_ascii=True))
    return 0 if result.get("status") == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
