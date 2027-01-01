"""T06（#2441）在线后端与启动修复等价求解输入契约测试。"""

from __future__ import annotations

import hashlib
import json
import os
import site
import sqlite3
import subprocess
import sys
from importlib import metadata
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from packaging.requirements import Requirement
from packaging.version import Version

from app.api.plugin import router as plugin_router
from app.config import ConfigCollection, UiVisibility
from app.core import Config, Plugin
from app.models.config import PluginMeta, PluginRecord
from app.models.config.plugin import PluginRegistryCollection
from app.plugin.base.plugin import BasePlugin
from app.plugin.runtime.core_version import source_core_version
from app.plugin.runtime.solver_input import (
    SdkIdentity,
    SolverInputError,
    SolverInputRequest,
    build_offline_solver_input,
    match_sdk_requirement,
    resolve_target_sdk,
)

ROOT = Path(__file__).resolve().parents[2]
HOST_APP_VERSION: str = json.loads(
    (ROOT / "res" / "version.json").read_text(encoding="utf-8")
)["version"]
# 这些测试只验证宿主依赖或安装状态，与工作树是否有待封版的补装项无关。
HOST_CATALOG = {
    "targetVersion": HOST_APP_VERSION,
    "presets": [],
    "adapters": [],
    "companions": [],
    "migrations": {},
}


@pytest.fixture
def baseline_sdk_version() -> str | None:
    try:
        return metadata.version("auto-mas-core")
    except metadata.PackageNotFoundError:
        return None


def _write_dist(
    site_dir: Path,
    *,
    package_name: str,
    version: str,
    plugin_id: str | None = None,
    import_name: str | None = None,
    requires_dist: list[str] | None = None,
    readme: str = "",
    module_source: str = "",
) -> None:
    """在隔离 site-packages 目录写入真实 dist-info 与源码文件。"""
    dist_slug = package_name.replace("-", "_")
    mod = import_name or dist_slug
    dist_info = site_dir / f"{dist_slug}-{version}.dist-info"
    dist_info.mkdir(parents=True, exist_ok=True)

    meta_lines = [
        "Metadata-Version: 2.1",
        f"Name: {package_name}",
        f"Version: {version}",
    ]
    if plugin_id is not None:
        meta_lines.append(f"Keywords: auto-mas-plugin, auto-mas-id:{plugin_id}")
    for req in requires_dist or ():
        meta_lines.append(f"Requires-Dist: {req}")
    meta_lines.append("")
    if readme:
        meta_lines.append(readme)
    (dist_info / "METADATA").write_text("\n".join(meta_lines) + "\n", encoding="utf-8")

    record_lines = [f"{dist_info.name}/METADATA,,"]
    if module_source:
        pkg_dir = site_dir / mod
        pkg_dir.mkdir(parents=True, exist_ok=True)
        (pkg_dir / "__init__.py").write_text(module_source, encoding="utf-8")
        record_lines.append(f"{mod}/__init__.py,,")
    (dist_info / "RECORD").write_text("\n".join(record_lines) + "\n", encoding="utf-8")


def _snapshot_tree(root: Path) -> dict[str, tuple[int, str]]:
    """对目录树所有文件记录 (大小, SHA-256)，用于断言严格零写盘。"""
    snap: dict[str, tuple[int, str]] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            data = path.read_bytes()
            rel = path.relative_to(root).as_posix()
            snap[rel] = (len(data), hashlib.sha256(data).hexdigest())
    return snap


def _build_fixture_data_root(
    base: Path, *, sdk_version: str = "5.10.0b1", app_version: str = "v5.10.0-beta.1"
) -> tuple[Path, dict[str, Any]]:
    """构造同时包含启用/停用发行插件、本地开发插件、已移除项、配置引用与站点元数据的目录。"""
    data_root = base / "data-root"
    config_dir = data_root / "config"
    plugins_site = data_root / "plugins" / "pypi" / "site-packages"
    data_dir = data_root / "data"
    history_dir = data_root / "history"
    for d in (config_dir, plugins_site, data_dir, history_dir):
        d.mkdir(parents=True, exist_ok=True)

    # 1) 旧设置中的镜像记录不参与选源
    (config_dir / "setting.yaml").write_text(
        json.dumps({"uv": {"preferred_mirror": "https://legacy.example/simple/"}}),
        encoding="utf-8",
    )

    # 2) 存量业务配置：引用 MaaConfig、MaaFWConfig 与 MuMuGame
    (config_dir / "scripts.yaml").write_text(
        json.dumps(
            {
                "order": [
                    {"uid": "s-maa", "type": "MaaConfig"},
                    {"uid": "s-mfw", "type": "MaaFWConfig"},
                ],
                "data": {
                    "s-maa": {"Info": {"Name": "MAA 1"}},
                    "s-mfw": {"Info": {"Name": "MFW 1"}},
                },
            }
        ),
        encoding="utf-8",
    )
    (config_dir / "games.yaml").write_text(
        json.dumps(
            {
                "order": [{"uid": "g-mumu", "type": "MuMuGame"}],
                "data": {"g-mumu": {"info": {"name": "MuMu"}}},
            }
        ),
        encoding="utf-8",
    )

    # 3) 任务数据库与历史文件（用于验证离线构造零改动）
    db_path = data_dir / "tasks.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO tasks (name) VALUES ('keep-me')")
        conn.commit()
    (history_dir / "2026-12-08.json").write_text('{"ok": true}\n', encoding="utf-8")

    # 4) 实际 site-packages（含停用插件与 README i18n）
    _write_dist(
        plugins_site,
        package_name="auto-mas-maa-adapter",
        version="0.1.4",
        plugin_id="maa_adapter",
        import_name="maa_adapter",
        requires_dist=[f"auto-mas-core=={sdk_version}"],
        readme='<!-- auto-mas:i18n {"display_name_i18n":{"zh-CN":"MAA 专项","en-US":"MAA"},"description_i18n":{"zh-CN":"明日方舟"},"tags_i18n":{"zh-CN":["专项"]}} -->',
        module_source='from auto_mas_core import BasePlugin\nclass MaaPlugin(BasePlugin):\n    provides_services = {"maa.core": "serve"}\n',
    )
    _write_dist(
        plugins_site,
        package_name="auto-mas-src-adapter",
        version="0.2.0",
        plugin_id="src_adapter",
        import_name="src_adapter",
        requires_dist=[f"auto-mas-core=={sdk_version}"],
        module_source="from auto_mas_core import BasePlugin\nclass SrcPlugin(BasePlugin):\n    pass\n",
    )
    _write_dist(
        plugins_site,
        package_name="auto-mas-mumu-adapter",
        version="0.1.3",
        plugin_id="mumu_adapter",
        import_name="mumu_adapter",
        requires_dist=[f"auto-mas-core=={sdk_version}"],
        module_source="class MuMuPlugin:\n    pass\n",
    )

    # 5) plugin_registry.yaml（含启用、停用、本地源码、核心、package_removed）
    registry_doc = {
        "order": [
            {"uid": "11111111-1111-1111-1111-111111111111", "type": "PluginRecord"},
            {"uid": "22222222-2222-2222-2222-222222222222", "type": "PluginRecord"},
            {"uid": "33333333-3333-3333-3333-333333333333", "type": "PluginRecord"},
            {"uid": "44444444-4444-4444-4444-444444444444", "type": "PluginRecord"},
            {"uid": "55555555-5555-5555-5555-555555555555", "type": "PluginRecord"},
            {"uid": "66666666-6666-6666-6666-666666666666", "type": "PluginRecord"},
        ],
        "data": {
            "11111111-1111-1111-1111-111111111111": {
                "info": {
                    "plugin_name": "auto_mas_core",
                    "package_name": "auto-mas-core",
                    "version": sdk_version,
                    "source": "installed",
                    "enabled": True,
                    "is_core": True,
                    "code_drift": "normal",
                }
            },
            "22222222-2222-2222-2222-222222222222": {
                "info": {
                    "plugin_name": "maa_adapter",
                    "package_name": "auto-mas-maa-adapter",
                    "version": "0.1.4",
                    "source": "installed",
                    "enabled": True,
                    "import_name": "maa_adapter",
                    "requires_dist": [f"auto-mas-core=={sdk_version}"],
                    "display_name_i18n": {"zh-CN": "MAA 专项", "en-US": "MAA"},
                    "description_i18n": {"zh-CN": "明日方舟"},
                    "tags_i18n": {"zh-CN": ["专项"]},
                    "code_drift": "normal",
                }
            },
            "33333333-3333-3333-3333-333333333333": {
                "info": {
                    "plugin_name": "src_adapter",
                    "package_name": "auto-mas-src-adapter",
                    "version": "0.2.0",
                    "source": "installed",
                    "enabled": False,
                    "import_name": "src_adapter",
                    "requires_dist": [f"auto-mas-core=={sdk_version}"],
                    "display_name_i18n": {"zh-CN": "SRC 专项"},
                    "code_drift": "normal",
                }
            },
            "44444444-4444-4444-4444-444444444444": {
                "info": {
                    "plugin_name": "mumu_adapter",
                    "package_name": "auto-mas-mumu-adapter",
                    "version": "0.1.3",
                    "source": "installed",
                    "enabled": True,
                    "import_name": "mumu_adapter",
                    "requires_dist": [f"auto-mas-core=={sdk_version}"],
                    "display_name_i18n": {"zh-CN": "MuMu 模拟器"},
                    "code_drift": "normal",
                }
            },
            "55555555-5555-5555-5555-555555555555": {
                "info": {
                    "plugin_name": "dev_local_only",
                    "package_name": "auto-mas-dev-local",
                    "version": "0.0.1",
                    "source": "local",
                    "enabled": True,
                    "is_local": True,
                    "code_drift": "normal",
                }
            },
            "66666666-6666-6666-6666-666666666666": {
                "info": {
                    "plugin_name": "gone_adapter",
                    "package_name": "auto-mas-gone-adapter",
                    "version": "0.1.0",
                    "source": "installed",
                    "enabled": False,
                    "code_drift": "package_removed",
                }
            },
        },
    }
    (config_dir / "plugin_registry.yaml").write_text(
        json.dumps(registry_doc), encoding="utf-8"
    )

    # 6) plugin_catalog.yaml 提供未装插件的展示信息
    catalog_doc = {
        "order": [
            {"uid": "77777777-7777-7777-7777-777777777777", "type": "PluginMeta"}
        ],
        "data": {
            "77777777-7777-7777-7777-777777777777": {
                "info": {
                    "plugin_name": "whimbox_adapter",
                    "package_name": "auto-mas-whimbox-adapter",
                    "version": "0.4.0",
                    "requires_dist": [f"auto-mas-core=={sdk_version}"],
                    "display_name_i18n": {"zh-CN": "奇想盒", "en-US": "Whimbox"},
                    "description_i18n": {"zh-CN": "奇想盒专项"},
                    "tags_i18n": {"zh-CN": ["专项"]},
                }
            }
        },
    }
    (config_dir / "plugin_catalog.yaml").write_text(
        json.dumps(catalog_doc), encoding="utf-8"
    )

    t02_catalog = {
        "originVersion": "v5.9.0",
        "targetVersion": app_version,
        "presets": [
            {
                "pluginName": "mumu_adapter",
                "packageName": "auto-mas-mumu-adapter",
                "minVersion": "0.1.1",
                "configTypes": [],
            },
            {
                "pluginName": "general_emulator_adapter",
                "packageName": "auto-mas-general-emulator-adapter",
                "minVersion": None,
                "configTypes": [],
            },
        ],
        "adapters": [
            {
                "pluginName": "maa_adapter",
                "packageName": "auto-mas-maa-adapter",
                "minVersion": "0.1.4",
                "configTypes": ["MaaConfig", "MaaPlanConfig"],
            },
            {
                "pluginName": "maafw_adapter",
                "packageName": "auto-mas-maafw-adapter",
                "minVersion": "0.3.0",
                "configTypes": ["MaaFWConfig"],
            },
            {
                "pluginName": "baah_adapter",
                "packageName": "auto-mas-baah-adapter",
                "minVersion": "0.1.0",
                "configTypes": ["BAAHConfig"],
            },
        ],
        "companions": [],
        "migrations": {
            "v5.10.0-beta.1": ["maa_adapter", "maafw_adapter", "baah_adapter"]
        },
    }
    return data_root, t02_catalog


@pytest.mark.asyncio
async def test_online_and_offline_produce_equivalent_solver_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, baseline_sdk_version: str | None
):
    """AC1：相同平台、源、目标 SDK 和插件集合下，在线 HTTP 与离线只读 CLI 产出完全等价。"""
    sdk_version = str(source_core_version(ROOT))
    data_root, t02_catalog = _build_fixture_data_root(
        tmp_path, sdk_version=sdk_version, app_version=HOST_APP_VERSION
    )
    # 设置开发态覆写环境变量，验证两条入口都使用实际 auto-mas-core 版本而不受覆写干扰
    monkeypatch.setenv("AUTO_MAS_DEV_CORE_VERSION", "9.9.9")

    plugins_site = data_root / "plugins/pypi/site-packages"
    (plugins_site / "maa_adapter/__init__.py").write_text(
        'from auto_mas_core import BasePlugin\nSERVICE = "maa.core"\nclass MaaPlugin(BasePlugin):\n    provides_services = {SERVICE: "serve"}\n',
        encoding="utf-8",
    )
    (plugins_site / "src_adapter/__init__.py").write_text(
        'from auto_mas_core import BasePlugin\nclass SrcPlugin(BasePlugin):\n    requires = ("maa.core",)\n',
        encoding="utf-8",
    )

    request_payload = {
        "operationKind": "full_upgrade",
        "operationId": "01K9T1S000B2C3D4E5F6G7H8J9",
        "target": {
            "appVersion": HOST_APP_VERSION,
            "originAppVersion": "v5.9.0",
            "pythonVersion": "3.12.13",
            "platform": "win32-x64",
            "sourceChannel": "release",
        },
        "catalog": {"status": "ok", **t02_catalog},
        "excludedVersions": {"auto-mas-mumu-adapter": ["0.1.3"]},
        "requestedInstalls": [
            {
                "pluginName": "whimbox_adapter",
                "packageName": "auto-mas-whimbox-adapter",
                "specifier": ">=0.4.0",
            }
        ],
        "confirmedUninstalls": ["maa_adapter"],
        "locale": "zh-CN",
    }

    # 1) 离线只读 CLI（独立子进程，业务后端未启动）
    req_file = tmp_path / "req.json"
    req_file.write_text(json.dumps(request_payload), encoding="utf-8")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.plugin.solver_input",
            "--data-root",
            str(data_root),
            "--repo-root",
            str(ROOT),
            "--request",
            str(req_file),
        ],
        cwd=ROOT,
        env={**os.environ, "AUTO_MAS_DEV_CORE_VERSION": "9.9.9"},
        check=False,
        text=True,
        capture_output=True,
    )
    assert proc.returncode == 0, proc.stderr
    offline = json.loads(proc.stdout)

    # 2) 在线后端 HTTP POST /api/plugin/solver-input（装配等价内存 Config 状态）
    reg_doc = json.loads(
        (data_root / "config" / "plugin_registry.yaml").read_text(encoding="utf-8")
    )
    cat_doc = json.loads(
        (data_root / "config" / "plugin_catalog.yaml").read_text(encoding="utf-8")
    )
    fake_registry = {
        uid: PluginRecord.build(info=entry["info"])
        for uid, entry in reg_doc["data"].items()
    }

    class LoadedMaaPlugin(BasePlugin):
        provides_services = {"maa.core": "serve"}

    for record in fake_registry.values():
        if record.info.plugin_name == "maa_adapter":
            record._plugin_cls = LoadedMaaPlugin

    fake_catalog = {
        uid: PluginMeta.build(info=entry["info"])
        for uid, entry in cat_doc["data"].items()
    }

    monkeypatch.setattr(Config, "plugin_registry", fake_registry)
    monkeypatch.setattr(Config, "plugin_catalog", fake_catalog)
    monkeypatch.setattr(Config, "config_path", data_root / "config")
    monkeypatch.setattr(Config, "plugins_path", data_root / "plugins")
    monkeypatch.setattr(Config, "source_path", ROOT)

    app = FastAPI()
    app.include_router(plugin_router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
        base_url="http://127.0.0.1:36164",
    ) as client:
        resp = await client.post("/api/plugin/solver-input", json=request_payload)
        target_request = {
            "operationId": request_payload["operationId"],
            "operationKind": "same_sdk_hot_update",
            "confirmedUninstalls": ["src_adapter"],
            "requestedInstalls": [{"packageName": "third-party-plugin"}],
            "target": {
                **request_payload["target"],
                "targetSourceCommit": "a" * 40,
                "sdkVersion": sdk_version,
            },
            "sources": [
                {"key": "target-test", "simpleUrl": "https://example.test/simple"},
                "https://pypi.org/simple",
            ],
        }
        req_file.write_text(json.dumps(target_request), encoding="utf-8")
        offline_missing = subprocess.run(
            proc.args, cwd=ROOT, check=False, text=True, capture_output=True
        )
        assert offline_missing.returncode == 1
        online_missing = await client.post(
            "/api/plugin/solver-input", json=target_request
        )
        assert online_missing.status_code == 422
        assert online_missing.json()["detail"] == {
            key: value
            for key, value in json.loads(offline_missing.stdout).items()
            if key != "status"
        }
        assert online_missing.json()["detail"]["code"] == "TARGET_HOST_METADATA_MISSING"
        assert online_missing.json()["detail"]["queryIncomplete"] is True
        assert online_missing.json()["detail"]["retryable"] is True

        target_request.update(
            hostDependencies=["anyio"], hostConstraints=["anyio==7.0"]
        )
        req_file.write_text(json.dumps(target_request), encoding="utf-8")
        target_offline = subprocess.run(
            proc.args, cwd=ROOT, check=False, text=True, capture_output=True
        )
        assert target_offline.returncode == 0, target_offline.stdout
        target_online = await client.post(
            "/api/plugin/solver-input", json=target_request
        )
        assert target_online.status_code == 200, target_online.text
        assert target_online.json() == {
            **json.loads(target_offline.stdout),
            "baselineSdkVersion": baseline_sdk_version,
        }
        assert target_online.json()["sdk"]["source"] == "explicit"
        target_solver = target_online.json()["solverInput"]
        assert target_solver["hostConstraints"] == ["anyio==7.0"]
        assert target_solver["sdkPinnedPackages"] == [
            "auto-mas-maa-adapter",
            "auto-mas-mumu-adapter",
        ]
        assert "third-party-plugin" in target_solver["requirements"]
        assert target_solver["sources"] == [
            {"key": "target-test", "simpleUrl": "https://example.test/simple/"},
            {"key": "pypi", "simpleUrl": "https://pypi.org/simple/"},
        ]
    assert resp.status_code == 200, resp.text
    online = resp.json()

    # 两条入口的求解结果等价，在线入口另附当前进程实际安装的 SDK 版本。
    assert online == {**offline, "baselineSdkVersion": baseline_sdk_version}
    assert offline["status"] == "ok"
    assert offline["readyToSolve"] is False
    (conflict,) = offline["uninstallConflicts"]
    assert conflict["pluginName"] == "maa_adapter"
    assert [item["pluginName"] for item in conflict["dependents"]] == ["src_adapter"]

    si = offline["solverInput"]
    assert si == {
        "schemaVersion": 1,
        "operationId": request_payload["operationId"],
        "target": {
            "appVersion": HOST_APP_VERSION,
            "sdkVersion": sdk_version,
            "pythonVersion": "3.12.13",
            "platform": "win32-x64",
            "sourceChannel": "release",
        },
        "hostDependencies": si["hostDependencies"],
        "hostConstraints": si["hostConstraints"],
        "requirements": [
            "auto-mas-baah-adapter>=0.1.0",
            "auto-mas-maa-adapter>=0.1.4",
            "auto-mas-maafw-adapter>=0.3.0",
            "auto-mas-mumu-adapter>=0.1.3",
            "auto-mas-src-adapter>=0.2.0",
            "auto-mas-whimbox-adapter>=0.4.0",
        ],
        "allowSdkRanges": True,
        "sdkPinnedPackages": [
            "auto-mas-baah-adapter",
            "auto-mas-maa-adapter",
            "auto-mas-maafw-adapter",
            "auto-mas-mumu-adapter",
            "auto-mas-src-adapter",
            "auto-mas-whimbox-adapter",
        ],
        "excludedVersions": {"auto-mas-mumu-adapter": ["0.1.3"]},
    }
    assert offline["sdk"]["version"] == sdk_version
    assert offline["sdk"]["kind"] == (
        "dev_revision" if source_core_version(ROOT).is_devrelease else "release"
    )
    assert offline["sdk"]["isDevRevision"] is Version(sdk_version).is_devrelease
    assert offline["inputDigest"].startswith("sha256:")
    assert offline["confirmedUninstalls"] == ["maa_adapter"]
    assert offline["originAppVersion"] == "v5.9.0"

    # 展示插件条目覆盖已装启用/停用、补装与新装，且携带 affectedData 与 displayName
    by_name = {p["pluginName"]: p for p in offline["plugins"]}
    assert by_name["src_adapter"]["installed"] is True
    assert by_name["src_adapter"]["enabled"] is False
    assert by_name["src_adapter"]["action"] == "keep"
    assert by_name["maa_adapter"]["displayName"] == "MAA 专项"
    assert by_name["maa_adapter"]["affectedData"]["scripts"] == 1
    assert by_name["maafw_adapter"]["affectedData"]["scripts"] == 1
    assert by_name["maafw_adapter"]["action"] == "install"
    assert by_name["mumu_adapter"]["action"] == "upgrade"
    # 旧注册表里还没有游戏类型归属，升级前仍能识别原有游戏。
    assert by_name["mumu_adapter"]["affectedData"]["games"] == 1
    assert by_name["whimbox_adapter"]["displayName"] == "奇想盒"
    assert "dev_local_only" not in by_name
    assert by_name["baah_adapter"]["action"] == "install"
    assert "gone_adapter" not in by_name


def test_sdk_pep440_matching_and_dev_vs_release_distinction(tmp_path: Path):
    """AC1：按实际 auto-mas-core 包版本与 PEP 440 匹配目标，严格区分开发修订与发行 SDK。"""
    # 1) 安装载体中的开发修订 .dev1
    dev_site = tmp_path / "dev-site"
    _write_dist(dev_site, package_name="auto-mas-core", version="5.10.0b2.dev1")
    dev_sdk = resolve_target_sdk(target_core_site=dev_site)
    assert dev_sdk.version == Version("5.10.0b2.dev1")
    assert dev_sdk.kind == "dev_revision"
    assert dev_sdk.release_target == "5.10.0b2"
    assert dev_sdk.source == "installed_package"

    # 2) 暂存源码中的发行预发布 5.10.0b2
    staged_repo = tmp_path / "staged-repo"
    ver_file = staged_repo / "plugins/auto_mas_core/pyproject.toml"
    ver_file.parent.mkdir(parents=True, exist_ok=True)
    ver_file.write_text('[project]\nversion = "5.10.0b2"\n', encoding="utf-8")
    rel_sdk = resolve_target_sdk(staged_source_root=staged_repo)
    assert rel_sdk.version == Version("5.10.0b2")
    assert rel_sdk.kind == "release"
    assert rel_sdk.source == "source_tree"
    # 开发者源码优先于共享解释器中残留的旧 Core 发行包。
    assert (
        resolve_target_sdk(repo_root=staged_repo, host_site_dirs=[dev_site]) == rel_sdk
    )

    # 显式 target.sdkVersion 与实际载体不一致必须失败关闭
    with pytest.raises(SolverInputError) as exc_info:
        resolve_target_sdk(explicit_sdk_version="5.10.0b2", target_core_site=dev_site)
    assert exc_info.value.code == "SDK_VERSION_MISMATCH"

    # PEP 440 写法归一匹配（v5.10.0-beta.2 == 5.10.0b2）
    matched_alias = resolve_target_sdk(
        explicit_sdk_version="v5.10.0-beta.2", staged_source_root=staged_repo
    )
    assert str(matched_alias.version) == "5.10.0b2"

    env = {"sys_platform": "win32", "python_version": "3.12", "extra": ""}

    # 精确开发修订只匹配同修订，不匹配相邻开发修订或发行版
    assert (
        match_sdk_requirement(
            ["auto-mas-core==5.10.0b2.dev1"], dev_sdk, marker_env=env
        )["matchesTarget"]
        is True
    )
    assert (
        match_sdk_requirement(
            ["auto-mas-core==5.10.0b2.dev1"], dev_sdk, marker_env=env
        )["exactMatch"]
        is True
    )
    assert (
        match_sdk_requirement(
            ["auto-mas-core==5.10.0b2.dev1"], dev_sdk, marker_env=env
        )["declaredSdkKind"]
        == "dev_revision"
    )
    assert (
        match_sdk_requirement(
            ["auto-mas-core==5.10.0b2.dev2"], dev_sdk, marker_env=env
        )["matchesTarget"]
        is False
    )
    assert (
        match_sdk_requirement(["auto-mas-core==5.10.0b2"], dev_sdk, marker_env=env)[
            "matchesTarget"
        ]
        is False
    )

    # 发行 SDK 不匹配开发修订
    assert (
        match_sdk_requirement(
            ["auto-mas-core==5.10.0b2.dev1"], rel_sdk, marker_env=env
        )["matchesTarget"]
        is False
    )
    assert (
        match_sdk_requirement(["auto-mas-core==5.10.0b2"], rel_sdk, marker_env=env)[
            "exactMatch"
        ]
        is True
    )
    assert (
        match_sdk_requirement(
            ["auto-mas-core==v5.10.0-beta.2"], rel_sdk, marker_env=env
        )["exactMatch"]
        is True
    )

    # 对已固定的目标版本按范围判断，预发布版也参与比较。
    final_sdk = SdkIdentity(version=Version("5.10.0"), source="explicit")
    next_dev_sdk = SdkIdentity(version=Version("5.10.1.dev1"), source="explicit")
    assert (
        match_sdk_requirement(
            ["auto-mas-core>=5.10.0,<6.0"], final_sdk, marker_env=env
        )["matchesTarget"]
        is True
    )
    assert (
        match_sdk_requirement(
            ["auto-mas-core>=5.10.0,<6.0"], next_dev_sdk, marker_env=env
        )["matchesTarget"]
        is True
    )
    for invalid in (
        ["auto-mas-core"],
        ["auto-mas-core>=5.9", "auto-mas-core<5.10"],
        ['auto-mas-core>=5.9; extra == ""'],
    ):
        assert not match_sdk_requirement(invalid, final_sdk, marker_env=env)[
            "matchesTarget"
        ]
    # 兼容范围与精确绑定是独立的判据。
    assert (
        match_sdk_requirement(["auto-mas-core==5.10.0"], final_sdk, marker_env=env)[
            "exactMatch"
        ]
        is True
    )
    range_match = match_sdk_requirement(
        ["auto-mas-core>=5.10.0,<6.0"], final_sdk, marker_env=env
    )
    assert range_match["matchesTarget"] is True
    assert range_match["exactMatch"] is False


def test_cross_platform_host_constraints_from_repo_lock(tmp_path: Path):
    """AC1：按目标平台而非当前运行 OS 评估宿主 pyproject.toml 与 uv.lock 约束。"""
    data_root = tmp_path / "empty-data"
    (data_root / "config").mkdir(parents=True)

    win_res = build_offline_solver_input(
        SolverInputRequest(
            catalog=HOST_CATALOG,
            target={"pythonVersion": "3.12.13", "platform": "win32-x64"},
        ),
        data_root=data_root,
        repo_root=ROOT,
    )
    linux_res = build_offline_solver_input(
        SolverInputRequest(
            catalog=HOST_CATALOG,
            target={"pythonVersion": "3.12.13", "platform": "linux-x64"},
        ),
        data_root=data_root,
        repo_root=ROOT,
    )
    win_pins = {p.split("==", 1)[0] for p in win_res["solverInput"]["hostConstraints"]}
    linux_pins = {
        p.split("==", 1)[0] for p in linux_res["solverInput"]["hostConstraints"]
    }
    assert {"pywin32", "comtypes", "pycaw", "windows-toasts"} <= win_pins
    assert not ({"pywin32", "comtypes", "pycaw", "windows-toasts"} & linux_pins)
    assert "fastapi" in win_pins and "fastapi" in linux_pins

    solver = win_res["solverInput"]
    constraints = solver["hostConstraints"]

    def replay(pins):
        return build_offline_solver_input(
            SolverInputRequest(
                catalog=HOST_CATALOG,
                target={"pythonVersion": "3.12.13", "platform": "win32-x64"},
                hostDependencies=solver["hostDependencies"],
                hostConstraints=pins,
            ),
            data_root=data_root,
            repo_root=ROOT,
        )["solverInput"]["hostConstraints"]

    assert replay(list(reversed(constraints))) == constraints
    # 测试清单未声明迁移下限，回放时也不能夹带旧宿主的插件约束。
    for changed in (
        constraints[1:],
        constraints + ["unknown-dependency==2"],
        constraints + ["auto-mas-maa-adapter>=0.1.10"],
        constraints + ["auto-mas-maa-adapter>=0.1.9"],
    ):
        with pytest.raises(SolverInputError) as error:
            replay(changed)
        assert error.value.code == "TARGET_HOST_METADATA_MISMATCH"


def test_uninstall_reference_conflicts_and_reselection_preserves_constraints(
    tmp_path: Path,
):
    """AC2：保留未获同意卸载的插件及其依赖；卸载项仍被引用时列出直接与传递依赖者；改选后保留 SDK/补装/撤包约束。"""
    data_root = tmp_path / "data"
    config_dir = data_root / "config"
    plugins_site = data_root / "plugins" / "pypi" / "site-packages"
    config_dir.mkdir(parents=True)
    plugins_site.mkdir(parents=True)

    # 包依赖链：grandchild -> child -> base；另有 via_lib -> shared_lib(非插件) -> base
    # 服务依赖：hsr_m7a requires "hsr.host" <- hsr_adapter provides_services（停用状态也通过 AST 检出）
    _write_dist(
        plugins_site,
        package_name="auto-mas-base",
        version="1.0.0",
        plugin_id="plugin_base",
        import_name="plugin_base",
        requires_dist=["auto-mas-core==5.10.0b1"],
        module_source="class BasePlugin:\n    pass\n",
    )
    _write_dist(
        plugins_site,
        package_name="auto-mas-child",
        version="2.0.0",
        plugin_id="plugin_child",
        import_name="plugin_child",
        requires_dist=["auto-mas-core==5.10.0b1", "auto-mas-base>=1.0.0"],
        module_source="class ChildPlugin:\n    pass\n",
    )
    _write_dist(
        plugins_site,
        package_name="auto-mas-grandchild",
        version="3.0.0",
        plugin_id="plugin_grandchild",
        import_name="plugin_grandchild",
        requires_dist=["auto-mas-core==5.10.0b1", "auto-mas-child>=2.0.0"],
        module_source="class GrandChildPlugin:\n    pass\n",
    )
    _write_dist(
        plugins_site,
        package_name="shared-helper-lib",
        version="0.5.0",
        plugin_id=None,
        requires_dist=['auto-mas-base>=1.0.0; extra == "base"'],
    )
    _write_dist(
        plugins_site,
        package_name="auto-mas-via-lib",
        version="1.2.0",
        plugin_id="plugin_via_lib",
        import_name="plugin_via_lib",
        requires_dist=["auto-mas-core==5.10.0b1", "shared-helper-lib[base]>=0.5.0"],
        module_source="class ViaLibPlugin:\n    pass\n",
    )
    _write_dist(
        plugins_site,
        package_name="auto-mas-hsr-adapter",
        version="0.1.0",
        plugin_id="hsr_adapter",
        import_name="hsr_adapter",
        requires_dist=["auto-mas-core==5.10.0b1"],
        module_source='from auto_mas_core import BasePlugin\nclass HsrPlugin(BasePlugin):\n    provides_services = {"hsr.host": "run"}\n',
    )
    _write_dist(
        plugins_site,
        package_name="auto-mas-hsr-m7a",
        version="0.1.0",
        plugin_id="hsr_m7a",
        import_name="hsr_m7a",
        requires_dist=["auto-mas-core==5.10.0b1"],
        module_source='from auto_mas_core import BasePlugin\nclass M7aPlugin(BasePlugin):\n    requires = ("hsr.host",)\n',
    )

    entries = [
        (
            "plugin_base",
            "auto-mas-base",
            "1.0.0",
            True,
            ["auto-mas-core==5.10.0b1"],
            [],
        ),
        (
            "plugin_child",
            "auto-mas-child",
            "2.0.0",
            False,
            ["auto-mas-core==5.10.0b1", "auto-mas-base>=1.0.0"],
            [],
        ),
        (
            "plugin_grandchild",
            "auto-mas-grandchild",
            "3.0.0",
            True,
            ["auto-mas-core==5.10.0b1", "auto-mas-child>=2.0.0"],
            [],
        ),
        (
            "plugin_via_lib",
            "auto-mas-via-lib",
            "1.2.0",
            True,
            ["auto-mas-core==5.10.0b1", "shared-helper-lib[base]>=0.5.0"],
            [],
        ),
        (
            "hsr_adapter",
            "auto-mas-hsr-adapter",
            "0.1.0",
            False,
            ["auto-mas-core==5.10.0b1"],
            [],
        ),
        (
            "hsr_m7a",
            "auto-mas-hsr-m7a",
            "0.1.0",
            False,
            ["auto-mas-core==5.10.0b1"],
            ["hsr.host"],
        ),
    ]
    (config_dir / "plugin_registry.yaml").write_text(
        json.dumps(
            {
                "order": [
                    {"uid": name, "type": "PluginRecord"} for name, *_ in entries
                ],
                "data": {
                    name: {
                        "info": {
                            "plugin_name": name,
                            "package_name": pkg,
                            "version": ver,
                            "source": "installed",
                            "enabled": enabled,
                            "import_name": name,
                            "requires_dist": reqs,
                            "requires": svc_reqs,
                            "code_drift": "normal",
                        }
                    }
                    for name, pkg, ver, enabled, reqs, svc_reqs in entries
                },
            }
        ),
        encoding="utf-8",
    )

    # 存量配置引用迁移项 maa_adapter
    (config_dir / "scripts.yaml").write_text(
        json.dumps(
            {
                "order": [{"uid": "s1", "type": "MaaConfig"}],
                "data": {"s1": {"Info": {"Name": "MAA"}}},
            }
        ),
        encoding="utf-8",
    )
    catalog = {
        "originVersion": "v5.9.0",
        "targetVersion": HOST_APP_VERSION,
        "presets": [],
        "adapters": [
            {
                "pluginName": "maa_adapter",
                "packageName": "auto-mas-maa-adapter",
                "minVersion": "0.1.4",
                "configTypes": ["MaaConfig"],
            }
        ],
        "companions": [],
        "migrations": {"v5.10.0-beta.1": ["maa_adapter"]},
    }
    excluded = {
        "auto-mas-base": ["1.0.0"],
        "auto-mas-maa-adapter": ["0.1.3"],
    }

    # 1) 仅卸载 plugin_base 与 hsr_adapter（未同意卸载其依赖者）
    blocked = build_offline_solver_input(
        SolverInputRequest(
            operationKind="existing_install_repair",
            target={
                "pythonVersion": "3.12.13",
                "platform": "win32-x64",
            },
            catalog=catalog,
            excludedVersions=excluded,
            confirmedUninstalls=["plugin_base", "hsr_adapter"],
        ),
        data_root=data_root,
        repo_root=ROOT,
    )
    assert blocked["readyToSolve"] is False
    conflicts = {c["pluginName"]: c for c in blocked["uninstallConflicts"]}
    assert set(conflicts) == {"plugin_base", "hsr_adapter"}

    base_deps = {d["pluginName"]: d for d in conflicts["plugin_base"]["dependents"]}
    assert set(base_deps) == {"plugin_child", "plugin_grandchild", "plugin_via_lib"}
    assert base_deps["plugin_child"]["direct"] is True
    assert base_deps["plugin_child"]["enabled"] is False
    assert base_deps["plugin_grandchild"]["direct"] is False
    assert base_deps["plugin_grandchild"]["path"] == [
        "plugin_grandchild",
        "plugin_child",
        "plugin_base",
    ]
    assert "shared-helper-lib" in base_deps["plugin_via_lib"]["requirement"]

    hsr_deps = conflicts["hsr_adapter"]["dependents"]
    assert len(hsr_deps) == 1
    assert hsr_deps[0]["pluginName"] == "hsr_m7a"
    assert hsr_deps[0]["relation"] == "service_dependency"
    assert hsr_deps[0]["requirement"] == "service:hsr.host"

    # 未获同意的依赖者及其依赖仍保留在 requirements 中
    reqs_blocked = blocked["solverInput"]["requirements"]
    assert any(r.startswith("auto-mas-base") for r in reqs_blocked)
    assert any(r.startswith("auto-mas-child") for r in reqs_blocked)
    assert any(r.startswith("auto-mas-grandchild") for r in reqs_blocked)
    assert any(r.startswith("auto-mas-hsr-adapter") for r in reqs_blocked)
    assert any(r.startswith("auto-mas-hsr-m7a") for r in reqs_blocked)

    # 2) 用户改选：一并同意卸载 plugin_base 整条依赖链，但保留 hsr_adapter 与 hsr_m7a
    reselected = build_offline_solver_input(
        SolverInputRequest(
            operationKind="existing_install_repair",
            target={
                "pythonVersion": "3.12.13",
                "platform": "win32-x64",
            },
            catalog=catalog,
            excludedVersions=excluded,
            confirmedUninstalls=[
                "plugin_base",
                "plugin_child",
                "plugin_grandchild",
                "auto-mas-via-lib",
            ],
        ),
        data_root=data_root,
        repo_root=ROOT,
    )
    assert reselected["readyToSolve"] is True
    assert reselected["uninstallConflicts"] == []
    si = reselected["solverInput"]
    # 被同意卸载的 4 个插件已移出 requirements
    assert not any(
        r.startswith(
            (
                "auto-mas-base",
                "auto-mas-child",
                "auto-mas-grandchild",
                "auto-mas-via-lib",
            )
        )
        for r in si["requirements"]
    )
    # 改选后继续保留 SDK、字典补装下限、其余保留插件与全部撤包约束
    assert si["target"]["sdkVersion"] == str(source_core_version(ROOT))
    assert "auto-mas-maa-adapter>=0.1.4" in si["requirements"]
    assert "auto-mas-hsr-adapter>=0.1.0" in si["requirements"]
    assert "auto-mas-hsr-m7a>=0.1.0" in si["requirements"]
    assert si["excludedVersions"] == {
        "auto-mas-base": ["1.0.0"],
        "auto-mas-maa-adapter": ["0.1.3"],
    }


def test_offline_readonly_zero_plugin_load_and_zero_disk_mutation(tmp_path: Path):
    """AC3：业务后端停机后只读预检与重算不加载业务插件、不导入 app.core、零改动插件/配置/任务数据。"""
    data_root, t02_catalog = _build_fixture_data_root(
        tmp_path, app_version=HOST_APP_VERSION
    )
    plugins_site = data_root / "plugins" / "pypi" / "site-packages"
    poison_sentinel = tmp_path / "poison_was_imported.flag"

    # 植入带导入毒药的插件：一旦被 import 立即写哨兵并抛异常，同时声明 provides_services 验证 AST 读取正常
    _write_dist(
        plugins_site,
        package_name="auto-mas-poison",
        version="1.0.0",
        plugin_id="poison_plugin",
        import_name="poison_plugin",
        requires_dist=["auto-mas-core==5.10.0b1"],
        module_source=(
            f"from pathlib import Path\n"
            f"Path({str(poison_sentinel)!r}).write_text('boom', encoding='utf-8')\n"
            f"raise RuntimeError('POISON_PLUGIN_MUST_NOT_LOAD')\n"
            f"from auto_mas_core import BasePlugin\nclass Poison(BasePlugin):\n"
            f"    provides_services = {{'poison.svc': 'serve'}}\n"
        ),
    )
    reg_path = data_root / "config" / "plugin_registry.yaml"
    reg = json.loads(reg_path.read_text(encoding="utf-8"))
    reg["order"].append(
        {"uid": "99999999-9999-9999-9999-999999999999", "type": "PluginRecord"}
    )
    reg["data"]["99999999-9999-9999-9999-999999999999"] = {
        "info": {
            "plugin_name": "poison_plugin",
            "package_name": "auto-mas-poison",
            "version": "1.0.0",
            "source": "installed",
            "enabled": True,
            "import_name": "poison_plugin",
            # 故意与托管配置重名，预检须按所属集合区分两个插件。
            "config_types": {"game": "MaaConfig"},
            "requires_dist": ["auto-mas-core==5.10.0b1"],
            "code_drift": "normal",
        }
    }
    reg_path.write_text(json.dumps(reg), encoding="utf-8")

    games_path = data_root / "config" / "games.yaml"
    games = json.loads(games_path.read_text(encoding="utf-8"))
    games["order"].append({"uid": "g-demo", "type": "MaaConfig"})
    games["data"]["g-demo"] = {"info": {"name": "Demo"}}
    games_path.write_text(json.dumps(games), encoding="utf-8")

    before_snapshot = _snapshot_tree(data_root)
    catalog_file = tmp_path / "catalog.json"
    catalog_file.write_text(json.dumps(t02_catalog), encoding="utf-8")

    # 1) 首次预检（隔离 Python 子进程，同时断言未导入 app.core 与 poison_plugin）
    probe_code = """
import json, sys
from pathlib import Path
from app.plugin.runtime.solver_input import SolverInputRequest, build_offline_solver_input

data_root = Path(sys.argv[1])
repo_root = Path(sys.argv[2])
catalog = json.loads(Path(sys.argv[3]).read_text(encoding="utf-8"))
out1 = build_offline_solver_input(
    SolverInputRequest(
        operationKind="existing_install_repair",
        target={"appVersion": catalog["targetVersion"], "originAppVersion": "v5.9.0", "pythonVersion": "3.12.13", "platform": "win32-x64"},
        catalog=catalog,
        excludedVersions={"auto-mas-mumu-adapter": ["0.1.3"]},
    ),
    data_root=data_root,
    repo_root=repo_root,
)
out2 = build_offline_solver_input(
    SolverInputRequest(
        operationKind="existing_install_repair",
        target={"appVersion": catalog["targetVersion"], "originAppVersion": "v5.9.0", "pythonVersion": "3.12.13", "platform": "win32-x64"},
        catalog=catalog,
        excludedVersions={"auto-mas-mumu-adapter": ["0.1.3"]},
        confirmedUninstalls=["poison_plugin"],
    ),
    data_root=data_root,
    repo_root=repo_root,
)
assert "app.core" not in sys.modules, "只读构造不得导入 app.core"
assert "poison_plugin" not in sys.modules, "只读构造不得加载业务插件"
print(json.dumps({"precheck": out1, "recalc": out2}))
"""
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            probe_code,
            str(data_root),
            str(ROOT),
            str(catalog_file),
        ],
        cwd=ROOT,
        check=False,
        text=True,
        capture_output=True,
    )
    assert proc.returncode == 0, proc.stderr
    parsed = json.loads(proc.stdout)
    for result in (parsed["precheck"], parsed["recalc"]):
        plugins = {p["pluginName"]: p for p in result["plugins"]}
        assert plugins["poison_plugin"]["affectedData"]["games"] == 1
        assert plugins["maa_adapter"]["affectedData"]["games"] == 0
        assert plugins["maa_adapter"]["affectedData"]["scripts"] == 1
    assert "auto-mas-poison>=1.0.0" in parsed["precheck"]["solverInput"]["requirements"]
    assert (
        "auto-mas-poison>=1.0.0" not in parsed["recalc"]["solverInput"]["requirements"]
    )
    assert parsed["recalc"]["solverInput"]["excludedVersions"] == {
        "auto-mas-mumu-adapter": ["0.1.3"]
    }

    # 2) 再通过 CLI --uninstall 重算一次
    cli_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.plugin.solver_input",
            "--data-root",
            str(data_root),
            "--repo-root",
            str(ROOT),
            "--operation-kind",
            "existing_install_repair",
            "--catalog",
            str(catalog_file),
            "--excluded",
            '{"auto-mas-mumu-adapter": ["0.1.3"]}',
            "--uninstall",
            "poison_plugin",
        ],
        cwd=ROOT,
        check=False,
        text=True,
        capture_output=True,
    )
    assert cli_proc.returncode == 0, cli_proc.stderr
    cli_out = json.loads(cli_proc.stdout)
    assert cli_out["status"] == "ok"
    assert "auto-mas-poison>=1.0.0" not in cli_out["solverInput"]["requirements"]

    # 3) 毒药未被导入，且整个 data_root（插件、配置、SQLite 任务数据、历史）逐字节零改动
    assert not poison_sentinel.exists()
    assert _snapshot_tree(data_root) == before_snapshot


def test_corrupt_registry_fails_closed_without_mutation(tmp_path: Path):
    """损坏的注册表必须失败关闭，不回退默认值且不改动原文件。"""
    data_root = tmp_path / "corrupt"
    config_dir = data_root / "config"
    config_dir.mkdir(parents=True)
    reg_file = config_dir / "plugin_registry.yaml"
    reg_file.write_text("null\n", encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.plugin.solver_input",
            "--data-root",
            str(data_root),
            "--repo-root",
            str(ROOT),
        ],
        cwd=ROOT,
        check=False,
        text=True,
        capture_output=True,
    )
    assert proc.returncode == 1
    out = json.loads(proc.stdout)
    assert out["status"] == "error"
    assert out["code"] == "CORRUPT_REGISTRY"
    assert reg_file.read_text(encoding="utf-8") == "null\n"


@pytest.mark.asyncio
async def test_online_endpoint_rejects_cross_origin_and_invalid_selection():
    """在线 HTTP 入口拦截跨站 Origin 及矛盾装卸/卸载核心请求。"""
    app = FastAPI()
    app.include_router(plugin_router)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
        base_url="http://127.0.0.1:36164",
    ) as client:
        cross_origin = await client.post(
            "/api/plugin/solver-input",
            headers={"Origin": "https://evil.example"},
            json={"unknownField": 1},
        )
        assert cross_origin.status_code == 403

        invalid = await client.post(
            "/api/plugin/solver-input", json={"unknownField": 1}
        )
        assert invalid.status_code == 422
        assert invalid.json()["detail"] == {
            "code": "INVALID_INPUT",
            "message": "求解输入请求参数无效",
        }

        uninstall_core = await client.post(
            "/api/plugin/solver-input",
            json={"catalog": HOST_CATALOG, "confirmedUninstalls": ["auto_mas_core"]},
        )
        assert uninstall_core.status_code == 422
        assert uninstall_core.json()["detail"]["code"] == "CANNOT_UNINSTALL_CORE"


@pytest.mark.asyncio
async def test_t15_online_batch_checks_current_market_and_config(tmp_path, monkeypatch):
    root, release = _build_fixture_data_root(tmp_path, app_version=HOST_APP_VERSION)
    # 受管启动从已核验的源码加载 Core，不需要一个合成发行包或 dist-info。
    initialized_sdk = str(source_core_version(ROOT))
    monkeypatch.setattr(Plugin, "_core_pep440", initialized_sdk)

    def missing_distribution(name: str) -> str:
        assert name == "auto-mas-core"
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr("app.core.plugin.solver_input.version", missing_distribution)
    registry = PluginRegistryCollection.build([PluginRecord])
    catalog = ConfigCollection[PluginMeta].build([PluginMeta])
    await registry.activate()
    await catalog.activate()
    registry.add(
        PluginRecord,
        payload={
            "info": {
                "package_name": "t15-fixture-tool",
                "plugin_name": "fixture_tool",
                "version": "1.0",
                "state": "disabled",
                "source": "installed",
                "config_types": {"tool": "FixtureTool"},
            }
        },
    )
    await registry.commit()
    uid = catalog.add(
        PluginMeta,
        payload={
            "info": {
                "package_name": "auto-mas-whimbox-adapter",
                "plugin_name": "whimbox_adapter",
                "version": "1.5",
            }
        },
    )
    await catalog.commit()
    monkeypatch.setattr(Config, "plugin_registry", registry)
    monkeypatch.setattr(Config, "plugin_catalog", catalog)
    monkeypatch.setattr(Config, "source_path", ROOT)
    monkeypatch.setattr(Config, "config_path", root / "config")
    monkeypatch.setattr(Config, "plugins_path", root / "plugins")
    monkeypatch.setattr(Config, "ToolConfig", {1: type("FixtureTool", (), {})()})
    op_id = "01K9T1S000B2C3D4E5F6G7H8J9"
    change = {
        "catalogUid": str(uid),
        "pluginName": "whimbox_adapter",
        "packageName": "auto-mas-whimbox-adapter",
        "version": "1.5",
    }
    payload = {
        "operationId": op_id,
        "operationKind": "online_plugin_batch",
        "onlineBatchApply": True,
        "catalog": {**release, "status": "ok", "originVersion": None, "migrations": {}},
        "includePresets": False,
        "requestedInstalls": [change],
    }
    app = FastAPI()
    app.include_router(plugin_router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
        base_url="http://127.0.0.1:36164",
    ) as client:
        path = "/api/plugin/solver-input"
        reply = await client.post(path, json=payload)
        assert reply.status_code == 200, reply.text
        assert reply.json()["solverInput"]["operationId"] == op_id
        assert reply.json()["baselineSdkVersion"] == initialized_sdk
        requirements = map(Requirement, reply.json()["solverInput"]["requirements"])
        requirement = next(
            r for r in requirements if r.name == "auto-mas-whimbox-adapter"
        )
        assert "1.5" in requirement.specifier
        # 目录版本用于核对用户选择。最新版本不兼容时允许联合求解回选。
        assert "1.4" in requirement.specifier
        assert "1.6" in requirement.specifier
        # 首次安装没有已装版本或补装下限，允许 Runtime 在 SDK 兼容范围内回选。
        assert not requirement.specifier
        assert reply.json()["solverInput"]["allowSdkRanges"] is True

        commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip()
        with monkeypatch.context() as managed:
            managed.setenv("AUTO_MAS_SUPERVISED", "1")
            managed.setenv("AUTO_MAS_EXPECTED_COMMIT", commit)
            managed.setenv("PATH", "")
            target = {"appVersion": HOST_APP_VERSION, "targetSourceCommit": commit}
            pinned_payload = {**payload, "target": target}
            pinned = await client.post(path, json=pinned_payload)
            assert pinned.status_code == 200, pinned.text
            assert (
                pinned.json()["solverInput"]["target"]["sdkVersion"] == initialized_sdk
            )
            assert pinned.json()["solverInput"]["hostConstraints"]
            target["targetSourceCommit"] = "f" * 40
            stale = await client.post(path, json=pinned_payload)
            assert stale.status_code == 422
            assert stale.json()["detail"]["code"] == "SOURCE_MISMATCH"

        old_preview = await client.post(
            path, json={**payload, "onlineBatchApply": False}
        )
        assert old_preview.status_code == 200
        assert old_preview.json()["baselineSdkVersion"] is None
        explicit = next(
            req
            for req in map(
                Requirement, old_preview.json()["solverInput"]["requirements"]
            )
            if req.name == "auto-mas-whimbox-adapter"
        )
        assert "1.4" not in explicit.specifier

        for wrong in (
            {"version": "0.1"},
            {"catalogUid": None},
            {"catalogUid": "invalid-uuid"},
            {"catalogUid": "00000000-0000-0000-0000-000000000000"},
            {"catalogUid": uid.hex},
        ):
            invalid = await client.post(
                path, json={**payload, "requestedInstalls": [{**change, **wrong}]}
            )
            assert invalid.status_code == 422
            assert invalid.json()["detail"]["code"] == "CATALOG_SELECTION_CHANGED"

        with monkeypatch.context() as visibility:
            visibility.setattr(
                PluginMeta, "_vis_install", lambda _: UiVisibility.DISABLE
            )
            blocked = await client.post(path, json=payload)
            assert blocked.status_code == 422
            assert blocked.json()["detail"]["code"] == "CATALOG_SELECTION_CHANGED"

        with monkeypatch.context() as protected:
            protected.setattr(
                "app.core.plugin.solver_input.restricted_plugin_names",
                lambda: {"fixture_tool"},
            )
            guarded = await client.post(path, json=payload)
            assert any(
                row["pluginName"] == "fixture_tool" and row.get("protected") is True
                for row in guarded.json()["plugins"]
            )
            refused = await client.post(
                path, json={**payload, "confirmedUninstalls": ["fixture_tool"]}
            )
            assert (
                refused.status_code == 422
                and refused.json()["detail"]["code"] == "UNINSTALL_SELECTION_CHANGED"
            )

        in_use = await client.post(
            path, json={**payload, "confirmedUninstalls": ["fixture_tool"]}
        )
        # 预览不删工具配置，旧实例执行前再核对清理清单和授权。
        assert in_use.status_code == 200
        assert any(
            item["pluginName"] == "fixture_tool" and item["action"] == "uninstall"
            for item in in_use.json()["plugins"]
        )


def test_hot_update_staged_commit_sdk_bump_downgrade_guard_and_ulid(tmp_path: Path):
    """覆盖同 SDK 热更远端暂存提交、SDK 升版动作、降级阻断、catalog 目标校验与 ULID 生成。"""
    data_root, t02_catalog = _build_fixture_data_root(tmp_path)

    # 1) 同 SDK 热更：targetSourceCommit 尚未在当前 repo_root 中（仅存在于 Runtime 暂存目录），
    #    传入显式实际 sdkVersion 与目标锁定约束后可正常构造，且无 catalog 时仍能识别 affectedData。
    remote_sha = "a" * 40
    request = SolverInputRequest(
        operationKind="same_sdk_hot_update",
        target={
            "appVersion": "v5.10.0-beta.1",
            "targetSourceCommit": remote_sha,
            "sdkVersion": "5.10.0b1",
            "pythonVersion": "3.12.13",
            "platform": "win32-x64",
        },
    )
    with pytest.raises(SolverInputError) as missing:
        build_offline_solver_input(request, data_root=data_root, repo_root=ROOT)
    assert missing.value.code == "TARGET_HOST_METADATA_MISSING"

    hot = build_offline_solver_input(
        request.model_copy(
            update={
                "hostDependencies": ["target-lib"],
                "hostConstraints": ["target-lib==2"],
            }
        ),
        data_root=data_root,
        repo_root=ROOT,
    )
    assert hot["status"] == "ok"
    assert hot["sdk"]["source"] == "explicit"
    op_id = hot["solverInput"]["operationId"]
    assert isinstance(op_id, str) and len(op_id) == 26 and op_id[0] <= "7"
    assert hot["solverInput"]["target"]["targetSourceCommit"] == remote_sha
    assert hot["solverInput"]["hostDependencies"] == ["target-lib"]
    assert hot["solverInput"]["hostConstraints"] == ["target-lib==2"]
    by_name = {p["pluginName"]: p for p in hot["plugins"]}
    assert by_name["maa_adapter"]["affectedData"]["scripts"] == 1

    # 2) 整包升级 SDK 变更（5.10.0b1 -> 5.11.0b1）：现装插件不再匹配新 SDK，action 标记为 upgrade
    upgrade_request = SolverInputRequest(
        operationKind="full_upgrade",
        target={
            "appVersion": "v5.11.0-beta.1",
            "originAppVersion": "v5.10.0-beta.1",
            "sdkVersion": "5.11.0b1",
            "pythonVersion": "3.12.13",
            "platform": "win32-x64",
        },
        catalog={
            **t02_catalog,
            "originVersion": "v5.10.0-beta.1",
            "targetVersion": "v5.11.0-beta.1",
            "migrations": {},
        },
    )
    with pytest.raises(SolverInputError) as missing:
        build_offline_solver_input(upgrade_request, data_root=data_root, repo_root=ROOT)
    assert missing.value.code == "TARGET_HOST_METADATA_MISSING"
    assert missing.value.query_incomplete is True
    upgrade = build_offline_solver_input(
        upgrade_request.model_copy(
            update={
                "hostDependencies": ["upgrade-lib"],
                "hostConstraints": ["upgrade-lib==3"],
            }
        ),
        data_root=data_root,
        repo_root=ROOT,
    )
    up_by_name = {p["pluginName"]: p for p in upgrade["plugins"]}
    assert up_by_name["maa_adapter"]["sdkRequirement"]["matchesTarget"] is False
    assert up_by_name["maa_adapter"]["action"] == "upgrade"
    assert up_by_name["src_adapter"]["action"] == "upgrade"

    # 3) 目标主程序版本低于起点版本时拒绝降级
    with pytest.raises(SolverInputError) as downgrade_exc:
        build_offline_solver_input(
            SolverInputRequest(
                operationKind="full_upgrade",
                target={
                    "appVersion": "v5.9.0",
                    "originAppVersion": "v5.10.0-beta.1",
                    "sdkVersion": "5.9.0",
                },
            ),
            data_root=data_root,
            repo_root=ROOT,
        )
    assert downgrade_exc.value.code == "DOWNGRADE_NOT_ALLOWED"

    # 4) catalog.targetVersion 与 target.appVersion 不一致时失败关闭
    with pytest.raises(SolverInputError) as mismatch_exc:
        build_offline_solver_input(
            SolverInputRequest(
                operationKind="full_upgrade",
                target={
                    "appVersion": "v5.10.0-beta.2",
                    "originAppVersion": "v5.9.0",
                    "sdkVersion": "5.10.0b2",
                },
                catalog=t02_catalog,
            ),
            data_root=data_root,
            repo_root=ROOT,
        )
    assert mismatch_exc.value.code == "CATALOG_TARGET_MISMATCH"


@pytest.mark.parametrize(
    ("catalog", "code"),
    [
        ({"status": "missing"}, "RELEASE_MANIFEST_MISSING"),
        ({"status": "incomplete"}, "QUERY_INCOMPLETE"),
        (
            {"status": "ok", "originVersion": "v5.8.0", "targetVersion": "v5.10.0"},
            "QUERY_INCOMPLETE",
        ),
        (
            {"originVersion": "v5.9.0", "targetVersion": "v5.10.0"},
            "CATALOG_ORIGIN_MISMATCH",
        ),
    ],
)
def test_repair_requires_catalog_for_original_upgrade_range(tmp_path, catalog, code):
    request = SolverInputRequest(
        operationKind="existing_install_repair",
        target={
            "originAppVersion": "v5.8.0",
            "appVersion": "v5.10.0",
            "sdkVersion": "5.10.0b1",
        },
        catalog=catalog,
    )
    with pytest.raises(SolverInputError) as error:
        build_offline_solver_input(request, data_root=tmp_path, repo_root=ROOT)
    assert error.value.code == code


@pytest.mark.parametrize("invalid_document", ["order: [", "[]", "order: {}"])
def test_repair_rejects_unreadable_configuration(tmp_path, invalid_document):
    data_root, catalog = _build_fixture_data_root(
        tmp_path, app_version=HOST_APP_VERSION
    )
    path = data_root / "config/scripts.yaml"
    path.write_text(invalid_document, encoding="utf-8")
    with pytest.raises(SolverInputError) as error:
        build_offline_solver_input(
            SolverInputRequest(catalog=catalog),
            data_root=data_root,
            repo_root=ROOT,
        )
    assert error.value.code == "CORRUPT_CONFIG"
    assert path.read_text(encoding="utf-8") == invalid_document


def test_local_build_keeps_public_floor_and_exact_exclusion(tmp_path):
    _write_dist(
        tmp_path / "plugins/pypi/site-packages",
        package_name="auto-mas-local-build",
        plugin_id="local_build",
        version="1.2+build.3",
    )
    result = build_offline_solver_input(
        SolverInputRequest(
            target={"appVersion": "v5.10.0-beta.1", "sdkVersion": "5.10.0b1"},
            hostDependencies=[],
            hostConstraints=[],
            excludedVersions={"auto-mas-local-build": ["1.2+build.3"]},
        ),
        data_root=tmp_path,
    )
    assert result["plugins"][0]["installedVersion"] == "1.2+build.3"
    assert result["solverInput"]["requirements"] == ["auto-mas-local-build>=1.2"]
    assert result["solverInput"]["sdkPinnedPackages"] == []
    assert result["solverInput"]["excludedVersions"] == {
        "auto-mas-local-build": ["1.2+build.3"]
    }


@pytest.mark.parametrize(
    "provider_source",
    [
        "from auto_mas_core import BasePlugin\nclass MaaPlugin(BasePlugin):\n    provides_services = get_services()\n",
        'from auto_mas_core import BasePlugin\nimport sys\nclass MaaPlugin(BasePlugin):\n    if sys.platform == "win32":\n        provides_services = {"maa.core": "serve"}\n',
    ],
)
def test_repair_blocks_uninstall_when_provider_declaration_requires_execution(
    tmp_path, provider_source
):
    data_root, _ = _build_fixture_data_root(tmp_path)
    site = data_root / "plugins/pypi/site-packages"
    (site / "maa_adapter/__init__.py").write_text(provider_source, encoding="utf-8")
    (site / "src_adapter/__init__.py").write_text(
        'from auto_mas_core import BasePlugin\nclass SrcPlugin(BasePlugin):\n    requires = ("maa.core",)\n',
        encoding="utf-8",
    )
    with pytest.raises(SolverInputError) as error:
        build_offline_solver_input(
            SolverInputRequest(
                catalog=HOST_CATALOG, confirmedUninstalls=["maa_adapter"]
            ),
            data_root=data_root,
            repo_root=ROOT,
        )
    assert error.value.code == "SERVICE_METADATA_INCOMPLETE"


@pytest.mark.parametrize(
    ("kind", "target", "code"),
    [
        ("first_run", {}, "RELEASE_MANIFEST_MISSING"),
        (
            "existing_install_repair",
            {"originAppVersion": "v99.0.0"},
            "DOWNGRADE_NOT_ALLOWED",
        ),
        ("online_plugin_batch", {"sdkVersion": "99.0"}, "SDK_VERSION_MISMATCH"),
    ],
)
def test_checks_apply_to_target_inferred_from_source(tmp_path, kind, target, code):
    with pytest.raises(SolverInputError) as error:
        build_offline_solver_input(
            SolverInputRequest(operationKind=kind, target=target),
            data_root=tmp_path,
            repo_root=ROOT,
        )
    assert error.value.code == code


@pytest.mark.asyncio
@pytest.mark.parametrize("managed_layout", [True, False], ids=["managed", "legacy"])
async def test_solver_reads_plugins_from_the_active_layout(
    tmp_path, monkeypatch, managed_layout, baseline_sdk_version
):
    venv_root = tmp_path / "venv"
    venv_root.mkdir()
    (venv_root / "pyvenv.cfg").write_text(
        "include-system-site-packages = false\n", encoding="utf-8"
    )
    if managed_layout:
        (venv_root / "auto-mas-managed-plugins.marker").touch()
    managed = venv_root / "Lib" / "site-packages"
    legacy = tmp_path / "plugins" / "pypi" / "site-packages"
    _write_dist(
        legacy, package_name="legacy-only", version="7", plugin_id="legacy_only"
    )
    _write_dist(
        legacy,
        package_name="consumer",
        version="2",
        plugin_id="consumer",
        requires_dist=["legacy-only"],
    )
    # 受管 venv 中的共享库、服务提供者和未登记插件都在实际目录中。
    _write_dist(
        managed, package_name="shared-lib", version="1", requires_dist=["disk-only"]
    )
    _write_dist(managed, package_name="disk-only", version="2", plugin_id="disk_only")
    _write_dist(
        managed,
        package_name="service-provider",
        version="3",
        plugin_id="service_provider",
        module_source=(
            "from .api import Reexported as Parent\nclass Provider(Parent):\n    pass\n"
        ),
    )
    (managed / "service_provider/api.py").write_text(
        "from .mixins import ServiceBase\nReexported = ServiceBase\n", encoding="utf-8"
    )
    (managed / "service_provider/mixins.py").write_text(
        "from auto_mas_core import BasePlugin as SDKBase\n"
        "class ServiceBase(SDKBase):\n    provides_services = {'example.api': 'invoke'}\n",
        encoding="utf-8",
    )
    _write_dist(
        managed,
        package_name="consumer",
        version="4",
        plugin_id="consumer",
        requires_dist=["shared-lib"],
        module_source=(
            "from auto_mas_core import BasePlugin\n"
            "class Helper:\n    requires = Field(default_factory=list)\n"
            "class Consumer(BasePlugin):\n    requires = ('example.api',)\n"
        ),
    )
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    uid = "11111111-1111-1111-1111-111111111111"
    pending_uid = "22222222-2222-2222-2222-222222222222"
    records = {
        uid: {
            "info": {
                "plugin_name": "consumer",
                "package_name": "consumer",
                "version": "1",
                "source": "installed",
            }
        },
        pending_uid: {"info": {"plugin_name": "pending_discovery", "source": ""}},
    }
    (config_dir / "plugin_registry.yaml").write_text(
        json.dumps(
            {
                "order": [{"uid": value, "type": "PluginRecord"} for value in records],
                "data": records,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(site, "getsitepackages", lambda: [str(managed)])
    monkeypatch.setattr(
        Config,
        "plugin_registry",
        {uid: PluginRecord.build(**entry) for uid, entry in records.items()},
    )
    monkeypatch.setattr(Config, "plugin_catalog", {})
    monkeypatch.setattr(Config, "config_path", config_dir)
    monkeypatch.setattr(Config, "plugins_path", tmp_path / "plugins")
    monkeypatch.setattr(Config, "source_path", ROOT)
    body = {
        "catalog": HOST_CATALOG,
        "operationId": "01K9T1S000B2C3D4E5F6G7H8J9",
        "sources": ["https://pypi.org/simple/"],
        "hostDependencies": [],
        "hostConstraints": [],
        "confirmedUninstalls": ["disk_only", "service_provider"],
    }
    app = FastAPI()
    app.include_router(plugin_router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
        base_url="http://127.0.0.1:36164",
    ) as client:
        response = await client.post("/api/plugin/solver-input", json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result == {
        **build_offline_solver_input(
            SolverInputRequest.model_validate(body), data_root=tmp_path, repo_root=ROOT
        ),
        "baselineSdkVersion": baseline_sdk_version,
    }
    requirements = result["solverInput"]["requirements"]
    consumer = next(
        plugin for plugin in result["plugins"] if plugin["pluginName"] == "consumer"
    )
    if managed_layout:
        assert result["readyToSolve"] is False
        assert "consumer>=4" in requirements
        assert "consumer>=2" not in requirements
        assert "legacy-only>=7" not in requirements
        assert consumer["installedVersion"] == "4"
        assert consumer["requiresDist"] == ["shared-lib"]
        assert {
            entry["pluginName"]: entry["dependents"][0]["relation"]
            for entry in result["uninstallConflicts"]
        } == {
            "disk_only": "package_dependency",
            "service_provider": "service_dependency",
        }
        # 保留离线调用显式选择旧插件安装目录的能力。
        override = build_offline_solver_input(
            SolverInputRequest.model_validate(body),
            data_root=tmp_path,
            repo_root=ROOT,
            plugins_site_dir=legacy,
        )
        assert "consumer>=2" in override["solverInput"]["requirements"]
        assert "legacy-only>=7" in override["solverInput"]["requirements"]
    else:
        assert result["readyToSolve"] is True
        assert "consumer>=2" in requirements
        assert "consumer>=4" not in requirements
        assert "legacy-only>=7" in requirements
        assert consumer["installedVersion"] == "2"
        assert consumer["requiresDist"] == ["legacy-only"]


@pytest.mark.parametrize("carrier", ["commit", "staged", "both"])
def test_upgrade_rejects_other_release_source_before_sdk_resolution(tmp_path, carrier):
    _, catalog = _build_fixture_data_root(tmp_path)
    new_tag = "v99.0.0"
    commit = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()
    target = {"appVersion": new_tag, "originAppVersion": "v5.10.0-beta.1"}
    if carrier != "staged":
        target["targetSourceCommit"] = commit
    request = SolverInputRequest(
        operationKind="full_upgrade",
        target=target,
        catalog={
            **catalog,
            "status": "ok",
            "originVersion": target["originAppVersion"],
            "targetVersion": new_tag,
            "migrations": {},
        },
    )
    with pytest.raises(SolverInputError) as error:
        build_offline_solver_input(
            request,
            data_root=tmp_path,
            repo_root=ROOT,
            staged_source_root=ROOT if carrier != "commit" else None,
        )
    assert error.value.code == "TARGET_APP_VERSION_MISMATCH"


@pytest.mark.parametrize("requested", [{"version": "2.0"}, {"specifier": "==2.0"}])
def test_exact_plugin_request_uses_yank_safe_bounds(tmp_path, requested):
    result = build_offline_solver_input(
        SolverInputRequest(
            catalog=HOST_CATALOG,
            hostDependencies=[],
            hostConstraints=[],
            requestedInstalls=[{"packageName": "new-plugin", **requested}],
        ),
        data_root=tmp_path,
        repo_root=ROOT,
    )
    assert result["solverInput"]["requirements"] == ["new-plugin<=2.0,>=2.0"]


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", ["python", "requirement", "marker", "version"])
async def test_online_rejects_invalid_host_lock(monkeypatch, broken):
    monkeypatch.setattr(Config, "plugin_registry", {})
    monkeypatch.setattr(Config, "plugin_catalog", {})
    monkeypatch.setattr(Config, "source_path", ROOT)
    pyproject = (
        '[project]\nname = "auto-mas"\nversion = "1"\ndependencies = ["example"]'
    )
    uv_lock = """requires-python = ">=3.12"
[[package]]
name = "auto-mas"
version = "1"
dependencies = [{name = "example", marker = "sys_platform == 'win32'"}]
[package.metadata]
requires-dist = [{name = "example"}]
[[package]]
name = "example"
version = "1"
"""
    if broken == "python":
        uv_lock = uv_lock.replace(">=3.12", "??")
    elif broken == "requirement":
        pyproject = pyproject.replace("example", "example @")
    elif broken == "marker":
        uv_lock = uv_lock.replace("sys_platform == 'win32'", "unknown == '1'")
    else:
        uv_lock = uv_lock.replace(
            'name = "example"\nversion = "1"', 'name = "example"\nversion = "bad"'
        )
    app = FastAPI()
    app.include_router(plugin_router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
        base_url="http://127.0.0.1:36164",
    ) as client:
        response = await client.post(
            "/api/plugin/solver-input",
            json={
                "sources": ["https://pypi.org/simple/"],
                "target": {"pythonVersion": "3.12.13", "platform": "win32-x64"},
                "pyprojectToml": pyproject,
                "uvLock": uv_lock,
            },
        )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "INVALID_HOST_LOCK"


def test_flat_legacy_users_do_not_block_preflight(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    (config / "ScriptConfig.json").write_text(
        json.dumps(
            {
                "instances": [{"type": "BetterGIConfig", "uid": 1}],
                "1": {"UserData": {"legacy": {"Switch": {"GamePath": "legacy"}}}},
            }
        ),
        encoding="utf-8",
    )
    result = build_offline_solver_input(
        SolverInputRequest(
            catalog=HOST_CATALOG, hostDependencies=[], hostConstraints=[]
        ),
        data_root=tmp_path,
        repo_root=ROOT,
    )
    assert result["readyToSolve"] is True


@pytest.mark.parametrize(
    "platform", ["win32-arm64", "win32-x86", "darwin-x64", "darwin-arm64"]
)
def test_solver_rejects_platforms_unsupported_by_t07(tmp_path, platform):
    with pytest.raises(SolverInputError) as error:
        build_offline_solver_input(
            SolverInputRequest(target={"platform": platform}),
            data_root=tmp_path,
            repo_root=ROOT,
        )
    assert error.value.code == "INVALID_PLATFORM"


def test_equivalent_target_release_label_can_use_current_host_lock(tmp_path):
    equivalent_tag = "v0" + HOST_APP_VERSION[1:]
    result = build_offline_solver_input(
        SolverInputRequest(target={"appVersion": equivalent_tag}),
        data_root=tmp_path,
        repo_root=ROOT,
    )
    assert result["solverInput"]["target"]["appVersion"] == equivalent_tag
    assert any(
        requirement.startswith("fastapi==")
        for requirement in result["solverInput"]["hostConstraints"]
    )


def test_not_downloaded_target_can_preflight_with_release_source_host_lock(
    tmp_path: Path,
):
    """目标版本尚未下载时，按发行源给出的 B SDK 与 B 宿主锁即可完成预检。"""
    data_root = tmp_path / "data"
    (data_root / "config").mkdir(parents=True)
    # 本地仓库仍是旧版本 A，目标 B 的源码尚未下载。
    _write_minimal_repo(
        tmp_path / "repo-a",
        app_version="v5.10.0-beta.1",
        sdk_version="5.10.0b1",
        project_version="5.10.0b1",
    )
    pyproject, lock = _release_host_files(app_version="5.10.0b2")
    result = build_offline_solver_input(
        SolverInputRequest(
            operationKind="same_sdk_hot_update",
            target={
                "appVersion": "v5.10.0-beta.2",
                "sdkVersion": "5.10.0b2",
                "pythonVersion": "3.12.13",
                "platform": "win32-x64",
            },
            pyprojectToml=pyproject,
            uvLock=lock,
        ),
        data_root=data_root,
        repo_root=tmp_path / "repo-a",
        host_site_dirs=[],
    )
    assert result["status"] == "ok"
    assert result["sdk"]["version"] == "5.10.0b2"
    assert result["sdk"]["source"] == "explicit"
    assert result["solverInput"]["hostDependencies"] == ["b-lib"]
    assert result["solverInput"]["hostConstraints"] == ["b-lib==1.0.0"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "loaded_sdk", "baseline_sdk"),
    [
        ("full_upgrade", None, "5.10.0b1"),
        ("full_upgrade", None, None),
        ("full_upgrade", "5.10.0b1", None),
        ("full_upgrade", "5.10.0b1", "5.9.0"),
        ("same_sdk_hot_update", "5.10.0b2", None),
    ],
)
async def test_online_upgrade_preflight_keeps_actual_baseline_with_remote_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    loaded_sdk: str | None,
    baseline_sdk: str | None,
):
    """目标未下载时在线预检仍可用，且现役 SDK 不会被远端目标 SDK 代替。"""
    from app.core.plugin import solver_input as online

    old_repo = tmp_path / "old"
    hot = kind == "same_sdk_hot_update"
    origin = "v5.10.0-beta.2" if hot else "v5.10.0-beta.1"
    source_sdk = "5.10.0b2" if hot else "5.10.0b1"
    _write_minimal_repo(
        old_repo,
        app_version=origin,
        sdk_version=source_sdk,
        project_version=source_sdk,
    )
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    monkeypatch.setattr(Config, "source_path", old_repo)
    monkeypatch.setattr(Config, "config_path", config_dir)
    monkeypatch.setattr(Config, "plugins_path", tmp_path / "plugins")
    monkeypatch.setattr(Config, "plugin_registry", {})
    monkeypatch.setattr(Config, "plugin_catalog", {})
    monkeypatch.setattr(site, "getsitepackages", lambda: [])

    def installed_version(name):
        assert name == "auto-mas-core"
        if baseline_sdk is None:
            raise metadata.PackageNotFoundError(name)
        return baseline_sdk

    monkeypatch.setattr(online, "version", installed_version)
    monkeypatch.setattr(Plugin, "_core_pep440", loaded_sdk)
    target_project, target_lock = _release_host_files(app_version="5.10.0b2")
    app = FastAPI()
    app.include_router(plugin_router)
    request = {
        "operationKind": kind,
        "target": {
            "originAppVersion": origin,
            "appVersion": "v5.10.0-beta.2",
            "targetSourceCommit": "a" * 40,
            "sdkVersion": "5.10.0b2",
        },
        "catalog": {
            "status": "ok",
            "originVersion": origin,
            "targetVersion": "v5.10.0-beta.2",
            "presets": [
                {"pluginName": "mumu_adapter", "packageName": "auto-mas-mumu-adapter"}
            ],
            "adapters": [],
            "companions": [],
            "migrations": {},
        },
        "sources": ["https://pypi.org/simple/"],
        "pyprojectToml": target_project,
        "uvLock": target_lock,
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
        base_url="http://127.0.0.1:36164",
    ) as client:
        response = await client.post("/api/plugin/solver-input", json=request)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["baselineSdkVersion"] == (loaded_sdk or baseline_sdk)
    assert payload["sdk"]["version"] == "5.10.0b2"
    assert payload["solverInput"]["hostConstraints"] == ["b-lib==1.0.0"]


def test_not_downloaded_target_rejects_other_release_host_lock(tmp_path: Path):
    """本地仍是 A、目标 B 未下载时，请求带 A 的宿主锁必须明确拒绝而不是混着算。"""
    data_root = tmp_path / "data"
    (data_root / "config").mkdir(parents=True)
    repo_a = tmp_path / "repo-a"
    _write_minimal_repo(
        repo_a,
        app_version="v5.10.0-beta.1",
        sdk_version="5.10.0b1",
        project_version="5.10.0b1",
    )
    stale_pyproject = (repo_a / "pyproject.toml").read_text(encoding="utf-8")
    stale_lock = (repo_a / "uv.lock").read_text(encoding="utf-8")
    # A 与 B 的 SDK 相同，只有主程序版本不同，A 的锁仍不能冒充 B。
    for override in (
        {"pyprojectToml": stale_pyproject},
        {"uvLock": stale_lock},
        {"pyprojectToml": stale_pyproject, "uvLock": stale_lock},
    ):
        with pytest.raises(SolverInputError) as error:
            build_offline_solver_input(
                SolverInputRequest(
                    operationKind="same_sdk_hot_update",
                    target={
                        "appVersion": "v5.10.0-beta.2",
                        "sdkVersion": "5.10.0b1",
                        "pythonVersion": "3.12.13",
                        "platform": "win32-x64",
                    },
                    **override,
                ),
                data_root=data_root,
                repo_root=repo_a,
                host_site_dirs=[],
            )
        assert error.value.code == "TARGET_HOST_METADATA_MISMATCH"


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_bound_target_rejects_mismatched_request_host_metadata(
    tmp_path: Path, newline: str
):
    """存在本地已验证目标载体时，请求中不一致的宿主文件与依赖必须拒绝。"""
    data_root = tmp_path / "data"
    (data_root / "config").mkdir(parents=True)
    staged = tmp_path / "staged"
    _write_minimal_repo(
        staged,
        app_version="v5.10.0-beta.1",
        sdk_version="5.10.0b1",
        project_version="5.10.0b1",
    )
    target_pyproject = (staged / "pyproject.toml").read_text(encoding="utf-8")
    target_lock = (staged / "uv.lock").read_text(encoding="utf-8")
    base = SolverInputRequest(
        operationKind="same_sdk_hot_update",
        target={
            "appVersion": "v5.10.0-beta.1",
            "sdkVersion": "5.10.0b1",
            "pythonVersion": "3.12.13",
            "platform": "win32-x64",
        },
    )

    matches = build_offline_solver_input(
        base.model_copy(
            update={
                "pyprojectToml": target_pyproject.replace("\n", newline),
                "uvLock": target_lock.replace("\n", newline),
                "hostDependencies": ["example>=1"],
                "hostConstraints": ["example==1.0.0"],
            }
        ),
        data_root=data_root,
        staged_source_root=staged,
    )
    assert matches["status"] == "ok"
    assert matches["solverInput"]["hostDependencies"] == ["example>=1"]

    for override in (
        {"pyprojectToml": target_pyproject.replace('"example>=1"', '"other-lib"')},
        {"uvLock": target_lock.replace('name = "example"', 'name = "other-lib"')},
        {"hostDependencies": ["other-lib"]},
        {"hostConstraints": ["other-lib==2.0.0"]},
    ):
        with pytest.raises(SolverInputError) as error:
            build_offline_solver_input(
                base.model_copy(update=override),
                data_root=data_root,
                staged_source_root=staged,
            )
        assert error.value.code == "TARGET_HOST_METADATA_MISMATCH"


def _write_minimal_repo(
    repo_root: Path,
    *,
    app_version: str | None = "v5.10.0-beta.1",
    sdk_version: str = "5.10.0b1",
    project_version: str = "5.10.0b1",
    version_plugins_text: str | None = None,
    include_lock: bool = True,
) -> None:
    """在临时目录构造最小可验证的目标源码载体。"""
    if app_version is not None:
        res_dir = repo_root / "res"
        res_dir.mkdir(parents=True, exist_ok=True)
        (res_dir / "version.json").write_text(
            json.dumps({"version": app_version}), encoding="utf-8"
        )
    if version_plugins_text is not None:
        res_dir = repo_root / "res"
        res_dir.mkdir(parents=True, exist_ok=True)
        (res_dir / "version-plugins.json").write_text(
            version_plugins_text, encoding="utf-8"
        )
    ver_file = (
        repo_root
        / "plugins"
        / "auto_mas_core"
        / "src"
        / "auto_mas_core"
        / "_version.py"
    )
    ver_file.parent.mkdir(parents=True, exist_ok=True)
    ver_file.write_text(f'__version__ = "{sdk_version}"\n', encoding="utf-8")
    (repo_root / "plugins" / "auto_mas_core" / "pyproject.toml").write_text(
        f'[project]\nname = "auto-mas-core"\nversion = "{sdk_version}"\n',
        encoding="utf-8",
    )
    if include_lock:
        (repo_root / "pyproject.toml").write_text(
            f'[project]\nname = "auto-mas"\nversion = "{project_version}"\ndependencies = ["example>=1"]\n',
            encoding="utf-8",
        )
        (repo_root / "uv.lock").write_text(
            'requires-python = ">=3.12"\n'
            f'[[package]]\nname = "auto-mas"\nversion = "{project_version}"\n'
            'source = { virtual = "." }\n'
            'dependencies = [{name = "example"}]\n'
            "[package.metadata]\n"
            'requires-dist = [{name = "example", specifier = ">=1"}]\n'
            '[[package]]\nname = "example"\nversion = "1.0.0"\n',
            encoding="utf-8",
        )


def _release_host_files(
    *, app_version: str, dependency: str = "b-lib", version: str = "1.0.0"
) -> tuple[str, str]:
    """构造发行源随附的宿主 pyproject.toml 与 uv.lock 文本。"""
    pyproject = (
        '[project]\nname = "auto-mas"\n'
        f'version = "{app_version}"\ndependencies = ["{dependency}"]\n'
    )
    lock = (
        'requires-python = ">=3.12"\n'
        f'[[package]]\nname = "auto-mas"\nversion = "{app_version}"\n'
        'source = { virtual = "." }\n'
        f'dependencies = [{{name = "{dependency}"}}]\n'
        "[package.metadata]\n"
        f'requires-dist = [{{name = "{dependency}"}}]\n'
        f'[[package]]\nname = "{dependency}"\nversion = "{version}"\n'
    )
    return pyproject, lock


def _pending_manifest() -> str:
    return json.dumps(
        {
            "schema": 1,
            "targetVersion": "v5.10.0-beta.1",
            "presets": [
                {
                    "pluginName": "mumu_adapter",
                    "packageName": "auto-mas-mumu-adapter",
                }
            ],
            "adapters": [],
            "companions": [],
            "migrations": {},
            "pending": ["mumu_adapter"],
        }
    )


def test_pending_only_allowed_for_current_development_source(tmp_path, monkeypatch):
    from app.plugin.runtime import solver_input

    repo = tmp_path / "repo"
    _write_minimal_repo(repo, version_plugins_text=_pending_manifest())
    manifest = repo / "res/version-plugins.json"
    monkeypatch.setattr(solver_input, "MANIFEST", manifest)
    monkeypatch.setenv("AUTO_MAS_ENV", "development")
    request = SolverInputRequest()
    result = build_offline_solver_input(request, data_root=tmp_path, repo_root=repo)
    assert not any(
        "mumu-adapter" in req for req in result["solverInput"]["requirements"]
    )
    assert json.loads(manifest.read_text(encoding="utf-8"))["pending"] == [
        "mumu_adapter"
    ]

    with pytest.raises(SolverInputError) as staged:
        build_offline_solver_input(
            request, data_root=tmp_path, repo_root=repo, staged_source_root=repo
        )
    assert staged.value.code == "QUERY_INCOMPLETE"
    monkeypatch.setenv("AUTO_MAS_ENV", "production")
    with pytest.raises(SolverInputError) as production:
        build_offline_solver_input(request, data_root=tmp_path, repo_root=repo)
    assert production.value.code == "QUERY_INCOMPLETE"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "manifest_kind",
    ["corrupt_json", "unreleased_pending"],
)
async def test_broken_bundled_manifest_sets_query_incomplete_online_and_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, manifest_kind: str
):
    """损坏或未封版的随附清单在在线 422 与离线 CLI 都必须带 queryIncomplete/retryable。"""
    repo_root = tmp_path / "repo"
    data_root = tmp_path / "data"
    (data_root / "config").mkdir(parents=True)
    manifest_text = (
        "{invalid-json" if manifest_kind == "corrupt_json" else _pending_manifest()
    )
    _write_minimal_repo(repo_root, version_plugins_text=manifest_text)

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.plugin.solver_input",
            "--data-root",
            str(data_root),
            "--repo-root",
            str(repo_root),
        ],
        cwd=ROOT,
        check=False,
        text=True,
        capture_output=True,
    )
    assert proc.returncode == 1
    offline = json.loads(proc.stdout)
    assert offline["status"] == "error"
    assert offline["code"] == "QUERY_INCOMPLETE"
    assert offline["queryIncomplete"] is True
    assert offline["retryable"] is True

    monkeypatch.setattr(Config, "plugin_registry", {})
    monkeypatch.setattr(Config, "plugin_catalog", {})
    monkeypatch.setattr(Config, "config_path", data_root / "config")
    monkeypatch.setattr(Config, "plugins_path", data_root / "plugins")
    monkeypatch.setattr(Config, "source_path", repo_root)
    monkeypatch.setattr(site, "getsitepackages", lambda: [])

    app = FastAPI()
    app.include_router(plugin_router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
        base_url="http://127.0.0.1:36164",
    ) as client:
        resp = await client.post("/api/plugin/solver-input", json={})
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail == {k: v for k, v in offline.items() if k != "status"}
    assert detail["code"] == "QUERY_INCOMPLETE"
    assert detail["queryIncomplete"] is True
    assert detail["retryable"] is True


def test_staged_source_missing_version_or_lock_is_incomplete(tmp_path: Path):
    """暂存源码缺 res/version.json 或缺锁文件时失败关闭并标记为可重试。"""
    data_root = tmp_path / "data"
    (data_root / "config").mkdir(parents=True)

    # 1) 暂存源码缺少 res/version.json
    no_ver_repo = tmp_path / "staged-no-version"
    _write_minimal_repo(no_ver_repo, app_version=None, sdk_version="5.10.0b1")
    req = SolverInputRequest(
        operationKind="same_sdk_hot_update",
        target={
            "appVersion": "v5.10.0-beta.1",
            "sdkVersion": "5.10.0b1",
            "pythonVersion": "3.12.13",
            "platform": "win32-x64",
        },
        hostDependencies=["example"],
        hostConstraints=["example==1.0.0"],
    )
    with pytest.raises(SolverInputError) as missing_ver:
        build_offline_solver_input(
            req, data_root=data_root, staged_source_root=no_ver_repo
        )
    assert missing_ver.value.code == "TARGET_APP_VERSION_MISSING"
    assert missing_ver.value.query_incomplete is True
    assert missing_ver.value.detail()["retryable"] is True

    # 2) 暂存源码有 res/version.json 但缺少 pyproject.toml / uv.lock
    no_lock_repo = tmp_path / "staged-no-lock"
    _write_minimal_repo(
        no_lock_repo,
        app_version="v5.10.0-beta.1",
        sdk_version="5.10.0b1",
        include_lock=False,
    )
    with pytest.raises(SolverInputError) as missing_lock:
        build_offline_solver_input(
            req, data_root=data_root, staged_source_root=no_lock_repo
        )
    assert missing_lock.value.code == "TARGET_HOST_METADATA_MISSING"
    assert missing_lock.value.query_incomplete is True


def test_sdk_pinned_packages_apply_to_release_and_prerelease(tmp_path: Path):
    """正式版与预发布版都输出维护范围内、本轮保留或安装的精确 SDK 核验名单。"""
    data_root, t02_catalog = _build_fixture_data_root(tmp_path)
    stable_repo = tmp_path / "stable-repo"
    _write_minimal_repo(
        stable_repo, app_version="v5.10.0", sdk_version="5.10.0", include_lock=True
    )
    stable_catalog = {
        **t02_catalog,
        "status": "ok",
        "originVersion": "v5.9.0",
        "targetVersion": "v5.10.0",
        "migrations": {},
    }

    # 正式发行 SDK（5.10.0）同样输出 sdkPinnedPackages
    stable = build_offline_solver_input(
        SolverInputRequest(
            operationKind="full_upgrade",
            target={
                "appVersion": "v5.10.0",
                "originAppVersion": "v5.9.0",
                "pythonVersion": "3.12.13",
                "platform": "win32-x64",
            },
            catalog=stable_catalog,
        ),
        data_root=data_root,
        repo_root=stable_repo,
        host_site_dirs=[],
    )
    assert stable["sdk"]["version"] == "5.10.0"
    assert stable["solverInput"]["sdkPinnedPackages"] == [
        "auto-mas-maa-adapter",
        "auto-mas-mumu-adapter",
    ]

    # 预发布 SDK（5.10.0b1）也输出同一份精确核验名单
    beta_repo = tmp_path / "beta-repo"
    _write_minimal_repo(beta_repo, app_version="v5.10.0-beta.1", sdk_version="5.10.0b1")
    beta = build_offline_solver_input(
        SolverInputRequest(
            operationKind="full_upgrade",
            target={
                "appVersion": "v5.10.0-beta.1",
                "originAppVersion": "v5.9.0",
                "pythonVersion": "3.12.13",
                "platform": "win32-x64",
            },
            catalog={"status": "ok", **t02_catalog},
        ),
        data_root=data_root,
        repo_root=beta_repo,
        host_site_dirs=[],
    )
    assert beta["solverInput"]["sdkPinnedPackages"] == [
        "auto-mas-baah-adapter",
        "auto-mas-maa-adapter",
        "auto-mas-maafw-adapter",
        "auto-mas-mumu-adapter",
    ]


def test_unknown_plugin_metadata_locale_uses_english_or_empty():
    from app.plugin.types import plugin_locale

    token = plugin_locale.set("fr-FR")
    try:
        assert PluginMeta._pick_str({"fr-FR": "Français", "en": "English"}) == "English"
        assert PluginMeta._pick_str({"ko": "한국어"}) == ""
        assert PluginMeta._pick_tags({"fr": ["Outils"], "en-US": ["Tools"]}) == [
            "Tools"
        ]
        assert PluginMeta._pick_tags({"ko": ["도구"]}) == []
    finally:
        plugin_locale.reset(token)


def test_unknown_solver_locale_uses_english_or_supplied_fallback():
    from app.plugin.runtime.solver_input import _pick_i18n_text

    assert (
        _pick_i18n_text({"fr-FR": "Français", "en": "English"}, "fr-FR", "id")
        == "English"
    )
    assert _pick_i18n_text({"ko": "한국어"}, "fr-FR", "id") == "id"


def test_baseline_sdk_uses_explicit_installation(tmp_path, monkeypatch):
    from app.plugin import solver_input as cli

    monkeypatch.setattr(cli, "version", lambda _: "5.10.0b3")
    site = tmp_path / "site-packages"
    meta = site / "auto_mas_core-5.10.0b1.dist-info/METADATA"
    meta.parent.mkdir(parents=True)
    meta.write_text("Name: auto-mas-core\nVersion: 5.10.0b1\n", encoding="utf-8")
    project = tmp_path / "plugins/auto_mas_core/pyproject.toml"
    project.parent.mkdir(parents=True)
    project.write_text('[project]\nname = "auto-mas-core"\nversion = "5.10.0b2"\n')
    assert cli._baseline_sdk_version([site], tmp_path) == "5.10.0b1"
    assert cli._baseline_sdk_version([], tmp_path) == "5.10.0b2"
    assert cli._baseline_sdk_version(None, None) == "5.10.0b3"


@pytest.mark.parametrize("layout", ["local", "shared", "relative"])
def test_online_batch_reads_pinned_commit_without_system_git(
    tmp_path, monkeypatch, layout
):
    """旧客户端仅发送提交号。工作树中的版本和锁均不能替代该提交。"""
    repo = tmp_path / "AUTO-MAS [beta]"
    _write_minimal_repo(repo)

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()

    git("init", "-q")
    git("add", ".")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.org",
        "commit",
        "-qm",
        "fixture",
    )
    commit = git("rev-parse", "HEAD")
    git("repack", "-ad")
    pack_dir = repo / ".git/objects/pack"
    if layout != "local":
        shared = tmp_path / "shared"
        git("clone", "--shared", "-q", ".", str(shared))
        if layout == "relative":
            # 从当前对象目录相对寻址，经过中间库；回指自身不能妨碍后续查找。
            objects = shared / ".git/objects"
            alternate = tmp_path / "alternate"
            (alternate / "info").mkdir(parents=True)
            (objects / "info/alternates").write_text(
                "../../../alternate\n", encoding="utf-8", newline="\n"
            )
            (alternate / "info/alternates").write_text(
                "../shared/.git/objects\n../AUTO-MAS [beta]/.git/objects\n",
                encoding="utf-8",
                newline="\n",
            )
        repo = shared
        assert git("cat-file", "-t", commit) == "commit"
    target = {"appVersion": "v5.10.0-beta.1", "targetSourceCommit": commit}
    request = SolverInputRequest(
        operationKind="online_plugin_batch", onlineBatchApply=True, target=target
    )
    expected = build_offline_solver_input(
        request, data_root=tmp_path, staged_source_root=repo
    )
    _write_minimal_repo(repo, app_version="v99.0.0", sdk_version="99.0.0")

    def no_git(*args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(subprocess, "run", no_git)
    monkeypatch.setattr(subprocess, "check_output", no_git)
    result = build_offline_solver_input(request, data_root=tmp_path, repo_root=repo)
    assert result["inputDigest"] == expected["inputDigest"]
    assert result["solverInput"]["target"]["targetSourceCommit"] == commit
    assert result["sdk"]["source"] == "source_commit"

    request.target.sdkVersion = "99.0.0"
    with pytest.raises(SolverInputError) as mismatch:
        build_offline_solver_input(request, data_root=tmp_path, repo_root=repo)
    assert mismatch.value.code == "SDK_VERSION_MISMATCH"

    # 损坏的 pack 也必须在 Windows 换入源码前释放，不能回退到工作树。
    pack = next(pack_dir.glob("*.pack"))
    pack.chmod(0o600)
    with pack.open("r+b") as stream:
        stream.write(b"BAD!")
    with pytest.raises(SolverInputError) as damaged:
        build_offline_solver_input(request, data_root=tmp_path, repo_root=repo)
    assert damaged.value.code == "READ_ERROR"
    for file in pack_dir.iterdir():
        file.rename(tmp_path / file.name)
    request.target.sdkVersion = "5.10.0b1"
    request.hostDependencies = ["example>=1"]
    request.hostConstraints = ["example==1.0.0"]
    with pytest.raises(SolverInputError) as missing:
        build_offline_solver_input(request, data_root=tmp_path, repo_root=repo)
    assert missing.value.code == "TARGET_HOST_METADATA_MISSING"
    assert missing.value.query_incomplete


def test_staged_source_is_read_without_system_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Runtime 暂存目录已核验提交；宿主按工作树读取，未安装 Git 时也能构造输入。"""
    data_root, _ = _build_fixture_data_root(tmp_path)
    staged = tmp_path / "staged"
    _write_minimal_repo(staged, sdk_version="5.10.0b1.dev3")
    assert not (staged / ".git").exists()

    def no_git(*args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(subprocess, "run", no_git)
    monkeypatch.setattr(subprocess, "check_output", no_git)
    request = SolverInputRequest(
        operationKind="same_sdk_hot_update",
        target={
            "appVersion": "v5.10.0-beta.1",
            "targetSourceCommit": "a" * 40,
            "platform": "win32-x64",
        },
    )
    result = build_offline_solver_input(
        request, data_root=data_root, staged_source_root=staged
    )
    assert result["status"] == "ok"
    assert result["solverInput"]["target"]["targetSourceCommit"] == "a" * 40
    assert result["solverInput"]["target"]["sdkVersion"] == "5.10.0b1.dev3"


def test_all_interval_nodes_are_required_even_without_references(tmp_path):
    data, catalog = _build_fixture_data_root(tmp_path, app_version=HOST_APP_VERSION)
    catalog["migrations"] = {
        "v5.9.1": ["baah_adapter"],
        "v5.10.0-beta.1": ["mumu_adapter"],
    }
    result = build_offline_solver_input(
        SolverInputRequest(
            operationKind="full_upgrade",
            target={
                "originAppVersion": catalog["originVersion"],
                "appVersion": catalog["targetVersion"],
            },
            catalog={"status": "ok", **catalog},
            confirmedUninstalls=["mumu_adapter"],
        ),
        data_root=data,
        repo_root=ROOT,
    )
    assert not result["readyToSolve"]
    assert result["uninstallConflicts"][0]["reason"] == "required_by_release"
    requirements = result["solverInput"]["requirements"]
    assert "auto-mas-baah-adapter>=0.1.0" in requirements
    assert "auto-mas-mumu-adapter>=0.1.3" in requirements
    assert all("maafw-adapter" not in req for req in requirements)


def test_default_sources_ignore_legacy_mirror(tmp_path):
    from app.plugin.runtime.solver_input import resolve_sources

    assert resolve_sources(None) == []
    custom = "https://example.org/simple/"
    assert resolve_sources([custom])[0]["simpleUrl"] == custom
    data, catalog = _build_fixture_data_root(tmp_path, app_version=HOST_APP_VERSION)
    result = build_offline_solver_input(
        SolverInputRequest(
            operationKind="existing_install_repair",
            catalog={**HOST_CATALOG, "originVersion": HOST_APP_VERSION},
            target={
                "appVersion": catalog["targetVersion"],
                "originAppVersion": catalog["targetVersion"],
            },
        ),
        data_root=data,
        repo_root=ROOT,
    )
    assert "sources" not in result["solverInput"]
    assert isinstance(result["installedPackages"], dict)
