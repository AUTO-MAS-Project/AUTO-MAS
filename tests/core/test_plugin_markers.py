from pathlib import Path

import pytest
import tomli_w

from app.plugin.runtime import markers


def write_source(
    path: Path, plugin_id: str = "probe_adapter", *, keywords: list[str] | None = None
) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "pyproject.toml").write_text(
        tomli_w.dumps(
            {
                "project": {
                    "name": "probe-adapter",
                    "version": "1.0.0",
                    "keywords": keywords
                    if keywords is not None
                    else ["auto-mas-plugin", f"auto-mas-id:{plugin_id}"],
                }
            }
        ),
        encoding="utf-8",
    )
    return path


def write_dist_info(
    path: Path, plugin_id: str | None = "probe_adapter", *, name: str = "probe-adapter"
) -> Path:
    info = path / f"{name.replace('-', '_')}-1.0.dist-info"
    info.mkdir(parents=True, exist_ok=True)
    lines = ["Metadata-Version: 2.1", f"Name: {name}", "Version: 1.0.0"]
    if plugin_id is not None:
        lines.append(f"Keywords: auto-mas-plugin, auto-mas-id:{plugin_id}")
    (info / "METADATA").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return info


def test_detect_source_plugin_marker(tmp_path):
    project = write_source(tmp_path / "local")
    marker = markers.detect_plugin_marker(project)
    assert marker == markers.PluginMarker("local", project, "probe_adapter")


@pytest.mark.parametrize(
    "keywords",
    [
        None,
        [],
        ["auto-mas-plugin"],
        ["auto-mas-id:probe_adapter"],
        ["auto-mas-library", "auto-mas-id:probe_adapter"],
        ["auto-mas-plugin", "auto-mas-id:bad id"],
        ["auto-mas-plugin", "auto-mas-id:a", "auto-mas-id:b"],
    ],
)
def test_non_plugin_or_invalid_source_marker_ignored(tmp_path, keywords):
    project = tmp_path / "project"
    if keywords is None:
        project.mkdir()
        (project / "pyproject.toml").write_text(
            '[project]\nname = "probe-adapter"\nversion = "1.0.0"\n',
            encoding="utf-8",
        )
    else:
        write_source(project, keywords=keywords)
    assert markers.detect_plugin_marker(project) is None


def test_malformed_pyproject_is_not_a_marker(tmp_path):
    project = tmp_path / "broken"
    project.mkdir()
    (project / "pyproject.toml").write_text("[project\n", encoding="utf-8")
    assert markers.detect_plugin_marker(project) is None


def test_detect_installed_plugin_marker(tmp_path):
    info = write_dist_info(tmp_path)
    marker = markers.detect_plugin_marker(info)
    assert marker == markers.PluginMarker("installed", info, "probe_adapter")
    assert markers.detect_plugin_marker(tmp_path) is None


def test_non_plugin_dist_info_ignored(tmp_path):
    info = write_dist_info(tmp_path, plugin_id=None)
    assert markers.detect_plugin_marker(info) is None
    missing = tmp_path / "bare-1.0.dist-info"
    missing.mkdir()
    assert markers.detect_plugin_marker(missing) is None


def test_scan_plugin_markers_covers_source_monorepo_and_installed(tmp_path):
    root = tmp_path / "plugins"
    source = write_source(root / "single", "single_adapter")
    member = write_source(root / "monorepo" / "packages" / "member", "member_adapter")
    info = write_dist_info(root, "installed_adapter", name="installed-adapter")
    (root / "installed_adapter").mkdir()
    write_source(root / "not_plugin", keywords=["auto-mas-library"])
    markers_found = markers.scan_plugin_markers(root)
    assert {
        (item.source, item.path.resolve(), item.plugin_id) for item in markers_found
    } == {
        ("local", source.resolve(), "single_adapter"),
        ("local", member.resolve(), "member_adapter"),
        ("installed", info.resolve(), "installed_adapter"),
    }
    assert markers.scan_plugin_markers(tmp_path / "missing") == []
