"""FluxDown 安装安全边界与失败恢复回归；不联网、不执行下载的程序。"""

import asyncio
import gzip
import hashlib
import os
import stat
import subprocess
import sys
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from app.api import update as api
from app.services.common.update import fluxdown_install as install
from app.utils import fluxdown_cli as cli
from app.utils.common.update_files import UnsafeLinkError, remove_tree


@pytest.fixture(autouse=True)
def windows_fluxdown_layout(monkeypatch):
    """用固定组件名隔离宿主平台，测试安装、解包与恢复边界。"""
    monkeypatch.setattr(
        install.update_native,
        "FLUXDOWN_EXE_NAMES",
        ("fluxdown.exe", "fluxdown-cli.exe"),
    )
    monkeypatch.setattr(
        install.update_native, "FLUXDOWN_AGENT_NAME", "fluxdown-agent.exe"
    )
    monkeypatch.setattr(install.update_native, "FLUXDOWN_DAEMON_NAME", "fluxdownd.exe")
    monkeypatch.setattr(
        cli, "_FLUXDOWN_EXE_NAMES", ("fluxdown.exe", "fluxdown-cli.exe")
    )


@pytest.fixture
def release():
    return install.FluxdownRelease(
        version="0.6.3",
        tag="v0.6.3",
        arch="x64",
        cli_name="cli.zip",
        server_name="server.zip",
        cli_url="",
        server_url="",
        cli_sha256="a" * 64,
        server_sha256="b" * 64,
    )


@pytest.fixture
def packages(tmp_path, monkeypatch, isolated_app_paths):
    monkeypatch.chdir(tmp_path)
    extracted = tmp_path / "extracted"
    extracted.mkdir()
    for name in install._REQUIRED_BINARIES:
        (extracted / name).write_bytes(b"new binary")
    target = install._install_dir()
    target.mkdir(parents=True)
    (target / "fluxdown.exe").write_bytes(b"old binary")
    (target / "portable_data").mkdir()
    (target / "portable_data" / "db").write_bytes(b"user data")
    return extracted, target


def test_zip_roundtrip_and_escape(tmp_path):
    archive = tmp_path / "package.zip"
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside user data")
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("package/bin/fluxdown.exe", b"ok")
    target = tmp_path / "out"
    install._extract_zip(archive, target)
    assert (target / "bin/fluxdown.exe").read_bytes() == b"ok"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("normal.exe", b"normal")
        bundle.writestr("../outside", b"bad")
    with pytest.raises(RuntimeError):
        install._extract_zip(archive, target)
    assert not (target / "normal.exe").exists()
    assert outside.read_bytes() == b"outside user data"


def test_zip_symlink_and_limits(tmp_path, monkeypatch):
    archive = tmp_path / "package.zip"
    info = zipfile.ZipInfo("link")
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(info, "../outside")
    with pytest.raises(RuntimeError):
        install._extract_zip(archive, tmp_path / "out")
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("file", b"0" * 100)
    monkeypatch.setattr(install, "_MAX_EXTRACTED_BYTES", 50)
    with pytest.raises(RuntimeError):
        install._extract_zip(archive, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_rollback_failure_survives_retry(packages, monkeypatch):
    extracted, target = packages
    original = os.replace

    def fail(source, destination):
        if Path(source).name.endswith((".new", ".old")):
            raise OSError("unavailable")
        return original(source, destination)

    monkeypatch.setattr(install.os, "replace", fail)
    with pytest.raises(RuntimeError):
        install._install_from(extracted)
    backup = target.with_name("bin.old")
    assert not target.exists()
    assert (backup / "fluxdown.exe").read_bytes() == b"old binary"
    with pytest.raises(OSError):
        install._install_from(extracted)
    assert not target.exists()
    assert (backup / "fluxdown.exe").read_bytes() == b"old binary"
    assert (backup / "portable_data/db").read_bytes() == b"user data"
    monkeypatch.setattr(install.os, "replace", original)
    assert install._install_from(extracted) == target
    for name in install._REQUIRED_BINARIES:
        assert (target / name).read_bytes() == b"new binary"
    assert (target / "portable_data/db").read_bytes() == b"user data"
    assert (target / "portable").is_file()
    assert not backup.exists()
    assert not target.with_name("bin.new").exists()


@pytest.mark.asyncio
async def test_hash_required_and_mirror_fallback(release, tmp_path, monkeypatch):
    contents = b"valid package"
    downloader = AsyncMock()
    monkeypatch.setattr(install, "download_file", downloader)
    with pytest.raises(RuntimeError):
        await install._download_asset(release, "cli.zip", None, "auto", tmp_path, None)
    downloader.assert_not_called()
    attempts = []

    async def download(url, destination, **kwargs):
        attempts.append(url)
        destination.write_bytes(b"tampered" if len(attempts) == 1 else contents)

    monkeypatch.setattr(install, "download_file", download)
    size = await install._download_asset(
        release, "cli.zip", hashlib.sha256(contents).hexdigest(), "auto", tmp_path, None
    )
    assert size == len(contents)
    assert len(attempts) == 2
    assert (tmp_path / "cli.zip").read_bytes() == contents


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "client,host,origin,allowed",
    [
        ("192.168.1.2", "localhost", None, False),
        ("127.0.0.1", "attacker.test", None, False),
        ("127.0.0.1", "localhost", "https://attacker.test", False),
        ("127.0.0.1", "127.0.0.1:36164", "http://localhost:5173", True),
        ("::1", "[::1]:36164", "null", True),
    ],
)
async def test_local_install_route(client, host, origin, allowed, monkeypatch):
    app = FastAPI()
    app.include_router(api.router)
    monkeypatch.setenv("AUTO_MAS_INSTALL_TOKEN", "test-install-session-token")
    installer = AsyncMock(return_value={"version": "0.6.3", "path": "installed"})
    monkeypatch.setattr(api._fluxdown_install, "install_fluxdown", installer)
    headers = {"host": host, "authorization": "Bearer test-install-session-token"}
    if origin is not None:
        headers["origin"] = origin
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(client, 123)),
        base_url="http://localhost",
    ) as session:
        response = await session.post(
            "/api/update/fluxdown/install", json={"mirror": "auto"}, headers=headers
        )
    assert response.status_code == (200 if allowed else 403)
    assert installer.await_count == int(allowed)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "server_token,provided",
    [
        ("test-install-session-token", None),
        ("test-install-session-token", "Bearer stale-session"),
        (None, "Bearer "),
    ],
)
async def test_install_requires_session_authorization(
    server_token, provided, monkeypatch
):
    app = FastAPI()
    app.include_router(api.router)
    if server_token is None:
        monkeypatch.delenv("AUTO_MAS_INSTALL_TOKEN", raising=False)
    else:
        monkeypatch.setenv("AUTO_MAS_INSTALL_TOKEN", server_token)
    installer = AsyncMock()
    monkeypatch.setattr(api._fluxdown_install, "install_fluxdown", installer)
    headers = {"host": "localhost"}
    if provided is not None:
        headers["authorization"] = provided
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 123)),
        base_url="http://localhost",
    ) as session:
        response = await session.post(
            "/api/update/fluxdown/install", json={"mirror": "auto"}, headers=headers
        )
    assert response.status_code == 403
    installer.assert_not_awaited()


def test_tar_install_rejects_traversal_without_changing_external_files(tmp_path):
    import io
    import tarfile

    package = tmp_path / "FluxDown-CLI.tar.gz"
    with tarfile.open(package, "w:gz") as archive:
        folder = tarfile.TarInfo("release")
        folder.type = tarfile.DIRTYPE
        archive.addfile(folder)
        member = tarfile.TarInfo("release/fluxdown")
        member.size = len(b"binary")
        member.mode = 0o755
        archive.addfile(member, io.BytesIO(b"binary"))

    install._check_package(package, {"fluxdown"}, {"fluxdown-agent"})
    out = tmp_path / "out"
    install._extract_package(package, out)
    assert (out / "fluxdown").read_bytes() == b"binary"
    if os.name != "nt":
        assert (out / "fluxdown").stat().st_mode & 0o111

    invalid = tmp_path / "wrong.tar.gz"
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside user data")
    with tarfile.open(invalid, "w:gz") as archive:
        member = tarfile.TarInfo("../outside")
        member.size = 1
        archive.addfile(member, io.BytesIO(b"X"))
    with pytest.raises(RuntimeError):
        install._extract_package(invalid, tmp_path / "bad")
    assert outside.read_bytes() == b"outside user data"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Junction 边界校验")
def test_install_from_allows_junction_data_dir_and_rejects_managed_junction(
    tmp_path, monkeypatch, isolated_app_paths
):
    real_data = tmp_path / "other_drive_data"
    real_data.mkdir()
    junction_data = tmp_path / "data_junction"
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction_data), str(real_data)],
        check=True,
        capture_output=True,
    )
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "keep.txt"
    sentinel.write_bytes(b"untouched")

    extracted = tmp_path / "extracted"
    extracted.mkdir()
    for name in install._REQUIRED_BINARIES:
        (extracted / name).write_bytes(b"v1-binary")

    monkeypatch.setattr(install.Config, "cache_path", junction_data)
    try:
        # 1. 上游 data 目录通过 Junction 迁盘：首装必须成功。
        target = install._install_from(extracted)
        assert target == junction_data / "fluxdown" / "bin"
        assert (target / "fluxdown.exe").read_bytes() == b"v1-binary"
        assert (target / "portable").is_file()

        # 2. 同一上游 Junction 下升级：更新二进制并完整保留 portable_data。
        (target / "portable_data").mkdir()
        (target / "portable_data" / "db").write_bytes(b"user-portable-state")
        for name in install._REQUIRED_BINARIES:
            (extracted / name).write_bytes(b"v2-binary")
        install._install_from(extracted)
        assert (target / "fluxdown.exe").read_bytes() == b"v2-binary"
        assert (target / "portable_data" / "db").read_bytes() == b"user-portable-state"

        # 3a. 受管目录内部（portable_data 下）存在 Junction：拒绝复制且不触碰外部哨兵。
        managed_link = target / "portable_data" / "linked"
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(managed_link), str(outside)],
            check=True,
            capture_output=True,
        )
        with pytest.raises(UnsafeLinkError):
            install._install_from(extracted)
        assert sentinel.read_bytes() == b"untouched"
        assert set(outside.iterdir()) == {sentinel}
        remove_tree(managed_link, missing_ok=True)

        # 3b. 受管根 cache/fluxdown 自身是 Junction：拒绝发布且不触碰外部目录。
        remove_tree(junction_data / "fluxdown", missing_ok=True)
        subprocess.run(
            [
                "cmd",
                "/c",
                "mklink",
                "/J",
                str(junction_data / "fluxdown"),
                str(outside),
            ],
            check=True,
            capture_output=True,
        )
        with pytest.raises(UnsafeLinkError):
            install._install_from(extracted)
        assert sentinel.read_bytes() == b"untouched"
        assert set(outside.iterdir()) == {sentinel}
    finally:
        remove_tree(junction_data / "fluxdown", missing_ok=True)
        remove_tree(junction_data, missing_ok=True)
        remove_tree(real_data, missing_ok=True)
        remove_tree(outside, missing_ok=True)


def _github_release(tag, *components, prerelease=False, draft=False):
    return {
        "tag_name": tag,
        "prerelease": prerelease,
        "draft": draft,
        "assets": [
            {
                "name": f"FluxDown-{component}-{tag[1:]}-windows-x64.zip",
                "digest": "sha256:" + "a" * 64,
            }
            for component in components
        ],
    }


@pytest.fixture
def github_releases(monkeypatch):
    monkeypatch.setattr(install, "_release_cache", None)
    monkeypatch.setattr(install.platform, "system", lambda: "Windows")
    monkeypatch.setattr(install.platform, "machine", lambda: "AMD64")
    client = httpx.AsyncClient

    def serve(handler):
        monkeypatch.setattr(
            install.httpx,
            "AsyncClient",
            lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs),
        )

    return serve


@pytest.mark.asyncio
async def test_desktop_only_release_falls_back_for_query_and_cold_install(
    tmp_path, monkeypatch, isolated_app_paths, github_releases
):
    latest = _github_release("v0.6.12", "Desktop")
    paired = _github_release("v0.6.11", "CLI", "Server")
    archives = {}
    for asset, names in zip(
        paired["assets"], [("fluxdown.exe",), install._server_names()], strict=True
    ):
        archive = tmp_path / asset["name"]
        with zipfile.ZipFile(archive, "w") as bundle:
            for name in names:
                bundle.writestr(name, b"fixture binary")
        data = archive.read_bytes()
        asset["digest"] = "sha256:" + hashlib.sha256(data).hexdigest()
        archives[asset["name"]] = data

    requests = []

    def respond(request):
        requests.append(request.url.path)
        if request.url.path.endswith("/latest"):
            return httpx.Response(200, json=latest)
        return httpx.Response(200, json=[latest, paired])

    github_releases(respond)
    downloaded = []

    async def download(url, destination, **kwargs):
        assert "/download/v0.6.11/" in url
        downloaded.append(destination.name)
        destination.write_bytes(archives[destination.name])

    monkeypatch.setattr(install, "download_file", download)
    monkeypatch.setattr(
        install, "_choose_install_target", lambda _: (install._install_dir(), False)
    )
    save_path = AsyncMock(side_effect=lambda original, target, **kw: kw)
    monkeypatch.setattr(install, "_save_path", save_path)

    info = await api.get_fluxdown_release()
    assert info.tag == "v0.6.11"
    assert info.release_page.endswith("/tag/v0.6.11")
    assert info.cli_url.endswith(f"/v0.6.11/{paired['assets'][0]['name']}")
    assert info.server_url.endswith(f"/v0.6.11/{paired['assets'][1]['name']}")
    assert (await install.install_fluxdown("github"))["version"] == "0.6.11"
    assert set(downloaded) == archives.keys()
    assert all(
        (install._install_dir() / name).is_file()
        for name in ("fluxdown.exe", *install._server_names())
    )
    # 查询和安装共用缓存；已有完整安装随后不需要查询或下载。
    assert [path.rsplit("/", 1)[-1] for path in requests] == ["latest", "releases"]
    monkeypatch.setattr(install, "_release_cache", None)
    assert (await install.install_fluxdown("github"))["version"] == "existing"
    assert len(requests) == 2
    assert len(downloaded) == 2


@pytest.mark.asyncio
async def test_latest_component_pair_needs_no_history_lookup(github_releases):
    def respond(request):
        assert request.url.path.endswith("/latest")
        return httpx.Response(200, json=_github_release("v0.6.11", "CLI", "Server"))

    github_releases(respond)
    assert (await install.fetch_latest_release()).tag == "v0.6.11"


@pytest.mark.asyncio
async def test_release_history_skips_prereleases_and_never_mixes_tags(github_releases):
    latest = _github_release("v0.6.12", "Desktop")

    def respond(request):
        if request.url.path.endswith("/latest"):
            return httpx.Response(200, json=latest)
        if request.url.params["page"] == "1":
            return httpx.Response(
                200,
                headers={
                    "Link": f'<{request.url.copy_set_param("page", 2)}>; rel="next"'
                },
                json=[
                    latest,
                    _github_release("v0.6.12-rc.1", "CLI", "Server", prerelease=True),
                    _github_release("v0.6.11", "CLI", "Server", draft=True),
                    _github_release("v0.6.10", "CLI"),
                ],
            )
        assert request.url.params["page"] == "2"
        return httpx.Response(200, json=[_github_release("v0.6.9", "Server")])

    github_releases(respond)
    with pytest.raises(RuntimeError, match="没有完整组件对"):
        await install.fetch_latest_release()


@pytest.mark.asyncio
async def test_release_history_transport_failure_is_not_missing_assets(github_releases):
    def respond(request):
        if request.url.path.endswith("/latest"):
            return httpx.Response(200, json=_github_release("v0.6.12", "Desktop"))
        return httpx.Response(503)

    github_releases(respond)
    with pytest.raises(RuntimeError, match="无法从 GitHub 获取可信 FluxDown 版本信息"):
        await install.fetch_latest_release()


class _InterruptedArchive(httpx.AsyncByteStream):
    def __init__(self, prefix, paused=None):
        self.prefix = prefix
        self.paused = paused

    async def __aiter__(self):
        yield self.prefix
        if self.paused is not None:
            self.paused.set()
            await asyncio.Event().wait()
        raise httpx.RemoteProtocolError("connection closed")


def _resume_release(release, payload):
    return replace(
        release,
        cli_sha256=hashlib.sha256(payload).hexdigest(),
        cli_bytes=len(payload),
        server_bytes=32,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("accept_range", [True, False])
async def test_install_asset_reuses_prefix_after_interruption(
    tmp_path, release, github_releases, accept_range
):
    prefix = b"a" * (1024 * 1024)
    suffix = b"b" * 127
    payload = prefix + suffix
    release = _resume_release(release, payload)
    requests = []

    def respond(request):
        requests.append(request.headers.get("Range"))
        assert request.headers.get("Accept-Encoding") == "identity"
        if len(requests) == 1:
            return httpx.Response(
                200,
                headers={"Content-Length": str(len(payload))},
                stream=_InterruptedArchive(prefix),
            )
        if accept_range:
            return httpx.Response(
                206,
                headers={
                    "Content-Range": f"bytes {len(prefix)}-{len(payload) - 1}/{len(payload)}"
                },
                content=suffix,
            )
        return httpx.Response(200, content=payload)

    github_releases(respond)
    with pytest.raises(RuntimeError, match="connection closed"):
        await install._download_asset(
            release, release.cli_name, release.cli_sha256, "github", tmp_path, None
        )
    cached = tmp_path / release.cli_name
    assert cached.read_bytes() == prefix
    assert await install._download_asset(
        release, release.cli_name, release.cli_sha256, "github", tmp_path, None
    ) == len(payload)
    assert requests == [None, f"bytes={len(prefix)}-"]
    assert cached.read_bytes() == payload

    # 已完整下载且校验通过的安装包直接复用，不再发起 GET。
    assert await install._download_asset(
        release, release.cli_name, release.cli_sha256, "github", tmp_path, None
    ) == len(payload)
    assert len(requests) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response_kind",
    [
        "range-start",
        "range-total",
        "range-end",
        "length",
        "encoding",
        "corrupt-prefix",
        "corrupt-complete",
    ],
)
async def test_invalid_resume_restarts_on_next_mirror(
    tmp_path, release, github_releases, response_kind
):
    payload = b"hello world"
    prefix = payload[:5]
    release = _resume_release(release, payload)
    cached = tmp_path / release.cli_name
    cached.write_bytes(
        b"!" * len(payload)
        if response_kind == "corrupt-complete"
        else b"!!!!!"
        if response_kind == "corrupt-prefix"
        else prefix
    )
    ranges = []

    def respond(request):
        ranges.append(request.headers.get("Range"))
        if response_kind == "corrupt-complete" or len(ranges) == 2:
            return httpx.Response(200, content=payload)
        headers = {"Content-Range": "bytes 5-10/11"}
        body = payload[5:]
        if response_kind == "range-start":
            headers["Content-Range"] = "bytes 4-10/11"
        elif response_kind == "range-total":
            headers["Content-Range"] = "bytes 5-10/12"
        elif response_kind == "range-end":
            headers["Content-Range"] = "bytes 5-9/11"
        elif response_kind == "length":
            headers["Content-Length"] = "5"
        elif response_kind == "encoding":
            headers["Content-Encoding"] = "gzip"
            body = gzip.compress(body)
        return httpx.Response(206, headers=headers, content=body)

    github_releases(respond)
    assert await install._download_asset(
        release, release.cli_name, release.cli_sha256, "auto", tmp_path, None
    ) == len(payload)
    assert ranges == (
        [None] if response_kind == "corrupt-complete" else ["bytes=5-", None]
    )
    assert cached.read_bytes() == payload


@pytest.mark.asyncio
async def test_cancelled_install_download_retains_closed_prefix(
    tmp_path, release, github_releases
):
    prefix = b"a" * (1024 * 1024)
    suffix = b"b" * 127
    payload = prefix + suffix
    release = _resume_release(release, payload)
    paused = asyncio.Event()
    requests = []

    def respond(request):
        requests.append(request.headers.get("Range"))
        if len(requests) == 1:
            return httpx.Response(
                200,
                headers={"Content-Length": str(len(payload))},
                stream=_InterruptedArchive(prefix, paused),
            )
        return httpx.Response(
            206,
            headers={
                "Content-Range": f"bytes {len(prefix)}-{len(payload) - 1}/{len(payload)}"
            },
            content=suffix,
        )

    github_releases(respond)
    task = asyncio.create_task(
        install._download_asset(
            release, release.cli_name, release.cli_sha256, "github", tmp_path, None
        )
    )
    try:
        await asyncio.wait_for(paused.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    cached = tmp_path / release.cli_name
    assert cached.read_bytes() == prefix
    assert await install._download_asset(
        release, release.cli_name, release.cli_sha256, "github", tmp_path, None
    ) == len(payload)
    assert requests == [None, f"bytes={len(prefix)}-"]
    assert cached.read_bytes() == payload


@pytest.mark.parametrize(
    "value", [None, True, False, 0, -1, "100", 17.5, install._MAX_ARCHIVE_BYTES + 1]
)
def test_untrusted_asset_sizes_use_legacy_download(value):
    assert install._asset_size({"size": value}) is None


def test_version_cache_population_is_isolated(release, isolated_app_paths):
    release = _resume_release(release, b"first")
    unrelated = install.Config.cache_path / "fluxdown" / "bin"
    unrelated.mkdir(parents=True)
    sentinel = unrelated / "keep"
    sentinel.write_bytes(b"existing user install")
    with install._download_cache_guard():
        first = install._prepare_download_cache(release)
        (first / release.cli_name).write_bytes(b"fir")
    with install._download_cache_guard():
        assert install._prepare_download_cache(release) == first
        assert (first / release.cli_name).read_bytes() == b"fir"
        second = install._prepare_download_cache(_resume_release(release, b"second"))
        assert first != second and not first.exists()
    assert sentinel.read_bytes() == b"existing user install"


@pytest.mark.asyncio
async def test_cold_install_reuses_completed_companion_and_clears_cache(
    tmp_path, monkeypatch, isolated_app_paths, github_releases
):
    release = _github_release("v0.6.11", "CLI", "Server")
    archives = {}
    for asset, names in zip(
        release["assets"], [("fluxdown.exe",), install._server_names()], strict=True
    ):
        archive = tmp_path / asset["name"]
        with zipfile.ZipFile(archive, "w") as bundle:
            for name in names:
                bundle.writestr(name, b"x" * (1024 * 1024))
        payload = archive.read_bytes()
        asset["digest"] = "sha256:" + hashlib.sha256(payload).hexdigest()
        asset["size"] = len(payload)
        archives[asset["name"]] = payload
    cli_name, server_name = archives
    requests = []
    prefix = 1024 * 1024

    def respond(request):
        if request.url.path.endswith("/latest"):
            return httpx.Response(200, json=release)
        name = request.url.path.rsplit("/", 1)[-1]
        payload = archives[name]
        requested = request.headers.get("Range")
        requests.append((name, requested))
        if name == server_name:
            if requested is None:
                return httpx.Response(
                    200,
                    headers={"Content-Length": str(len(payload))},
                    stream=_InterruptedArchive(payload[:prefix]),
                )
            assert requested == f"bytes={prefix}-"
            return httpx.Response(
                206,
                content=payload[prefix:],
                headers={
                    "Content-Range": f"bytes {prefix}-{len(payload) - 1}/{len(payload)}"
                },
            )
        return httpx.Response(200, content=payload)

    github_releases(respond)
    monkeypatch.setattr(
        install, "_choose_install_target", lambda _: (install._install_dir(), False)
    )
    monkeypatch.setattr(
        install, "_save_path", AsyncMock(side_effect=lambda original, target, **kw: kw)
    )
    with pytest.raises(RuntimeError, match="connection closed"):
        await install.install_fluxdown("github")
    assert not install._install_dir().exists()
    cache = install._download_cache_path()
    (work,) = cache.iterdir()
    assert (work / cli_name).read_bytes() == archives[cli_name]
    assert (work / server_name).read_bytes() == archives[server_name][:prefix]
    assert not (install.Config.temp_path / "fluxdown/install_tmp").exists()

    result = await install.install_fluxdown("github")
    assert result["version"] == "0.6.11"
    assert requests == [
        (cli_name, None),
        (server_name, None),
        (server_name, f"bytes={prefix}-"),
    ]
    assert not list(cache.iterdir())
    for name in ("fluxdown.exe", *install._server_names()):
        assert (install._install_dir() / name).read_bytes() == b"x" * (1024 * 1024)


@pytest.mark.asyncio
async def test_other_resumable_transport_preserves_existing_request_and_digest(
    tmp_path,
):
    from app.services.common.update.transport import download_resumable

    target = tmp_path / "other-download"
    target.write_bytes(b"abc")
    digest = hashlib.sha256()
    deltas = []

    async def on_bytes(delta):
        deltas.append(delta)

    def respond(request):
        assert request.headers["Range"] == "bytes=3-"
        assert request.headers["Accept-Encoding"] != "identity"
        return httpx.Response(
            206, headers={"Content-Range": "bytes 3-5/6"}, content=b"def"
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        assert (
            await download_resumable(
                client,
                "https://example.invalid/file",
                target,
                expected_size=6,
                digest=digest,
                on_bytes=on_bytes,
            )
            == 6
        )
    assert deltas == [3]
    assert target.read_bytes() == b"abcdef"
    assert digest.hexdigest() == hashlib.sha256(b"abcdef").hexdigest()


@pytest.mark.asyncio
@pytest.mark.parametrize("fresh_result", ["200", "206", "416", "503", "disconnect"])
async def test_rejected_resume_range_retries_same_source_once(
    tmp_path,
    release,
    github_releases,
    fresh_result,
):
    payload = b"hello world"
    prefix = payload[:5]
    release = _resume_release(release, payload)
    cached = tmp_path / release.cli_name
    cached.write_bytes(prefix)
    requests = []

    def respond(request):
        requested = request.headers.get("Range")
        requests.append(requested)
        if len(requests) == 1:
            assert requested == "bytes=5-"
            return httpx.Response(416)
        assert requested is None
        # 拒绝 Range 不代表已有文件无效，整包响应可用前保留它。
        assert cached.read_bytes() == prefix
        if fresh_result == "200":
            return httpx.Response(200, content=payload)
        if fresh_result == "206":
            return httpx.Response(
                206, headers={"Content-Range": "bytes 0-10/11"}, content=payload
            )
        if fresh_result == "disconnect":
            raise httpx.ConnectError("fresh connection failed")
        return httpx.Response(int(fresh_result))

    github_releases(respond)
    if fresh_result in ("200", "206"):
        assert await install._download_asset(
            release, release.cli_name, release.cli_sha256, "github", tmp_path, None
        ) == len(payload)
        assert cached.read_bytes() == payload
    else:
        with pytest.raises(RuntimeError):
            await install._download_asset(
                release, release.cli_name, release.cli_sha256, "github", tmp_path, None
            )
        assert cached.read_bytes() == prefix
    assert requests == ["bytes=5-", None]


@pytest.mark.asyncio
async def test_forbidden_range_does_not_retry_without_range(
    tmp_path, release, github_releases
):
    payload = b"hello world"
    release = _resume_release(release, payload)
    cached = tmp_path / release.cli_name
    cached.write_bytes(payload[:5])
    requests = []

    def respond(request):
        requests.append(request.headers.get("Range"))
        return httpx.Response(403)

    github_releases(respond)
    with pytest.raises(RuntimeError):
        await install._download_asset(
            release, release.cli_name, release.cli_sha256, "github", tmp_path, None
        )
    assert requests == ["bytes=5-"]
    assert cached.read_bytes() == payload[:5]


@pytest.mark.asyncio
async def test_other_resumable_transport_does_not_retry_416(tmp_path):
    from app.services.common.update.transport import download_resumable

    target = tmp_path / "other-download"
    target.write_bytes(b"abc")
    requests = []

    def respond(request):
        requests.append(request.headers.get("Range"))
        return httpx.Response(416)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await download_resumable(
                client, "https://example.invalid/file", target, expected_size=6
            )
    assert requests == ["bytes=3-"]
    assert target.read_bytes() == b"abc"
