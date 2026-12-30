"""旧安装器退出后，迁移前不得改变现场。"""

import json
import sys

import pytest

from app.plugin.errors import PluginError
from app.plugin.uv import environment


def test_legacy_site_is_only_reported(tmp_path):
    site = tmp_path / "pypi" / "site-packages"
    before = sys.path.copy()
    assert environment.check_legacy_installation(tmp_path) is None
    assert not site.parent.exists()
    site.mkdir(parents=True)
    assert environment.check_legacy_installation(tmp_path) is None
    (site / "local.py").write_bytes(b"original")
    for state in ("succeeded", "failed"):
        (site.parent / "installation.json").write_text(
            json.dumps({"progress": {"state": state}}), encoding="utf-8"
        )
        assert environment.check_legacy_installation(tmp_path) == site
    assert sys.path == before


@pytest.mark.parametrize(
    "name,content",
    [
        ("installation.json", b'{"progress":{"state":"waiting_restart"}}'),
        ("installation.json", b'{"progress":{"state":"applying"}}'),
        ("installation.json", b'{"progress":{"state":"unknown"}}'),
        ("installation.json", b'{"progress":null}'),
        ("installation.json", b"{"),
        ("installation.tmp", b"partial"),
        ("site-packages.previous/original", b"old"),
        ("site-packages.pending/new", b"new"),
        (".publish-123/manifest.json", b"backup"),
    ],
)
def test_legacy_handoff_blocks_migration_without_repair(tmp_path, name, content):
    root = tmp_path / "pypi"
    artifact = root / name
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(content)
    with pytest.raises(PluginError, match="旧版"):
        environment.check_legacy_installation(tmp_path)
    assert artifact.read_bytes() == content
    assert not (root / "site-packages").exists()


@pytest.mark.parametrize("state", ["failed", "succeeded"])
def test_legacy_backup_takes_priority_over_terminal_state(tmp_path, state):
    root = tmp_path / "pypi"
    backup = root / "site-packages.previous"
    backup.mkdir(parents=True)
    (backup / "user-data").write_bytes(b"original")
    record = root / "installation.json"
    progress = json.dumps({"progress": {"state": state}})
    record.write_text(progress, encoding="utf-8")
    with pytest.raises(PluginError, match="site-packages.previous"):
        environment.check_legacy_installation(tmp_path)
    assert record.read_text(encoding="utf-8") == progress
    assert (backup / "user-data").read_bytes() == b"original"
