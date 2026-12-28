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


@pytest.mark.parametrize("custom", [False, True])
@pytest.mark.parametrize("second_enabled", [True, False])
def test_shared_same_project_archives_require_separate_exports(
    tmp_path: Path, custom: bool, second_enabled: bool
) -> None:
    archive_root = tmp_path / ("custom" if custom else "maaend")
    old = archive_root / "Same-logs-1.0-20261129-220000"
    old.mkdir(parents=True)
    with ZipFile(old / f"{old.name}-part01.zip", "w") as bundle:
        bundle.writestr("app.log", "second-before-switch")

    scripts = []
    for name in ("first", "second"):
        install = tmp_path / name
        (install / "debug").mkdir(parents=True)
        (install / "interface.json").write_text('{"name":"Same","version":"1.0"}')
        (install / "debug" / "app.log").write_text(name)
        scripts.append(
            {
                "info": {"path": str(install)},
                "run": {
                    "if_save_log_bundle": name == "first" or second_enabled,
                    "log_bundle_path": str(archive_root) if custom else "",
                },
            }
        )

    # 两份配置指向同一物理安装仍可复用。
    same = resolve_package_log_bundles(
        _RULE, [scripts[0]] * 2, diagnostic_root=tmp_path
    )
    assert same.directories == [str(old)]
    assert not same.needs_directory

    # 关闭第二套安装的自动归档不会删除旧包，也不能让第一套安装认领它。
    probe = resolve_package_log_bundles(_RULE, scripts, diagnostic_root=tmp_path)
    assert probe.needs_directory
    assert not probe.directories
    exported = resolve_package_log_bundles(
        _RULE, scripts, diagnostic_root=tmp_path, output_directory=tmp_path / "output"
    )
    assert not exported.needs_directory
    assert not exported.incomplete_count
    assert len(set(exported.directories)) == 2
    for directory, expected in zip(
        exported.directories, (b"first", b"second"), strict=True
    ):
        [volume] = Path(directory).glob("*.zip")
        with ZipFile(volume) as bundle:
            assert bundle.namelist() == ["app.log"]
            assert bundle.read("app.log") == expected


@pytest.mark.parametrize("second_enabled", [True, False])
def test_ambiguous_latest_archive_does_not_hide_an_exclusive_one(
    tmp_path: Path, second_enabled: bool
):
    first, second = tmp_path / "first", tmp_path / "second"
    for install in (first, second):
        install.mkdir()
        (install / "interface.json").write_text('{"name":"Same","version":"1.0"}')
    shared = tmp_path / "shared" / "Same-logs-1.0-20261130-220000"
    private = tmp_path / "private" / "Same-logs-1.0-20261129-220000"
    for archive in (shared, private):
        archive.mkdir(parents=True)
        with ZipFile(archive / f"{archive.name}-part01.zip", "w") as bundle:
            bundle.writestr("app.log", archive.parent.name)
    result = resolve_log_bundles(
        [
            MaaEndInstallation(first, (shared.parent,)),
            MaaEndInstallation(first, (private.parent,)),
            MaaEndInstallation(second, (shared.parent,), reuse_enabled=second_enabled),
        ],
        layout=_LAYOUT,
    )
    assert result.needs_directory
    assert result.directories == [str(private)]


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
