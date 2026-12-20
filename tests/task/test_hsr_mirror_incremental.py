import importlib
import json
import zipfile

import pytest

from app.task.HSR.tools.update import apply
from app.task.HSR.tools.update.engines import M7A, SRA

PREFIX = "March7thAssistant_full/"
MARKER = "assets/config/version.txt"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "spec,version,kind",
    [
        (M7A, "v1.0.0", "incremental"),
        (M7A, "v1.0.0", "full"),
        (M7A, None, "full"),
        (SRA, "v1.0.0", "full"),
    ],
)
async def test_mirror_download_selection(monkeypatch, spec, version, kind):
    discovery = importlib.import_module("app.task.HSR.tools.update.discover")
    calls = []

    async def request(rid, *, params, **kwargs):
        calls.append(params)
        return {
            "data": {
                "version_name": "v2.0.0",
                "update_type": kind,
                "url": "https://example.org/update.zip",
                "sha256": "a" * 64,
            }
        }

    monkeypatch.setattr(discovery, "request_mirror_resource", request)
    result = await discovery.discover(
        spec,
        current_version=version,
        source="MirrorChyan",
        cdk="test",
        for_download=True,
    )
    assert calls[-1].get("current_version") == (version if spec == M7A else None)
    assert result.candidate and result.candidate.incremental == (kind == "incremental")


@pytest.mark.parametrize(
    "case", ["success", "rollback", "stale", "escape", "missing", "extra"]
)
def test_mirror_delta_transaction(tmp_path, monkeypatch, case):
    root = tmp_path / "engine"
    (root / MARKER).parent.mkdir(parents=True)
    (root / MARKER).write_text("v1.0.0")
    (root / "March7th Assistant.exe").write_bytes(b"desktop")
    (root / "m7a.exe").write_bytes(b"cli")
    (root / "old").mkdir()
    (root / "old/a").write_bytes(b"old")
    (root / "userdata").mkdir()
    (root / "userdata/save").write_bytes(b"keep")
    manifest = {
        "added": [PREFIX + "new/a"],
        "modified": [PREFIX + MARKER],
        "added_dir": [PREFIX + "new"],
        "deleted": [PREFIX + "old/a"],
        "deleted_dir": [PREFIX + "old", PREFIX + "userdata"],
    }
    if case == "escape":
        manifest["deleted"].append(PREFIX + "../outside")
    package = tmp_path / "delta.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("changes.json", json.dumps(manifest))
        archive.writestr(PREFIX + MARKER, "v2.0.0")
        if case != "missing":
            archive.writestr(PREFIX + "new/a", b"new")
        if case == "extra":
            archive.writestr(PREFIX + "unknown", b"extra")
    if case == "rollback":
        probe = apply.read_installed_version
        monkeypatch.setattr(
            apply,
            "read_installed_version",
            lambda spec, path: "v1.0.0" if path == root else probe(spec, path),
        )

    def install():
        return apply.apply_package(
            package,
            root,
            engine="M7A",
            from_version="v0.9.0" if case == "stale" else "v1.0.0",
            to_version="v2.0.0",
            seven_zip=None,
            incremental=True,
        )

    if case == "success":
        with pytest.raises(apply.HSRUpdateError):
            apply.apply_package(
                package,
                root,
                engine="M7A",
                from_version="v1.0.0",
                to_version="v2.0.0",
                seven_zip=None,
            )
        install()
        assert (root / MARKER).read_text() == "v2.0.0"
        assert not (root / "old").exists()
        assert (root / "new/a").read_bytes() == b"new"
    else:
        with pytest.raises(apply.HSRUpdateError) as error:
            install()
        if case == "rollback":
            assert error.value.rolled_back
        assert (root / MARKER).read_text() == "v1.0.0"
        assert (root / "old/a").read_bytes() == b"old"
        assert not (root / "new").exists()
    assert (root / "userdata/save").read_bytes() == b"keep"
    assert (root / "m7a.exe").read_bytes() == b"cli"
    assert not (root / PREFIX).exists()
    assert not (root / "changes.json").exists()


@pytest.mark.asyncio
async def test_mirror_delta_requires_hash(monkeypatch):
    discovery = importlib.import_module("app.task.HSR.tools.update.discover")

    async def request(rid, *, params, **kwargs):
        return {
            "data": {
                "version_name": "v2.0.0",
                "update_type": "incremental",
                "url": "https://example.org/update.zip",
            }
        }

    monkeypatch.setattr(discovery, "request_mirror_resource", request)
    with pytest.raises(apply.HSRUpdateError, match="SHA-256"):
        await discovery.discover(
            M7A,
            current_version="v1.0.0",
            source="MirrorChyan",
            cdk="test",
            for_download=True,
        )
