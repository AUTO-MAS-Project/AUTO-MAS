"""T12 用目标提交的实际发行表、SDK 和宿主锁构造预置要求。"""

import importlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def preset(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    return importlib.import_module("build_release_preset")


def test_release_input_from_target_commit(preset, tmp_path, monkeypatch):
    repo = tmp_path / "target"
    repo.mkdir()
    tag = "v5.10.0-beta.2"
    for name in (".python-version", "uv.lock", "pyproject.toml"):
        shutil.copyfile(ROOT / name, repo / name)
    core = repo / "plugins/auto_mas_core/pyproject.toml"
    core.parent.mkdir(parents=True)
    core.write_text('[project]\nname = "auto_mas_core"\nversion = "5.10.0b2"\n')
    (repo / "res").mkdir()
    (repo / "res/version.json").write_text(json.dumps({"version": tag}))
    table = json.loads((ROOT / "res/version-plugins.json").read_text(encoding="utf8"))
    table.update(targetVersion=tag, pending=[])
    manifest = repo / "res/version-plugins.json"
    manifest.write_text(json.dumps(table))
    catalog = preset.query("catalog", "--manifest", str(manifest), "--target", tag)

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()

    git("init", "-q")
    git("add", ".")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.org",
        "commit",
        "-qm",
        "fixture",
    )
    monkeypatch.setattr(preset, "ROOT", repo)
    solver = preset.release_input(
        tmp_path / "data", tag, git("rev-parse", "HEAD"), catalog
    )
    assert solver["target"]["sdkVersion"] == "5.10.0b2"
    assert solver["hostDependencies"]
    assert set(solver["sdkPinnedPackages"]) == {
        item["packageName"] for item in table["presets"]
    }
    with pytest.raises(ValueError):
        preset.release_input(tmp_path, "v5.10.0", git("rev-parse", "HEAD"), catalog)


def test_preset_wheels_require_complete_coverage_and_hashes(preset):
    catalog = {"presets": [{"packageName": "test-plugin"}]}
    wheel = {
        "package": "test_plugin",
        "filename": "test_plugin-1-py3-none-any.whl",
        "version": "1",
        "sha256": "a" * 64,
    }
    assert preset.preset_pins(catalog, {"wheels": [wheel]}) == ["test_plugin==1"]
    for wheels in [
        [],
        [dict(wheel, filename="test.tar.gz")],
        [dict(wheel, sha256="ab")],
    ]:
        with pytest.raises(ValueError):
            preset.preset_pins(catalog, {"wheels": wheels})


def test_retry_rebuilds_only_preset_output(preset, tmp_path):
    app = tmp_path / "win-unpacked"
    binary = app / preset.RUNTIME
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"runtime")
    work = tmp_path / "work"
    work.mkdir()
    for name in preset.FILES:
        (work / name).write_bytes(b"old")
    table = tmp_path / "version-plugins.json"
    table.write_bytes(b"catalog")
    out = preset.copy_preset_files(app, work, table)
    (out / "release.json").write_bytes(b"stale")
    (out / "obsolete.txt").write_bytes(b"stale")
    (work / "solver-input.json").write_bytes(b"new")

    preset.copy_preset_files(app, work, table)
    assert {p.name for p in out.iterdir()} == {*preset.FILES, table.name}
    assert (out / "solver-input.json").read_bytes() == b"new"
    assert (out / table.name).read_bytes() == b"catalog"
    assert binary.read_bytes() == b"runtime"


def test_cnb_upload_includes_only_manifests_paired_with_setup_zip(
    tmp_path, monkeypatch
):
    monkeypatch.syspath_prepend(str(ROOT / ".github/workflows"))
    # 这里只验证发布制品选择，不需要工作流的进度条或上传凭据。
    monkeypatch.setitem(sys.modules, "tqdm", SimpleNamespace(tqdm=None))
    upload = importlib.import_module("github_download_and_cnb_upload")
    setup = "AUTO-MAS-Setup-v5.10.0-x64.zip"
    portable = "AUTO-MAS-Portable-v5.10.0-x64.zip"
    legacy = "AUTO-MAS-Setup-v5.9.0-x64.zip"
    for name in (
        setup,
        setup + ".json",
        portable,
        portable + ".json",
        legacy,
        "AUTO-MAS-Setup-v5.8.0-x64.zip.json",
    ):
        (tmp_path / name).touch()
    assert {asset.name for asset in upload.release_assets(tmp_path)} == {
        setup,
        setup + ".json",
        portable,
        legacy,
    }
