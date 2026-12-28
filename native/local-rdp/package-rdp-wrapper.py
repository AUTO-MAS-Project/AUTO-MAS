"""校验并打包 GitHub Actions 构建出的 RDP Wrapper。"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import struct
from pathlib import Path

UPSTREAM_SHA = "a5c64a43319e4e375b391ad42c41504bcb349b4a"
INI_SHA = "314105a95bd2458c05863952414b9ba0661a7dc1"
FILES = ("rdpwrap.dll", "rdpwrap.ini", "LICENSE.txt")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def package(dll: Path, source: Path, output: Path, app_sha: str, run_id: str) -> None:
    data = dll.read_bytes()
    if len(data) < 0x100 or data[:2] != b"MZ":
        raise ValueError("rdpwrap.dll 不是 PE 文件")
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe : pe + 4] != b"PE\0\0":
        raise ValueError("rdpwrap.dll 缺少 PE 签名")
    machine = struct.unpack_from("<H", data, pe + 4)[0]
    magic = struct.unpack_from("<H", data, pe + 24)[0]
    if machine != 0x8664 or magic != 0x20B:
        raise ValueError("rdpwrap.dll 必须是 x64 PE32+")
    output.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(dll, output / "rdpwrap.dll")
    shutil.copyfile(source / "rdpwrap.ini", output / "rdpwrap.ini")
    shutil.copyfile(source / "LICENSE", output / "LICENSE.txt")
    manifest = {
        "upstream": "stascorp/rdpwrap",
        "upstream_sha": UPSTREAM_SHA,
        "ini_upstream": "sebaxakerhtc/rdpwrap.ini",
        "ini_upstream_sha": INI_SHA,
        "app_sha": app_sha,
        "run_id": run_id,
        "architecture": "x64",
        "sha256": {name: sha256(output / name) for name in FILES},
    }
    (output / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("dll", type=Path)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("app_sha")
    parser.add_argument("run_id")
    args = parser.parse_args()
    package(args.dll, args.source, args.output, args.app_sha, args.run_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
