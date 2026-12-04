"""将锁定的插件发行包安装到隔离测试目录，供主仓回归、接口生成及词表审计使用。"""

import argparse
import hashlib
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

# 配套 wheel 发布后将清单改回发行摘要，并删除对应的源码固定项。
_CANDIDATE_SOURCES = {
    "auto-mas-maa-adapter": (
        "AUTO-MAS-MAA-Adapter",
        "6b767ce106ac462c117526f62f463c8af5286836",
    ),
    "auto-mas-whimbox-adapter": (
        "AUTO-MAS-Whimbox-Adapter",
        "88dcf671ea632f01ffeb013c1eb1a15a407b78a9",
    ),
    "auto-mas-okww-adapter": (
        "AUTO-MAS-Okww-Adapter",
        "e3c8697b691a90a17bf04ed41107ebb98f32e26d",
    ),
    "auto-mas-oknte-adapter": (
        "AUTO-MAS-OkNte-Adapter",
        "62bdf5753b2103d4c1cbb726ab54dc2bb4e8a409",
    ),
}


def _candidate_requirement(
    name: str, version: str, workspace: Path, wheel_output: Path | None
) -> str:
    repo, revision = _CANDIDATE_SOURCES[name]
    source = workspace / repo
    source.mkdir()
    subprocess.run(["git", "init", "--quiet"], cwd=source, check=True)
    subprocess.run(
        [
            "git",
            "fetch",
            "--depth=1",
            f"https://github.com/AUTO-MAS-Project/{repo}.git",
            revision,
        ],
        cwd=source,
        check=True,
    )
    subprocess.run(
        ["git", "checkout", "--quiet", "--detach", revision], cwd=source, check=True
    )
    dist = workspace / "dist"
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(dist)],
        cwd=source,
        check=True,
    )
    wheels = list(dist.glob(f"{name.replace('-', '_')}-{version}-*.whl"))
    if len(wheels) != 1:
        raise RuntimeError(f"应从 {repo}@{revision} 生成一个 {name}=={version} wheel")
    wheel = wheels[0]
    with wheel.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    if wheel_output is not None:
        wheel_output.mkdir(parents=True, exist_ok=True)
        shutil.copy2(wheel, wheel_output / wheel.name)
    return f"{name} @ {wheel.as_uri()} --hash=sha256:{digest}"


def main() -> None:
    """使用 uv 校验发行文件摘要；宿主运行依赖和 SDK 由现有锁定环境及源码提供。"""
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--requirements",
        type=Path,
        default=root / "tests/requirements-plugins.txt",
        help="带摘要的发行包清单，可指定尚未发布的本地配套 wheel 清单",
    )
    parser.add_argument(
        "--candidate-wheel-dir",
        type=Path,
        help="保留尚未发布的候选 wheel，供浏览器隔离环境使用相同发行包",
    )
    args = parser.parse_args()
    requirements = args.requirements.resolve()
    with TemporaryDirectory(prefix="mas-test-plugins-") as directory:
        workspace = Path(directory)
        if requirements == root / "tests/requirements-plugins.txt":
            resolved = []
            for line in requirements.read_text(encoding="utf-8").splitlines():
                name, separator, version = line.partition("==")
                if separator and name in _CANDIDATE_SOURCES and "--hash" not in line:
                    line = _candidate_requirement(
                        name, version.strip(), workspace, args.candidate_wheel_dir
                    )
                resolved.append(line)
            requirements = workspace / "requirements.txt"
            requirements.write_text("\n".join(resolved) + "\n", encoding="utf-8")
        subprocess.run(
            [
                "uv",
                "pip",
                "install",
                "--python",
                sys.executable,
                "--target",
                str(root / ".test-plugins"),
                "--upgrade",
                "--no-deps",
                "--require-hashes",
                "--only-binary",
                ":all:",
                "--requirement",
                str(requirements),
            ],
            check=True,
        )


if __name__ == "__main__":
    main()
