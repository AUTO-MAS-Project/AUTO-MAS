"""MaaEnd beta 通道同号转正后的托管安装恢复。"""

import hashlib
import io
import json
import zipfile
from importlib import import_module

import httpx
import pytest

from app.models.config import GlobalConfig, MaaEndConfig
from app.services import script_install
from app.task.MaaEnd.tools.managed_recovery import MaaEndInstallAdapter
from tests.config_support import activate_config


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rc_published_at", "mirror_tag", "expected_version"),
    [
        ("2026-11-26T14:37:11Z", "v3.3.0", "3.3.0"),
        ("2026-11-28T14:37:11Z", "v3.3.0-rc.1", "3.3.0rc1"),
    ],
    ids=["promoted-rc", "rc-published-after-stable"],
)
async def test_beta_channel_repairs_install_with_old_receipt(
    tmp_path,
    monkeypatch,
    isolated_app_paths,
    rc_published_at,
    mirror_tag,
    expected_version,
):
    encrypted_fields = import_module("app.config.fields.encrypted")
    monkeypatch.setattr(
        encrypted_fields, "dpapi_decrypt", lambda ciphertext: ciphertext
    )
    setting = await activate_config(GlobalConfig.build())
    monkeypatch.setattr(isolated_app_paths, "setting", setting)
    config = await activate_config(
        MaaEndConfig.build(
            payload={
                "Update": {
                    "TakeoverEnabled": True,
                    "PackageMode": "full",
                    "Channel": "beta",
                    "MirrorChyanCDK": "DPAPI:fixture-cdk",
                }
            }
        )
    )

    stable_tag, rc_tag = "v3.3.0", "v3.3.0-rc.1"
    stable_interface = json.dumps({"name": "MaaEnd", "version": stable_tag}).encode()
    rc_interface = json.dumps({"name": "MaaEnd", "version": rc_tag}).encode()
    pe = b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0\x64\x86"
    root = tmp_path / "MaaEnd"
    (root / "agent").mkdir(parents=True)
    (root / "resource").mkdir()
    (root / "MaaEnd.exe").write_bytes(pe)
    (root / "interface.json").write_bytes(stable_interface)
    identity = script_install.record_path(root, "program-identity.json")
    identity.parent.mkdir(parents=True)
    identity.write_text('{"arch":"x86_64","version":"3.3.0rc1"}', encoding="utf-8")
    receipt = script_install.record_path(root, "installed.json")
    receipt.write_text(
        json.dumps(
            {"files": {"interface.json": hashlib.sha256(rc_interface).hexdigest()}}
        ),
        encoding="utf-8",
    )

    releases = []
    packages = {}
    for tag, interface, published_at in (
        (rc_tag, rc_interface, rc_published_at),
        (stable_tag, stable_interface, "2026-11-27T12:29:53Z"),
    ):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("MaaEnd.exe", pe)
            archive.writestr("interface.json", interface)
            archive.writestr("agent/", b"")
            archive.writestr("resource/", b"")
        package = packages[tag] = buffer.getvalue()
        releases.append(
            {
                "tag_name": tag,
                "published_at": published_at,
                "prerelease": tag == rc_tag,
                "assets": [
                    {
                        "name": f"MaaEnd-win-x86_64-{tag}.zip",
                        "size": len(package),
                        "digest": f"sha256:{hashlib.sha256(package).hexdigest()}",
                    }
                ],
            }
        )

    def respond(request: httpx.Request) -> httpx.Response:
        if (
            request.url
            == "https://api.github.com/repos/MaaEnd/MaaEnd/releases?per_page=100"
        ):
            return httpx.Response(200, json=releases)
        if request.url.path == "/api/resources/MaaEnd/latest":
            assert request.url.params["channel"] == "beta"
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "version_name": mirror_tag,
                        "update_type": "full",
                        "url": "https://mirror.example/maaend.zip",
                    },
                },
            )
        if request.url == "https://mirror.example/maaend.zip":
            return httpx.Response(200, content=packages[mirror_tag])
        raise AssertionError(
            f"未预期的 HTTP 请求: {request.url.host}{request.url.path}"
        )

    client = httpx.AsyncClient
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: client(transport=transport, **kwargs)
    )
    adapter = MaaEndInstallAdapter(root, config, takeover_enabled=True)
    assert not (await adapter.inspect()).healthy

    with script_install.installation_access(root):
        await adapter.repair_program()

    state = await adapter.inspect()
    assert state.healthy and not state.pending
    assert state.installed_version == expected_version
    assert (
        json.loads(identity.read_text(encoding="utf-8"))["version"] == expected_version
    )
