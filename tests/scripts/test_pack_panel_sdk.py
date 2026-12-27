"""tests for scripts/pack_panel_sdk.py."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from pack_panel_sdk import npm_version, pack_panel_sdk  # noqa: E402
from sdk_version import CORE_PROJECT, parse_version  # noqa: E402


@pytest.mark.parametrize(
    ("pep440", "semver", "channel"),
    [
        ("5.10.0", "5.10.0", "latest"),
        ("5.10.0a1", "5.10.0-alpha.1", "alpha"),
        ("5.10.0b4", "5.10.0-beta.4", "beta"),
        ("5.10.0rc2", "5.10.0-rc.2", "rc"),
        ("5.10.0b2.dev7", "5.10.0-beta.2.dev.7", "dev"),
        ("5.10.0.dev0", "5.10.0-dev.0", "dev"),
    ],
)
def test_npm_version(pep440: str, semver: str, channel: str) -> None:
    assert npm_version(parse_version(pep440)) == (semver, channel)


@pytest.fixture
def source(tmp_path: Path) -> Path:
    source = tmp_path / "source"
    project = source / CORE_PROJECT
    project.parent.mkdir(parents=True)
    project.write_text('[project]\nversion = "5.10.0b4"\n', encoding="utf-8")
    return source


@pytest.mark.parametrize("tag", ["sdk/v5.10.0b3", "v5.10.0b4", "sdk/v5.10.0b4.dev1"])
def test_reject_mismatched_sdk(tag: str, source: Path, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="与源码 Core 版本"):
        pack_panel_sdk(tag=tag, source=source, out=tmp_path / "out")


def test_pack_panel_sdk_writes_pure_types_package(tmp_path: Path, source: Path) -> None:
    dts = source / "docs/plugin/panel-sdk.d.ts"
    dts.parent.mkdir(parents=True)
    dts_content = "declare module '@auto-mas/ui' { export const X: number }\n"
    dts.write_text(dts_content, encoding="utf-8")
    (source / "LICENSE").write_text("AGPL\n", encoding="utf-8")

    out = tmp_path / "out"
    result = pack_panel_sdk(
        tag="refs/tags/sdk/v5.10.0b4",
        source=source,
        out=out,
        package_name="@auto-mas/panel-sdk",
    )

    assert result == {
        "package_name": "@auto-mas/panel-sdk",
        "pep440": "5.10.0b4",
        "semver": "5.10.0-beta.4",
        "dist_tag": "beta",
    }
    assert (out / "index.d.ts").read_text(encoding="utf-8") == dts_content
    assert (out / "LICENSE").is_file()
    manifest = json.loads((out / "package.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "@auto-mas/panel-sdk"
    assert manifest["version"] == "5.10.0-beta.4"
    assert manifest["types"] == "./index.d.ts"
    assert manifest["exports"] == {".": {"types": "./index.d.ts"}}
    assert manifest["publishConfig"] == {"access": "public"}
    assert manifest["autoMasSdk"] == {
        "tag": "sdk/v5.10.0b4",
        "coreVersion": "5.10.0b4",
    }
