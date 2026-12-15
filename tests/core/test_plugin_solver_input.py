"""T06（#2441）在线后端与启动修复等价求解输入契约测试。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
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
from packaging.version import Version

from app.api.plugin import router as plugin_router
from app.core import Config
from app.models.config import PluginMeta, PluginRecord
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
    base: Path, *, sdk_version: str = "5.10.0b1"
) -> tuple[Path, dict[str, Any]]:
    """构造同时包含启用/停用发行插件、本地开发插件、已移除项、配置引用与站点元数据的目录。"""
    data_root = base / "data-root"
    config_dir = data_root / "config"
    plugins_site = data_root / "plugins" / "pypi" / "site-packages"
    data_dir = data_root / "data"
    history_dir = data_root / "history"
    for d in (config_dir, plugins_site, data_dir, history_dir):
        d.mkdir(parents=True, exist_ok=True)

    # 1) setting.yaml 指定首选镜像
    (config_dir / "setting.yaml").write_text(
        json.dumps(
            {"uv": {"preferred_mirror": "https://pypi.tuna.tsinghua.edu.cn/simple/"}}
        ),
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
        "targetVersion": "v5.10.0-beta.1",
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
    data_root, t02_catalog = _build_fixture_data_root(tmp_path, sdk_version=sdk_version)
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
            "appVersion": "v5.10.0-beta.1",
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

    class _FakeUv:
        preferred_mirror = "https://pypi.tuna.tsinghua.edu.cn/simple/"

    class _FakeSetting:
        uv = _FakeUv()

    monkeypatch.setattr(Config, "plugin_registry", fake_registry)
    monkeypatch.setattr(Config, "plugin_catalog", fake_catalog)
    monkeypatch.setattr(Config, "setting", _FakeSetting())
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
            "appVersion": "v5.10.0-beta.1",
            "sdkVersion": sdk_version,
            "pythonVersion": "3.12.13",
            "platform": "win32-x64",
            "sourceChannel": "release",
        },
        "sources": [
            {
                "key": "tsinghua",
                "simpleUrl": "https://pypi.tuna.tsinghua.edu.cn/simple/",
            },
            {"key": "aliyun", "simpleUrl": "https://mirrors.aliyun.com/pypi/simple/"},
            {"key": "ustc", "simpleUrl": "https://pypi.mirrors.ustc.edu.cn/simple/"},
            {"key": "pypi", "simpleUrl": "https://pypi.org/simple/"},
        ],
        "hostDependencies": si["hostDependencies"],
        "hostConstraints": si["hostConstraints"],
        "requirements": [
            "auto-mas-maa-adapter>=0.1.4",
            "auto-mas-maafw-adapter>=0.3.0",
            "auto-mas-mumu-adapter>=0.1.3",
            "auto-mas-src-adapter>=0.2.0",
            "auto-mas-whimbox-adapter>=0.4.0",
        ],
        "sdkPinnedPackages": [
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
    assert by_name["whimbox_adapter"]["displayName"] == "奇想盒"
    assert "dev_local_only" not in by_name
    assert "baah_adapter" not in by_name
    assert "gone_adapter" not in by_name


def test_staged_sdk_requires_project_declaration(tmp_path: Path):
    version_file = tmp_path / "plugins/auto_mas_core/src/auto_mas_core/_version.py"
    version_file.parent.mkdir(parents=True)
    version_file.write_text('__version__ = "5.10.0b2"\n', encoding="utf-8")

    with pytest.raises(SolverInputError) as missing:
        resolve_target_sdk(staged_source_root=tmp_path)
    assert missing.value.code == "CORE_METADATA_ERROR"

    project_file = version_file.parents[2] / "pyproject.toml"
    project_file.write_text(
        '[project]\ndynamic = ["version"]\n'
        "[tool.setuptools.dynamic]\n"
        'version = { attr = "auto_mas_core._version.__version__" }\n',
        encoding="utf-8",
    )
    assert resolve_target_sdk(staged_source_root=tmp_path).version == Version(
        "5.10.0b2"
    )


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

    # 正式发行区间 >=5.10.0,<6.0 匹配 5.10.0，但不匹配开发修订 5.10.1.dev1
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
        is False
    )


def test_cross_platform_host_constraints_from_repo_lock(tmp_path: Path):
    """AC1：按目标平台而非当前运行 OS 评估宿主 pyproject.toml 与 uv.lock 约束。"""
    data_root = tmp_path / "empty-data"
    (data_root / "config").mkdir(parents=True)

    win_res = build_offline_solver_input(
        SolverInputRequest(
            target={"pythonVersion": "3.12.13", "platform": "win32-x64"},
        ),
        data_root=data_root,
        repo_root=ROOT,
    )
    linux_res = build_offline_solver_input(
        SolverInputRequest(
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
        "targetVersion": "v5.10.0-beta.1",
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
    # 改选后继续保留 SDK、补装（maa_adapter>=0.1.4）、其余保留插件与全部撤包约束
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
    data_root, t02_catalog = _build_fixture_data_root(tmp_path)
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
            "requires_dist": ["auto-mas-core==5.10.0b1"],
            "code_drift": "normal",
        }
    }
    reg_path.write_text(json.dumps(reg), encoding="utf-8")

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
        target={"appVersion": "v5.10.0-beta.1", "originAppVersion": "v5.9.0", "pythonVersion": "3.12.13", "platform": "win32-x64"},
        catalog=catalog,
        excludedVersions={"auto-mas-mumu-adapter": ["0.1.3"]},
    ),
    data_root=data_root,
    repo_root=repo_root,
)
out2 = build_offline_solver_input(
    SolverInputRequest(
        operationKind="existing_install_repair",
        target={"appVersion": "v5.10.0-beta.1", "originAppVersion": "v5.9.0", "pythonVersion": "3.12.13", "platform": "win32-x64"},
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


def test_corrupt_registry_or_setting_fails_closed_without_mutation(tmp_path: Path):
    """损坏的注册表或设置文件必须失败关闭，不回退默认值且不改动原文件。"""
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
            json={},
        )
        assert cross_origin.status_code == 403

        uninstall_core = await client.post(
            "/api/plugin/solver-input",
            json={"confirmedUninstalls": ["auto_mas_core"]},
        )
        assert uninstall_core.status_code == 422
        assert uninstall_core.json()["detail"]["code"] == "CANNOT_UNINSTALL_CORE"


@pytest.mark.parametrize(
    ("layout", "sdk_declaration"),
    [("loose", "static"), ("packed", "dynamic"), ("detached", "static")],
)
def test_runtime_staged_commit_uses_pinned_objects_without_system_git(
    tmp_path: Path, layout: str, sdk_declaration: str
):
    """安装包的独立暂存即使已经 pack，也能读同一提交的 SDK、版本与宿主锁。"""
    repo = tmp_path / "candidate" / "repo"
    repo.mkdir(parents=True)
    git = shutil.which("git")
    assert git is not None

    def run_git(*args: str) -> str:
        return subprocess.check_output(
            [git, "-C", str(repo), *args], text=True, stderr=subprocess.DEVNULL
        ).strip()

    run_git("init", "-b", "staged")
    sdk_file = "plugins/auto_mas_core/src/auto_mas_core/_version.py"
    sdk_project = "plugins/auto_mas_core/pyproject.toml"
    expected_sdk = str(resolve_target_sdk(repo_root=ROOT).version)
    files = [
        ".python-version",
        "pyproject.toml",
        "uv.lock",
        "res/version.json",
        "res/version-plugins.json",
    ]
    for name in files:
        destination = repo / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, destination)
    sdk_path = repo / sdk_file
    sdk_path.parent.mkdir(parents=True)
    fallback_sdk = "98.0.0" if sdk_declaration == "static" else expected_sdk
    sdk_path.write_text(f'__version__ = "{fallback_sdk}"\n', encoding="utf-8")
    files.append(sdk_file)
    version_field = (
        f'version = "{expected_sdk}"'
        if sdk_declaration == "static"
        else (
            'dynamic = ["version"]\n[tool.setuptools.dynamic]\n'
            'version = {attr = "auto_mas_core._version.__version__"}'
        )
    )
    (repo / sdk_project).write_text(f"[project]\n{version_field}\n", encoding="utf-8")
    files.append(sdk_project)
    run_git("add", "--", *files)
    run_git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-m",
        "pinned metadata",
    )
    commit = run_git("rev-parse", "HEAD")
    if layout == "packed":
        run_git("gc", "--prune=now")
        assert list((repo / ".git" / "objects" / "pack").glob("*.pack"))
        assert not (repo / ".git" / "refs" / "heads" / "staged").exists()
    elif layout == "detached":
        run_git("checkout", "--detach", commit)

    # 提交后的工作区改写也不得影响 T06 读取的静态输入。
    sdk_path.write_text('__version__ = "99.0.0"\n', encoding="utf-8")
    (repo / sdk_project).write_text('[project]\nversion = "99.0.0"\n', encoding="utf-8")
    (repo / ".python-version").write_text("99.0.0", encoding="utf-8")
    (repo / "uv.lock").write_text("invalid", encoding="utf-8")
    no_git = tmp_path / "empty-path"
    no_git.mkdir()
    assert shutil.which("git", path=str(no_git)) is None
    cli = [
        sys.executable,
        "-B",
        "-m",
        "app.plugin.solver_input",
        "--repo-root",
        str(ROOT),
        "--data-root",
        str(tmp_path / "data"),
        "--staged-source",
        str(repo),
        "--request",
        "-",
    ]
    request = {
        "operationKind": "same_sdk_hot_update",
        "target": {"targetSourceCommit": commit, "platform": "win32-x64"},
    }

    def invoke() -> tuple[int, dict[str, Any]]:
        proc = subprocess.run(
            cli,
            cwd=ROOT,
            env={**os.environ, "PATH": str(no_git), "PYTHONUTF8": "1"},
            input=json.dumps(request),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.stdout, proc.stderr
        return proc.returncode, json.loads(proc.stdout)

    status, result = invoke()
    assert status == 0, result
    assert result["readyToSolve"] is True
    target = result["solverInput"]["target"]
    assert target["targetSourceCommit"] == commit
    assert target["sdkVersion"] == expected_sdk
    assert target["pythonVersion"] == (ROOT / ".python-version").read_text().strip()
    assert result["solverInput"]["hostConstraints"]

    request["target"]["targetSourceCommit"] = "b" * 40
    status, result = invoke()
    assert status == 1
    assert result["code"] == "STAGED_SOURCE_MISMATCH"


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

    with pytest.raises(SolverInputError) as wrong_checkout:
        build_offline_solver_input(
            request, data_root=data_root, repo_root=ROOT, staged_source_root=ROOT
        )
    assert wrong_checkout.value.code == "STAGED_SOURCE_MISMATCH"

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
    data_root, catalog = _build_fixture_data_root(tmp_path)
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
            SolverInputRequest(confirmedUninstalls=["maa_adapter"]),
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
        SolverInputRequest(hostDependencies=[], hostConstraints=[]),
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
    tag = json.loads((ROOT / "res" / "version.json").read_text(encoding="utf-8"))[
        "version"
    ]
    equivalent_tag = "v0" + tag[1:]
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
