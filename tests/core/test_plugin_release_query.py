"""发行预置表、升级起点和已确认撤回版本的跨进程契约。"""

import json
import runpy
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from app.plugin.runtime.version_plugins import MANIFEST, query_version_plugins
from app.plugin.runtime.yank_query import query_yanks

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
        pending=["maafw_adapter"],
    )
    manifest.write_text(json.dumps(table), encoding="utf-8")
    manifest.write_text(release(manifest, "v5.10.0-beta.2"), encoding="utf-8")
    manifest.write_text(release(manifest, target), encoding="utf-8")

    def query(*args):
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
            check=True,
            text=True,
            capture_output=True,
        )
        return json.loads(proc.stdout)

    plan = query("--origin", "v5.9.0")
    assert plan["originVersion"] == "v5.9.0"
    assert plan["targetVersion"] == target
    assert list(plan["migrations"]) == ["v5.10.0-beta.1", "v5.10.0-beta.2"]
    assert "maa_adapter" in plan["migrations"]["v5.10.0-beta.1"]
    assert "maafw_adapter" in plan["migrations"]["v5.10.0-beta.2"]
    assert "maa_adapter" not in plan["migrations"]["v5.10.0-beta.2"]
    assert {p["pluginName"] for p in plan["presets"]} == {
        "mumu_adapter",
        "ldplayer_adapter",
        "general_emulator_adapter",
        "win_process_adapter",
    }
    previous = tmp_path / "plan.json"
    previous.write_text(json.dumps(plan), encoding="utf-8")
    assert query("--previous", str(previous)) == plan
    assert list(query("--origin", "v5.10.0-beta.1")["migrations"]) == ["v5.10.0-beta.2"]
    assert query()["migrations"] == {}


@pytest.mark.asyncio
async def test_fresh_install_requires_the_complete_preset_list(tmp_path):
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
    assert result["status"] == "incomplete"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "status"), [(404, "missing"), (429, "incomplete"), (200, "incomplete")]
)
async def test_target_table_status(response, status):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(response, json={}))
    ) as client:
        result = await query_version_plugins(client, "v5.10.0-beta.2", "v5.9.0")
    assert result == {
        "targetVersion": "v5.10.0-beta.2",
        "originVersion": "v5.9.0",
        "status": status,
    }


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
            return httpx.Response(
                200,
                text="""
                <a href="gone_pkg-1.0-py3-none-any.whl" data-yanked="">撤回</a>
                <a href="gone_pkg-1.0.tar.gz" data-yanked>撤回</a>
                <a href="gone_pkg-1.1.tar.gz">其他版本</a>
                <a href="other-1.0.tar.gz">其他包</a>""",
            )
        assert path.endswith("/present/")
        if request.url.host == "mirrors.aliyun.com":
            return httpx.Response(404)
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
        raise httpx.ReadTimeout("timeout", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout)) as client:
        retry = await query_yanks(client, registry, result["excludedVersions"])
        assert retry["status"] == "incomplete"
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
