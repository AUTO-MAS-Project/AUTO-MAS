"""MaaEnd 分卷导出在没有适配器运行环境时仍能使用。"""

from pathlib import Path
from zipfile import ZipFile

import pytest

from app.services.maaend_issue_report import (
    MaaEndInstallation,
    MaaEndIssueReportRule,
    SegmentedArchiveLayout,
    resolve_log_bundles,
    resolve_package_log_bundles,
)

_LAYOUT = SegmentedArchiveLayout(
    project_identity_file="interface.json",
    debug_directory="debug",
    root_log_extensions=frozenset({".log", ".dmp"}),
    nested_log_extensions=frozenset({".log", ".json", ".dmp"}),
    configuration_directory="config",
    image_directories=("on_error", "vision"),
    image_extensions=frozenset({".png", ".jpg", ".jpeg"}),
)

_RULE = MaaEndIssueReportRule(
    installation_path_field="Path",
    reuse_flag_field="IfSaveLogBundle",
    reuse_directory_field="LogBundlePath",
    default_reuse_directory="maaend",
    layout=_LAYOUT,
)


def test_current_config_reuses_only_enabled_archives(tmp_path: Path) -> None:
    root = tmp_path / "maaend"
    root.mkdir()
    (root / "interface.json").write_text('{"name":"ProjectA","version":"1.0"}')
    archive = tmp_path / "custom" / "ProjectA-logs-1.0-20261129-220000"
    archive.mkdir(parents=True)
    with ZipFile(archive / f"{archive.name}-part01.zip", "w") as bundle:
        bundle.writestr("before.log", "preserve")
    run = {"if_save_log_bundle": True, "log_bundle_path": str(archive.parent)}
    script = {"info": {"path": str(root)}, "run": run}
    result = resolve_package_log_bundles(
        _RULE, [script], diagnostic_root=tmp_path / "debug"
    )
    assert result.directories == [str(archive)]
    assert not result.needs_directory

    # 新值明确关闭复用时，旧字段残留的 True 不能重新开启。
    run.update(if_save_log_bundle=False, IfSaveLogBundle=True)
    result = resolve_package_log_bundles(
        _RULE, [script], diagnostic_root=tmp_path / "debug"
    )
    assert result.directories == []
    assert result.needs_directory


def test_legacy_snapshot_only_keeps_installation_and_archive_settings(tmp_path: Path):
    from app.models.config.script import MaaEndConfig

    script = MaaEndConfig.model_validate(
        {
            "Info": {"Name": "private", "Path": str(tmp_path)},
            "Run": {"IfSaveLogBundle": True, "LogBundlePath": str(tmp_path)},
        }
    )
    assert _RULE.snapshot(script) == {
        "Info": {"Path": str(tmp_path)},
        "Run": {"IfSaveLogBundle": True, "LogBundlePath": str(tmp_path)},
    }


def test_reuse_one_installation_and_export_the_other(tmp_path: Path) -> None:
    existing = tmp_path / "existing"
    sample = existing / "ProjectA-logs-1.0-20261129-220000"
    sample.mkdir(parents=True)
    with ZipFile(sample / f"{sample.name}-part01.zip", "w") as bundle:
        bundle.writestr("before.log", "preserve")
    first = tmp_path / "first"
    first.mkdir()
    (first / "interface.json").write_text('{"name":"ProjectA","version":"1.0"}')
    second = tmp_path / "second"
    files = {
        "interface.json": '{"name":"ProjectB","version":"2.0"}',
        "debug/app.log": "current",
        "debug/agent/run.json": "{}",
        "debug/on_error/last.png": "screenshot",
        "config/profile.json": "{}",
    }
    for filename, contents in files.items():
        target = second / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(contents, encoding="utf-8")
    installations = [
        MaaEndInstallation(first, existing_exports=(existing,)),
        MaaEndInstallation(second),
        MaaEndInstallation(second),
    ]
    probe = resolve_log_bundles(installations, layout=_LAYOUT)
    assert probe.directories == [str(sample)]
    assert probe.needs_directory

    result = resolve_log_bundles(
        installations, layout=_LAYOUT, output_directory=tmp_path / "output"
    )
    assert result.directories[0] == str(sample)
    assert len(result.directories) == 2
    assert result.incomplete_count == 0
    [volume] = list(Path(result.directories[1]).glob("*.zip"))
    assert volume.name.startswith("ProjectB-logs-2.0-")
    with ZipFile(volume) as bundle:
        assert bundle.namelist() == [
            "app.log",
            "config/profile.json",
            "agent/run.json",
            "on_error/last.png",
        ]


def test_unloaded_installation_cannot_export_host_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_root = tmp_path / "host"
    actual_installation = tmp_path / "maaend"
    for directory in (app_root, actual_installation):
        logs = directory / "debug"
        logs.mkdir(parents=True)
        (logs / "runtime.log").write_text(directory.name, encoding="utf-8")
    config = app_root / "config"
    config.mkdir()
    (config / "settings.yaml").write_text("host-only", encoding="utf-8")
    monkeypatch.chdir(app_root)
    result = resolve_package_log_bundles(
        _RULE,
        [{"Info": {"Path": str(path)}} for path in (app_root, actual_installation)],
        diagnostic_root=app_root / "debug",
        output_directory=tmp_path / "output",
    )

    assert result.incomplete_count == 1
    [directory] = result.directories
    [volume] = list(Path(directory).glob("*.zip"))
    with ZipFile(volume) as bundle:
        assert bundle.namelist() == ["runtime.log"]
        assert bundle.read("runtime.log") == b"maaend"
