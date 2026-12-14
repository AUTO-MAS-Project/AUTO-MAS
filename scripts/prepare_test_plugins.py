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
    "auto-mas-baah-adapter": (
        "AUTO-MAS-BAAH-Adapter",
        "05c80f7cb6633bbc91260e9dd7132dca97201009",
        ".",
    ),
    "auto-mas-bettergi-adapter": (
        "AUTO-MAS-BetterGI-Adapter",
        "e6675c7ae553ec47b8e65476990073dff749ddf5",
        ".",
    ),
    "auto-mas-general-emulator-adapter": (
        "AUTO-MAS-General-Emulator-Adapter",
        "449f92151ae69d14e00a06fdb523191463c2c075",
        ".",
    ),
    "auto-mas-hsr-adapter": (
        "AUTO-MAS-HSR-Adapter",
        "e0af56f2aedf244d318c2c5b467b0ed7079bd1a9",
        "packages/hsr_adapter",
    ),
    "auto-mas-hsr-m7a": (
        "AUTO-MAS-HSR-Adapter",
        "e0af56f2aedf244d318c2c5b467b0ed7079bd1a9",
        "packages/hsr_m7a",
    ),
    "auto-mas-hsr-sra": (
        "AUTO-MAS-HSR-Adapter",
        "e0af56f2aedf244d318c2c5b467b0ed7079bd1a9",
        "packages/hsr_sra",
    ),
    "auto-mas-ldplayer-adapter": (
        "AUTO-MAS-LDPlayer-Adapter",
        "c397438f74251d132ec67fddd5539666e1d0968e",
        ".",
    ),
    "auto-mas-m9a-adapter": (
        "AUTO-MAS-M9A-Adapter",
        "53a7689f649a5eacb34f2940a8b2f9269fa0db52",
        ".",
    ),
    "auto-mas-maa-adapter": (
        "AUTO-MAS-MAA-Adapter",
        "b040290da0348434caac505bda9002d9cc94cf72",
        ".",
    ),
    "auto-mas-maaend-adapter": (
        "AUTO-MAS-MaaEnd-Adapter",
        "ad3062917b6b75f4dbb0657d778ccaac3961ee85",
        ".",
    ),
    "auto-mas-maafw-adapter-kit": (
        "AUTO-MAS-MaaFW",
        "0a3ce836a7c2191c083986e1399dca42b19064ad",
        "packages/auto-mas-maafw-adapter-kit",
    ),
    "auto-mas-maafw-agent-env": (
        "AUTO-MAS-MaaFW",
        "0a3ce836a7c2191c083986e1399dca42b19064ad",
        "packages/auto-mas-maafw-agent-env",
    ),
    "auto-mas-maafw-interface": (
        "AUTO-MAS-MaaFW",
        "0a3ce836a7c2191c083986e1399dca42b19064ad",
        "packages/auto-mas-maafw-interface",
    ),
    "auto-mas-maafw-native": (
        "AUTO-MAS-MaaFW",
        "0a3ce836a7c2191c083986e1399dca42b19064ad",
        "packages/auto-mas-maafw-native",
    ),
    "auto-mas-maafw-project-update": (
        "AUTO-MAS-MaaFW",
        "0a3ce836a7c2191c083986e1399dca42b19064ad",
        "packages/auto-mas-maafw-project-update",
    ),
    "auto-mas-maafw-runner": (
        "AUTO-MAS-MaaFW",
        "0a3ce836a7c2191c083986e1399dca42b19064ad",
        "packages/auto-mas-maafw-runner",
    ),
    "auto-mas-maafw-adapter": (
        "AUTO-MAS-MaaFW-Adapter",
        "def5011261f01ead13125fffcd31f17e86b06a9c",
        ".",
    ),
    "auto-mas-mod-avd-adapter": (
        "AUTO-MAS-ModAVD-Adapter",
        "4846c6c3f2306e544c67d3373cdb7472dfa89a53",
        ".",
    ),
    "auto-mas-mss-adapter": (
        "AUTO-MAS-MSS-Adapter",
        "0df17c9cae254f55bfc2c88be00614d6b97a08c9",
        ".",
    ),
    "auto-mas-mumu-adapter": (
        "AUTO-MAS-MuMu-Adapter",
        "65d7fb5806f8f2f6bbcf044f0de2a19b44f77716",
        ".",
    ),
    "auto-mas-oknte-adapter": (
        "AUTO-MAS-OkNte-Adapter",
        "f9aac2be769de9596a4b29dabe543dffa74cdbda",
        ".",
    ),
    "auto-mas-okww-adapter": (
        "AUTO-MAS-Okww-Adapter",
        "aca339327f9ad90e4545c24e90b65fbb362ef2ab",
        ".",
    ),
    "auto-mas-src-adapter": (
        "AUTO-MAS-SRC-Adapter",
        "69a30d848a6e7ff1317fecbdeafad442940df939",
        ".",
    ),
    "auto-mas-whimbox-adapter": (
        "AUTO-MAS-Whimbox-Adapter",
        "e924b7c3b3100695dccab3b39d05bc98937cfe02",
        ".",
    ),
    "auto-mas-win-process-adapter": (
        "AUTO-MAS-Win-Process-Adapter",
        "b1166216e6b6d6171fcb9d67c511f7a66b1505eb",
        ".",
    ),
    "auto-mas-zzzod-adapter": (
        "AUTO-MAS-ZzzOd-Adapter",
        "3fcec2425808e2a30618e222ac3fd8274b84cec3",
        ".",
    ),
}


def _candidate_requirement(
    name: str, version: str, workspace: Path, wheel_output: Path | None
) -> str:
    repo, revision, subdirectory = _CANDIDATE_SOURCES[name]
    source = workspace / repo
    source.mkdir(exist_ok=True)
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
    project = source / subdirectory
    dist = workspace / "dist"
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(dist)],
        cwd=project,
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
