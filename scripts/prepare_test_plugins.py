"""从已分号宿主的配套 wheel 批次准备插件验收目录。"""

import argparse
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from packaging.utils import canonicalize_name, parse_wheel_filename

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from plugin_acceptance.wheel_manifest import (  # noqa: E402
    REQUIRED_PACKAGES,
    read_wheel_manifest,
)

from app.plugin.runtime.core_version import current_core_version  # noqa: E402


def prepare(
    wheel_dir: Path,
    required_packages: Path,
    target: Path,
    packages: set[str] | None = None,
) -> None:
    """先验证选中批次（默认整批），离线安装成功后再替换本脚本生成的目录。"""
    sources = {}
    for wheel in sorted(wheel_dir.resolve(strict=True).rglob("*.whl")):
        package = str(parse_wheel_filename(wheel.name)[0])
        if package in sources:
            raise ValueError(f"重复提供插件 wheel：{package}")
        sources[package] = wheel
    sdk = current_core_version()
    manifest = read_wheel_manifest(
        sources,
        required_packages=required_packages,
        sdk_version=sdk,
        packages=packages,
    )
    marker = ".acceptance.json"
    if (
        target.is_symlink()
        or target.is_junction()
        or (target.exists() and not (target / marker).is_file())
    ):
        raise ValueError(f"请先移走旧测试目录：{target}")
    with TemporaryDirectory(dir=target.parent) as directory:
        temp = Path(directory)
        requirements = temp / "requirements.txt"
        requirements.write_text(
            "".join(
                f"{item['package']} @ {sources[item['package']].as_uri()} --hash=sha256:{item['sha256']}\n"
                for item in manifest
            ),
            encoding="utf-8",
        )
        site = temp / "site"
        subprocess.run(
            [
                "uv",
                "pip",
                "install",
                "--python",
                sys.executable,
                "--target",
                str(site),
                "--no-deps",
                "--no-index",
                "--require-hashes",
                "-r",
                str(requirements),
            ],
            check=True,
        )
        (site / marker).write_text(
            json.dumps({"sdk": sdk, "wheels": manifest}, indent=2), encoding="utf-8"
        )
        if target.exists():
            target.rename(temp / "previous")
        site.rename(target)
    print(f"SDK {sdk}，已准备 {len(manifest)} 个配套 wheel")


def _configure_utf8_stdio() -> None:
    """非交互输出统一用 UTF-8，避免英文 Windows runner 的 cp1252 管道编码中文时报错。"""
    for stream in (sys.stdout, sys.stderr):
        if stream.isatty():
            continue
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="backslashreplace")
            except (OSError, ValueError):
                pass


def main() -> None:
    _configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel-dir", type=Path, required=True)
    parser.add_argument(
        "--packages",
        default="",
        help="逗号分隔的发行名子集；留空校验并安装整批清单",
    )
    args = parser.parse_args()
    packages = {
        str(canonicalize_name(token.strip()))
        for token in args.packages.split(",")
        if token.strip()
    } or None
    prepare(args.wheel_dir, REQUIRED_PACKAGES, ROOT / ".test-plugins", packages)


if __name__ == "__main__":
    main()
