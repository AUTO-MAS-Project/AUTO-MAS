"""市场刷新使用官方元数据，网络故障不能覆盖已有目录。"""

import json
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zipfile import ZipFile

import httpx
import pytest
import pytest_asyncio

from app.config import ConfigCollection, config_manager
from app.models.config import (
    GlobalConfig,
    PluginMeta,
    PluginRecord,
    PluginRegistryCollection,
)
from app.plugin.runtime import market
from app.plugin.runtime.catalog_protocol import content_revision

CATALOG_ICON = (
    "/api/v1/files/auto-mas/plugin-icons/auto-mas-maa-adapter/cover?version_no=1"
)


def published_catalog(*, empty=False):
    """加载与独立生成仓库共用的旧日期线协议样例，确保目录不会因长期未变而失效。"""
    return json.loads(
        (
            Path(__file__).parents[1]
            / "fixtures"
            / ("plugin_catalog_empty_v2.json" if empty else "plugin_catalog_v2.json")
        ).read_text(encoding="utf-8")
    )


@pytest.mark.asyncio
async def test_same_version_additions_survive_conditional_refresh(catalog, monkeypatch):
    """新增字段参与条目摘要并可复用 304 缓存；配置只接收已知的目录数据。"""
    monkeypatch.setenv("AUTO_MAS_PLUGIN_INDEX_URL", "https://catalog.test/plugins.json")
    document = published_catalog()
    document["generated_by"] = "plugin-index"
    entry = document["plugins"][0]
    note = {"version": entry["version"], "body": "Preview update"}
    entry.update(
        icon_png=CATALOG_ICON,
        publisher_organization="auto-mas",
        license="GNU AFFERO GENERAL PUBLIC LICENSE\nVersion 3",
        install={"label": "Install"},
        changelog=[{**note, "highlights": ["Preview"]}],
    )
    document["revision"] = content_revision(document["plugins"])
    requests = []

    def handler(request):
        assert request.url.host == "catalog.test"
        etag = request.headers.get("If-None-Match")
        requests.append(etag)
        if etag == '"catalog"':
            return httpx.Response(304)
        return httpx.Response(200, json=document, headers={"ETag": '"catalog"'})

    serve(monkeypatch, handler)
    await market.refresh()
    (uid,) = catalog.keys()
    await market.refresh()
    assert list(catalog.keys()) == [uid]
    assert requests == [None, '"catalog"']
    info = catalog[uid].info
    assert info.icon_png == CATALOG_ICON
    assert info.publisher_organization is None
    assert info.install is None
    assert info.license == ""
    assert [value.model_dump() for value in info.changelog] == [note]


@pytest.mark.asyncio
async def test_official_v2_ownership_survives_only_built_in_fallback(
    catalog, monkeypatch
):
    """内置目录或已验证的同包缓存可以提供官方归属，自定义源只提供头像。"""
    monkeypatch.delenv("AUTO_MAS_PLUGIN_INDEX_URL")
    document = published_catalog()
    entry = document["plugins"][0]
    entry.update(publisher_organization="auto-mas", icon_png=CATALOG_ICON)
    document["revision"] = content_revision(document["plugins"])
    custom_url = "https://custom.test/plugins.json"
    mirror_url = market._CATALOG_URL.replace(
        "data.auto-mas.top", "data2.auto-mas.top", 1
    )
    redirect_url = mirror_url
    offline = False
    package = project(version=entry["version"])

    def handler(request):
        url = str(request.url)
        if url == market._CATALOG_URL and redirect_url:
            return httpx.Response(307, headers={"Location": redirect_url})
        if url in {market._CATALOG_URL, mirror_url, custom_url}:
            return (
                httpx.Response(503) if offline else httpx.Response(200, json=document)
            )
        if request.url.path.endswith("/simple/"):
            return httpx.Response(
                200, text='<a href="auto-mas-demo/">auto-mas-demo</a>'
            )
        return httpx.Response(200, json=package)

    serve(monkeypatch, handler)
    await market.refresh()
    (uid,) = catalog.keys()
    assert catalog[uid].info.publisher_organization == "auto-mas"
    assert catalog[uid].info.icon_png == CATALOG_ICON

    # 显式指定内置 URL 同样属于自定义源，不能污染官方目录的条件请求缓存。
    for override in (custom_url, market._CATALOG_URL):
        monkeypatch.setenv("AUTO_MAS_PLUGIN_INDEX_URL", override)
        redirect_url = custom_url
        entry["publisher_organization"] = "custom-org"
        document["revision"] = content_revision(document["plugins"])
        await market.refresh()
        assert catalog[uid].info.publisher_organization is None
        assert catalog[uid].info.icon_png == CATALOG_ICON

    monkeypatch.delenv("AUTO_MAS_PLUGIN_INDEX_URL")
    redirect_url = None
    offline = True
    await market.refresh()
    assert catalog[uid].info.publisher_organization == "auto-mas"
    assert catalog[uid].info.icon_png is None
    package["info"]["keywords"] = "auto-mas-plugin,auto-mas-id:renamed"
    await market.refresh()
    assert next(iter(catalog.values())).info.publisher_organization is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "location",
    [
        "https://catalog.test/plugins.json",
        "http://data2.auto-mas.top/plugins.json",
    ],
)
async def test_official_v2_rejects_untrusted_redirects(catalog, monkeypatch, location):
    """不跟随外部跳转，改由发行源刷新。"""
    monkeypatch.delenv("AUTO_MAS_PLUGIN_INDEX_URL")

    def handler(request):
        if str(request.url) == market._CATALOG_URL:
            return httpx.Response(307, headers={"Location": location})
        assert request.url.host == "pypi.org"
        if request.url.path.endswith("/simple/"):
            return httpx.Response(
                200, text='<a href="auto-mas-demo/">auto-mas-demo</a>'
            )
        return httpx.Response(200, json=project())

    serve(monkeypatch, handler)
    await market.refresh()
    (entry,) = catalog.values()
    assert entry.info.publisher_organization is None


@pytest.mark.asyncio
async def test_refresh_preserves_install_target_when_catalog_changes(
    catalog, monkeypatch
):
    """新插件和文案变更不会使等待重启的安装丢失入口，版本变更仍使用新入口。"""
    monkeypatch.setenv("AUTO_MAS_PLUGIN_INDEX_URL", "https://catalog.test/plugins.json")
    document = published_catalog()
    serve(monkeypatch, lambda _: httpx.Response(200, json=document))

    await market.refresh()
    (pending_uid,) = catalog.keys()

    entry = document["plugins"][0]
    entry["display_name_i18n"]["en"] = "Updated Demo Adapter"
    new_entry = deepcopy(entry)
    new_entry.update(package_name="auto-mas-another", plugin_name="another_adapter")
    document["plugins"] = [new_entry, entry]
    document["revision"] = content_revision(document["plugins"])
    await market.refresh()

    assert [meta.info.package_name for meta in catalog.values()] == [
        "auto-mas-another",
        "auto-mas-demo",
    ]
    assert catalog[pending_uid].info.display_name_i18n["en"] == "Updated Demo Adapter"

    entry["version"] = "0.2.0"
    document["revision"] = content_revision(document["plugins"])
    await market.refresh()

    assert pending_uid not in catalog
    assert [
        meta.info.version
        for meta in catalog.values()
        if meta.info.plugin_name == "demo_adapter"
    ] == ["0.2.0"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["network", "revision", "identity", "cache"])
async def test_invalid_data_station_catalog_uses_existing_fallback(
    catalog, monkeypatch, failure
):
    """网络、协议、摘要、身份或无缓存 304 失败时进入现有 PyPI 检索，不发布损坏目录。"""
    monkeypatch.setenv("AUTO_MAS_PLUGIN_INDEX_URL", "https://catalog.test/plugins.json")
    document = deepcopy(published_catalog())
    if failure == "revision":
        # 保留原摘要，只改动旧宿主不认识的字段。
        document["plugins"][0]["future_field"] = "changed"
    elif failure == "identity":
        document["plugins"].append(deepcopy(document["plugins"][0]))
    hosts = []

    def handler(request):
        """隔离两类 HTTP 源，完整执行回退枚举、元数据解析及配置提交。"""
        hosts.append(request.url.host)
        if request.url.host == "catalog.test":
            if failure == "network":
                raise httpx.ConnectError("offline", request=request)
            return (
                httpx.Response(304)
                if failure == "cache"
                else httpx.Response(200, json=document)
            )
        if request.url.path.endswith("/simple/"):
            return httpx.Response(
                200, text='<a href="auto-mas-demo/">auto-mas-demo</a>'
            )
        return httpx.Response(200, json=project())

    serve(monkeypatch, handler)
    await market.refresh()
    assert hosts[0] == "catalog.test"
    assert "pypi.org" in hosts
    assert [item.info.version for item in catalog.values()] == ["0.1.1"]


@pytest.mark.asyncio
async def test_both_directory_sources_failing_preserves_catalog(catalog, monkeypatch):
    """数据站及发行源均失败时，真实目录与持久化文件保持原样并报告失败。"""
    monkeypatch.setenv("AUTO_MAS_PLUGIN_INDEX_URL", "https://catalog.test/plugins.json")
    draft = market.parse_to_plugin_meta(project())
    assert draft is not None
    catalog.add(PluginMeta, payload={"info": draft.info.model_dump()})
    await catalog.commit()
    await config_manager.flush()
    previous = catalog.model_dump()
    path = market.Config.config_path / "catalog.yaml"
    saved = path.read_bytes()

    def handler(request):
        """在两类源的真实 HTTP 边界注入故障，保留原刷新与事务逻辑。"""
        raise httpx.ConnectError("offline", request=request)

    serve(monkeypatch, handler)
    with pytest.raises(RuntimeError):
        await market.refresh()
    await config_manager.flush()
    assert catalog.model_dump() == previous
    assert path.read_bytes() == saved


def project(name="auto-mas-demo", version="0.1.1"):
    """按 PyPI JSON 契约构造带完整市场声明的发行包。"""
    display = {
        "display_name_i18n": {"en": "Demo Adapter", "zh_CN": "示例专项"},
        "description_i18n": {"en": "Demo script adapter"},
        "tags_i18n": {"en": ["Adapter"]},
    }
    return {
        "info": {
            "name": name,
            "version": version,
            "summary": "Demo script adapter",
            "description": "<!-- auto-mas:i18n\n"
            + json.dumps(display, ensure_ascii=False)
            + "\n-->",
            "keywords": "auto-mas-plugin,auto-mas-id:demo_adapter",
            "project_urls": {
                "Documentation": "https://example.org/docs",
                "Homepage": "https://example.org/demo",
                "Repository": "https://example.org/source",
            },
            "author": "Demo Team",
            "license_expression": "AGPL-3.0-or-later",
            "requires_dist": ["auto-mas-core>=5.8,<5.9"],
        }
    }


@pytest_asyncio.fixture
async def catalog(isolated_app_paths, monkeypatch):
    """激活真实配置集合并隔离网络，避免刷新测试读写用户目录。"""
    config = isolated_app_paths
    monkeypatch.setenv("AUTO_MAS_PLUGIN_INDEX_URL", "")
    monkeypatch.setattr(market, "_unreachable_until", {})
    # 推进模拟传输结果，不等失败重试的退避计时；保留真实并发请求与解析。
    monkeypatch.setattr(
        market,
        "asyncio",
        SimpleNamespace(
            Semaphore=market.asyncio.Semaphore,
            gather=market.asyncio.gather,
            sleep=AsyncMock(),
        ),
    )
    col = ConfigCollection[PluginMeta].build(
        [PluginMeta], file=config.config_path / "catalog.yaml"
    )
    registry = PluginRegistryCollection.build()
    setting = GlobalConfig.build()
    await col.activate()
    await registry.activate()
    registry.add(
        PluginRecord,
        payload={
            "info": {
                "plugin_name": "auto_mas_core",
                "package_name": "auto-mas-core",
                "is_core": True,
            }
        },
    )
    await registry.commit()
    monkeypatch.setattr(config, "plugin_catalog", col)
    monkeypatch.setattr(config, "plugin_registry", registry)
    monkeypatch.setattr(config, "setting", setting)
    return col


def serve(monkeypatch, handler):
    """只替换 HTTP 传输，保留刷新、解析、配置提交与持久化的真实实现。"""
    client_class = httpx.AsyncClient
    sync_client_class = httpx.Client

    def mock_client(cls, **kwargs):
        # 真实代理会注册独立传输并绕过 MockTransport。保留业务层代理选择，隔离网络出口。
        kwargs.pop("proxy", None)
        return cls(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(
        market.httpx, "AsyncClient", lambda **kw: mock_client(client_class, **kw)
    )
    monkeypatch.setattr(
        market.httpx, "Client", lambda **kw: mock_client(sync_client_class, **kw)
    )


@pytest.mark.asyncio
async def test_refresh_discovers_pypi_plugin_independently_of_install_mirror(
    catalog, monkeypatch
):
    """插件管理器刷新时跳过中继，镜像没有新包时仍能发现官方发布的插件。"""
    from app.core import Plugin

    monkeypatch.setenv(
        "AUTO_MAS_MIRROR_PACKAGE_INDEX",
        "http://127.0.0.1:40001/simple/;https://mirror.test/simple/;https://pypi.org/simple/",
    )
    requests = []

    def handler(request):
        requests.append(str(request.url))
        if request.url.host != "pypi.org":
            return httpx.Response(200, text="<html></html>")
        if request.url.path == "/simple/":
            return httpx.Response(
                200, text='<a href="/simple/auto-mas-demo/">auto-mas-demo</a>'
            )
        return httpx.Response(200, json=project())

    serve(monkeypatch, handler)
    await Plugin.refresh_market()
    assert [
        (item.info.package_name, item.info.version) for item in catalog.values()
    ] == [("auto-mas-demo", "0.1.1")]
    assert requests == [
        "https://mirror.test/simple/",
        "https://pypi.org/simple/",
        "https://pypi.org/pypi/auto-mas-demo/json",
    ]


@pytest.mark.asyncio
async def test_refresh_recovers_from_transient_protocol_failure(catalog, monkeypatch):
    """短暂协议中断后在同次刷新内恢复，真实 404 包不会阻止有效插件入库。"""
    failed = set()

    def handler(request):
        if request.url.path not in failed:
            failed.add(request.url.path)
            raise httpx.RemoteProtocolError("response interrupted", request=request)
        if request.url.path == "/simple/":
            return httpx.Response(
                200,
                text='<a href="auto-mas-demo/">auto-mas-demo</a>\n'
                '<a href="auto-mas-removed/">auto-mas-removed</a>',
            )
        if "auto-mas-removed" in request.url.path:
            return httpx.Response(404)
        return httpx.Response(200, json=project())

    serve(monkeypatch, handler)
    await market.refresh()
    assert [item.info.package_name for item in catalog.values()] == ["auto-mas-demo"]


@pytest.mark.asyncio
@pytest.mark.parametrize("format", ["range", "whole"])
async def test_refresh_reads_mirror_metadata_when_pypi_is_unreachable(
    catalog, monkeypatch, format
):
    """官方来源不可用时读取单个镜像的完整元数据，不执行候选代码。"""
    info = project()["info"]
    metadata = (
        "Metadata-Version: 2.3\nName: auto-mas-demo\nVersion: 0.1.1\n"
        f"Summary: {info['summary']}\nKeywords: {info['keywords']}\n"
        "Project-URL: Documentation, https://example.org/docs\n"
        "Project-URL: Homepage, https://example.org/demo\n"
        "Project-URL: Repository, https://example.org/source\n"
        "Author: Demo Team\nLicense-Expression: AGPL-3.0-or-later\n"
        "Requires-Dist: auto-mas-core>=5.8,<5.9\n\n" + info["description"]
    ).encode()
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("auto_mas_demo-0.1.1.dist-info/METADATA", metadata)
        archive.writestr(
            "demo_adapter/__init__.py", 'raise RuntimeError("Do not import")'
        )
        archive.writestr("demo_adapter/data.bin", b"x" * 100_000)
    wheel = buffer.getvalue()
    transferred = 0
    hosts = []

    def handler(request):
        nonlocal transferred
        hosts.append(request.url.host)
        assert request.extensions["timeout"]["connect"] == 5
        assert request.extensions["timeout"]["read"] == 15
        if request.url.host == "pypi.org":
            raise httpx.ConnectError("TLS connection interrupted", request=request)
        if request.url.path.endswith("/simple/"):
            return httpx.Response(
                200,
                text='<a href="auto-mas-demo/">auto-mas-demo</a>\n'
                '<a href="auto-mas-unidentified/">auto-mas-unidentified</a>',
            )
        if request.url.path.endswith("/auto-mas-unidentified/"):
            return httpx.Response(404)
        if request.url.path.endswith("/auto-mas-demo/"):
            return httpx.Response(
                200,
                text='<a href="../../files/auto_mas_demo-0.1.1-py3-none-any.whl">wheel</a>'
                '<a href="../../files/auto_mas_demo-0.2.0-py3-none-any.whl" data-yanked="bad release">wheel</a>',
            )
        assert request.url.path.endswith("auto_mas_demo-0.1.1-py3-none-any.whl")
        if format == "whole":
            return httpx.Response(200, content=wheel)
        interval = request.headers["Range"].removeprefix("bytes=")
        first, last = interval.split("-")
        start = int(first) if first else max(0, len(wheel) - int(last))
        end = min(int(last) if first else len(wheel) - 1, len(wheel) - 1)
        content = wheel[start : end + 1]
        transferred += len(content)
        return httpx.Response(
            206,
            content=content,
            headers={"Content-Range": f"bytes {start}-{end}/{len(wheel)}"},
        )

    serve(monkeypatch, handler)
    await market.refresh()
    assert [
        (item.info.package_name, item.info.version) for item in catalog.values()
    ] == [("auto-mas-demo", "0.1.1")]
    assert hosts[:2] == ["pypi.org", "mirrors.aliyun.com"]
    if format == "range":
        assert transferred < len(wheel)
    assert next(iter(catalog.values())).info.display_name_i18n["zh_CN"] == "示例专项"
    saved = next(iter(catalog.values())).info
    assert saved.docs_url == "https://example.org/docs"
    assert saved.homepage == "https://example.org/demo"
    assert saved.repository == "https://example.org/source"
    assert saved.author == "Demo Team"
    assert saved.license == "AGPL-3.0-or-later"
    assert saved.requires_dist == ["auto-mas-core>=5.8,<5.9"]
    hosts.clear()
    await market.refresh()
    assert set(hosts) == {"mirrors.aliyun.com"}


@pytest.mark.asyncio
async def test_market_uses_known_package_json_when_root_index_is_unavailable(
    catalog, monkeypatch
):
    """能连上官方站点但总索引被禁用时，已知包仍可通过单包接口刷新。"""
    monkeypatch.setenv("AUTO_MAS_MIRROR_PACKAGE_INDEX", "HTTPS://PYPI.ORG/simple/")
    monkeypatch.setenv("AUTO_MAS_PLUGIN_EXTRA_PACKAGES", "auto-mas-demo")

    def handler(request):
        if request.url.path == "/simple/":
            return httpx.Response(403)
        assert request.url.path == "/pypi/auto-mas-demo/json"
        return httpx.Response(200, json=project())

    serve(monkeypatch, handler)
    await market.refresh()
    assert [item.info.package_name for item in catalog.values()] == ["auto-mas-demo"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", [httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout]
)
async def test_market_skips_unreachable_host_for_seeds_and_retries_after_cooldown(
    catalog, monkeypatch, failure
):
    """连接失败或读取超时直接切源，单包补查和全量刷新按同一代理的退避顺序请求。"""
    from time import monotonic

    now = monotonic()
    monkeypatch.setattr(market, "monotonic", lambda: now)
    monkeypatch.setenv(
        "AUTO_MAS_MIRROR_PACKAGE_INDEX",
        "https://pypi.org/simple/;https://mirror.test/simple/",
    )
    monkeypatch.setenv("AUTO_MAS_PLUGIN_EXTRA_PACKAGES", "auto-mas-demo")
    requests = []

    def handler(request):
        if request.url.host == "catalog.test":
            return httpx.Response(200, json=published_catalog(empty=True))
        requests.append(str(request.url))
        if request.url.host == "pypi.org":
            raise failure("offline", request=request)
        if request.url.path == "/simple/":
            return httpx.Response(
                200, text='<a href="auto-mas-demo/">auto-mas-demo</a>'
            )
        return httpx.Response(404)

    serve(monkeypatch, handler)
    await market.refresh()
    assert [url for url in requests if "pypi.org" in url] == [
        "https://pypi.org/simple/"
    ]
    requests.clear()
    await market.refresh()
    assert requests[0] == "https://mirror.test/simple/"
    monkeypatch.setenv("AUTO_MAS_PLUGIN_INDEX_URL", "https://catalog.test/plugins.json")
    requests.clear()
    await market.refresh()
    assert requests[0] == "https://mirror.test/simple/auto-mas-demo/"

    proxy = httpx.Proxy("http://127.0.0.1:12345")
    monkeypatch.setattr(type(market.Config), "proxy", property(lambda _: proxy))
    requests.clear()
    await market.refresh()
    assert requests[0] == "https://pypi.org/pypi/auto-mas-demo/json"

    monkeypatch.setenv("AUTO_MAS_PLUGIN_INDEX_URL", "")
    requests.clear()
    await market.refresh()
    assert requests[0] == "https://mirror.test/simple/"
    now += 120
    requests.clear()
    await market.refresh()
    assert requests[0] == "https://pypi.org/simple/"


@pytest.mark.asyncio
async def test_incomplete_mirror_is_discarded_before_next_source(catalog, monkeypatch):
    """第一镜像仅返回部分结果时，最终目录只使用第二镜像的完整结果。"""
    monkeypatch.setenv(
        "AUTO_MAS_MIRROR_PACKAGE_INDEX",
        "https://first.test/simple/;https://second.test/simple/",
    )
    requests = []

    def handler(request):
        """第一镜像只能完整读取一个包，第二镜像提供自洽的两个包。"""
        requests.append(str(request.url))
        if request.url.host == "pypi.org":
            return httpx.Response(503)
        if request.url.path == "/simple/":
            return httpx.Response(
                200,
                text='<a href="auto-mas-demo/">auto-mas-demo</a><a href="auto-mas-other/">auto-mas-other</a>',
            )
        name = "auto-mas-other" if "other" in request.url.path else "auto-mas-demo"
        if name == "auto-mas-other" and request.url.host == "first.test":
            return httpx.Response(503)
        version = (
            "2.0.0"
            if request.url.host == "first.test"
            else "0.2.0"
            if name == "auto-mas-other"
            else "0.1.1"
        )
        if request.url.path.endswith("/"):
            filename = f"{name.replace('-', '_')}-{version}-py3-none-any.whl"
            return httpx.Response(
                200,
                text=f'<a href="/files/{filename}" data-core-metadata="true">wheel</a>',
            )
        assert request.url.path.endswith(".metadata")
        info = project(name, version)["info"]
        identity = name.removeprefix("auto-mas-") + "_adapter"
        metadata = (
            f"Metadata-Version: 2.3\nName: {name}\nVersion: {version}\n"
            f"Keywords: auto-mas-plugin,auto-mas-id:{identity}\n"
            "Requires-Dist: auto-mas-core>=5.8,<5.9\n\n" + info["description"]
        )
        return httpx.Response(200, text=metadata)

    serve(monkeypatch, handler)
    await market.refresh()
    assert {item.info.package_name: item.info.version for item in catalog.values()} == {
        "auto-mas-demo": "0.1.1",
        "auto-mas-other": "0.2.0",
    }
    assert any("first.test" in url for url in requests)
    assert any("second.test" in url for url in requests)


@pytest.mark.asyncio
async def test_changelog_range_and_fallback_on_same_install_target(
    catalog, monkeypatch
):
    """已装版本使用 PEP 440 筛选跨版说明，发行源回退清空同一条目内的数据站日志。"""
    monkeypatch.setenv("AUTO_MAS_PLUGIN_INDEX_URL", "https://catalog.test/plugins.json")
    document = published_catalog()
    entry = document["plugins"][0]
    entry["version"] = "1.10"
    entry["changelog"] = [
        {"version": version, "body": f"Notes {version}"}
        for version in ("1.10", "1.3", "1.2")
    ]
    document["revision"] = content_revision(document["plugins"])
    registry = market.Config.plugin_registry
    registry.add(
        PluginRecord,
        payload={
            "info": {
                "plugin_name": entry["plugin_name"],
                "package_name": entry["package_name"],
                "source": "installed",
                "version": "1.2.0",
            }
        },
    )
    await registry.commit()
    online = True

    def handler(request):
        if request.url.host == "catalog.test":
            return httpx.Response(200, json=document) if online else httpx.Response(503)
        if request.url.path == "/simple/":
            return httpx.Response(
                200, text='<a href="/simple/auto-mas-demo/">auto-mas-demo</a>'
            )
        return httpx.Response(200, json=project(version="1.10"))

    serve(monkeypatch, handler)
    await market.refresh()
    (uid,) = catalog.keys()
    from app.api.plugin import PluginCatalogGetIn, get_plugin_catalog

    result = await get_plugin_catalog(PluginCatalogGetIn(metaId=str(uid)))
    assert result.code == 200
    info = result.data[str(uid)].model_dump()["info"]
    assert info["changelog_versions"] == {
        "installed": "1.2",
        "target": "1.10",
        "updates": ["1.10", "1.3"],
    }
    assert info["changelog"] == entry["changelog"]

    online = False
    await market.refresh()
    result = await get_plugin_catalog(PluginCatalogGetIn(metaId=str(uid)))
    assert result.data[str(uid)].model_dump()["info"]["changelog"] == []
