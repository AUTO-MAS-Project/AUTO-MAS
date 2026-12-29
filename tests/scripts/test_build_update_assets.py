"""Windows 发行资产与客户端选包契约。"""

import hashlib
import importlib
import json
import zipfile
from pathlib import Path

import pytest


@pytest.fixture
def ota(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    return importlib.import_module("build_update_assets")


def test_baselines_stay_within_two_same_channel_releases(ota):
    def release(tag: str, *, draft=False):
        return {
            "tag_name": tag,
            "prerelease": "-beta" in tag,
            "draft": draft,
            "assets": [
                {"name": f"AUTO-MAS-{tag}-x64.zip", "digest": "sha256:" + "1" * 64},
                {
                    "name": f"AUTO-MAS-Full-{tag}-x64.maspkg",
                    "digest": "sha256:" + "2" * 64,
                },
            ],
        }

    previous = release("v5.10.0-beta.10")
    older = release("v5.10.0-beta.9")
    older["assets"].pop()  # 过渡期只有便携包。
    releases = [
        release("v5.10.0-beta.8"),
        older,
        release("v5.10.0-beta.11", draft=True),
        release("v5.10.0"),
        previous,
        release("v5.10.0-beta.13"),
    ]
    target = "v5.10.0-beta.12"
    assert list(ota.baselines(releases, target)) == [
        ("v5.10.0-beta.10", "AUTO-MAS-Full-v5.10.0-beta.10-x64.maspkg", "2" * 64),
        ("v5.10.0-beta.9", "AUTO-MAS-v5.10.0-beta.9-x64.zip", "1" * 64),
    ]
    previous["assets"] = []
    assert [tag for tag, *_ in ota.baselines(releases, target)] == ["v5.10.0-beta.9"]


def test_legacy_baseline_must_match_github_before_extracting(ota, tmp_path):
    archive = tmp_path / "old.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("AUTO-MAS.exe", b"signed app")
    base = tmp_path / "base"
    with pytest.raises(ValueError, match="SHA-256"):
        ota.unpack_base(
            packer=Path("mas-pack"), asset=archive, checksum="0" * 64, base=base
        )
    assert not base.exists()
    ota.unpack_base(
        packer=Path("mas-pack"),
        asset=archive,
        checksum=hashlib.sha256(archive.read_bytes()).hexdigest(),
        base=base,
    )
    assert (base / "AUTO-MAS.exe").read_bytes() == b"signed app"


def test_mirror_platforms_match_the_verified_manifest(ota, tmp_path):
    def package(name: str):
        content = name.encode()
        (tmp_path / name).write_bytes(content)
        return {
            "asset": name,
            "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }

    full = package("AUTO-MAS-Full-v5.10.0-x64.maspkg")
    bases = ["v5.9.1", "v5.9.0"]
    deltas = [
        dict(package(f"AUTO-MAS-Delta-{base}-to-v5.10.0-x64.maspkg"), fromVersion=base)
        for base in bases
    ]
    manifest = tmp_path / "AUTO-MAS-Update-Manifest-v5.10.0-x64.json"
    manifest.write_text(
        json.dumps(
            dict(
                version="v5.10.0",
                minUpdaterVersion="v0.1.1",
                mirrorChyanRid="TEST_OTA",
                full=full,
                deltas=deltas,
            )
        )
    )
    options = dict(
        manifest=manifest,
        tag="v5.10.0",
        bases=bases,
        mirror_rid="TEST_OTA",
        min_updater_version="v0.1.1",
    )
    packages = ota.check_packages(**options)
    assert [(p["asset"], p["os"], p["arch"]) for p in packages] == [
        (full["asset"], "windows", "x64"),
        (deltas[0]["asset"], "windows", ""),
        (deltas[1]["asset"], "", "x64"),
    ]
    second = tmp_path / deltas[1]["asset"]
    second.write_bytes(b"!" * second.stat().st_size)
    with pytest.raises(ValueError, match="更新包与清单不一致"):
        ota.check_packages(**options)
