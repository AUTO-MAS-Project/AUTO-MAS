"""按 PyPI 发行记录核对替换 wheel 的内容摘要与 SDK 依赖。"""

import asyncio
import hashlib
import re
from tempfile import TemporaryFile
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

import httpx
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

from app.plugin.types import CORE_DISTRIBUTION_NAME

from .market_index import wheel_metadata


async def query_replacement(client: httpx.AsyncClient, filename: str, sdk: str) -> dict:
    """只为调用方指定的 wheel 提供发行证据，目标 SDK 取自实际发行或暂存源码。"""
    package, version, _, _ = parse_wheel_filename(filename)
    target = Version(sdk)
    source = f"https://pypi.org/pypi/{package}/{version}/json"
    try:
        async with asyncio.timeout(60):
            release = await client.get(source, follow_redirects=False)
            if release.status_code != 200:
                raise ValueError("未取得完整发行记录")
            (artifact,) = (
                f for f in release.json()["urls"] if f["filename"] == filename
            )
            if artifact["yanked"] is True:
                return {"status": "yanked", "source": source, "wheel": filename}
            if artifact["yanked"] is not False:
                raise ValueError("撤包状态未知")
            digest = artifact["digests"]["sha256"]
            url = httpx.URL(artifact["url"])
            if (
                not re.fullmatch(r"[0-9a-f]{64}", digest)
                or url.scheme != "https"
                or url.host != "files.pythonhosted.org"
                or url.path.rsplit("/", 1)[-1] != filename
            ):
                raise ValueError("发行文件身份无效")
            with TemporaryFile() as file:
                actual = hashlib.sha256()
                async with client.stream(
                    "GET", url, follow_redirects=False
                ) as response:
                    if response.status_code != 200:
                        raise ValueError("未取得完整 wheel")
                    async for chunk in response.aiter_bytes():
                        file.write(chunk)
                        actual.update(chunk)
                if actual.hexdigest() != digest:
                    raise ValueError("wheel 摘要不匹配")
                with ZipFile(file) as archive:
                    metadata = wheel_metadata(archive)
        if (
            len(metadata.get_all("Name", [])) != 1
            or len(metadata.get_all("Version", [])) != 1
            or canonicalize_name(str(metadata["Name"]), validate=True) != package
            or Version(str(metadata["Version"])) != version
        ):
            raise ValueError("wheel 元数据身份不匹配")
        requirements = [Requirement(r) for r in metadata.get_all("Requires-Dist", [])]
        pins = [
            r
            for r in requirements
            if canonicalize_name(r.name) == canonicalize_name(CORE_DISTRIBUTION_NAME)
        ]
        evidence = {
            "source": source,
            "packageName": package,
            "version": str(version),
            "wheel": filename,
            "url": str(url),
            "sha256": digest,
            "targetSdkVersion": str(target),
            "sdkRequirements": [str(r) for r in pins],
        }
        if len(pins) == 1 and pins[0].marker is None:
            specs = list(pins[0].specifier)
            if (
                len(specs) == 1
                and specs[0].operator == "=="
                and "*" not in specs[0].version
            ):
                pinned = Version(specs[0].version)
                return dict(
                    evidence,
                    sdkVersion=str(pinned),
                    status="ok" if target == pinned else "incompatible",
                )
        return dict(evidence, status="incompatible")
    except (TimeoutError, httpx.TimeoutException):
        return {"status": "incomplete", "reason": "timeout", "source": source}
    except (
        httpx.HTTPError,
        httpx.InvalidURL,
        ZlibError,
        BadZipFile,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        EOFError,
    ):
        return {"status": "incomplete", "reason": "invalid_release", "source": source}
