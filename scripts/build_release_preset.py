"""T12 — 为已签名的 Windows 主程序生成发行预置锁，绝不读取用户环境。"""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from packaging.utils import canonicalize_name
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = "resources/auto-mas-runtime.exe"
FILES = ("solver-input.json",)


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def query(*args: str) -> dict[str, Any]:
    result = subprocess.run(
        [sys.executable, "-m", "app.plugin.release_query", *args],
        capture_output=True,
        text=True,
        encoding="utf8",
        cwd=ROOT,
        timeout=120,
    )
    if result.returncode:
        raise ValueError(f"发行查询失败: {result.stdout or result.stderr}")
    data = json.loads(result.stdout)
    if data.get("status") != "ok":
        raise ValueError("发行查询不完整，停止生成预置锁")
    return data


def run_runtime(binary: Path, root: Path, *args: str) -> dict[str, Any]:
    proc = subprocess.run(
        [
            str(binary),
            "--app-root",
            str(root),
            "--output",
            "ndjson",
            "--protocol",
            "1",
            *args,
        ],
        cwd=root,
        text=True,
        encoding="utf8",
        capture_output=True,
        timeout=1800,
    )
    if proc.returncode:
        raise ValueError(
            f"Runtime {args[:2]} 失败: {(proc.stderr or proc.stdout)[-1200:]}"
        )
    events = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    results = [event for event in events if event.get("type") == "result"]
    if (
        len(results) != 1
        or results[0].get("success") is not True
        or results[0].get("protocol") != 1
    ):
        raise ValueError("Runtime 未确认成功")
    return results[0]["details"]


def preset_pins(catalog: dict[str, Any], solved: dict[str, Any]) -> list[str]:
    required = {canonicalize_name(item["packageName"]) for item in catalog["presets"]}
    wheels = [
        w for w in solved["wheels"] if canonicalize_name(w["package"]) in required
    ]
    if not required or {canonicalize_name(w["package"]) for w in wheels} != required:
        raise ValueError("目标版本缺少预置插件 wheel")
    for w in wheels:
        if (
            not w["filename"].endswith(".whl")
            or len(bytes.fromhex(w["sha256"].removeprefix("sha256:"))) != 32
        ):
            raise ValueError("预置插件必须提供带 SHA-256 的 wheel")
    return [f"{w['package']}=={w['version']}" for w in wheels]


def release_input(
    root: Path, tag: str, commit: str, catalog: dict[str, Any]
) -> dict[str, Any]:
    from app.plugin.runtime.solver_input import (
        SolverInputRequest,
        build_offline_solver_input,
    )

    sdk = Version(tag)
    if sdk.is_devrelease or catalog["targetVersion"] != tag:
        raise ValueError("预置表与发行目标不匹配")
    request = SolverInputRequest.model_validate(
        {
            "operationKind": "first_run",
            "catalog": catalog,
            "target": {
                "appVersion": tag,
                "sdkVersion": str(sdk),
                "platform": "win32-x64",
                "pythonVersion": (ROOT / ".python-version").read_text().strip(),
                "targetSourceCommit": commit,
            },
            "sources": [{"key": "pypi", "simpleUrl": "https://pypi.org/simple/"}],
        }
    )
    result = build_offline_solver_input(
        request,
        data_root=root,
        repo_root=ROOT,
        staged_source_root=ROOT,
        plugins_site_dir=root / "empty",
        host_site_dirs=[],
    )
    if result["status"] != "ok" or not result["readyToSolve"]:
        raise ValueError("预置插件要求不完整")
    solver = result["solverInput"]
    required = {canonicalize_name(item["packageName"]) for item in catalog["presets"]}
    if not required or not required.issubset(solver["sdkPinnedPackages"]):
        raise ValueError("预置插件未纳入精确 SDK 核验")
    solver["baseline"] = {
        "appVersion": tag,
        "sdkVersion": str(sdk),
        "sourceCommit": commit,
    }
    return solver


def copy_preset_files(app: Path, work: Path, table: Path) -> Path:
    # 打包重试只重建本次解压目录下的发行证据，不沿用旧清单或候选。
    out = app / "resources/preset"
    if out.resolve() != app.resolve() / "resources/preset":
        raise ValueError("预置目录不能重定向到其他路径")
    if out.exists():
        shutil.rmtree(out)
    out.mkdir()
    for name in FILES:
        shutil.copyfile(work / name, out / name)
    shutil.copyfile(table, out / "version-plugins.json")
    return out


def build(app: Path, tag: str, root: Path) -> None:
    binary = app / RUNTIME
    commit = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()
    table = ROOT / "res/version-plugins.json"
    catalog = query("catalog", "--manifest", str(table), "--target", tag)
    solver = release_input(root, tag, commit, catalog)
    op = solver["operationId"]
    work = root / "runtime-state/operations" / op
    runtime = run_runtime(binary, root, "version")
    runtime_version = (ROOT / "res/runtime-version.txt").read_text().strip()
    if runtime.get("candidateSolve") is not True or runtime["runtimeVersion"].lstrip(
        "v"
    ) != runtime_version.lstrip("v"):
        raise ValueError("随包 Runtime 版本不匹配或缺少 T07 能力")
    run_runtime(binary, root, "environment", "ensure")
    work.mkdir(parents=True, exist_ok=True)
    (work / "solver-input.json").write_text(json.dumps(solver), encoding="utf8")

    def candidate(action: str, *args: str) -> dict[str, Any]:
        details = run_runtime(
            binary, root, "candidate", action, "--operation-id", op, *args
        )
        if details["operationId"] != op or details["lockSha256"] != digest(
            work / "native.uv.lock"
        ):
            raise ValueError("运行时返回的操作编号或锁摘要不匹配")
        return details

    solved = candidate("solve")
    if solved["outcome"] != "solved":
        raise ValueError("预置锁未解出")
    pins = preset_pins(catalog, solved)
    query("yanks", *(arg for pin in pins for arg in ("--package", pin)))
    prepared = candidate("prepare")
    verified = candidate("verify", "--expected-digest", prepared["candidateDigest"])
    if (
        verified["verified"] is not True
        or verified["candidateDigest"] != prepared["candidateDigest"]
        or any(
            verified[k] != solver["target"][k]
            for k in ("platform", "pythonVersion", "sdkVersion", "targetSourceCommit")
        )
    ):
        raise ValueError("候选环境与发行目标不匹配")

    # 只交付发行证据，构建机上的 venv 不会成为用户的已验证候选。
    out = copy_preset_files(app, work, table)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--onedir",
            # SDK 的类型提示会让静态分析收录整个业务宿主与图像处理依赖。
            "--exclude-module",
            "app.plugin.base",
            "--exclude-module",
            "app.core",
            "--exclude-module",
            "app.api",
            "--exclude-module",
            "cv2",
            "--exclude-module",
            "PIL",
            "--exclude-module",
            "numpy",
            "--noconfirm",
            "--paths",
            str(ROOT),
            "--distpath",
            str(out),
            "--workpath",
            str(root / "preflight-build"),
            "--specpath",
            str(root),
            str(ROOT / "scripts/startup_preflight.py"),
        ],
        cwd=ROOT,
        check=True,
    )
    paths = [
        "AUTO-MAS.exe",
        *(
            p.relative_to(app).as_posix()
            for p in sorted((out / "startup_preflight").rglob("*"))
            if p.is_file()
        ),
        RUNTIME,
        *(f"resources/preset/{p}" for p in (*FILES, "version-plugins.json")),
    ]
    manifest = {
        "schemaVersion": 1,
        "appVersion": tag,
        "sourceCommit": commit,
        "runtimeVersion": runtime_version,
        "sdkVersion": verified["sdkVersion"],
        "pythonVersion": verified["pythonVersion"],
        "platform": verified["platform"],
        "candidateDigest": verified["candidateDigest"],
        "uvVersion": solved["uvVersion"],
        "wheels": solved["wheels"],
        "sha256": {name: digest(app / name) for name in paths},
    }
    (out / "release.json").write_text(json.dumps(manifest, indent=2), encoding="utf8")
    print(f"已核验 {tag} / {runtime_version} / {pins} / {solved['lockSha256']}")


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", required=True, type=Path)
    parser.add_argument("--version", required=True)
    options = parser.parse_args()
    # PyInstaller 需要脚本和 spec 位于同一盘符，系统临时目录未必与检出目录同盘。
    with tempfile.TemporaryDirectory(prefix="mas-preset-", dir=ROOT) as temp:
        build(options.app.resolve(), options.version, Path(temp))
