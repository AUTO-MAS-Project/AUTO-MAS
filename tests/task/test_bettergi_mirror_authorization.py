"""BetterGI 免费查版本、授权边界与失败缓存复用回归。"""

import hashlib
import json
import shutil
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from packaging.version import Version

from app.services import script_install
from app.task.BetterGI.tools import program_update as update


def pe():
    data = bytearray(134)
    data[:2] = b"MZ"
    data[60:64] = (128).to_bytes(4, "little")
    data[128:132] = b"PE\0\0"
    data[132:134] = (0x8664).to_bytes(2, "little")
    return bytes(data)


@pytest.fixture
def installation(tmp_path, monkeypatch):
    root = tmp_path / "BetterGI"
    (root / "User").mkdir(parents=True)
    (root / "BetterGI.exe").write_bytes(pe())
    (root / "User/config.json").write_text('{"custom": true}')
    source = tmp_path / "installer.exe"
    source.write_bytes(pe())
    release = {
        "tag_name": "0.56.0",
        "assets": [
            {
                "name": "BetterGI.Install.0.56.0.exe",
                "size": source.stat().st_size,
                "digest": "sha256:" + hashlib.sha256(source.read_bytes()).hexdigest(),
            }
        ],
    }
    monkeypatch.setattr(update, "assert_idle", lambda root: None)
    version = [Version("0.55.0")]
    monkeypatch.setattr(update, "read_version", lambda root: version[0])
    monkeypatch.setattr(update, "request_release", AsyncMock(return_value=release))
    monkeypatch.setattr(
        update, "check_stable_distribution", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        update,
        "Config",
        SimpleNamespace(
            proxy=None,
            setting=SimpleNamespace(Update=SimpleNamespace(MirrorChyanCDK="")),
        ),
    )

    async def download(url, destination, **kwargs):
        shutil.copyfile(source, destination)

    monkeypatch.setattr(
        update, "download_script_package", AsyncMock(side_effect=download)
    )

    async def install(installer, path):
        assert json.loads((path / "User/config.json").read_text()) == {"custom": True}
        version[0] = Version("0.56.0")

    monkeypatch.setattr(update, "run_installer", AsyncMock(side_effect=install))
    config = SimpleNamespace(
        Update=SimpleNamespace(
            TakeoverEnabled=True, Channel="stable", MirrorChyanCDK=""
        )
    )
    return root, config, release


@pytest.mark.asyncio
async def test_mirror_alpha_current_version_does_not_authorize(
    installation, monkeypatch
):
    root, config, _ = installation
    config.Update.Channel = "beta"
    config.Update.MirrorChyanCDK = "test-cdk"
    monkeypatch.setattr(update, "read_version", lambda root: Version("0.68.0a1"))
    query = AsyncMock(return_value="0.68.0-alpha.1")
    authorize = AsyncMock()
    monkeypatch.setattr(update, "_query_mirror_version", query)
    monkeypatch.setattr(update, "_authorize_mirror_download", authorize)
    assert "无需更新" in await update.update_before_run(root, config)
    query.assert_awaited_once_with("alpha")
    authorize.assert_not_awaited()
    update.download_script_package.assert_not_awaited()


@pytest.mark.asyncio
async def test_mirror_stable_unannounced_never_authorizes(
    installation, monkeypatch
):
    root, config, _ = installation
    config.Update.MirrorChyanCDK = "test-cdk"
    gate = AsyncMock(return_value="暂缓本次更新")
    authorize = AsyncMock()
    monkeypatch.setattr(update, "check_stable_distribution", gate)
    monkeypatch.setattr(update, "_authorize_mirror_download", authorize)
    assert "暂缓" in await update.update_before_run(root, config)
    gate.assert_awaited_once_with(Version("0.56.0"))
    authorize.assert_not_awaited()
    update.download_script_package.assert_not_awaited()


@pytest.mark.asyncio
async def test_retry_reuses_verified_installer(installation):
    root, config, _ = installation
    original = update.run_installer.side_effect
    update.run_installer.side_effect = RuntimeError("interrupted")
    with pytest.raises(RuntimeError, match="interrupted"):
        await update.update_before_run(root, config)
    update.run_installer.side_effect = original
    assert "已更新" in await update.update_before_run(root, config)
    update.download_script_package.assert_awaited_once()




@pytest.mark.asyncio
@pytest.mark.parametrize("tamper", [False, True])
async def test_mirror_retry_only_authorizes_again_if_cache_invalid(
    installation, monkeypatch, tmp_path, tamper
):
    root, config, _ = installation
    config.Update.MirrorChyanCDK = "test-cdk"
    archive = tmp_path / "mirror.zip"
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("BetterGI.Install.0.56.0.exe", pe() + b"VC runtime")
    authorize = AsyncMock(
        return_value={
            "data": {
                "update_type": "full",
                "version_name": "0.56.0",
                "url": "https://example.test/installer.zip",
                "filesize": archive.stat().st_size,
                "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
            }
        }
    )
    monkeypatch.setattr(update, "_authorize_mirror_download", authorize)

    async def download(url, destination, **kwargs):
        shutil.copyfile(archive, destination)

    update.download_script_package.side_effect = download
    original = update.run_installer.side_effect
    update.run_installer.side_effect = RuntimeError("interrupted")
    with pytest.raises(RuntimeError, match="interrupted"):
        await update.update_before_run(root, config)
    directory = script_install.workspace(root)
    marker = directory / "bgi-install.json"
    assert marker.exists()
    if tamper:
        receipt = json.loads(marker.read_text())["verified_installer"]
        (directory / receipt["cache"] / receipt["name"]).write_bytes(b"tampered")
    update.run_installer.side_effect = original
    assert "已更新" in await update.update_before_run(root, config)
    assert authorize.await_count == (2 if tamper else 1)
    assert update.download_script_package.await_count == (2 if tamper else 1)
    assert not marker.exists()
