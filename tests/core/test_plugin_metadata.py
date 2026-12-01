"""市场、安装包及源码发现统一读取 README 多语言声明。"""

import importlib.metadata
import json
import sys
from pathlib import Path
from shutil import copytree

import pytest
from packaging.requirements import Requirement
from pyproject_metadata import StandardMetadata

from app.plugin.runtime.discover import (
    _parse_installed_package,
    _parse_source_package,
)
from app.plugin.runtime.metadata import parse_to_plugin_meta, parse_to_plugin_record


@pytest.fixture
def plugin_metadata_source(tmp_path):
    """创建不允许导入执行的插件及其真实构建元数据，所有入口只读取声明。"""
    display = {
        "display_name_i18n": {"zh_CN": "示例专项", "en": "Demo Adapter"},
        "description_i18n": {"zh_CN": "示例适配插件", "en": "Demo script adapter"},
        "tags_i18n": {"zh_CN": ["专项适配"], "en": ["Adapter"]},
    }
    readme = (
        "<!-- auto-mas:i18n\n"
        + json.dumps(display, ensure_ascii=False)
        + "\n-->\n\n# Demo\n\nPlugin documentation.\n"
    )
    project = {
        "name": "auto-mas-demo",
        "version": "0.1.0",
        "description": "Demo script adapter",
        "readme": {"file": "README.md", "content-type": "text/markdown"},
        "keywords": ["auto-mas-plugin", "auto-mas-id:demo_adapter", "adapter"],
        "dependencies": ["auto-mas-core>=5.8,<5.9"],
        "authors": [{"name": "Demo Team"}],
        "license": "AGPL-3.0-or-later",
        "urls": {
            "Home page": "https://example.org/demo",
            "DOCUMENTATION": "https://example.org/docs",
            "Source Code": "https://example.org/source",
        },
    }
    (tmp_path / "README.md").write_text(readme, encoding="utf-8")
    source = tmp_path / "plugin"
    package = source / "src/demo_adapter"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(
        'raise RuntimeError("Metadata discovery must not execute plugin code")\n',
        encoding="utf-8",
    )
    (source / "README.md").write_text(readme, encoding="utf-8")
    import tomli_w

    (source / "pyproject.toml").write_text(
        tomli_w.dumps({"project": project}), encoding="utf-8"
    )
    return project, readme, display, source


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["pypi", "installed", "local"])
async def test_readme_i18n_matches_across_discovery_sources(
    plugin_metadata_source, tmp_path, origin
):
    """使用实际源码及发行版发现入口，保证尚未安装时也能显示相同的多语言信息。"""
    project, readme, display, source = plugin_metadata_source
    if origin == "pypi":
        item = parse_to_plugin_meta(
            {
                "info": {
                    "name": project["name"],
                    "version": project["version"],
                    "summary": project["description"],
                    "description": readme,
                    "keywords": ",".join(project["keywords"]),
                    "project_urls": project["urls"],
                    "requires_dist": project["dependencies"],
                    "author": "Demo Team",
                    "license_expression": project["license"],
                }
            }
        )
    elif origin == "local":
        item = await _parse_source_package(source)
    else:
        installed = tmp_path / "site"
        dist_info = installed / "auto_mas_demo-0.1.0.dist-info"
        dist_info.mkdir(parents=True)
        package = installed / "demo_adapter"
        package.mkdir()
        (package / "__init__.py").write_text(
            'raise RuntimeError("Do not import during discovery")\n', encoding="utf-8"
        )
        message = StandardMetadata.from_pyproject(
            {"project": project}, project_dir=source
        ).as_rfc822()
        (dist_info / "METADATA").write_text(message.as_string(), encoding="utf-8")
        (dist_info / "RECORD").write_text(
            "demo_adapter/__init__.py,,\n"
            "auto_mas_demo-0.1.0.dist-info/METADATA,,\n"
            "auto_mas_demo-0.1.0.dist-info/RECORD,,\n",
            encoding="utf-8",
        )
        dist = next(iter(importlib.metadata.distributions(path=[str(installed)])))
        item = await _parse_installed_package(dist)
    assert item is not None
    assert item.info.package_name == "auto-mas-demo"
    assert item.info.plugin_name == "demo_adapter"
    assert item.info.version == "0.1.0"
    assert item.info.homepage == "https://example.org/demo"
    assert item.info.docs_url == "https://example.org/docs"
    assert item.info.repository == "https://example.org/source"
    assert item.info.author == "Demo Team"
    assert item.info.license == "AGPL-3.0-or-later"
    assert [str(Requirement(value)) for value in item.info.requires_dist] == [
        "auto-mas-core<5.9,>=5.8"
    ]
    for field, expected in display.items():
        assert getattr(item.info, field) == expected


@pytest.mark.parametrize(
    "readme",
    [
        "# Plugin without listing translations",
        "<!-- auto-mas:i18n\n{invalid json}\n-->",
        '<!-- auto-mas:i18n\n{"display_name_i18n": {"en": "Demo"}}\n-->',
        '<!-- auto-mas:i18n\n{"display_name_i18n": [], '
        '"description_i18n": {"en": "Demo"}, "tags_i18n": {"en": ["Adapter"]}}\n-->',
    ],
)
def test_invalid_readme_is_excluded_from_market_without_hiding_installed_plugin(readme):
    """不完整或损坏的市场声明不能入目录，安装记录仍保留标准元数据与身份。"""
    metadata = {
        "name": "auto-mas-demo",
        "version": "0.1.0",
        "summary": "Demo script adapter",
        "description": readme,
        "keywords": ["auto-mas-plugin", "auto-mas-id:demo_adapter"],
    }
    assert parse_to_plugin_meta(metadata) is None
    record = parse_to_plugin_record(
        metadata, import_name="demo_adapter", source="installed"
    )
    assert record is not None
    assert record.info.display_name_i18n == {"en": "demo_adapter"}
    assert record.info.description_i18n == {"en": "Demo script adapter"}
    assert record.info.tags_i18n == {}


@pytest.mark.asyncio
async def test_read_issue_report_rules_without_importing_plugin(
    plugin_metadata_source, isolated_app_paths, monkeypatch
):
    """静态导出契约使用发现结果，适配器导入失败也能读取规则。"""
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.api.plugin import router
    from app.core.i18n import PluginResources
    from app.models.config import PluginRecord, PluginRegistryCollection
    from app.plugin.runtime import discover

    config = isolated_app_paths
    _, _, _, source = plugin_metadata_source
    project = config.plugins_path / "demo"
    copytree(source, project)
    rules = project / "src/demo_adapter/issue-report.json"
    rule = {"configType": "OfflineNewConfig", "archivePrefix": "demo"}
    document = {"version": 1, "reports": [rule]}
    rules.write_text(json.dumps(document), encoding="utf-8")
    registry = PluginRegistryCollection.build(
        [PluginRecord],
        name="test_issue_report_plugin_registry",
        file=config.config_path / "plugin_registry.yaml",
    )
    await registry.activate()
    monkeypatch.setattr(config, "plugin_registry", registry, raising=False)
    monkeypatch.setattr(PluginResources, "_package_roots", {})
    monkeypatch.setattr(PluginResources, "_plugin_sources", {})
    monkeypatch.setattr(PluginResources, "_snapshot", None)
    await discover.refresh(installed_path=config.plugins_path)

    app = FastAPI()
    app.include_router(router)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        endpoint = "/api/plugin/issue-report-rules"
        response = await client.get(endpoint)
        assert (
            await client.post(
                "/api/plugin/issue-report-bundles",
                json={"scriptId": "00000000-0000-0000-0000-000000000001"},
            )
        ).status_code == 403
        assert response.status_code == 200
        assert response.json() == {
            "OfflineNewConfig": {"pluginName": "demo_adapter", "rule": rule}
        }

        rules.write_text(
            '{"version": 1, "reports": [{"configType": "OfflineNewConfig", "limit": 1e999}]}',
            encoding="utf-8",
        )
        assert (await client.get(endpoint)).json() == {}
        rules.write_text(json.dumps(document), encoding="utf-8")

        record = registry.by_name("demo_adapter")
        assert record is not None
        record.info.config_types = {"script": "PreviouslyRegisteredConfig"}
        await record.commit()
        assert (await client.get(endpoint)).json() == {}

        rules.unlink()
        assert (await client.get(endpoint)).json() == {}
    async with AsyncClient(
        transport=ASGITransport(app=app, client=("198.51.100.2", 1234)),
        base_url="http://test",
    ) as remote:
        assert (await remote.get(endpoint)).status_code == 403
    assert "demo_adapter" not in sys.modules


@pytest.mark.parametrize(
    "identity",
    ["../outside", "..\\outside", "drive:name", "auto_mas_core", "AUTO_MAS_CORE"],
)
def test_unsafe_plugin_identity_is_rejected_in_metadata_and_catalog(identity):
    """发行元数据和目录都拒绝越界路径、Windows 路径及普通发行包冒充 core。"""
    from app.plugin.runtime.catalog_protocol import validate_entries
    from app.plugin.runtime.metadata import parse_to_plugin_record

    assert (
        parse_to_plugin_record(
            {
                "info": {
                    "name": "demo-package",
                    "version": "1",
                    "keywords": f"auto-mas-plugin, auto-mas-id:{identity}",
                }
            },
            import_name="demo",
            source="installed",
        )
        is None
    )
    entry = json.loads(
        (Path(__file__).parents[1] / "fixtures/plugin_catalog_v2.json").read_text(
            encoding="utf-8"
        )
    )["plugins"][0]
    entry["plugin_name"] = identity
    with pytest.raises(ValueError):
        validate_entries([entry])


def test_bundled_uv_uses_numeric_release_order(tmp_path, monkeypatch):
    """宿主从实际目录选择 0.10 而非字典序较大的 0.9，非版本目录不参与选择。"""
    from app.plugin.uv.ops import ensure

    monkeypatch.chdir(tmp_path)
    # ensure() 会回写查找结果，即使原环境无此键也需由夹具恢复。
    monkeypatch.setenv("AUTO_MAS_UV_EXE", "")
    name = "uv.exe" if sys.platform == "win32" else "uv"
    for version in ("0.9.0", "0.10.0", "temporary"):
        target = tmp_path / "runtime/tools/uv" / version / name
        target.parent.mkdir(parents=True)
        target.write_bytes(b"tool-fixture")
    assert ensure() == str(tmp_path / "runtime/tools/uv/0.10.0" / name)
