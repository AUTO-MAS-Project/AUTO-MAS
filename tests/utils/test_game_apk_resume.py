"""Official opt-in APK continuation: synthetic APK bytes and actual file writes."""

from __future__ import annotations

import asyncio
import functools
import io
import struct
import threading
import zipfile
from contextvars import Context

import httpx
import pytest

from app.utils.common import game_apk

SOURCE = "https://official.example.invalid/latest"
PACKAGE = "com.example.synthetic"
VERSION = "2.8.01"
ETAG = '"object-a"'
CHUNK = 1024 * 1024


def synthetic_apk(
    package: str = PACKAGE, version: str = "2.8.1", fill: bytes = b"a"
) -> bytes:
    # Build the tiny binary AXML manifest required by the existing parser.
    values = ["manifest", "package", "versionName", package, version]
    pool_data = bytearray()
    offsets = []
    for value in values:
        encoded = value.encode("utf-8")
        assert len(value) < 128 and len(encoded) < 128
        offsets.append(len(pool_data))
        pool_data += bytes([len(value), len(encoded)]) + encoded + b"\x00"
    pool_data += b"\x00" * (-len(pool_data) % 4)
    pool_start = 28 + 4 * len(values)
    pool = (
        struct.pack("<HHI", 1, 28, pool_start + len(pool_data))
        + struct.pack("<IIIII", len(values), 0, 0x100, pool_start, 0)
        + struct.pack(f"<{len(values)}I", *offsets)
        + pool_data
    )
    ext = struct.pack("<IIHHHHHH", 0xFFFFFFFF, 0, 20, 20, 2, 0, 0, 0)
    attrs = b"".join(
        struct.pack("<IIiHBBI", 0xFFFFFFFF, name, value, 8, 0, 3, value)
        for name, value in [(1, 3), (2, 4)]
    )
    start = struct.pack("<HHIII", 0x0102, 16, 16 + len(ext) + len(attrs), 0, 0xFFFFFFFF)
    axml = struct.pack("<HHI", 3, 8, 8 + len(pool) + len(start + ext + attrs))
    axml += pool + start + ext + attrs
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("AndroidManifest.xml", axml)
        archive.writestr("synthetic-payload.bin", fill * (2 * CHUNK + 19))
    return output.getvalue()


class Body(httpx.AsyncByteStream):
    def __init__(self, data=b"", *, interrupted=False, forbidden=False):
        self.data = data
        self.interrupted = interrupted
        self.forbidden = forbidden
        self.started = False

    async def __aiter__(self):
        self.started = True
        assert not self.forbidden, "invalid response body must not be read"
        if self.interrupted:
            yield self.data[:CHUNK]
            raise httpx.ReadError("synthetic interruption")
        yield self.data


def full_response(data, *, etag=ETAG, body=None):
    headers = {"Content-Length": str(len(data))}
    if etag:
        headers["ETag"] = etag
    return httpx.Response(200, headers=headers, stream=body or Body(data))


def range_response(data, start, end, *, etag=ETAG, total=None, body=None):
    total = len(data) if total is None else total
    headers = {
        "ETag": etag,
        "Content-Length": str(end - start + 1),
        "Content-Range": f"bytes {start}-{end}/{total}",
    }
    return httpx.Response(
        206, headers=headers, stream=body or Body(data[start : end + 1])
    )


@pytest.fixture
def transport(monkeypatch):
    client_class = httpx.AsyncClient
    monkeypatch.setattr(game_apk, "APK_MIN_BYTES", 1)

    def bind(handler):
        monkeypatch.setattr(
            game_apk.httpx,
            "AsyncClient",
            lambda **kwargs: client_class(
                transport=httpx.MockTransport(handler), **kwargs
            ),
        )

    return bind


async def seed_partial(transport, target, data, *, source=SOURCE):
    def serve(request):
        assert "range" not in request.headers
        return full_response(data, body=Body(data, interrupted=True))

    transport(serve)
    with pytest.raises(httpx.ReadError):
        await game_apk.download_apk(source, target, resume_for=(PACKAGE, VERSION))
    part, meta = game_apk._apk_partial_paths(target)
    assert part.read_bytes() == data[:CHUNK]
    assert meta.is_file()
    assert not target.exists()
    return part, meta


@pytest.mark.asyncio
async def test_exact_resume_from_existing_bytes(transport, tmp_path):
    data = synthetic_apk(version="2.8.1-build")
    target = tmp_path / "official-2.8.01.apk"
    part, meta = await seed_partial(transport, target, data)
    other = tmp_path / "official-old.apk.downloading"
    other.write_bytes(b"old")
    game_apk.cleanup_apk_leftovers(tmp_path, "official-", preserve_target=target)
    assert not other.exists()
    assert part.exists() and meta.exists()
    requests = []

    def serve(request):
        requests.append(request)
        assert request.headers["range"] == f"bytes={CHUNK}-{len(data) - 1}"
        assert request.headers["if-range"] == ETAG
        assert request.headers["accept-encoding"] == "identity"
        return range_response(data, CHUNK, len(data) - 1)

    transport(serve)
    assert (
        await game_apk.download_apk(SOURCE, target, resume_for=(PACKAGE, VERSION))
        == target
    )
    assert len(requests) == 1
    assert target.read_bytes() == data
    assert not part.exists() and not meta.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode", ["changed-etag", "bad-range", "200", "416", "changed-url"]
)
async def test_invalid_resume_never_reads_body_and_restarts(transport, tmp_path, mode):
    old = synthetic_apk(fill=b"a")
    new = synthetic_apk(fill=b"b")
    target = tmp_path / "official.apk"
    part, meta = await seed_partial(transport, target, old)
    wrong = Body(forbidden=True)
    seen = []

    def serve(request):
        seen.append((str(request.url), request.headers.get("range")))
        if mode == "changed-url" and request.url == httpx.URL(SOURCE):
            return httpx.Response(
                302, headers={"Location": "https://official.example.invalid/object"}
            )
        if request.headers.get("range"):
            assert request.headers["if-range"] == ETAG
            end = len(old) - 1
            if mode == "changed-etag":
                return range_response(new, CHUNK, end, etag='"object-b"', body=wrong)
            if mode == "bad-range":
                return range_response(new, CHUNK + 1, end, body=wrong)
            if mode == "200":
                return full_response(new, body=wrong)
            if mode == "416":
                return httpx.Response(416, stream=wrong)
            return range_response(new, CHUNK, end, body=wrong)
        return full_response(new, etag='"object-b"')

    transport(serve)
    await game_apk.download_apk(SOURCE, target, resume_for=(PACKAGE, VERSION))
    assert not wrong.started
    assert seen[-1][1] is None
    assert target.read_bytes() == new
    assert not part.exists() and not meta.exists()


@pytest.mark.asyncio
async def test_complete_part_is_rechecked_without_empty_range(transport, tmp_path):
    data = synthetic_apk()
    target = tmp_path / "official.apk"
    part, meta = await seed_partial(transport, target, data)
    part.write_bytes(data)
    body = Body(forbidden=True)

    def serve(request):
        assert request.headers["range"] == "bytes=0-0"
        assert request.headers["if-range"] == ETAG
        return range_response(data, 0, 0, body=body)

    transport(serve)
    await game_apk.download_apk(SOURCE, target, resume_for=(PACKAGE, VERSION))
    assert not body.started
    assert target.read_bytes() == data
    assert not part.exists() and not meta.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("resume", [None, (PACKAGE, VERSION)])
async def test_no_strong_identity_never_leaves_reusable_partial(
    transport, tmp_path, resume
):
    data = synthetic_apk()
    target = tmp_path / "official.apk"
    seen = []

    def serve(request):
        seen.append(request)
        assert not request.headers.get("range")
        return full_response(data, etag='W/"weak"', body=Body(data, interrupted=True))

    transport(serve)
    with pytest.raises(httpx.ReadError):
        await game_apk.download_apk(SOURCE, target, resume_for=resume)
    part, meta = game_apk._apk_partial_paths(target)
    assert not part.exists() and not meta.exists()
    assert not target.exists()
    assert len(seen) == (2 if resume else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("wrong", ["package", "version"])
async def test_manifest_mismatch_never_publishes_apk(transport, tmp_path, wrong):
    data = (
        synthetic_apk(package="com.example.unrelated")
        if wrong == "package"
        else synthetic_apk(version="2.7.9")
    )
    target = tmp_path / "official.apk"
    transport(lambda _: full_response(data))
    with pytest.raises(RuntimeError, match="安装包与本次目标不符"):
        await game_apk.download_apk(SOURCE, target, resume_for=(PACKAGE, VERSION))
    part, meta = game_apk._apk_partial_paths(target)
    assert not part.exists() and not meta.exists()
    assert not target.exists()


@pytest.mark.asyncio
async def test_explicit_cancel_keeps_closed_prefix(transport, tmp_path):
    data = synthetic_apk()
    target = tmp_path / "official.apk"
    blocked = asyncio.Event()

    class Stalled(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield data[:CHUNK]
            blocked.set()
            await asyncio.Event().wait()

    transport(lambda _: full_response(data, body=Stalled()))
    task = asyncio.create_task(
        game_apk.download_apk(SOURCE, target, resume_for=(PACKAGE, VERSION))
    )
    await asyncio.wait_for(blocked.wait(), 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    part, meta = game_apk._apk_partial_paths(target)
    assert part.read_bytes() == data[:CHUNK]
    assert meta.exists() and not target.exists()
    # 同一测试文件可立即重命名，证明取消返回后不再占用（Windows 实测）。
    renamed = part.with_suffix(".closed")
    part.rename(renamed)
    renamed.rename(part)
    game_apk.cleanup_apk_leftovers(tmp_path, "official")
    assert not part.exists() and not meta.exists()


@pytest.mark.asyncio
async def test_original_android_install_contract(tmp_path):
    apk = tmp_path / "synthetic.apk"
    apk.write_bytes(b"inert")
    received = []

    async def runner(*args, timeout):
        received.append((args, timeout))
        return 0, "Success"

    with game_apk.adb_runner_scope(runner):
        await game_apk.install_apk(None, "fixture", apk, timeout=23)
    assert received == [(("install", "-r", str(apk)), 23)]


@pytest.mark.asyncio
@pytest.mark.parametrize("weak", [None, 'W/"weak"'])
@pytest.mark.parametrize("wrong", ["package", "version"])
async def test_independent_opt_in_fallback_still_checks_expected_package(
    transport, tmp_path, weak, wrong
):
    data = (
        synthetic_apk(package="com.example.unrelated")
        if wrong == "package"
        else synthetic_apk(version="2.7.9")
    )
    target = tmp_path / "official.apk"
    seen = []

    def serve(req):
        seen.append(req)
        return full_response(data, etag=weak)

    transport(serve)
    try:
        await game_apk.download_apk(SOURCE, target, resume_for=(PACKAGE, VERSION))
    except (RuntimeError, ValueError):
        assert not target.exists()
        return
    raise AssertionError(
        f"opt-in published wrong APK to target after {len(seen)} requests: {target.exists()}"
    )


@pytest.mark.asyncio
async def test_independent_cancel_and_timeout_wait_for_running_file_write(
    transport, tmp_path, monkeypatch
):
    data = synthetic_apk()
    target = tmp_path / "official.apk"
    transport(lambda _: full_response(data))
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    results = []
    original = asyncio.to_thread

    async def held_to_thread(fn, *args, **kwargs):
        if getattr(fn, "__name__", "") == "write" and isinstance(
            getattr(fn, "__self__", None), io.BufferedWriter
        ):

            def held():
                started.set()
                try:
                    assert release.wait(4)
                    try:
                        value = fn(*args, **kwargs)
                        results.append(("write", value))
                        return value
                    except Exception as e:
                        results.append(("write-error", type(e).__name__, str(e)))
                        raise
                finally:
                    finished.set()

            return await original(held)
        return await original(fn, *args, **kwargs)

    monkeypatch.setattr(game_apk.asyncio, "to_thread", held_to_thread)
    lock = game_apk.get_apk_update_lock(PACKAGE)

    async def invoke():
        async with lock:
            return await game_apk.download_apk(
                SOURCE, target, timeout=0.30, resume_for=(PACKAGE, VERSION)
            )

    task = asyncio.create_task(invoke())
    try:
        assert await original(started.wait, 2)
        task.cancel()  # user stop while writer is already running
        await asyncio.sleep(0.50)  # real wall timer also cancels
        done_before_release = task.done()
        lock_held_before_release = lock.locked()
    finally:
        release.set()
        try:
            await task
        except (asyncio.CancelledError, RuntimeError):
            pass
        assert await original(finished.wait, 2)
    assert not done_before_release and lock_held_before_release, (
        done_before_release,
        lock_held_before_release,
        results,
    )
    assert results == [("write", CHUNK)]
    assert not lock.locked()
    part, meta = game_apk._apk_partial_paths(target)
    assert part.read_bytes() == data[:CHUNK]
    assert meta.exists() and not target.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [503, 429])
async def test_independent_transient_status_does_not_lose_validated_prefix(
    transport, tmp_path, status
):
    data = synthetic_apk()
    target = tmp_path / "official.apk"
    part, meta = await seed_partial(transport, target, data)
    seen = []

    def serve(req):
        seen.append(req.headers.get("range"))
        return httpx.Response(status, stream=Body(forbidden=True))

    transport(serve)
    with pytest.raises(httpx.HTTPStatusError):
        await game_apk.download_apk(SOURCE, target, resume_for=(PACKAGE, VERSION))
    assert seen == [f"bytes={CHUNK}-{len(data) - 1}"]
    assert part.read_bytes() == data[:CHUNK] and meta.exists()
    assert not target.exists()
    transport(lambda req: range_response(data, CHUNK, len(data) - 1))
    await game_apk.download_apk(SOURCE, target, resume_for=(PACKAGE, VERSION))
    assert target.read_bytes() == data
    assert not part.exists() and not meta.exists()


@pytest.mark.asyncio
async def test_independent_opt_in_weak_etag_fallback_joins_write_on_cancel(
    transport, tmp_path, monkeypatch
):
    data = synthetic_apk()
    target = tmp_path / "official.apk"
    transport(lambda _: full_response(data, etag='W/"weak"'))
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    results = []
    loop = asyncio.get_running_loop()
    original = loop.run_in_executor

    def held_executor(executor, fn, *args):
        actual = fn
        while isinstance(actual, functools.partial):
            # aiofiles passes write directly; asyncio.to_thread wraps it in Context.run.
            if isinstance(getattr(actual.func, "__self__", None), Context):
                actual = actual.args[0]
            else:
                actual = actual.func
        if getattr(actual, "__name__", "") == "write" and isinstance(
            getattr(actual, "__self__", None), io.BufferedWriter
        ):

            def held():
                started.set()
                try:
                    assert release.wait(4)
                    try:
                        value = fn(*args)
                        results.append(("write", value))
                        return value
                    except Exception as e:
                        results.append(("write-error", type(e).__name__, str(e)))
                        raise
                finally:
                    finished.set()

            return original(executor, held)
        return original(executor, fn, *args)

    monkeypatch.setattr(loop, "run_in_executor", held_executor)
    lock = game_apk.get_apk_update_lock(PACKAGE)

    async def invoke():
        async with lock:
            return await game_apk.download_apk(
                SOURCE, target, timeout=5, resume_for=(PACKAGE, VERSION)
            )

    task = asyncio.create_task(invoke())
    try:
        assert await asyncio.to_thread(started.wait, 2)
        task.cancel()
        await asyncio.sleep(0.20)
        done_before_release = task.done()
        lock_held_before_release = lock.locked()
    finally:
        release.set()
        try:
            await task
        except (asyncio.CancelledError, RuntimeError):
            pass
        assert await asyncio.to_thread(finished.wait, 2)
    assert not done_before_release and lock_held_before_release, (
        done_before_release,
        lock_held_before_release,
        results,
    )
    assert results == [("write", CHUNK)]
    assert not lock.locked()
    part, meta = game_apk._apk_partial_paths(target)
    assert not part.exists() and not meta.exists()
    assert not target.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("resume", [None, (PACKAGE, VERSION)])
async def test_full_fallback_preserves_existing_default_and_validates_opt_in(
    transport, tmp_path, resume
):
    # Legacy callers still accept a full response without a manifest expectation.
    data = synthetic_apk(package=PACKAGE if resume else "com.example.unrelated")
    target = tmp_path / "official.apk"
    transport(lambda request: full_response(data, etag='W/"weak"'))
    await game_apk.download_apk(SOURCE, target, resume_for=resume)
    assert target.read_bytes() == data
    part, meta = game_apk._apk_partial_paths(target)
    assert not part.exists() and not meta.exists()
