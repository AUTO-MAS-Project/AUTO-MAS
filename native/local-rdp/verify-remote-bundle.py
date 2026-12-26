"""核验 data 站本地 RDP 组件包的客户端可读性与下载完整性。

供 `.github/workflows/build-local-rdp.yml` 在两个阶段调用：
1. `check`：按与 Electron 客户端（`localRdpComponentService.ts`）完全一致的元数据规则筛选
   `/api/v1/files/auto-mas/Resource/local-rdp/versions`，并从客户端实际下载入口
   `/download?version_no=<n>` 读回校验字节数、SHA-256 与清单版本号；
   只有真正可下载且完整的版本才返回 `ready` 允许跳过重复发布。
2. `verify`：上传完成后从客户端实际下载入口读回核验，确保刚发布的版本与本地压缩包
   大小、SHA-256 和清单版本完全一致，否则阻断主包发版。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

DEFAULT_BASE_URLS: tuple[str, ...] = (
    "https://data.auto-mas.top/api/v1",
    "https://data2.auto-mas.top/api/v1",
)
PROJECT_KEY = "auto-mas"
CATEGORY_KEY = "Resource"
FILE_KEY = "local-rdp"
MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
MAX_REDIRECTS = 5
USER_AGENT = "AUTO-MAS-Release/1.0 (+https://github.com/AUTO-MAS-Project/AUTO-MAS)"
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
VERSION_RE = re.compile(r"^v\d+(\.\d+)*([-+][0-9A-Za-z.-]+)?$")
REQUIRED_ARCHIVE_FILES: tuple[str, ...] = (
    "local-rdp/auto-mas-local-rdp.exe",
    "local-rdp/ycn_rdp.dll",
    "rdp-wrapper/rdpwrap.dll",
    "rdp-wrapper/rdpwrap.ini",
    "rdp-wrapper/LICENSE.txt",
    "rdp-wrapper/manifest.json",
)


@dataclass(frozen=True)
class RemoteVersionEntry:
    version_no: int
    file_size: int
    sha256: str
    change_note: str


@dataclass(frozen=True)
class InspectionResult:
    status: str  # "ready" | "missing" | "unusable"
    reason: str
    entry: RemoteVersionEntry | None = None


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """拒绝 HTTPS→HTTP 降级、携带凭据或过深跳转，与客户端策略保持一致。"""

    http_error_308 = urllib.request.HTTPRedirectHandler.http_error_302

    def __init__(self, require_https: bool) -> None:
        super().__init__()
        self._require_https = require_https
        self._hops = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self._hops += 1
        if self._hops > MAX_REDIRECTS:
            raise urllib.error.HTTPError(newurl, code, "重定向次数过多", headers, fp)
        parsed = urllib.parse.urlparse(newurl)
        if parsed.username or parsed.password:
            raise urllib.error.HTTPError(
                newurl, code, "重定向 URL 包含凭据", headers, fp
            )
        if self._require_https and parsed.scheme.lower() != "https":
            raise urllib.error.HTTPError(
                newurl, code, f"拒绝降级重定向: {parsed.scheme}", headers, fp
            )
        if parsed.scheme.lower() not in {"http", "https"}:
            raise urllib.error.HTTPError(
                newurl, code, f"不支持的重定向协议: {parsed.scheme}", headers, fp
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _build_opener(base_url: str) -> urllib.request.OpenerDirector:
    require_https = base_url.lower().startswith("https://")
    return urllib.request.build_opener(_SafeRedirectHandler(require_https))


def _is_valid_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def parse_client_versions(payload: object) -> list[RemoteVersionEntry]:
    """按与 `localRdpComponentService.ts` 一致的规则过滤并按 version_no 降序排序。"""
    if (
        not isinstance(payload, dict)
        or payload.get("code") != 0
        or not isinstance(payload.get("data"), list)
    ):
        raise ValueError(f"响应结构无效: {payload!r}")

    entries: list[RemoteVersionEntry] = []
    for item in payload["data"]:
        if not isinstance(item, dict):
            continue
        version_no = item.get("version_no")
        file_size = item.get("file_size")
        sha256 = item.get("sha256")
        raw_note = item.get("change_note")
        change_note = raw_note.strip() if isinstance(raw_note, str) else ""
        if (
            not _is_valid_positive_int(version_no)
            or not _is_valid_positive_int(file_size)
            or file_size > MAX_ARCHIVE_BYTES
            or not isinstance(sha256, str)
            or not SHA256_RE.fullmatch(sha256)
        ):
            continue
        entries.append(
            RemoteVersionEntry(
                version_no=version_no,
                file_size=file_size,
                sha256=sha256.lower(),
                change_note=change_note,
            )
        )
    entries.sort(key=lambda item: item.version_no, reverse=True)
    return entries


def has_raw_version_note(payload: object, version: str) -> bool:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        return False
    return any(
        isinstance(item, dict) and str(item.get("change_note") or "").strip() == version
        for item in payload["data"]
    )


def select_client_entry(payload: object, version: str) -> RemoteVersionEntry | None:
    for entry in parse_client_versions(payload):
        if entry.change_note == version:
            return entry
    return None


def _verify_archive_manifest(archive_path: Path, expected_version: str) -> str | None:
    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            names = set(zf.namelist())
            if "manifest.json" not in names:
                return "下载压缩包缺少 manifest.json"
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            if not isinstance(manifest, dict):
                return "manifest.json 不是 JSON 对象"
            if manifest.get("schemaVersion") != 1:
                return f"manifest.json schemaVersion 无效: {manifest.get('schemaVersion')!r}"
            if manifest.get("version") != expected_version:
                return f"manifest.json 版本不匹配: {manifest.get('version')!r} != {expected_version!r}"
            if manifest.get("architecture") != "x64":
                return f"manifest.json 架构无效: {manifest.get('architecture')!r}"
            files = manifest.get("files")
            if not isinstance(files, dict):
                return "manifest.json 缺少 files 字典"
            for required in REQUIRED_ARCHIVE_FILES:
                if required not in files or required not in names:
                    return f"下载压缩包缺少必需文件: {required}"
    except (zipfile.BadZipFile, OSError, UnicodeDecodeError, ValueError) as err:
        return f"下载压缩包结构无效: {err}"
    return None


def _download_and_verify(
    base_url: str,
    entry: RemoteVersionEntry,
    expected_version: str,
    timeout: float,
    expected_size: int | None = None,
    expected_sha256: str | None = None,
) -> str | None:
    if expected_size is not None and entry.file_size != expected_size:
        return f"远端元数据大小不匹配: {entry.file_size} != {expected_size}"
    if expected_sha256 is not None and entry.sha256 != expected_sha256.lower():
        return f"远端元数据 SHA-256 不匹配: {entry.sha256} != {expected_sha256.lower()}"

    download_url = (
        f"{base_url.rstrip('/')}/files/{PROJECT_KEY}/{CATEGORY_KEY}/{FILE_KEY}"
        f"/download?version_no={entry.version_no}"
    )
    req = urllib.request.Request(
        download_url,
        headers={"User-Agent": USER_AGENT},
    )
    opener = _build_opener(base_url)
    hasher = hashlib.sha256()
    actual_size = 0
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
            tmp_path = Path(tmp.name)
            try:
                with opener.open(req, timeout=timeout) as resp:
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        actual_size += len(chunk)
                        if actual_size > MAX_ARCHIVE_BYTES:
                            return f"下载体超过上限 {MAX_ARCHIVE_BYTES} 字节"
                        hasher.update(chunk)
                        tmp.write(chunk)
                tmp.flush()
            except Exception as err:
                return f"下载入口不可用 ({download_url}): {err}"

        actual_sha = hasher.hexdigest().lower()
        if actual_size != entry.file_size:
            return f"实际下载大小与元数据不匹配: {actual_size} != {entry.file_size}"
        if actual_sha != entry.sha256:
            return f"实际下载 SHA-256 与元数据不匹配: {actual_sha} != {entry.sha256}"
        if expected_size is not None and actual_size != expected_size:
            return f"实际下载大小与本地产物不匹配: {actual_size} != {expected_size}"
        if expected_sha256 is not None and actual_sha != expected_sha256.lower():
            return f"实际下载 SHA-256 与本地产物不匹配: {actual_sha} != {expected_sha256.lower()}"
        return _verify_archive_manifest(tmp_path, expected_version)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def inspect_remote_version(
    version: str,
    base_urls: Sequence[str] = DEFAULT_BASE_URLS,
    *,
    timeout: float = 30.0,
    expected_size: int | None = None,
    expected_sha256: str | None = None,
) -> InspectionResult:
    """检查目标版本在远端是否满足客户端元数据校验且可完整下载。"""
    if not VERSION_RE.fullmatch(version):
        raise ValueError(f"本地 RDP 组件版本号无效: {version!r}")

    last_api_error: str | None = None
    for raw_base in base_urls:
        base_url = raw_base.rstrip("/")
        versions_url = (
            f"{base_url}/files/{PROJECT_KEY}/{CATEGORY_KEY}/{FILE_KEY}/versions"
        )
        req = urllib.request.Request(
            versions_url,
            headers={"Accept": "application/json", "User-Agent": USER_AGENT},
        )
        opener = _build_opener(base_url)
        try:
            with opener.open(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            if err.code == 404:
                return InspectionResult(
                    "missing", f"未找到文件记录 ({versions_url}: HTTP 404)"
                )
            last_api_error = f"{versions_url}: HTTP {err.code}"
            continue
        except Exception as err:
            last_api_error = f"{versions_url}: {err}"
            continue

        try:
            entry = select_client_entry(payload, version)
        except ValueError as err:
            last_api_error = f"{versions_url}: {err}"
            continue

        if entry is None:
            if has_raw_version_note(payload, version):
                return InspectionResult(
                    "unusable",
                    f"存在 change_note={version} 的记录，但缺少有效的 version_no / file_size / sha256 元数据，客户端将拒绝该记录",
                )
            return InspectionResult("missing", f"版本列表中不存在 {version}")

        download_err = _download_and_verify(
            base_url,
            entry,
            version,
            timeout=timeout,
            expected_size=expected_size,
            expected_sha256=expected_sha256,
        )
        if download_err is not None:
            return InspectionResult("unusable", download_err, entry=entry)

        return InspectionResult(
            "ready",
            f"version_no={entry.version_no} size={entry.file_size} sha256={entry.sha256}",
            entry=entry,
        )

    raise RuntimeError(f"查询 data 站本地 RDP 版本列表失败: {last_api_error}")


def hash_local_file(path: Path) -> tuple[int, str]:
    hasher = hashlib.sha256()
    size = 0
    with path.open("rb") as fp:
        while True:
            chunk = fp.read(256 * 1024)
            if not chunk:
                break
            size += len(chunk)
            hasher.update(chunk)
    return size, hasher.hexdigest().lower()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验 data 站本地 RDP 组件包可下载性")
    sub = parser.add_subparsers(dest="command", required=True)

    for cmd in ("check", "verify"):
        p = sub.add_parser(cmd)
        p.add_argument(
            "--version",
            required=True,
            help="目标版本号（来自 res/local-rdp-version.txt）",
        )
        p.add_argument(
            "--base-url",
            action="append",
            dest="base_urls",
            help="覆盖 data 站 API 基址（可多次指定，按顺序回退）",
        )
        p.add_argument("--timeout", type=float, default=30.0)
        if cmd == "verify":
            p.add_argument(
                "--expected-file",
                type=Path,
                help="刚上传的本地压缩包路径，用于比对大小与 SHA-256",
            )
            p.add_argument("--retries", type=int, default=3)
            p.add_argument("--retry-delay", type=float, default=5.0)

    args = parser.parse_args(argv)
    base_urls = tuple(args.base_urls) if args.base_urls else DEFAULT_BASE_URLS

    if args.command == "check":
        try:
            result = inspect_remote_version(
                args.version, base_urls, timeout=args.timeout
            )
        except Exception as err:
            print(f"[check] {err}", file=sys.stderr)
            return 1
        print(f"[check] {result.status}: {result.reason}", file=sys.stderr)
        print(result.status)
        return 0

    expected_size: int | None = None
    expected_sha256: str | None = None
    if args.expected_file is not None:
        if not args.expected_file.is_file():
            print(
                f"[verify] 找不到待比对的本地压缩包: {args.expected_file}",
                file=sys.stderr,
            )
            return 1
        expected_size, expected_sha256 = hash_local_file(args.expected_file)

    attempts = max(1, int(args.retries))
    last_failure = ""
    for attempt in range(1, attempts + 1):
        try:
            result = inspect_remote_version(
                args.version,
                base_urls,
                timeout=args.timeout,
                expected_size=expected_size,
                expected_sha256=expected_sha256,
            )
            if result.status == "ready":
                print(f"[verify] 读回核验通过 ({attempt}/{attempts}): {result.reason}")
                return 0
            last_failure = f"{result.status}: {result.reason}"
        except Exception as err:
            last_failure = str(err)
        print(
            f"[verify] 第 {attempt}/{attempts} 次读回核验未通过: {last_failure}",
            file=sys.stderr,
        )
        if attempt < attempts:
            time.sleep(max(0.0, float(args.retry_delay)))

    print(f"[verify] 上传后读回核验失败: {last_failure}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
