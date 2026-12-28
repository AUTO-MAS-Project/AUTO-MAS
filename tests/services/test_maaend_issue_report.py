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
    rule = MaaEndIssueReportRule(
        installation_path_field="Path",
        reuse_flag_field="IfSaveLogBundle",
        reuse_directory_field="LogBundlePath",
        default_reuse_directory="maaend",
        layout=_LAYOUT,
    )
    result = resolve_package_log_bundles(
        rule,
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


@pytest.mark.parametrize(
    ("info_key", "path_key", "run_key", "flag_key", "directory_key"),
    [
        ("info", "path", "run", "if_save_log_bundle", "log_bundle_path"),
        ("Info", "Path", "Run", "IfSaveLogBundle", "LogBundlePath"),
    ],
)
def test_package_rule_reads_persisted_fields_and_reuses_bundle(
    tmp_path: Path,
    info_key: str,
    path_key: str,
    run_key: str,
    flag_key: str,
    directory_key: str,
) -> None:
    installation = tmp_path / "installation"
    installation.mkdir()
    (installation / "interface.json").write_text(
        '{"name":"Project","version":"1.0"}', encoding="utf-8"
    )
    existing = tmp_path / "previous"
    bundle = existing / "Project-logs-1.0-20261129-220000"
    bundle.mkdir(parents=True)
    with ZipFile(bundle / f"{bundle.name}-part01.zip", "w") as archive:
        archive.writestr("before.log", "existing")
    rule = MaaEndIssueReportRule(
        installation_path_field="Path",
        reuse_flag_field="IfSaveLogBundle",
        reuse_directory_field="LogBundlePath",
        default_reuse_directory="maaend",
        layout=_LAYOUT,
    )
    result = resolve_package_log_bundles(
        rule,
        [
            {
                info_key: {path_key: str(installation)},
                run_key: {flag_key: True, directory_key: str(existing)},
            }
        ],
        diagnostic_root=tmp_path / "debug",
    )
    assert result.directories == [str(bundle)]
    assert not result.needs_directory
