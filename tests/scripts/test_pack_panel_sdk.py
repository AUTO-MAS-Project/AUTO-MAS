"""tests for scripts/pack_panel_sdk.py."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from pack_panel_sdk import pack_panel_sdk, pep440_to_semver, tag_to_semver  # noqa: E402


@pytest.mark.parametrize(
    ("pep440", "semver"),
    [
        ("5.10.0", "5.10.0"),
        ("5.10.0a1", "5.10.0-alpha.1"),
        ("5.10.0b4", "5.10.0-beta.4"),
        ("5.10.0rc2", "5.10.0-rc.2"),
        ("5.10.0b2.dev7", "5.10.0-beta.2.dev.7"),
        ("5.10.0.dev3", "5.10.0-dev.3"),
    ],
)
def test_pep440_to_semver(pep440: str, semver: str) -> None:
    assert pep440_to_semver(pep440) == semver


@pytest.mark.parametrize("bad", ["5.10", "v5.10.0", "5.10.0.post1", "5.10.0+local"])
def test_pep440_to_semver_rejects_unsupported(bad: str) -> None:
    with pytest.raises(ValueError):
        pep440_to_semver(bad)


def test_semver_ordering_matches_pep440_sequence() -> None:
    ordered = [
        pep440_to_semver("5.10.0b2"),
        pep440_to_semver("5.10.0b2.dev7"),
        pep440_to_semver("5.10.0b3"),
        pep440_to_semver("5.10.0"),
    ]
    assert ordered == [
        "5.10.0-beta.2",
        "5.10.0-beta.2.dev.7",
        "5.10.0-beta.3",
        "5.10.0",
    ]


def test_pack_panel_sdk_writes_pure_types_package(tmp_path: Path) -> None:
    source = tmp_path / "source"
    dts = source / "docs/plugin/panel-sdk.d.ts"
    dts.parent.mkdir(parents=True)
    dts_content = "declare module '@auto-mas/ui' { export const X: number }\n"
    dts.write_text(dts_content, encoding="utf-8")
    (source / "LICENSE").write_text("AGPL\n", encoding="utf-8")

    out = tmp_path / "out"
    result = pack_panel_sdk(
        tag="sdk/v5.10.0b4",
        source=source,
        out=out,
        package_name="@auto-mas/panel-sdk",
    )

    assert result == {
        "package_name": "@auto-mas/panel-sdk",
        "pep440": "5.10.0b4",
        "semver": "5.10.0-beta.4",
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


def test_tag_to_semver_accepts_full_ref() -> None:
    assert tag_to_semver("refs/tags/sdk/v5.10.0b2.dev7") == (
        "5.10.0b2.dev7",
        "5.10.0-beta.2.dev.7",
    )
