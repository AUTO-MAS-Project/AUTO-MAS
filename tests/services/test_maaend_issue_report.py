"""MaaEnd 分卷导出在没有适配器运行环境时仍能使用。"""

from pathlib import Path
from zipfile import ZipFile

from app.services.maaend_issue_report import (
    MaaEndInstallation,
    SegmentedArchiveLayout,
    resolve_log_bundles,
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
