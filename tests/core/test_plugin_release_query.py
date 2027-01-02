"""发行预置表、升级起点和已确认撤回版本的跨进程契约。"""

import asyncio
import json
import runpy
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from packaging.version import Version

from app.plugin.package_indexes import DEFAULT_MIRRORS
from app.plugin.release_query import main as release_query
from app.plugin.runtime.version_plugins import MANIFEST, query_version_plugins
from app.plugin.runtime.yank_query import query_package_yanks, query_yanks

ROOT = Path(__file__).resolve().parents[2]


def test_release_and_resume_across_versions(tmp_path):
    release = runpy.run_path(str(ROOT / "scripts/changelog.py"))["release_plugin_table"]
    target = "v5.10.0-beta.10"
    manifest = tmp_path / "version-plugins.json"
    # 固定两次迁移的输入，实际发版后仓库的 pending 会清空。
    table = json.loads(MANIFEST.read_bytes())
    table.update(
        targetVersion="v5.10.0-beta.1",
        migrations={"v5.10.0-beta.1": ["maa_adapter"]},
        pending=["maafw_project_update", "maafw_adapter", "m9a_adapter", "mss_adapter"],
    )
    manifest.write_text(json.dumps(table), encoding="utf-8")
    manifest.write_text(release(manifest, "v5.10.0-beta.2"), encoding="utf-8")
    manifest.write_text(release(manifest, target), encoding="utf-8")

    def query(*args, expected_code=0):
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "app.plugin.release_query",
                "catalog",
                "--target",
                target,
                "--manifest",
                str(manifest),
                *args,
            ],
            cwd=ROOT,
            check=False,
            text=True,
            capture_output=True,
        )
        assert proc.returncode == expected_code, proc.stderr
        return json.loads(proc.stdout)

    plan = query("--origin", "v5.9.0")
    assert plan["originVersion"] == "v5.9.0"
    assert plan["targetVersion"] == target
    assert list(plan["migrations"]) == ["v5.10.0-beta.1", "v5.10.0-beta.2"]
    assert "maa_adapter" in plan["migrations"]["v5.10.0-beta.1"]
    assert {
        "maafw_adapter",
        "maafw_project_update",
        "m9a_adapter",
        "mss_adapter",
    } <= set(plan["migrations"]["v5.10.0-beta.2"])
    assert "maa_adapter" not in plan["migrations"]["v5.10.0-beta.2"]
    assert {p["pluginName"] for p in plan["presets"]} == {
        "mumu_adapter",
        "ldplayer_adapter",
        "general_emulator_adapter",
        "win_process_adapter",
    }
    assert list(query("--origin", "v5.10.0-beta.1")["migrations"]) == ["v5.10.0-beta.2"]
    fresh = query()
    assert fresh["migrations"] == {}
    assert fresh["presets"] == plan["presets"]

    published = manifest.read_bytes()
    manifest.unlink()
    missing = query("--origin", plan["originVersion"], expected_code=1)
    assert missing == {
        "status": "missing",
        "reason": "not_found",
        "attempts": [{"source": "local", "reason": "not_found"}],
        "originVersion": "v5.9.0",
        "targetVersion": target,
    }
    manifest.write_bytes(published)
    assert query("--origin", missing["originVersion"]) == plan


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "reason"),
    [(404, "not_found"), (206, "http_error"), (503, "http_error")],
)
async def test_yank_http_failure_contract(code, reason):
    calls = []

    def serve(request):
        calls.append(request)
        return httpx.Response(code)

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        result = await query_package_yanks(
            client, {("Probe", Version("1")), ("probe", Version("2"))}, {"old": ["2"]}
        )
    assert [str(r.url) for r in calls] == [url + "probe/" for url in DEFAULT_MIRRORS]
    assert result["reason"] == reason and result["status"] == "incomplete"
    assert result["excludedVersions"] == {"old": ["2"]}
    assert [row["version"] for row in result["packages"]] == ["1", "2"]
    for row in result["packages"]:
        assert row["status"] == "incomplete"
        assert row["attempts"] == [
            {"source": url, "reason": reason, "httpStatus": code}
            for url in DEFAULT_MIRRORS
        ]


@pytest.mark.asyncio
async def test_yank_cli_shares_index_within_round_and_refetches_next_round(
    tmp_path, monkeypatch, capsys
):
    registry = tmp_path / "plugin_registry.yaml"
    registry.write_text(
        json.dumps(
            {
                "order": [{"uid": "probe", "type": "PluginRecord"}],
                "data": {
                    "probe": {
                        "info": {
                            "plugin_name": "probe",
                            "package_name": "Probe_Pkg",
                            "source": "installed",
                            "version": "1",
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    calls = []
    pages = iter(
        [
            '<a href="probe_pkg-1.tar.gz" data-yanked>old</a>'
            '<a href="probe_pkg-2-py3-none-any.whl">new</a>',
            '<a href="probe_pkg-1.tar.gz">old</a>',
        ]
    )

    def serve(request):
        calls.append(str(request.url))
        return httpx.Response(
            200, text=next(pages, '<a href="probe_pkg-1.tar.gz">old</a>')
        )

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: client(transport=httpx.MockTransport(serve), **kwargs),
    )
    args = [
        "release_query",
        "yanks",
        "--registry",
        str(registry),
        "--package",
        "probe.pkg==2",
    ]
    monkeypatch.setattr(sys, "argv", args)
    assert await release_query() == 1
    first = json.loads(capsys.readouterr().out)
    assert first["status"] == "yanked"
    assert [(row["version"], row["status"]) for row in first["packages"]] == [
        ("1", "yanked"),
        ("2", "ok"),
    ]
    assert first["excludedVersions"] == {"probe-pkg": ["1"]}
    assert calls == ["https://pypi.org/simple/probe-pkg/"]

    monkeypatch.setattr(
        sys, "argv", [*args, "--excluded", json.dumps(first["excludedVersions"])]
    )
    assert await release_query() == 1
    second = json.loads(capsys.readouterr().out)
    assert second["status"] == "incomplete"
    assert second["reason"] == "version_missing"
    assert [(row["version"], row["status"]) for row in second["packages"]] == [
        ("1", "ok"),
        ("2", "incomplete"),
    ]
    assert second["excludedVersions"] == first["excludedVersions"]
    assert calls[1:] == [url + "probe-pkg/" for url in DEFAULT_MIRRORS]

    for policy, expected in [
        (
            "http://127.0.0.1:40234/simple/;https://b.test/simple/;https://a.test/simple/",
            ["b", "a"],
        ),
        ("", []),
    ]:
        calls.clear()
        monkeypatch.setenv("AUTO_MAS_MIRROR_PACKAGE_INDEX", policy)
        assert await release_query() == 1
        result = json.loads(capsys.readouterr().out)
        assert result["status"] == "incomplete"
        assert result["excludedVersions"] == first["excludedVersions"]
        assert calls == [f"https://{host}.test/simple/probe-pkg/" for host in expected]


@pytest.mark.asyncio
@pytest.mark.parametrize("disconnect", [httpx.RemoteProtocolError, httpx.ReadError])
async def test_yank_switches_on_transient_disconnect(disconnect):
    calls = []

    def serve(request):
        calls.append(request)
        if len(calls) == 1:
            raise disconnect("connection reset", request=request)
        return httpx.Response(
            200, text='<a href="probe-1.tar.gz" data-yanked>probe</a>'
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        result = await query_package_yanks(client, {("probe", Version("1"))}, {})
    assert [r.url.host for r in calls] == ["pypi.org", "mirrors.aliyun.com"]
    assert result["status"] == "yanked"
    assert result["excludedVersions"] == {"probe": ["1"]}


@pytest.mark.asyncio
async def test_publisher_and_reader_accept_future_preset_lists(tmp_path):
    target = "v5.10.0-beta.2"
    table = json.loads(MANIFEST.read_bytes())
    table.update(targetVersion=target, pending=[])
    table["presets"].pop()
    # 引用也可能随缺项一同消失，只检查节点引用不能发现漏装。
    table["migrations"] = {}
    path = tmp_path / "version-plugins.json"
    path.write_text(json.dumps(table), encoding="utf-8")
    async with httpx.AsyncClient() as client:
        result = await query_version_plugins(client, target, manifest=path)
    assert result["status"] == "ok" and len(result["presets"]) == 3
    release = runpy.run_path(str(ROOT / "scripts/changelog.py"))
    assert release["release_plugin_table"](path, target) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "status"), [(404, "missing"), (429, "incomplete"), (200, "incomplete")]
)
async def test_target_table_status(response, status):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(response, json={}))
    ) as client:
        result = await query_version_plugins(client, "v5.10.0-beta.2", "v5.9.0")
    reason = {404: "not_found", 429: "http_error", 200: "invalid_manifest"}[response]
    attempts = result.pop("attempts")
    assert len(attempts) == 1 and attempts[0]["source"].startswith(
        "https://data.auto-mas.top/"
    )
    assert all(a["reason"] == reason for a in attempts)
    assert result == {
        "reason": reason,
        "targetVersion": "v5.10.0-beta.2",
        "originVersion": "v5.9.0",
        "status": status,
    }


def test_release_rejects_unknown_pending_id(tmp_path):
    release = runpy.run_path(str(ROOT / "scripts/changelog.py"))
    path = tmp_path / "plugins.json"
    table = json.loads(MANIFEST.read_bytes())
    table["pending"] = ["missing_plugin"]
    path.write_text(json.dumps(table), encoding="utf-8")
    with pytest.raises(release["ChangelogError"], match="未知的插件"):
        release["release_plugin_table"](path, "v9.0.0")


@pytest.mark.asyncio
async def test_rolling_catalog_ignores_unreleased_and_future_nodes():
    table = json.loads(MANIFEST.read_bytes())
    table.update(
        targetVersion=None,
        pending=["maafw_adapter"],
        migrations={
            "v5.10.0-beta.1": ["maa_adapter"],
            "v5.10.0-beta.10": ["src_adapter"],
            "v5.10.0": ["maafw_adapter"],
        },
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=table))
    ) as client:
        result = await query_version_plugins(
            client, "v5.10.0-beta.10", "v5.10.0-beta.2"
        )
    assert result["migrations"] == {"v5.10.0-beta.10": ["src_adapter"]}


@pytest.mark.asyncio
async def test_offline_dictionary_uses_matching_bundle_only(tmp_path):
    table = json.loads(MANIFEST.read_bytes())
    target = "v5.10.0-beta.10"
    table.update(targetVersion=target, pending=[], migrations={target: ["maa_adapter"]})
    local = tmp_path / "version-plugins.json"
    local.write_text(json.dumps(table), encoding="utf8")

    def offline(request):
        raise httpx.ConnectError("offline")

    async with httpx.AsyncClient(transport=httpx.MockTransport(offline)) as client:
        result = await query_version_plugins(
            client, target, "v5.9.0", manifest=local, fallback=True
        )
        missing = await query_version_plugins(
            client, "v6.0.0", manifest=local, fallback=True
        )
    assert result["migrations"] == {target: ["maa_adapter"]}
    assert missing["status"] == "incomplete"


@pytest.mark.asyncio
@pytest.mark.parametrize("online", [True, False])
async def test_refresh_bypasses_valid_local_catalog(tmp_path, online):
    target = "v9.0.0"
    table = json.loads(MANIFEST.read_bytes())
    table.update(targetVersion=target, pending=[])
    local = tmp_path / "manifest.json"
    local.write_text(json.dumps(table), encoding="utf8")
    table["presets"][0]["minVersion"] = "9.9.9"
    calls = []

    def serve(request):
        calls.append(request.url.host)
        return (
            httpx.Response(404)
            if not online or request.url.host == "cnb.cool"
            else httpx.Response(200, json=table)
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        result = await query_version_plugins(
            client,
            target,
            manifest=local,
            preferred_source="cnb",
            fallback=True,
        )
    if online:
        assert result["status"] == "ok"
        assert result["presets"][0]["minVersion"] == "9.9.9"
    else:
        assert result["status"] == "missing"
    assert calls == ["data.auto-mas.top"]


@pytest.mark.asyncio
async def test_yanks_includes_requested_installs_and_filters_deleted_registry_entries(
    tmp_path,
):
    registry = tmp_path / "registry.yaml"
    removed = dict(
        plugin_name="old",
        package_name="old",
        source="installed",
        version="1.0",
        code_drift="package_removed",
    )
    installed = dict(
        plugin_name="active", package_name="active", source="installed", version="1.1"
    )
    registry.write_text(
        json.dumps(
            {
                "order": [
                    {"uid": row["plugin_name"], "type": "PluginRecord"}
                    for row in (removed, installed)
                ],
                "data": {
                    row["plugin_name"]: {"info": row} for row in (removed, installed)
                },
            }
        ),
        encoding="utf-8",
    )
    calls = []

    def serve(request):
        package = request.url.path.split("/")[-2]
        calls.append(package)
        version = "1.1" if package == "active" else "2.0"
        yanked = ' data-yanked="fixture"' if package == "active" else ""
        return httpx.Response(
            200,
            text=f'<a href="{package}-{version}-py3-none-any.whl"{yanked}>wheel</a>',
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        result = await query_yanks(
            client,
            registry,
            {},
            {("ACTIVE", Version("1.1")), ("new", Version("2.0"))},
        )
    assert sorted(calls) == ["active", "new"]
    assert result["status"] == "yanked"
    assert result["excludedVersions"] == {"active": ["1.1"]}


@pytest.mark.asyncio
async def test_checked_files_and_exclusions_survive_retry(tmp_path):
    registry = tmp_path / "plugin_registry.yaml"
    plugins = [
        ("Gone_Pkg", "installed", False),
        ("present", "installed", True),
        ("local_plugin", "local", True),
        ("auto_mas_core", "installed", True),
    ]
    registry.write_text(
        json.dumps(
            {
                "order": [
                    {"uid": name, "type": "PluginRecord"} for name, _, _ in plugins
                ],
                "data": {
                    name: {
                        "info": {
                            "plugin_name": name,
                            "package_name": name,
                            "source": source,
                            "enabled": enabled,
                            "version": "1.0",
                        }
                    }
                    for name, source, enabled in plugins
                },
            }
        ),
        encoding="utf-8",
    )

    def index(request):
        path = request.url.path
        if path.endswith("/gone-pkg/"):
            if request.url.host != "pypi.org":
                # 下载镜像尚未同步 PyPI 对现装版本的撤回标记。
                return httpx.Response(
                    200, text='<a href="gone_pkg-1.0.tar.gz">旧索引</a>'
                )
            return httpx.Response(
                200,
                text="""
                <a href="gone_pkg-1.0-py3-none-any.whl" data-yanked="">撤回</a>
                <a href="gone_pkg-1.0.tar.gz" data-yanked>撤回</a>
                <a href="gone_pkg-1.1.tar.gz">其他版本</a>
                <a href="other-1.0.tar.gz">其他包</a>""",
            )
        assert path.endswith("/present/")
        return httpx.Response(
            200,
            text="""
            <a href="present-1.0-py3-none-any.whl" data-yanked>撤回</a>
            <a href="present-1.0.tar.gz">可用</a>""",
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(index)) as client:
        result = await query_yanks(client, registry, {})
    assert result["status"] == "yanked"
    assert {p["packageName"]: p["status"] for p in result["packages"]} == {
        "gone-pkg": "yanked",
        "present": "ok",
    }
    assert result["excludedVersions"] == {"gone-pkg": ["1.0"]}

    def timeout(request):
        if request.url.host != "pypi.org":
            return index(request)
        raise httpx.ReadTimeout("timeout", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout)) as client:
        retry = await query_yanks(client, registry, result["excludedVersions"])
        assert retry["status"] == "yanked"
        assert all(p["status"] == "ok" for p in retry["packages"])
        assert retry["excludedVersions"] == result["excludedVersions"]

    def unavailable(request):
        raise httpx.ReadTimeout("timeout", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(unavailable)) as client:
        retry = await query_yanks(client, registry, result["excludedVersions"])
        assert retry["status"] == "incomplete"
        assert retry["reason"] == "timeout"
        assert all(p["status"] == "incomplete" for p in retry["packages"])
        assert retry["excludedVersions"] == result["excludedVersions"]
        registry.write_text("null", encoding="utf-8")
        invalid = await query_yanks(client, registry, retry["excludedVersions"])
        assert invalid["status"] == "incomplete"
        assert invalid["excludedVersions"] == result["excludedVersions"]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["unindexed", "partial_page", "core_mismatch"])
async def test_startup_cannot_accept_incomplete_release_evidence(tmp_path, case):
    uid = "08a2a074-97e8-482f-9652-80a75aa2dfcd"
    registry = tmp_path / "plugin_registry.yaml"
    info = {
        "plugin_name": "auto_mas_core" if case == "core_mismatch" else "probe",
        "package_name": "auto-mas-probe",
        "source": "installed",
        "version": "1.0",
    }
    registry.write_text(
        json.dumps(
            {
                "order": []
                if case == "unindexed"
                else [{"uid": uid, "type": "PluginRecord"}],
                "data": {uid: {"info": info}},
            }
        ),
        encoding="utf-8",
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                206, text='<a href="auto_mas_probe-1.0.tar.gz">probe</a>'
            )
        )
    ) as client:
        report = await query_yanks(client, registry, {"old-pkg": ["2.0"]})
    assert report["status"] == "incomplete"
    assert report["excludedVersions"] == {"old-pkg": ["2.0"]}
    if case != "partial_page":
        assert report["reason"] == "invalid_registry"


@pytest.mark.asyncio
async def test_uninstalled_registry_entries_need_no_index(tmp_path):
    path = tmp_path / "registry.yaml"
    exclusions = {"old": ["1"]}
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: pytest.fail("不应查询索引"))
    ) as client:
        for payload in (
            None,
            {
                "order": [{"uid": "gone", "type": "PluginRecord"}],
                "data": {
                    "gone": {
                        "info": {"source": "installed", "code_drift": "package_removed"}
                    }
                },
            },
        ):
            if payload is not None:
                path.write_text(json.dumps(payload), encoding="utf-8")
            result = await query_yanks(client, path, exclusions)
            assert result["status"] == "ok" and result["packages"] == []
            assert result["excludedVersions"] == exclusions


@pytest.mark.parametrize("mode", ["pending", "tag", "unknown", "minimum"])
def test_release_snapshot_gate(mode, tmp_path):
    release = runpy.run_path(str(ROOT / "scripts/changelog.py"))
    table = json.loads(MANIFEST.read_bytes())
    target = "v9.0.0"
    table.update(targetVersion=target, pending=[])
    if mode == "pending":
        table["pending"] = [table["presets"][0]["pluginName"]]
    elif mode == "tag":
        table["targetVersion"] = "v8.0.0"
    elif mode == "minimum":
        table["presets"][0]["minVersion"] = "invalid"
    else:
        table["migrations"][target] = ["missing_plugin"]
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(table), encoding="utf-8")
    with pytest.raises(release["ChangelogError"]):
        release["read_plugin_table"](path, target)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("catalog_status", "yanks_status", "expected_status", "exit_code"),
    [
        ("ok", "ok", "ok", 0),
        ("ok", "yanked", "yanked", 1),
        ("ok", "incomplete", "incomplete", 1),
        ("missing", "ok", "missing", 1),
        ("incomplete", "yanked", "incomplete", 1),
    ],
)
async def test_snapshot_starts_catalog_and_yanks_together(
    tmp_path,
    monkeypatch,
    capsys,
    catalog_status,
    yanks_status,
    expected_status,
    exit_code,
):
    from app.plugin import release_query
    from app.plugin.runtime import version_plugins

    started = asyncio.Event()

    async def table(client, target, origin, **opts):
        assert target == "v5.10.0"
        await asyncio.wait_for(started.wait(), timeout=2)
        return {"status": catalog_status}

    async def yanks(client, registry, excluded, packages):
        assert registry == tmp_path / "registry.yaml"
        started.set()
        return {"status": yanks_status, "excludedVersions": {"test": ["1.0"]}}

    monkeypatch.setattr(version_plugins, "query_version_plugins", table)
    monkeypatch.setattr(release_query, "query_yanks", yanks)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "app.plugin.release_query",
            "snapshot",
            "--target",
            "v5.10.0",
            "--registry",
            str(tmp_path / "registry.yaml"),
        ],
    )
    assert await release_query.main() == exit_code
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == expected_status
    assert data["catalog"]["status"] == catalog_status
    assert data["yanks"]["status"] == yanks_status
    assert data["yanks"]["excludedVersions"] == {"test": ["1.0"]}
