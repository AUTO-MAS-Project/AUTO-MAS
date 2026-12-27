"""校验并合并打包本地 RDP 预览客户端与 RDP Wrapper 为独立组件包。"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import zipfile
from pathlib import Path

VERSION_PATTERN = re.compile(r"^v\d+(\.\d+)*([-+][0-9A-Za-z.-]+)?$")
# 与 data.auto-mas.top auto-mas/Resource 分类上限（50 MiB）保持一致。
MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
REQUIRED_LOCAL_RDP_FILES = (
    "auto-mas-local-rdp.exe",
    "ycn_rdp.dll",
    "ycn_rdp.capabilities.json",
    "native-deps.lock.json",
    "build-origin.json",
    "THIRD-PARTY.md",
)
REQUIRED_WRAPPER_FILES = (
    "rdpwrap.dll",
    "rdpwrap.ini",
    "LICENSE.txt",
    "manifest.json",
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _collect_directory(
    root: Path, prefix: str, required: tuple[str, ...]
) -> list[tuple[str, Path]]:
    if not root.is_dir():
        raise ValueError(f"缺少组件目录：{root}")
    for name in required:
        candidate = root / name
        if not candidate.is_file() or candidate.is_symlink():
            raise ValueError(f"组件目录 {prefix} 缺少必需文件：{name}")
    collected: list[tuple[str, Path]] = []
    for item in sorted(root.rglob("*")):
        if item.is_symlink():
            raise ValueError(f"组件包不允许包含符号链接：{item}")
        if not item.is_file():
            continue
        rel = item.relative_to(root).as_posix()
        collected.append((f"{prefix}/{rel}", item))
    return collected


def package_bundle(
    *,
    version: str,
    local_rdp_dir: Path,
    wrapper_dir: Path,
    output_dir: Path,
    app_sha: str,
    run_id: str,
    rdp_runtime_lock: Path | None = None,
) -> tuple[Path, Path]:
    version = version.strip()
    if not VERSION_PATTERN.fullmatch(version):
        raise ValueError(f"本地 RDP 组件版本号无效：{version}")

    entries = [
        *_collect_directory(local_rdp_dir, "local-rdp", REQUIRED_LOCAL_RDP_FILES),
        *_collect_directory(wrapper_dir, "rdp-wrapper", REQUIRED_WRAPPER_FILES),
    ]

    rdp_runtime_version: str | None = None
    if rdp_runtime_lock and rdp_runtime_lock.is_file():
        lock_data = json.loads(rdp_runtime_lock.read_text(encoding="utf-8"))
        if isinstance(lock_data, dict) and isinstance(lock_data.get("version"), str):
            rdp_runtime_version = lock_data["version"].strip() or None

    file_hashes = {rel: sha256_file(file_path) for rel, file_path in entries}
    manifest = {
        "schemaVersion": 1,
        "version": version,
        "architecture": "x64",
        "platform": "win32",
        "rdpRuntimeVersion": rdp_runtime_version,
        "appSha": app_sha,
        "runId": run_id,
        "files": file_hashes,
    }
    manifest_bytes = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode(
        "utf-8"
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    archive_name = f"AUTO-MAS-Local-RDP-{version}-win-x64.zip"
    archive_path = output_dir / archive_name
    with zipfile.ZipFile(
        archive_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as archive:
        archive.writestr("manifest.json", manifest_bytes)
        for rel, file_path in entries:
            archive.write(file_path, arcname=rel)

    archive_size = archive_path.stat().st_size
    if archive_size > MAX_ARCHIVE_BYTES:
        archive_path.unlink(missing_ok=True)
        raise ValueError(
            f"组件压缩包大小 {archive_size} 字节超过 data 站 Resource 分类上限 {MAX_ARCHIVE_BYTES} 字节"
        )

    archive_hash = sha256_file(archive_path)
    checksums_path = output_dir / "SHA256SUMS.txt"
    checksums_path.write_text(f"{archive_hash}  {archive_name}\n", encoding="utf-8")
    return archive_path, checksums_path


def main() -> int:
    parser = argparse.ArgumentParser(description="合并打包本地 RDP 组件")
    parser.add_argument("--version", required=True, help="组件版本号，例如 v0.1.0")
    parser.add_argument("--local-rdp", type=Path, required=True, help="local-rdp 目录")
    parser.add_argument(
        "--rdp-wrapper", type=Path, required=True, help="rdp-wrapper 目录"
    )
    parser.add_argument("--output", type=Path, required=True, help="输出目录")
    parser.add_argument("--app-sha", default="", help="源仓库提交 SHA")
    parser.add_argument("--run-id", default="", help="GitHub Actions 运行 ID")
    parser.add_argument(
        "--rdp-runtime-lock",
        type=Path,
        default=Path(__file__).resolve().parent / "rdp-runtime.lock.json",
        help="rdp-runtime.lock.json 路径",
    )
    args = parser.parse_args()
    archive_path, checksums_path = package_bundle(
        version=args.version,
        local_rdp_dir=args.local_rdp,
        wrapper_dir=args.rdp_wrapper,
        output_dir=args.output,
        app_sha=args.app_sha,
        run_id=args.run_id,
        rdp_runtime_lock=args.rdp_runtime_lock,
    )
    print(f"已生成组件包：{archive_path} ({archive_path.stat().st_size} bytes)")
    print(f"校验清单：{checksums_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
