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


def test_solver_input_blocks_unfinished_legacy_handoff(tmp_path):
    """迁移构造输入在读取旧目录前必须拦截未完成交接现场。"""
    from pathlib import Path

    from app.plugin.runtime.core_version import source_core_version
    from app.plugin.runtime.solver_input import (
        SolverInputError,
        SolverInputRequest,
        SolverTargetInput,
        build_solver_input,
        default_platform_id,
    )

    repo_root = Path(__file__).resolve().parents[2]
    root = tmp_path / "plugins" / "pypi"
    (root / "site-packages.previous").mkdir(parents=True)
    version = json.loads((repo_root / "res/version.json").read_text(encoding="utf-8"))[
        "version"
    ]
    request = SolverInputRequest(
        operationKind="existing_install_repair",
        catalog={"targetVersion": version},
        target=SolverTargetInput(
            appVersion=version,
            sdkVersion=str(source_core_version(repo_root)),
            pythonVersion="3.12.13",
            platform=default_platform_id(),
        ),
    )
    with pytest.raises(SolverInputError, match="site-packages.previous") as raised:
        build_solver_input(
            request,
            installed_records=[],
            config_dir=tmp_path / "config",
            legacy_plugins_site_dir=root / "site-packages",
            repo_root=repo_root,
            host_site_dirs=[tmp_path / "plain-site"],
        )
    assert raised.value.code == "LEGACY_INSTALLATION_INCOMPLETE"


@pytest.mark.asyncio
async def test_plugin_initialize_blocks_unfinished_legacy_handoff(
    tmp_path, monkeypatch
):
    """后端启动初始化必须拦截未完成旧交接现场，防止损坏现场穿透。"""
    from app.core.config import Config
    from app.core.plugin.manager import _PluginManager

    plugins_path = tmp_path / "plugins"
    (plugins_path / "pypi" / "site-packages.pending").mkdir(parents=True)
    monkeypatch.setattr(Config, "plugins_path", plugins_path)

    manager = _PluginManager()
    with pytest.raises(PluginError, match="site-packages.pending"):
        await manager.initialize()
