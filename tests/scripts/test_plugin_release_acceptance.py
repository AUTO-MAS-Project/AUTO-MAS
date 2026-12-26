"""发行源配套验收：SDK 兼容范围、证据摘要、升级替换与批次状态口径。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import platform
import subprocess
import sys
import threading
import zipfile
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
for entry in (str(SCRIPTS), str(ROOT)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from packaging.tags import sys_tags  # noqa: E402
from packaging.utils import parse_wheel_filename  # noqa: E402
from packaging.version import Version  # noqa: E402
from plugin_acceptance import verify as verify_module  # noqa: E402
from plugin_acceptance.inputs import InputError, load_context  # noqa: E402
from plugin_acceptance.wheel_manifest import (  # noqa: E402
    SdkVersionMismatch,
    inspect_wheel,
)
from plugin_release_acceptance import _parser, main  # noqa: E402

from tests.wheel_support import write_record  # noqa: E402

HOST_SHA = "a" * 40


def _wheel(
    directory: Path,
    *,
    package: str = "sample-plugin",
    plugin_id: str | None = "sample_plugin",
    version: str = "1.0.0",
    core: str | None = ">=0.1.0",
    tag: str = "py3-none-any",
) -> Path:
    """生成合成插件或共享库 wheel。"""
    module = package.replace("-", "_")
    info = f"{module}-{version}.dist-info"
    keywords = (
        "auto-mas-plugin,auto-mas-id:" + plugin_id if plugin_id else "auto-mas-library"
    )
    requires = f"Requires-Dist: auto-mas-core{core}\n" if core else ""
    filename = f"{module}-{version}-{tag}.whl"
    path = directory / filename
    directory.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{module}/__init__.py", f"VERSION = {version!r}\n")
        archive.writestr(
            f"{info}/METADATA",
            "Metadata-Version: 2.1\n"
            f"Name: {package}\nVersion: {version}\nKeywords: {keywords}\n"
            f"{requires}\n",
        )
        archive.writestr(
            f"{info}/WHEEL",
            f"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: {tag}\n",
        )
        write_record(archive, info)
    return path


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _platform_tag() -> str:
    return (
        f"{platform.python_version()}-{platform.system().lower()}"
        f"-{platform.machine().lower()}"
    )


def _host(
    root: Path, *, sdk: str = "5.10.0b2.dev5", app_version: str = "v5.10.0-beta.2"
) -> Path:
    core = root / "plugins/auto_mas_core"
    core.mkdir(parents=True)
    (core / "pyproject.toml").write_text(
        f'[project]\nname = "auto_mas_core"\nversion = "{sdk}"\n', encoding="utf-8"
    )
    (root / "res").mkdir()
    (root / "res/version.json").write_text(
        json.dumps({"version": app_version}), encoding="utf-8"
    )
    return root


def _manifest(
    root: Path, plugins: dict[str, str], libraries: tuple[str, ...] = ()
) -> Path:
    lines = [
        "libraries = [" + ", ".join(f'"{lib}"' for lib in libraries) + "]",
        "[plugins]",
    ]
    lines.extend(f'{name} = "{plugin_id}"' for name, plugin_id in plugins.items())
    path = root / "packages.toml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _simple_page(links: list[tuple[str, str, dict[str, str]]]) -> str:
    anchors = []
    for href, filename, attrs in links:
        attr_text = "".join(f' {key}="{value}"' for key, value in attrs.items())
        anchors.append(f'<a href="{href}"{attr_text}>{filename}</a>')
    return "<!DOCTYPE html><html><body>" + "\n".join(anchors) + "</body></html>"


@contextmanager
def _serving(root: Path):
    handler = partial(SimpleHTTPRequestHandler, directory=str(root))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/simple/"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def _publish(
    root: Path,
    source: Path,
    package: str,
    wheels: list[tuple[Path, dict[str, str]]],
) -> None:
    """把 wheel 放进 Simple 目录并生成带 #sha256 的页面链接。"""
    dist = source / "files"
    dist.mkdir(parents=True, exist_ok=True)
    links = []
    for wheel, attrs in wheels:
        target = dist / wheel.name
        target.write_bytes(wheel.read_bytes())
        fragment = "".join(f"#{key}={value}" for key, value in attrs.items())
        links.append((f"../files/{wheel.name}{fragment}", wheel.name, {}))
    page = source / package
    page.mkdir(parents=True, exist_ok=True)
    (page / "index.html").write_text(_simple_page(links), encoding="utf-8")


def _evidence(
    root: Path,
    *,
    wheels: list[tuple[Path, str]],
    sdk: str = "5.10.0b2.dev5",
    host_sha: str = HOST_SHA,
    platform_tag: str | None = None,
    stage_status: dict[str, str] | None = None,
    blocked: bool = False,
    tool_error: bool = False,
    enforcement_mode: str = "enforce-strict",
    artifact_coverage: dict[str, dict[str, str]] | None = None,
) -> Path:
    provenance = []
    coverage: dict[str, dict[str, str]] = {}
    for wheel, sha in wheels:
        name, version, _, _ = parse_wheel_filename(wheel.name)
        raw_path = f"/tmp/{wheel.name}"
        provenance.append(
            {
                "path": raw_path,
                "kind": "local_wheel",
                "wheel_sha256": sha,
                "package_name": str(name),
                "version": str(version),
            }
        )
        coverage[raw_path] = {"BASE-S01": "PASS"}
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"evidence-{len(list(root.glob('evidence-*.json')))}.json"
    path.write_text(
        json.dumps(
            {
                "host_commit": host_sha,
                "host_core_version": sdk,
                "platform": platform_tag or _platform_tag(),
                "stage_status": stage_status
                or {"static": "PASS", "install": "PASS", "runtime": "PASS"},
                "enforcement_mode": enforcement_mode,
                "artifact_coverage": (
                    artifact_coverage if artifact_coverage is not None else coverage
                ),
                "blocked": blocked,
                "tool_error": tool_error,
                "provenance": provenance,
            }
        ),
        encoding="utf-8",
    )
    return path


def _args(host: Path, manifest: Path, source: str, *extra: str) -> list[str]:
    return [
        "--host-root",
        str(host),
        "--host-sha",
        HOST_SHA,
        "--manifest",
        str(manifest),
        "--source",
        source,
        *extra,
    ]


def test_inspect_wheel_checks_sdk_compatibility(tmp_path):
    exact = _wheel(tmp_path, version="2.0.0", core="==5.10.0b2.dev5")
    assert (
        inspect_wheel(exact, sdk_version="5.10.0b2.dev5").plugin_id == "sample_plugin"
    )
    ranged = _wheel(tmp_path / "r", version="2.0.0", core=">=5.9,<6")
    assert (
        inspect_wheel(ranged, sdk_version="5.10.0b2.dev5").plugin_id == "sample_plugin"
    )
    with pytest.raises(SdkVersionMismatch):
        inspect_wheel(ranged, sdk_version="6.0")
    with pytest.raises(SdkVersionMismatch):
        inspect_wheel(exact, sdk_version="5.10.0b2.dev6")
    helper = _wheel(tmp_path / "h", package="helper", plugin_id=None, core=">=1.0")
    assert inspect_wheel(helper, sdk_version="5.10.0b2.dev5").plugin_id is None


def test_full_batch_passes_with_matching_evidence_and_upgrade(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    old = _wheel(tmp_path / "build-old", version="1.0.0", core=">=0.1.0")
    new = _wheel(tmp_path / "build-new", version="2.0.0", core="==5.10.0b2.dev5")
    _publish(
        tmp_path,
        source,
        "sample-plugin",
        [
            (old, {"sha256": _sha256(old)}),
            (new, {"sha256": _sha256(new)}),
        ],
    )
    evidence = _evidence(tmp_path, wheels=[(new, _sha256(new))])
    downloads = tmp_path / "downloads"
    report_path = tmp_path / "report.json"

    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--stage",
                "candidate",
                "--expected-digests",
                str(evidence),
                "--upgrade-baseline",
                "sample-plugin==1.0.0",
                "--download-dir",
                str(downloads),
                "--report",
                str(report_path),
                "--require-complete",
            )
        )
    assert code == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    (row,) = report["packages"]
    assert row["status"] == "passed" and row["upgrade"] == "passed"
    assert row["sha256"] == _sha256(new)
    assert report["fullBatch"] is True
    assert (downloads / new.name).is_file()
    assert not (downloads / old.name).exists()


def _resolved(resolution: dict[str, str]):
    async def fake(ctx, wheels, work):
        return resolution

    return fake


def test_missing_evidence_is_pending_not_failed(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    new = _wheel(tmp_path / "build", version="2.0.0", core="==5.10.0b2.dev5")
    _publish(tmp_path, source, "sample-plugin", [(new, {"sha256": _sha256(new)})])
    downloads = tmp_path / "downloads"
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        code = main(_args(host, manifest, simple, "--report", str(tmp_path / "r.json")))
        strict = main(
            _args(
                host,
                manifest,
                simple,
                "--require-complete",
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    assert code == 0
    assert strict == 1
    report = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    (row,) = report["packages"]
    assert row["status"] == "pending"
    assert row["reason"] == "awaiting_evidence"
    assert row["version"] == "2.0.0"
    assert report["resolution"] == {"status": "skipped", "reason": "incomplete_batch"}
    assert not downloads.exists()


def test_automatic_source_retries_baseline_and_dependency_gaps(tmp_path, monkeypatch):
    from plugin_acceptance import batch

    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    old = _wheel(tmp_path / "old", version="1.0.0", core=">=0.1.0")
    new = _wheel(tmp_path / "new", version="2.0.0", core="==5.10.0b2.dev5")
    source = tmp_path / "simple"
    _publish(tmp_path, source / "recent", "sample-plugin", [(new, {})])
    for folder in (source / "stale", source / "complete"):
        _publish(tmp_path, folder, "sample-plugin", [(old, {}), (new, {})])
    evidence = _evidence(tmp_path, wheels=[(new, _sha256(new))])
    report = tmp_path / "report.json"
    original = batch.run_uv

    async def run_uv(args, **kwargs):
        if "compile" in args and args[args.index("--index-url") + 1].endswith(
            "/stale/"
        ):
            return subprocess.CompletedProcess(
                args,
                1,
                "",
                "No solution found: Because all versions of a depend on b==2",
            )
        return await original(args, **kwargs)

    monkeypatch.setattr(batch, "run_uv", run_uv)
    with _serving(tmp_path) as simple:
        sources = [simple + name + "/" for name in ("recent", "stale", "complete")]
        monkeypatch.setattr(verify_module, "source_candidates", lambda: sources)
        args = _args(host, manifest, simple)[:-2]
        assert (
            main(
                [
                    *args,
                    "--expected-digests",
                    str(evidence),
                    "--upgrade-baseline",
                    "sample-plugin==1.0.0",
                    "--report",
                    str(report),
                    "--require-complete",
                ]
            )
            == 0
        )
    assert json.loads(report.read_text(encoding="utf-8"))["source"] == sources[-1]


def test_default_source_rotates_without_mixing_reports(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    wheel = _wheel(tmp_path / "build", version="2.0.0", core="==5.10.0b2.dev5")
    _publish(tmp_path, tmp_path / "simple", "sample-plugin", [(wheel, {})])
    report = tmp_path / "r.json"
    with _serving(tmp_path) as simple:
        monkeypatch.setattr(
            verify_module, "source_candidates", lambda: [simple + "missing/", simple]
        )
        args = _args(host, manifest, simple)
        del args[-2:]
        assert main([*args, "--report", str(report)]) == 0
    result = json.loads(report.read_text(encoding="utf-8"))
    assert result["source"] == simple
    assert result["packages"][0]["version"] == "2.0.0"


def test_evidence_digest_mismatch_fails_batch(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    wheel = _wheel(tmp_path / "build", version="2.0.0", core="==5.10.0b2.dev5")
    _publish(tmp_path, source, "sample-plugin", [(wheel, {})])
    evidence = _evidence(tmp_path, wheels=[(wheel, "0" * 64)])
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--expected-digests",
                str(evidence),
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    assert code == 1
    report = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    (row,) = report["packages"]
    assert row["status"] == "failed" and row["reason"] == "digest_mismatch"
    assert report["resolution"]["reason"] == "existing_failures"


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"tool_error": True}, "未通过"),
        ({"blocked": True}, "未通过"),
        ({"stage_status": {"static": "FAIL", "install": "PASS"}}, "含失败或工具错误"),
        ({"host_sha": "b" * 40}, "宿主提交"),
        ({"sdk": "5.10.0b1"}, "SDK"),
        ({"platform_tag": "3.12-plan9-sparc"}, "平台"),
        (
            {"stage_status": {"static": "NOT_RUN", "install": "PASS"}},
            "evidence_incomplete",
        ),
        (
            {"stage_status": {"static": "PASS", "install": "PASS", "runtime": "FAIL"}},
            "含失败或工具错误",
        ),
        ({"enforcement_mode": "shadow"}, "evidence_not_strict"),
        ({"artifact_coverage": {}}, "evidence_coverage_incomplete"),
    ],
)
def test_invalid_evidence_rejected_before_download(tmp_path, overrides, message):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    wheel = _wheel(tmp_path / "build", version="2.0.0", core="==5.10.0b2.dev5")
    evidence = _evidence(tmp_path, wheels=[(wheel, _sha256(wheel))], **overrides)
    args = _parser().parse_args(
        _args(
            host,
            manifest,
            "https://example.test/simple/",
            "--expected-digests",
            str(evidence),
        )
    )
    with pytest.raises(InputError, match=message):
        load_context(args)


def test_prefers_native_wheel_over_universal_and_reports_platform_priority(
    tmp_path, monkeypatch
):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    tag = str(next(iter(sys_tags())))
    native = _wheel(
        tmp_path / "native", version="2.0.0", core="==5.10.0b2.dev5", tag=tag
    )
    universal = _wheel(tmp_path / "universal", version="2.0.0", core="==5.10.0b2.dev5")
    _publish(
        tmp_path,
        source,
        "sample-plugin",
        [
            (native, {"sha256": _sha256(native)}),
            (universal, {"sha256": _sha256(universal)}),
        ],
    )
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        main(_args(host, manifest, simple, "--report", str(tmp_path / "r.json")))
    report = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    (row,) = report["packages"]
    assert row["filename"] == native.name


def test_upgrade_must_strictly_increase_version(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    wheel = _wheel(tmp_path / "build", version="2.0.0", core="==5.10.0b2.dev5")
    _publish(tmp_path, source, "sample-plugin", [(wheel, {})])
    evidence = _evidence(tmp_path, wheels=[(wheel, _sha256(wheel))])
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--expected-digests",
                str(evidence),
                "--upgrade-baseline",
                "sample-plugin==2.0.0",
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    assert code == 1
    (row,) = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["packages"]
    assert row["status"] == "failed" and row["reason"] == "upgrade_not_newer"


def test_dependency_unresolved_marks_ready_rows_failed(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(
        tmp_path,
        {"first-plugin": "first_plugin", "second-plugin": "second_plugin"},
    )
    source = tmp_path / "simple"
    wheels = {}
    for name, plugin_id in (
        ("first-plugin", "first_plugin"),
        ("second-plugin", "second_plugin"),
    ):
        old = _wheel(
            tmp_path / f"old-{name}",
            package=name,
            plugin_id=plugin_id,
            version="1.0.0",
            core=">=0.1.0",
        )
        new = _wheel(
            tmp_path / f"new-{name}",
            package=name,
            plugin_id=plugin_id,
            version="2.0.0",
            core="==5.10.0b2.dev5",
        )
        _publish(
            tmp_path,
            source,
            name,
            [(old, {"sha256": _sha256(old)}), (new, {"sha256": _sha256(new)})],
        )
        wheels[new.name] = new
    evidence = _evidence(
        tmp_path, wheels=[(wheel, _sha256(wheel)) for wheel in wheels.values()]
    )
    monkeypatch.setattr(
        verify_module,
        "resolve_batch",
        _resolved({"status": "dependency_unresolved"}),
    )
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--expected-digests",
                str(evidence),
                "--upgrade-baseline",
                "first-plugin==1.0.0",
                "--upgrade-baseline",
                "second-plugin==1.0.0",
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    assert code == 1
    report = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert report["resolution"] == {"status": "dependency_unresolved"}
    for row in report["packages"]:
        assert row["status"] == "failed"
        assert row["reason"] == "dependency_unresolved"
        assert row["dependencies"] == "failed"
        assert row["evidence"] == "matched" and row["upgrade"] == "passed"


def test_resolution_tool_error_keeps_rows_pending(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    old = _wheel(tmp_path / "old", version="1.0.0", core=">=0.1.0")
    new = _wheel(tmp_path / "new", version="2.0.0", core="==5.10.0b2.dev5")
    _publish(
        tmp_path,
        source,
        "sample-plugin",
        [(old, {"sha256": _sha256(old)}), (new, {"sha256": _sha256(new)})],
    )
    evidence = _evidence(tmp_path, wheels=[(new, _sha256(new))])
    monkeypatch.setattr(
        verify_module,
        "resolve_batch",
        _resolved({"status": "tool_error", "reason": "uv missing"}),
    )
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--expected-digests",
                str(evidence),
                "--upgrade-baseline",
                "sample-plugin==1.0.0",
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    assert code == 1
    report = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    (row,) = report["packages"]
    assert row["status"] == "pending" and row["reason"] == "dependencies_not_run"
    assert row["evidence"] == "matched" and row["upgrade"] == "passed"
    assert report["resolution"]["status"] == "tool_error"


def test_release_stage_rejects_dev_sdk(tmp_path):
    host = _host(tmp_path / "host", sdk="5.10.0b2.dev5", app_version="v5.10.0-beta.1")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    args = _parser().parse_args(
        _args(host, manifest, "https://example.test/simple/", "--stage", "release")
    )
    with pytest.raises(InputError):
        load_context(args)


def test_release_stage_accepts_matching_release_version(tmp_path):
    host = _host(tmp_path / "host", sdk="5.10.0b1", app_version="v5.10.0-beta.1")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    args = _parser().parse_args(
        _args(host, manifest, "https://example.test/simple/", "--stage", "release")
    )
    ctx = load_context(args)
    assert ctx.strict is True
    assert str(ctx.sdk) == "5.10.0b1"


def test_non_empty_download_dir_rejected(tmp_path):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (downloads / "old.whl").write_bytes(b"stale")
    args = _parser().parse_args(
        _args(
            host,
            manifest,
            "https://example.test/simple/",
            "--download-dir",
            str(downloads),
        )
    )
    with pytest.raises(InputError, match="必须为空"):
        load_context(args)


@pytest.mark.parametrize(
    ("returncode", "detail", "expected"),
    [
        (0, "", "passed"),
        (1, "No solution found: dependencies", "dependency_unresolved"),
        (2, "cache error", "tool_error"),
    ],
)
def test_resolve_batch_classifies_uv_outcome(
    tmp_path, monkeypatch, returncode, detail, expected
):
    from types import SimpleNamespace

    from plugin_acceptance import batch as batch_module

    ctx = SimpleNamespace(
        sdk="5.10.0b2.dev5",
        source="https://example.test/simple/",
        host_root=tmp_path,
    )
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")

    async def locked_dependencies(**kwargs):
        return ["dep==1.0"]

    async def fake_run_uv(args, *, timeout, env=None):
        return SimpleNamespace(returncode=returncode, stdout="", stderr=detail)

    monkeypatch.setattr(
        batch_module.precheck, "locked_dependencies", locked_dependencies
    )
    monkeypatch.setattr(
        batch_module.precheck,
        "locked_host_metadata",
        lambda lockfile, dependencies: {},
    )
    monkeypatch.setattr(batch_module, "run_uv", fake_run_uv)
    wheel = _wheel(tmp_path / "w", version="2.0.0", core="==5.10.0b2.dev5")
    result = __import__("asyncio").run(
        batch_module.resolve_batch(ctx, [("sample-plugin", wheel)], tmp_path / "work")
    )
    assert result["status"] == expected


def test_parse_wheel_links_reads_pep658_and_yanked():
    from app.plugin.runtime.market_index import parse_simple_wheel_links

    page = (
        '<a href="https://files.test/a-1.0-py3-none-any.whl#sha256=' + "a" * 64 + '"'
        ' data-core-metadata="sha256=' + "b" * 64 + '">a-1.0</a>'
        '<a href="https://files.test/a-1.1-py3-none-any.whl" data-yanked="broken">a-1.1</a>'
        '<a href="https://files.test/a-1.2.tar.gz">sdist</a>'
    )
    links = parse_simple_wheel_links(page, "https://index.test/simple/a/", "a")
    assert [link.filename for link in links] == [
        "a-1.0-py3-none-any.whl",
        "a-1.1-py3-none-any.whl",
    ]
    first, second = links
    assert first.sha256 == "a" * 64
    assert first.metadata_hash == ("sha256", "b" * 64)
    assert first.yanked is False
    assert second.yanked is True
    assert second.metadata_hash is None


def test_metadata_url_keeps_query_after_path_extension():
    from plugin_acceptance.source import metadata_url

    assert (
        metadata_url("https://files.test/pkg-1.0-py3-none-any.whl?token=1#sha256=abc")
        == "https://files.test/pkg-1.0-py3-none-any.whl.metadata?token=1"
    )


def test_fetch_metadata_rejects_digest_mismatch_and_undeclared_sidecar():
    import asyncio

    import httpx
    from packaging.tags import Tag
    from plugin_acceptance.source import SimpleWheelLink, fetch_metadata

    link = SimpleWheelLink(
        url="https://files.test/a-1.0-py3-none-any.whl",
        filename="a-1.0-py3-none-any.whl",
        version=Version("1.0"),
        tags=frozenset({Tag("py3", "none", "any")}),
        yanked=False,
        sha256=None,
        metadata_hash=("sha256", "0" * 64),
    )
    good = b"Metadata-Version: 2.1\nName: a\nVersion: 1.0\n"
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, content=good)

    async def run(target):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await fetch_metadata(client, target)

    assert asyncio.run(run(link)) is None
    assert seen == ["https://files.test/a-1.0-py3-none-any.whl.metadata"]
    no_decl = SimpleWheelLink(**{**link.__dict__, "metadata_hash": None})
    assert asyncio.run(run(no_decl)) is None
    assert len(seen) == 1


def test_resolve_batch_writes_locked_host_metadata_and_protects_core(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from plugin_acceptance import batch as batch_module

    calls = []

    def fake_write(directory, name, version, raw_meta):
        calls.append((name, version))
        return Path(directory) / f"{name}-{version}-py3-none-any.whl"

    async def locked_dependencies(**kwargs):
        return ["dep==1.0"]

    async def fake_run_uv(args, *, timeout, env=None):
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(
        batch_module.precheck, "locked_dependencies", locked_dependencies
    )
    monkeypatch.setattr(
        batch_module.precheck,
        "locked_host_metadata",
        lambda lockfile, dependencies: {
            "auto-mas-core": (
                "9.9.9",
                "Metadata-Version: 2.1\nName: auto-mas-core\nVersion: 9.9.9\n",
            ),
            "dep": ("1.0", "Metadata-Version: 2.1\nName: dep\nVersion: 1.0\n"),
        },
    )
    monkeypatch.setattr(batch_module.precheck, "write_raw_metadata_wheel", fake_write)
    monkeypatch.setattr(batch_module, "run_uv", fake_run_uv)
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    ctx = SimpleNamespace(
        sdk="5.10.0b2.dev5",
        source="https://example.test/simple/",
        host_root=tmp_path,
    )
    wheel = _wheel(tmp_path / "w", version="2.0.0", core="==5.10.0b2.dev5")
    result = asyncio.run(
        batch_module.resolve_batch(ctx, [("sample-plugin", wheel)], tmp_path / "work")
    )
    assert result["status"] == "passed"
    assert calls == [("dep", "1.0")]


def test_resolve_batch_tool_error_when_host_metadata_write_fails(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from plugin_acceptance import batch as batch_module

    ctx = SimpleNamespace(
        sdk="5.10.0b2.dev5",
        source="https://example.test/simple/",
        host_root=tmp_path,
    )
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")

    async def locked_dependencies(**kwargs):
        return ["dep==1.0"]

    monkeypatch.setattr(
        batch_module.precheck, "locked_dependencies", locked_dependencies
    )
    monkeypatch.setattr(
        batch_module.precheck,
        "locked_host_metadata",
        lambda lockfile, dependencies: {
            "dep": ("1.0", "Metadata-Version: 2.1\nName: dep\nVersion: 1.0\n"),
            "broken": ("bad", "Metadata-Version: 2.1\nName: broken\n"),
        },
    )
    wheel = _wheel(tmp_path / "w", version="2.0.0", core="==5.10.0b2.dev5")
    result = __import__("asyncio").run(
        batch_module.resolve_batch(ctx, [("sample-plugin", wheel)], tmp_path / "work")
    )
    assert result["status"] == "tool_error"
    assert "broken" in result["reason"]


def test_manifest_shape_error_and_non_string_stage_status_rejected(tmp_path):
    host = _host(tmp_path / "host")
    broken = tmp_path / "broken.toml"
    broken.write_text('plugins = "not-a-table"\nlibraries = []\n', encoding="utf-8")
    args = _parser().parse_args(_args(host, broken, "https://example.test/simple/"))
    with pytest.raises(InputError, match="plugins"):
        load_context(args)

    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    evidence = tmp_path / "evidence.json"
    evidence.write_text(
        json.dumps(
            {
                "host_commit": HOST_SHA,
                "host_core_version": "5.10.0b2.dev5",
                "platform": _platform_tag(),
                "stage_status": {"static": ["FAIL"]},
                "provenance": [],
            }
        ),
        encoding="utf-8",
    )
    # 非字符串状态值是畸形证据，必须以 InputError 拒绝而不是被当作无失败放行。
    with pytest.raises(InputError, match="stage_status"):
        load_context(
            _parser().parse_args(
                _args(
                    host,
                    manifest,
                    "https://example.test/simple/",
                    "--expected-digests",
                    str(evidence),
                )
            )
        )


def test_yanked_only_version_is_pending_with_yanked_reason(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    new = _wheel(tmp_path / "build", version="2.0.0", core="==5.10.0b2.dev5")
    dist = source / "files"
    dist.mkdir(parents=True)
    (dist / new.name).write_bytes(new.read_bytes())
    page = source / "sample-plugin"
    page.mkdir(parents=True)
    (page / "index.html").write_text(
        _simple_page(
            [(f"../files/{new.name}", new.name, {"data-yanked": "retracted"})]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--require-complete",
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    assert code == 1
    (row,) = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["packages"]
    assert row["status"] == "pending" and row["reason"] == "yanked"


def test_filename_safety_rejects_path_traversal():
    from plugin_acceptance.inputs import filename_safe

    assert filename_safe("auto_mas_probe-1.0-py3-none-any.whl")
    for unsafe in ("", "../evil.whl", "a/b.whl", "a\\b.whl", ".."):
        assert not filename_safe(unsafe)


def test_workflow_exposes_evidence_manifest_and_package_inputs():
    import yaml

    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/plugin-acceptance.yml").read_text(encoding="utf-8")
    )
    steps = {
        step.get("id") or step["name"]: step
        for step in workflow["jobs"]["accept"]["steps"]
    }
    triggers = workflow.get("on") or workflow.get(True)
    dispatch_inputs = triggers["workflow_dispatch"]["inputs"]
    call_inputs = triggers["workflow_call"]["inputs"]
    for name in (
        "evidence_manifest",
        "expected_digest_artifact",
        "expected_digest_run_id",
        "packages",
        "upgrade_baseline",
    ):
        assert name in dispatch_inputs, name
        assert name in call_inputs, name
    # 参数校验步骤绑定 stage 环境变量；发行版本校验统一在 CLI --stage release 完成。
    assert steps["校验宿主提交与阶段参数"]["env"]["STAGE"] == "${{ inputs.stage }}"
    assert "res/version.json" not in steps["host"]["run"]
    evidence = steps["evidence"]
    assert evidence["if"] == (
        "${{ inputs.wheel_source == 'release' && "
        "(inputs.expected_digest_artifact != '' || inputs.evidence_manifest != '') }}"
    )
    assert "evidence_manifest" in json.dumps(evidence["env"])
    # 证据按逗号分隔逐项下载，支持精确名与 Go filepath.Match 通配。
    assert "--pattern" in evidence["run"] and "--name" in evidence["run"]
    assert "Contains('*')" not in evidence["run"]
    # 手动触发时仅在使用 expected_digest_artifact 或 manifest 条目省略 run_id 时要求运行编号。
    run_id_input = dispatch_inputs["expected_digest_run_id"]
    assert "省略 run_id" in run_id_input["description"]
    assert "expected_digest_artifact" in run_id_input["description"]
    assert "EXPECTED_DIGEST_RUN_ID" in evidence["env"]
    assert "workflow_dispatch" in evidence["run"]


def test_fetch_metadata_missing_sidecar_returns_none():
    import asyncio

    import httpx
    from packaging.tags import Tag
    from plugin_acceptance.source import SimpleWheelLink, fetch_metadata

    link = SimpleWheelLink(
        url="https://files.test/a-1.0-py3-none-any.whl",
        filename="a-1.0-py3-none-any.whl",
        version=Version("1.0"),
        tags=frozenset({Tag("py3", "none", "any")}),
        yanked=False,
        sha256=None,
        metadata_hash=("", ""),
    )

    def handler(request):
        return httpx.Response(404)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await fetch_metadata(client, link)

    assert asyncio.run(run()) is None


def test_evidence_filename_only_on_other_platform_reported_as_evidence_incompatible(
    tmp_path,
):
    from packaging.tags import Tag
    from plugin_acceptance.source import SimpleWheelLink
    from plugin_acceptance.verify import _select_from_evidence

    foreign = SimpleWheelLink(
        url="https://files.test/sample_plugin-2.0.0-cp311-cp311-macosx_11_0_arm64.whl",
        filename="sample_plugin-2.0.0-cp311-cp311-macosx_11_0_arm64.whl",
        version=Version("2.0.0"),
        tags=frozenset({Tag("cp311", "cp311", "macosx_11_0_arm64")}),
        yanked=False,
        sha256=None,
    )

    class Entry:
        filename = foreign.filename
        sha256 = "0" * 64

    class Selection:
        libraries: set[str] = set()
        expected_ids = {"sample-plugin": "sample_plugin"}

    result = asyncio.run(
        _select_from_evidence(
            type(
                "Ctx",
                (),
                {"sdk": Version("5.10.0b2.dev5"), "selection": Selection()},
            )(),
            {},
            "sample-plugin",
            Entry(),
            [],
            [foreign],
            None,
            tmp_path / "staging",
        )
    )
    assert result == (None, None, "evidence_incompatible")


def test_directory_evidence_skips_other_platform_reports(tmp_path):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    wheel = _wheel(tmp_path / "build", version="2.0.0", core="==5.10.0b2.dev5")
    directory = tmp_path / "acceptance-evidence"
    (directory / "current").mkdir(parents=True)
    (directory / "other").mkdir()
    current = _evidence(directory / "current", wheels=[(wheel, _sha256(wheel))])
    current.rename(directory / "current/plugin-compliance.json")
    other_platform = (
        "3.12-linux-x86_64" if sys.platform == "win32" else "3.12-windows-amd64"
    )
    foreign = directory / "other/plugin-compliance.json"
    foreign.write_text(
        json.dumps(
            {
                "host_commit": HOST_SHA,
                "host_core_version": "5.10.0b2.dev5",
                "platform": other_platform,
                "stage_status": {"static": "PASS", "runtime": "PASS"},
                "blocked": False,
                "tool_error": False,
                "provenance": [],
            }
        ),
        encoding="utf-8",
    )
    ctx = load_context(
        _parser().parse_args(
            _args(
                host,
                manifest,
                "https://example.test/simple/",
                "--expected-digests",
                str(directory),
            )
        )
    )
    entries = ctx.evidence["sample-plugin"]
    assert len(entries) == 1 and entries[0].sha256 == _sha256(wheel)

    # 显式单文件仍按平台严格校验。
    with pytest.raises(InputError, match="平台"):
        load_context(
            _parser().parse_args(
                _args(
                    host,
                    manifest,
                    "https://example.test/simple/",
                    "--expected-digests",
                    str(foreign),
                )
            )
        )


def test_query_failure_is_failed_not_pending(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})

    async def failing_fetch(client, source, package):
        return [], "query_failed"

    monkeypatch.setattr(
        __import__("plugin_acceptance.verify", fromlist=["x"]),
        "fetch_links",
        failing_fetch,
    )
    code = main(
        _args(
            host,
            manifest,
            "https://example.test/simple/",
            "--report",
            str(tmp_path / "r.json"),
        )
    )
    assert code == 1
    (row,) = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["packages"]
    assert row["status"] == "failed" and row["reason"] == "query_failed"


def test_empty_manifest_rejected(tmp_path):
    host = _host(tmp_path / "host")
    manifest = tmp_path / "empty.toml"
    manifest.write_text("libraries = []\n[plugins]\n", encoding="utf-8")
    args = _parser().parse_args(_args(host, manifest, "https://example.test/simple/"))
    with pytest.raises(InputError, match="不能为空"):
        load_context(args)


def test_report_write_failure_does_not_deliver_downloads(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    old = _wheel(tmp_path / "old", version="1.0.0", core=">=0.1.0")
    new = _wheel(tmp_path / "new", version="2.0.0", core="==5.10.0b2.dev5")
    _publish(
        tmp_path,
        source,
        "sample-plugin",
        [(old, {"sha256": _sha256(old)}), (new, {"sha256": _sha256(new)})],
    )
    evidence = _evidence(tmp_path, wheels=[(new, _sha256(new))])
    downloads = tmp_path / "downloads"
    report_path = tmp_path / "missing-dir" / "report.json"
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--expected-digests",
                str(evidence),
                "--upgrade-baseline",
                "sample-plugin==1.0.0",
                "--download-dir",
                str(downloads),
                "--report",
                str(report_path),
            )
        )
    assert code == 2
    assert not downloads.exists()


def test_source_with_credentials_rejected(tmp_path):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    args = _parser().parse_args(
        _args(host, manifest, "https://user:secret@example.test/simple/")
    )
    with pytest.raises(InputError, match="用户名或密码"):
        load_context(args)


def test_manifest_reader_rejects_source_key_mismatch(tmp_path):
    from plugin_acceptance.wheel_manifest import read_wheel_manifest

    wheel = _wheel(tmp_path / "b", version="2.0.0", core=">=0.1.0")
    with pytest.raises(ValueError, match="来源键"):
        read_wheel_manifest({"_wrong": wheel})

    # 页面与 sidecar 体积守卫存在。
    from plugin_acceptance import source as source_module

    assert source_module.MAX_METADATA_BYTES > 0


def _corrupt_metadata_stream(wheel: Path) -> None:
    """把 wheel 内 METADATA 条目的压缩数据翻转一个字节，制造损坏的压缩流。"""
    data = bytearray(wheel.read_bytes())
    marker = b"METADATA"
    name_pos = data.find(marker)
    assert name_pos > 0
    # 本地文件头：Find where filename begins, then skip filename and locate data.
    header_pos = data.rfind(b"PK\x03\x04", 0, name_pos)
    assert header_pos >= 0
    name_len = int.from_bytes(data[header_pos + 26 : header_pos + 28], "little")
    extra_len = int.from_bytes(data[header_pos + 28 : header_pos + 30], "little")
    data_start = header_pos + 30 + name_len + extra_len
    data[data_start + 2] ^= 0xFF
    wheel.write_bytes(bytes(data))


def test_inspect_wheel_damaged_compressed_metadata_is_metadata_invalid(tmp_path):
    from plugin_acceptance.wheel_manifest import PluginMetadataError, inspect_wheel

    wheel = tmp_path / "sample_plugin-2.0.0-py3-none-any.whl"
    info = "sample_plugin-2.0.0.dist-info"
    with zipfile.ZipFile(wheel, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            f"{info}/METADATA",
            "Metadata-Version: 2.1\nName: sample-plugin\nVersion: 2.0.0\n" * 20,
        )
        write_record(archive, info)
    _corrupt_metadata_stream(wheel)
    with pytest.raises(PluginMetadataError, match="无法读取 wheel"):
        inspect_wheel(wheel)

    # 主流程应按 metadata_invalid 记录而不是崩溃并跳过报告。
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    dist = source / "files"
    dist.mkdir(parents=True)
    (dist / wheel.name).write_bytes(wheel.read_bytes())
    page = source / "sample-plugin"
    page.mkdir(parents=True)
    (page / "index.html").write_text(
        _simple_page([(f"../files/{wheel.name}", wheel.name, {})]),
        encoding="utf-8",
    )
    report_path = tmp_path / "r.json"
    with _serving(tmp_path) as simple:
        code = main(_args(host, manifest, simple, "--report", str(report_path)))
    assert code == 1
    (row,) = json.loads(report_path.read_text(encoding="utf-8"))["packages"]
    assert row["status"] == "failed" and row["reason"] == "metadata_invalid"


def test_inspect_wheel_rejects_oversize_metadata(tmp_path, monkeypatch):
    from plugin_acceptance import wheel_manifest
    from plugin_acceptance.wheel_manifest import PluginMetadataError, inspect_wheel

    wheel = _wheel(tmp_path, version="2.0.0", core="==5.10.0b2.dev5")
    monkeypatch.setattr(wheel_manifest, "MAX_METADATA_BYTES", 10)
    with pytest.raises(PluginMetadataError, match="超过 8 MB"):
        inspect_wheel(wheel)


def test_missing_package_is_pending_not_published(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    source.mkdir()
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--require-complete",
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    assert code == 1
    (row,) = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["packages"]
    assert row["status"] == "pending" and row["reason"] == "not_published"


def test_upgrade_baseline_unavailable_and_identity_unconfirmed(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    old = _wheel(tmp_path / "old", version="1.0.0", core=">=0.1.0")
    old_other = _wheel(
        tmp_path / "old-other",
        version="0.5.0",
        core=">=0.1.0",
        plugin_id="other_plugin",
    )
    new = _wheel(tmp_path / "new", version="2.0.0", core="==5.10.0b2.dev5")
    _publish(
        tmp_path,
        source,
        "sample-plugin",
        [
            (old, {"sha256": _sha256(old)}),
            (old_other, {"sha256": _sha256(old_other)}),
            (new, {"sha256": _sha256(new)}),
        ],
    )
    evidence = _evidence(tmp_path, wheels=[(new, _sha256(new))])
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--expected-digests",
                str(evidence),
                "--upgrade-baseline",
                "sample-plugin==9.9.9",
                "--report",
                str(tmp_path / "missing.json"),
            )
        )
        identity = main(
            _args(
                host,
                manifest,
                simple,
                "--expected-digests",
                str(evidence),
                "--upgrade-baseline",
                "sample-plugin==0.5.0",
                "--report",
                str(tmp_path / "identity.json"),
            )
        )
    assert code == 0 and identity == 0
    missing = json.loads((tmp_path / "missing.json").read_text(encoding="utf-8"))[
        "packages"
    ][0]
    assert missing["status"] == "pending"
    assert missing["reason"] == "upgrade_baseline_unavailable"
    unconfirmed = json.loads((tmp_path / "identity.json").read_text(encoding="utf-8"))[
        "packages"
    ][0]
    assert unconfirmed["status"] == "pending"
    assert unconfirmed["reason"] == "upgrade_baseline_identity_unconfirmed"


def test_release_stage_rejects_version_sdk_mismatch(tmp_path):
    host = _host(tmp_path / "host", sdk="5.10.0b1", app_version="v5.10.0-beta.2")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    args = _parser().parse_args(
        _args(host, manifest, "https://example.test/simple/", "--stage", "release")
    )
    with pytest.raises(InputError, match="不一致"):
        load_context(args)


def test_directory_evidence_skips_failed_reports_from_other_platform(tmp_path):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    wheel = _wheel(tmp_path / "build", version="2.0.0", core="==5.10.0b2.dev5")
    directory = tmp_path / "acceptance-evidence"
    (directory / "current").mkdir(parents=True)
    (directory / "other").mkdir()
    (directory / "current/plugin-compliance.json").write_text(
        _evidence(directory / "current", wheels=[(wheel, _sha256(wheel))]).read_text(
            encoding="utf-8"
        ),
        encoding="utf-8",
    )
    other_platform = (
        "3.12-linux-x86_64" if sys.platform == "win32" else "3.12-windows-amd64"
    )
    # 其它平台的报告含 FAIL/tool_error/blocked 与旧宿主提交，应被平台筛选先跳过。
    (directory / "other/plugin-compliance.json").write_text(
        json.dumps(
            {
                "host_commit": "b" * 40,
                "host_core_version": "5.10.0b1",
                "platform": other_platform,
                "stage_status": {"static": "FAIL"},
                "blocked": True,
                "tool_error": True,
                "provenance": [],
            }
        ),
        encoding="utf-8",
    )
    ctx = load_context(
        _parser().parse_args(
            _args(
                host,
                manifest,
                "https://example.test/simple/",
                "--expected-digests",
                str(directory),
            )
        )
    )
    entries = ctx.evidence["sample-plugin"]
    assert len(entries) == 1 and entries[0].sha256 == _sha256(wheel)


def _publish_package(tmp_path, source, package, plugin_id, versions):
    """按 (旧版本, 旧core) / (新版本) 发布并返回新旧 wheel。"""
    old = _wheel(
        tmp_path / f"old-{package}",
        package=package,
        plugin_id=plugin_id,
        version=versions[0],
        core=">=0.1.0",
    )
    new = _wheel(
        tmp_path / f"new-{package}",
        package=package,
        plugin_id=plugin_id,
        version=versions[1],
        core="==5.10.0b2.dev5",
    )
    _publish(
        tmp_path,
        source,
        package,
        [(old, {"sha256": _sha256(old)}), (new, {"sha256": _sha256(new)})],
    )
    return old, new


def test_subset_acceptance_not_blocked_by_other_packages(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(
        tmp_path, {"first-plugin": "first_plugin", "second-plugin": "second_plugin"}
    )
    source = tmp_path / "simple"
    old, new = _publish_package(
        tmp_path, source, "first-plugin", "first_plugin", ("1.0.0", "2.0.0")
    )
    evidence = _evidence(tmp_path, wheels=[(new, _sha256(new))])
    downloads = tmp_path / "downloads"
    report_path = tmp_path / "report.json"
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--package",
                "first-plugin",
                "--expected-digests",
                str(evidence),
                "--upgrade-baseline",
                "first-plugin==1.0.0",
                "--download-dir",
                str(downloads),
                "--report",
                str(report_path),
                "--require-complete",
            )
        )
    assert code == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert [row["packageName"] for row in report["packages"]] == ["first-plugin"]
    assert report["packages"][0]["status"] == "passed"
    assert report["fullBatch"] is False
    assert (downloads / new.name).is_file()
    assert not (downloads / old.name).exists()


@pytest.mark.parametrize("automatic", [False, True])
def test_full_batch_missing_package_still_resolves_and_delivers_ready_subset(
    tmp_path, monkeypatch, automatic
):
    host = _host(tmp_path / "host")
    manifest = _manifest(
        tmp_path, {"first-plugin": "first_plugin", "second-plugin": "second_plugin"}
    )
    source = tmp_path / "simple"
    old, new = _publish_package(
        tmp_path, source, "first-plugin", "first_plugin", ("1.0.0", "2.0.0")
    )
    evidence = _evidence(tmp_path, wheels=[(new, _sha256(new))])
    downloads = tmp_path / "downloads"
    report_path = tmp_path / "report.json"

    async def resolve_subset(ctx, wheels, work):
        assert [package for package, _ in wheels] == ["first-plugin"]
        return {"status": "passed"}

    monkeypatch.setattr(verify_module, "resolve_batch", resolve_subset)
    with _serving(tmp_path) as simple:
        monkeypatch.setattr(
            verify_module, "source_candidates", lambda: [simple, simple + "missing/"]
        )
        args = _args(host, manifest, simple)
        if automatic:
            del args[-2:]
        code = main(
            [
                *args,
                "--expected-digests",
                str(evidence),
                "--upgrade-baseline",
                "first-plugin==1.0.0",
                "--download-dir",
                str(downloads),
                "--report",
                str(report_path),
            ]
        )
    assert code == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    rows = {row["packageName"]: row for row in report["packages"]}
    assert rows["first-plugin"]["status"] == "passed"
    assert rows["second-plugin"]["status"] == "pending"
    assert rows["second-plugin"]["reason"] == "not_published"
    assert (downloads / new.name).is_file()


def test_legacy_wheel_without_plugin_id_is_skipped_not_metadata_invalid(
    tmp_path, monkeypatch
):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    legacy = _wheel(
        tmp_path / "legacy",
        version="0.9.0",
        core=">=5.8,<5.9",
        plugin_id=None,
    )
    _publish(tmp_path, source, "sample-plugin", [(legacy, {})])
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    assert code == 0 or code == 1
    (row,) = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["packages"]
    assert row["status"] == "pending"
    assert row["reason"] == "no_sdk_compatible_wheel"


def test_directory_evidence_tolerates_shadow_and_stale_reports(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(
        tmp_path, {"first-plugin": "first_plugin", "second-plugin": "second_plugin"}
    )
    source = tmp_path / "simple"
    first_old, first_new = _publish_package(
        tmp_path, source, "first-plugin", "first_plugin", ("1.0.0", "2.0.0")
    )
    second_old, second_new = _publish_package(
        tmp_path, source, "second-plugin", "second_plugin", ("1.0.0", "2.0.0")
    )
    evidence_dir = tmp_path / "evidence"
    (evidence_dir / "first").mkdir(parents=True)
    (evidence_dir / "second").mkdir()
    (evidence_dir / "broken").mkdir()
    (evidence_dir / "first/plugin-compliance.json").write_text(
        _evidence(
            tmp_path / "ev1",
            wheels=[(first_new, _sha256(first_new))],
            enforcement_mode="shadow",
        ).read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (evidence_dir / "second/plugin-compliance.json").write_text(
        _evidence(
            tmp_path / "ev2",
            wheels=[(second_new, _sha256(second_new))],
            host_sha="b" * 40,
        ).read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (evidence_dir / "broken/plugin-compliance.json").write_text(
        "{not json", encoding="utf-8"
    )
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--expected-digests",
                str(evidence_dir),
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    report = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    rows = {row["packageName"]: row for row in report["packages"]}
    assert rows["first-plugin"]["reason"] == "evidence_not_strict"
    assert rows["second-plugin"]["reason"] == "evidence_stale"
    assert code == 0
    assert len(report["skippedReports"]) >= 2


def test_yanked_baseline_and_auto_baseline_upgrade(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    old = _wheel(tmp_path / "old", version="1.0.0", core=">=0.1.0")
    new = _wheel(tmp_path / "new", version="2.0.0", core="==5.10.0b2.dev5")
    dist = source / "files"
    dist.mkdir(parents=True)
    (dist / old.name).write_bytes(old.read_bytes())
    (dist / new.name).write_bytes(new.read_bytes())
    page = source / "sample-plugin"
    page.mkdir(parents=True)
    (page / "index.html").write_text(
        _simple_page(
            [
                (f"../files/{old.name}", old.name, {"data-yanked": "retracted"}),
                (f"../files/{new.name}", new.name, {}),
            ]
        ),
        encoding="utf-8",
    )
    evidence = _evidence(tmp_path, wheels=[(new, _sha256(new))])
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--expected-digests",
                str(evidence),
                "--upgrade-baseline",
                "sample-plugin==1.0.0",
                "--report",
                str(tmp_path / "r.json"),
            )
        )
        auto = main(
            _args(
                host,
                manifest,
                simple,
                "--expected-digests",
                str(evidence),
                "--report",
                str(tmp_path / "auto.json"),
            )
        )
    assert code == 0 and auto == 0
    row = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["packages"][0]
    assert row["upgrade"] == "passed"
    assert row["upgradeInfo"]["baselineYanked"] is True
    auto_row = json.loads((tmp_path / "auto.json").read_text(encoding="utf-8"))[
        "packages"
    ][0]
    assert auto_row["status"] == "pending"
    assert auto_row["reason"] == "upgrade_baseline_unavailable"


def test_new_package_without_history_passes_strict_mode(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    new = _wheel(tmp_path / "new", version="1.0.0", core="==5.10.0b2.dev5")
    _publish(tmp_path, source, "sample-plugin", [(new, {"sha256": _sha256(new)})])
    evidence = _evidence(tmp_path, wheels=[(new, _sha256(new))])
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--expected-digests",
                str(evidence),
                "--require-complete",
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    assert code == 0
    row = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["packages"][0]
    assert row["upgrade"] == "not_applicable"
    assert row["upgradeReason"] == "new_package"


def test_third_party_package_requires_plugin_marker_and_exact_sdk(
    tmp_path, monkeypatch
):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    third = _wheel(
        tmp_path / "third",
        package="third-party-plugin",
        plugin_id="third_party_plugin",
        version="1.0.0",
        core="==5.10.0b2.dev5",
    )
    _publish(
        tmp_path, source, "third-party-plugin", [(third, {"sha256": _sha256(third)})]
    )
    evidence = _evidence(tmp_path, wheels=[(third, _sha256(third))])
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--package",
                "third-party-plugin",
                "--expected-digests",
                str(evidence),
                "--require-complete",
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    assert code == 0
    row = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["packages"][0]
    assert row["thirdParty"] is True
    assert row["status"] == "passed"


def test_markdown_support_table_lists_each_package(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    new = _wheel(tmp_path / "build", version="2.0.0", core="==5.10.0b2.dev5")
    _publish(tmp_path, source, "sample-plugin", [(new, {"sha256": _sha256(new)})])
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    markdown = tmp_path / "table.md"
    with _serving(tmp_path) as simple:
        main(
            _args(
                host,
                manifest,
                simple,
                "--report",
                str(tmp_path / "r.json"),
                "--markdown",
                str(markdown),
            )
        )
    text = markdown.read_text(encoding="utf-8")
    assert "sample_plugin" in text
    assert "2.0.0" in text
    assert _sha256(new) in text


def test_upgrade_tool_error_reported_pending_with_tool_errors(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    old, new = _publish_package(
        tmp_path, source, "sample-plugin", "sample_plugin", ("1.0.0", "2.0.0")
    )
    evidence = _evidence(tmp_path, wheels=[(new, _sha256(new))])

    async def tool_failure(*args, **kwargs):
        return ("tool_error", "uv 执行失败：不存在的 uv", {})

    monkeypatch.setattr(verify_module, "check_upgrade", tool_failure)
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--expected-digests",
                str(evidence),
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    assert code == 1
    report = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    (row,) = report["packages"]
    assert row["status"] == "pending"
    assert row["reason"] == "upgrade_tool_error"
    assert report["summary"]["toolErrors"] == 1


def test_history_scan_cap_leaves_package_pending(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    wheels = []
    for index in range(12):
        version = f"1.{index}.0"
        wheel = _wheel(
            tmp_path / f"build-{index}",
            version=version,
            core=">=5.8,<5.9",
        )
        wheels.append((wheel, {"sha256": _sha256(wheel)}))
    _publish(tmp_path, source, "sample-plugin", wheels)
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        code = main(_args(host, manifest, simple, "--report", str(tmp_path / "r.json")))
    assert code == 0
    (row,) = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["packages"]
    assert row["status"] == "pending"
    assert row["reason"] == "history_scan_exhausted"


def test_directory_evidence_skips_version_mismatched_provenance_entry(tmp_path):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    wheel = _wheel(tmp_path / "build", version="2.0.0", core="==5.10.0b2.dev5")
    directory = tmp_path / "evidence"
    (directory / "good").mkdir(parents=True)
    (directory / "good/plugin-compliance.json").write_text(
        _evidence(directory / "ev", wheels=[(wheel, _sha256(wheel))]).read_text(
            encoding="utf-8"
        ),
        encoding="utf-8",
    )
    bad = directory / "bad"
    bad.mkdir()
    document = json.loads(
        (directory / "good/plugin-compliance.json").read_text(encoding="utf-8")
    )
    document["provenance"][0]["version"] = "9.9.9"
    (bad / "plugin-compliance.json").write_text(json.dumps(document), encoding="utf-8")
    ctx = load_context(
        _parser().parse_args(
            _args(
                host,
                manifest,
                "https://example.test/simple/",
                "--expected-digests",
                str(directory),
            )
        )
    )
    assert len(ctx.evidence["sample-plugin"]) == 1


def test_workflow_requires_full_batch_for_ready():
    import yaml

    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/plugin-acceptance.yml").read_text(encoding="utf-8")
    )
    steps = {
        step.get("id") or step["name"]: step
        for step in workflow["jobs"]["accept"]["steps"]
    }
    assert "$report.complete -and $report.fullBatch" in steps["release"]["run"]


def test_failed_evidence_issue_overrides_valid_entry(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    wheel = _wheel(tmp_path / "build", version="2.0.0", core="==5.10.0b2.dev5")
    _publish(tmp_path, source, "sample-plugin", [(wheel, {"sha256": _sha256(wheel)})])
    directory = tmp_path / "evidence"
    (directory / "good").mkdir(parents=True)
    (directory / "bad").mkdir()
    (directory / "good/plugin-compliance.json").write_text(
        _evidence(directory / "ev1", wheels=[(wheel, _sha256(wheel))]).read_text(
            encoding="utf-8"
        ),
        encoding="utf-8",
    )
    bad = json.loads(
        (directory / "good/plugin-compliance.json").read_text(encoding="utf-8")
    )
    bad["artifact_coverage"] = {}
    (directory / "bad/plugin-compliance.json").write_text(
        json.dumps(bad), encoding="utf-8"
    )
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--expected-digests",
                str(directory),
                "--expected-digests",
                str(directory / "good/plugin-compliance.json"),
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    # good 单文件被覆盖不全的目录报告触发失败归类，不应被有效条目掩盖。
    assert code == 1
    row = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["packages"][0]
    assert row["status"] == "failed"
    assert row["reason"] == "evidence_coverage_incomplete"


def test_auto_baseline_ignores_yanked_versions(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    old = _wheel(tmp_path / "old", version="1.0.0", core=">=0.1.0")
    new = _wheel(tmp_path / "new", version="2.0.0", core="==5.10.0b2.dev5")
    dist = source / "files"
    dist.mkdir(parents=True)
    (dist / old.name).write_bytes(old.read_bytes())
    (dist / new.name).write_bytes(new.read_bytes())
    page = source / "sample-plugin"
    page.mkdir(parents=True)
    (page / "index.html").write_text(
        _simple_page(
            [
                (f"../files/{old.name}", old.name, {"data-yanked": "retracted"}),
                (f"../files/{new.name}", new.name, {}),
            ]
        ),
        encoding="utf-8",
    )
    evidence = _evidence(tmp_path, wheels=[(new, _sha256(new))])
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--expected-digests",
                str(evidence),
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    assert code == 0
    row = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["packages"][0]
    assert row["status"] == "pending"
    assert row["reason"] == "upgrade_baseline_unavailable"


def test_import_smoke_tool_failure_is_tool_error(tmp_path, monkeypatch):
    from plugin_acceptance import batch as batch_module

    async def failing(*args, **kwargs):
        raise TimeoutError("timeout")

    monkeypatch.setattr(batch_module.ProcessRunner, "run_process", failing)
    status, reason = asyncio.run(
        batch_module._import_smoke(tmp_path, tmp_path, "sample_plugin")
    )
    assert status == "tool_error"
    assert "导入冒烟无法执行" in reason


def test_historical_wheel_without_plugin_markers_is_skipped_as_sdk_mismatch(
    tmp_path, monkeypatch
):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    path = legacy / "sample_plugin-0.8.0-py3-none-any.whl"
    info = "sample_plugin-0.8.0.dist-info"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("sample_plugin/__init__.py", "")
        archive.writestr(
            f"{info}/METADATA",
            "Metadata-Version: 2.1\nName: sample-plugin\nVersion: 0.8.0\n",
        )
        archive.writestr(
            f"{info}/WHEEL",
            "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        write_record(archive, info)
    _publish(tmp_path, source, "sample-plugin", [(path, {})])
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        code = main(_args(host, manifest, simple, "--report", str(tmp_path / "r.json")))
    assert code == 0
    (row,) = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["packages"]
    assert row["status"] == "pending"
    assert row["reason"] == "no_sdk_compatible_wheel"


def test_coverage_accepts_runtime_not_run_and_static_not_run(tmp_path):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    wheel = _wheel(tmp_path / "build", version="2.0.0", core="==5.10.0b2.dev5")
    evidence = _evidence(
        tmp_path,
        wheels=[(wheel, _sha256(wheel))],
        artifact_coverage={
            f"/tmp/{wheel.name}": {
                "BASE-S01": "PASS",
                "BASE-S04": "NOT_RUN",
                "BASE-R01": "NOT_RUN",
            }
        },
    )
    ctx = load_context(
        _parser().parse_args(
            _args(
                host,
                manifest,
                "https://example.test/simple/",
                "--expected-digests",
                str(evidence),
            )
        )
    )
    assert ctx.evidence["sample-plugin"]

    rejected = _evidence(
        tmp_path,
        wheels=[(wheel, _sha256(wheel))],
        artifact_coverage={
            f"/tmp/{wheel.name}": {
                "BASE-S01": "NOT_VERIFIED",
                "BASE-R01": "NOT_RUN",
            }
        },
    )
    with pytest.raises(InputError, match="evidence_coverage_incomplete"):
        load_context(
            _parser().parse_args(
                _args(
                    host,
                    manifest,
                    "https://example.test/simple/",
                    "--expected-digests",
                    str(rejected),
                )
            )
        )


def test_import_smoke_does_not_interpolate_module_name(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from plugin_acceptance import batch as batch_module

    seen = []

    async def fake_run(*args, **kwargs):
        seen.append(args)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(batch_module.ProcessRunner, "run_process", fake_run)
    status, _ = asyncio.run(
        batch_module._import_smoke(tmp_path, tmp_path, "sample_plugin")
    )
    assert status == "passed"
    code = seen[0][2]
    assert "sample_plugin" not in code
    assert seen[0][3] == "sample_plugin"
    invalid_status, _ = asyncio.run(
        batch_module._import_smoke(tmp_path, tmp_path, "x; import os")
    )
    assert invalid_status == "failed"
    assert len(seen) == 1


def test_upgrade_wheel_commands_use_offline_replacement(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from plugin_acceptance import batch as batch_module

    seen = []

    async def fake_run_uv(args, *, timeout, env=None):
        seen.append(args)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    wheel = _wheel(tmp_path / "w", version="2.0.0", core="==5.10.0b2.dev5")
    monkeypatch.setattr(batch_module, "run_uv", fake_run_uv)
    site = tmp_path / "site"
    site.mkdir()
    info = site / "sample_plugin-2.0.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: sample-plugin\nVersion: 2.0.0\n"
        "Requires-Dist: auto-mas-core==5.10.0b2.dev5\n",
        encoding="utf-8",
    )
    status, reason = asyncio.run(
        batch_module._install_wheel(
            site=site,
            package="sample-plugin",
            wheel=wheel,
            expected_version=Version("2.0.0"),
            work=tmp_path,
            upgrade=True,
        )
    )
    assert status == "passed" and reason is None
    command = seen[0]
    assert "--no-deps" in command and "--offline" in command
    assert "--upgrade" in command
    for flag in ("--find-links", "--constraint", "--index-url", "--prerelease"):
        assert flag not in command

    baseline_status, baseline_reason = asyncio.run(
        batch_module._install_wheel(
            site=site,
            package="sample-plugin",
            wheel=wheel,
            expected_version=Version("2.0.0"),
            work=tmp_path,
        )
    )
    assert baseline_status == "passed" and baseline_reason is None
    assert "--upgrade" not in seen[1]


def test_upgrade_accepts_historical_sdk_range_baseline(tmp_path):
    # 历史基线的 SDK 区间依赖与新版宿主不同，不应因套用新版约束而误杀。
    from plugin_acceptance import batch as batch_module

    old = _wheel(tmp_path / "old", version="1.0.0", core=">=5.9,<5.10")
    new = _wheel(tmp_path / "new", version="2.0.0", core="==5.10.0b2.dev5")
    site = tmp_path / "site"
    work = tmp_path / "work"
    status, reason = asyncio.run(
        batch_module._install_upgrade(
            site=site,
            package="sample-plugin",
            baseline_meta=inspect_wheel(old),
            baseline_path=old,
            candidate=inspect_wheel(new),
            candidate_path=new,
            work=work,
        )
    )
    assert status == "passed" and reason is None
    assert (site / "sample_plugin-2.0.0.dist-info").is_dir()
    assert not (site / "sample_plugin-1.0.0.dist-info").exists()
    # 升级步不再创建或写入共享求解目录。
    assert not (work / "solve-env").exists()


def test_shared_solve_links_contains_only_target_sdk_core(tmp_path):
    from types import SimpleNamespace

    from plugin_acceptance import batch as batch_module

    ctx = SimpleNamespace(host_root=tmp_path / "host", sdk=Version("5.10.0b2.dev5"))
    (tmp_path / "host").mkdir()
    work = tmp_path / "work"

    async def run():
        return await batch_module.prepare_solve_links(ctx, work)

    environment, error = asyncio.run(run())
    assert error is None and environment is not None
    cores = sorted(
        path.name for path in environment["links"].glob("auto_mas_core-*.whl")
    )
    assert cores == ["auto_mas_core-5.10.0b2.dev5-py3-none-any.whl"]


def test_import_dependencies_expand_non_host_transitive_deps(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from plugin_acceptance import batch as batch_module

    candidate = _metadata_wheel(
        tmp_path / "build",
        requires=[
            "auto-mas-core==5.10.0b2.dev5",
            "host-dep>=1.0",
            "shared-kit>=0.1",
        ],
    )
    site = tmp_path / "site"
    site.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    ctx = SimpleNamespace(source="https://example.test/simple/")
    seen = []

    async def fake_host_names(context, work_path):
        return {"host-dep"}, None

    async def fake_run_uv(args, *, timeout, env=None):
        seen.append(args)
        spec = args[-1]
        if spec.startswith("shared-kit"):
            name, module = "shared-kit", "shared_kit"
            requires = ["transitive-dep>=2.0", "auto-mas-core==5.10.0b2.dev5"]
        elif spec.startswith("transitive-dep"):
            name, module = "transitive-dep", "transitive_dep"
            requires = ["shared-kit>=0.1", "host-dep>=1.0"]
        else:
            raise AssertionError(spec)
        info = site / f"{module}-1.0.dist-info"
        info.mkdir(exist_ok=True)
        requires_text = "".join(f"Requires-Dist: {item}\n" for item in requires)
        (info / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n{requires_text}",
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(batch_module, "host_dependency_names", fake_host_names)
    monkeypatch.setattr(batch_module, "run_uv", fake_run_uv)
    status, reason = asyncio.run(
        batch_module._install_import_dependencies(
            ctx, site=site, candidate_path=candidate, work=work
        )
    )
    assert status == "passed" and reason is None
    assert [args[-1].split(">=")[0] for args in seen] == [
        "shared-kit",
        "transitive-dep",
    ]
    for args in seen:
        assert "--no-deps" in args
        assert "--find-links" not in args and "--constraint" not in args
        assert "https://example.test/simple/" in args


def test_import_dependency_unresolved_is_upgrade_import_failed(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from plugin_acceptance import batch as batch_module

    candidate = _metadata_wheel(tmp_path / "build", requires=["shared-kit>=1.0"])
    site = tmp_path / "site"
    site.mkdir()

    async def fake_host_names(context, work_path):
        return set(), None

    async def unresolved(args, *, timeout, env=None):
        return SimpleNamespace(
            returncode=1, stdout="", stderr="No solution found when resolving"
        )

    monkeypatch.setattr(batch_module, "host_dependency_names", fake_host_names)
    monkeypatch.setattr(batch_module, "run_uv", unresolved)
    status, reason = asyncio.run(
        batch_module._install_import_dependencies(
            SimpleNamespace(source="https://example.test/simple/"),
            site=site,
            candidate_path=candidate,
            work=tmp_path,
        )
    )
    assert status == "failed" and reason == "upgrade_import_failed"


def test_import_dependency_rejects_direct_url_requirement(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from packaging.requirements import Requirement
    from plugin_acceptance import batch as batch_module

    candidate = _metadata_wheel(
        tmp_path / "build",
        requires=["shared-kit @ https://example.test/shared_kit-1.0-py3-none-any.whl"],
    )
    site = tmp_path / "site"
    site.mkdir()

    async def fake_host_names(context, work_path):
        return set(), None

    async def forbidden(args, *, timeout, env=None):
        raise AssertionError("直接 URL 依赖不应退化为按索引名安装")

    monkeypatch.setattr(batch_module, "host_dependency_names", fake_host_names)
    monkeypatch.setattr(batch_module, "run_uv", forbidden)
    status, reason = asyncio.run(
        batch_module._install_import_dependencies(
            SimpleNamespace(source="https://example.test/simple/"),
            site=site,
            candidate_path=candidate,
            work=tmp_path,
        )
    )
    assert status == "failed" and reason == "upgrade_import_url_dependency"

    direct_status, direct_reason = asyncio.run(
        batch_module._install_dependency(
            SimpleNamespace(source="https://example.test/simple/"),
            site,
            {},
            Requirement(
                "shared-kit @ https://example.test/shared_kit-1.0-py3-none-any.whl"
            ),
        )
    )
    assert (
        direct_status == "failed" and direct_reason == "upgrade_import_url_dependency"
    )


def test_upgrade_after_baseline_skips_import_deps_without_evidence(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from plugin_acceptance import batch as batch_module

    async def fake_install_upgrade(**kwargs):
        return "passed", None

    async def forbidden(*args, **kwargs):
        raise AssertionError("无 T04 证据时不应安装依赖或导入候选")

    monkeypatch.setattr(batch_module, "_install_upgrade", fake_install_upgrade)
    monkeypatch.setattr(batch_module, "_install_import_dependencies", forbidden)
    monkeypatch.setattr(batch_module, "_import_smoke", forbidden)
    meta = inspect_wheel(
        _wheel(tmp_path / "w", version="2.0.0", core="==5.10.0b2.dev5")
    )
    ctx = SimpleNamespace(host_root=tmp_path)
    status, reason = asyncio.run(
        batch_module._upgrade_after_baseline(
            ctx,
            site=tmp_path / "site",
            package="sample-plugin",
            baseline_meta=meta,
            baseline_path=tmp_path / "old.whl",
            candidate=meta,
            candidate_path=tmp_path / "new.whl",
            work=tmp_path,
            run_import_smoke=False,
        )
    )
    assert status == "passed" and reason is None


def test_import_smoke_skipped_without_t04_evidence(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    old, new = _publish_package(
        tmp_path, source, "sample-plugin", "sample_plugin", ("1.0.0", "2.0.0")
    )
    calls = []

    async def tool_failure(*args, **kwargs):
        calls.append(kwargs)
        return ("passed", None, {})

    monkeypatch.setattr(verify_module, "check_upgrade", tool_failure)
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        main(_args(host, manifest, simple, "--report", str(tmp_path / "r.json")))
    assert calls[0]["run_import_smoke"] is False


def test_subset_real_dependency_conflict_fails(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    old, new = _publish_package(
        tmp_path, source, "sample-plugin", "sample_plugin", ("1.0.0", "2.0.0")
    )
    evidence = _evidence(tmp_path, wheels=[(new, _sha256(new))])
    monkeypatch.setattr(
        verify_module,
        "resolve_batch",
        _resolved({"status": "dependency_unresolved"}),
    )
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--expected-digests",
                str(evidence),
                "--upgrade-baseline",
                "sample-plugin==1.0.0",
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    assert code == 1
    report = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert report["resolution"] == {"status": "dependency_unresolved"}
    (row,) = report["packages"]
    assert row["status"] == "failed" and row["reason"] == "dependency_unresolved"


def _wheel_with_extra_requirement(tmp_path: Path, base: Path, *requires: str) -> Path:
    """在合成 wheel 的 METADATA 中追加 Requires-Dist 声明后返回新 wheel。"""
    target_dir = tmp_path / f"extra-{len(list(tmp_path.glob('extra-*')))}"
    target_dir.mkdir(parents=True)
    rebuilt = target_dir / base.name
    lines = "".join(f"Requires-Dist: {item}\n" for item in requires).encode()
    with zipfile.ZipFile(base) as src, zipfile.ZipFile(rebuilt, "w") as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename.endswith("METADATA"):
                data = data.replace(b"\n\n", b"\n" + lines + b"\n")
            dst.writestr(item, data)
    return rebuilt


def test_subset_retries_visible_versions_before_attributing_missing_package(
    tmp_path, monkeypatch
):
    host = _host(tmp_path / "host")
    manifest = _manifest(
        tmp_path, {"sample-plugin": "sample_plugin", "other-plugin": "other_plugin"}
    )
    base = _wheel(tmp_path / "new", version="2.0.0", core="==5.10.0b2.dev5")
    new = _wheel_with_extra_requirement(tmp_path, base, "other-plugin>=2")
    evidence = _evidence(tmp_path, wheels=[(new, _sha256(new))])
    for folder in ("stale", "complete"):
        _publish(tmp_path, tmp_path / "simple" / folder, "sample-plugin", [(new, {})])

    async def resolve(ctx, wheels, work):
        if ctx.source.endswith("/stale/"):
            return {"status": "dependency_unresolved", "reason": "index_versions"}
        return {"status": "passed"}

    monkeypatch.setattr(verify_module, "resolve_batch", resolve)
    report = tmp_path / "r.json"
    with _serving(tmp_path) as simple:
        monkeypatch.setattr(
            verify_module,
            "source_candidates",
            lambda: [simple + "stale/", simple + "complete/"],
        )
        args = _args(host, manifest, simple)[:-2]
        assert (
            main(
                [
                    *args,
                    "--download-dir",
                    str(tmp_path / "out"),
                    "--package",
                    "sample-plugin",
                    "--expected-digests",
                    str(evidence),
                    "--report",
                    str(report),
                    "--require-complete",
                ]
            )
            == 0
        )
    result = json.loads(report.read_text(encoding="utf-8"))
    assert (tmp_path / "out" / new.name).is_file()
    assert result["source"] == simple + "complete/"
    assert result["packages"][0]["status"] == "passed"


def test_subset_missing_dependency_stays_pending(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(
        tmp_path, {"sample-plugin": "sample_plugin", "other-plugin": "other_plugin"}
    )
    source = tmp_path / "simple"
    old = _wheel(tmp_path / "old", version="1.0.0", core=">=0.1.0")
    new = _wheel(
        tmp_path / "new",
        version="2.0.0",
        core="==5.10.0b2.dev5",
    )
    # 候选声明依赖受维护清单中尚未就绪的其他插件。
    rebuilt = _wheel_with_extra_requirement(tmp_path, new, "other-plugin==1.0")
    _publish(
        tmp_path,
        source,
        "sample-plugin",
        [(old, {"sha256": _sha256(old)}), (rebuilt, {"sha256": _sha256(rebuilt)})],
    )
    evidence = _evidence(tmp_path, wheels=[(rebuilt, _sha256(rebuilt))])
    monkeypatch.setattr(
        verify_module,
        "check_upgrade",
        lambda *args, **kwargs: asyncio.sleep(0, result=("passed", None, {})),
    )
    monkeypatch.setattr(
        verify_module,
        "resolve_batch",
        _resolved({"status": "dependency_unresolved"}),
    )
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--package",
                "sample-plugin",
                "--expected-digests",
                str(evidence),
                "--upgrade-baseline",
                "sample-plugin==1.0.0",
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    assert code == 0
    report = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert report["resolution"]["reason"] == "subset_dependency_unresolved"
    assert report["resolution"]["missingDependencies"] == ["other-plugin"]
    (row,) = report["packages"]
    assert row["status"] == "pending"
    assert row["reason"] == "subset_dependency_unresolved"


def test_third_party_dependency_does_not_downgrade_real_conflict(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(
        tmp_path, {"sample-plugin": "sample_plugin", "other-plugin": "other_plugin"}
    )
    source = tmp_path / "simple"
    old = _wheel(tmp_path / "old", version="1.0.0", core=">=0.1.0")
    new = _wheel(tmp_path / "new", version="2.0.0", core="==5.10.0b2.dev5")
    # 普通 PyPI 第三方依赖不在受维护清单内，不能把真实宿主冲突降级为待验收。
    rebuilt = _wheel_with_extra_requirement(tmp_path, new, "pywinauto>=1.0")
    _publish(
        tmp_path,
        source,
        "sample-plugin",
        [(old, {"sha256": _sha256(old)}), (rebuilt, {"sha256": _sha256(rebuilt)})],
    )
    evidence = _evidence(tmp_path, wheels=[(rebuilt, _sha256(rebuilt))])
    monkeypatch.setattr(
        verify_module,
        "check_upgrade",
        lambda *args, **kwargs: asyncio.sleep(0, result=("passed", None, {})),
    )
    monkeypatch.setattr(
        verify_module,
        "resolve_batch",
        _resolved({"status": "dependency_unresolved"}),
    )
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--expected-digests",
                str(evidence),
                "--upgrade-baseline",
                "sample-plugin==1.0.0",
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    assert code == 1
    report = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert report["resolution"] == {"status": "dependency_unresolved"}
    rows = {row["packageName"]: row for row in report["packages"]}
    assert rows["sample-plugin"]["status"] == "failed"
    assert rows["sample-plugin"]["reason"] == "dependency_unresolved"


def test_workflow_dispatch_requires_run_id_only_for_defaulted_entries():
    import yaml

    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/plugin-acceptance.yml").read_text(encoding="utf-8")
    )
    steps = {
        step.get("id") or step["name"]: step
        for step in workflow["jobs"]["accept"]["steps"]
    }
    script = steps["evidence"]["run"]
    # manifest 条目自带 run_id 时无需 expected_digest_run_id；仅默认编号条目才要求。
    assert "$missingRunId = @($manifestEntries | Where-Object { -not $_.run_id })" in (
        script
    )
    assert "($artifactEntries.Count -gt 0 -or $missingRunId.Count -gt 0)" in script
    assert "$entries = @($manifestEntries) + @($artifactEntries)" in script


def test_workflow_maps_artifact_globs_and_keeps_default_token():
    import yaml

    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/plugin-acceptance.yml").read_text(encoding="utf-8")
    )
    steps = {
        step.get("id") or step["name"]: step
        for step in workflow["jobs"]["accept"]["steps"]
    }
    script = steps["evidence"]["run"]
    assert "$name -match '[*?\\[]'" in script
    assert "pattern = $name" in script
    assert "$defaultToken = $env:GH_TOKEN" in script
    assert "else { $defaultToken }" in script
    assert "else { $env:GH_TOKEN }" not in script


def test_workflow_checks_out_acceptance_tool_outside_host_tree():
    import yaml

    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/plugin-acceptance.yml").read_text(encoding="utf-8")
    )
    steps = {
        step.get("id") or step["name"]: step
        for step in workflow["jobs"]["accept"]["steps"]
    }
    host_checkout = steps["检出固定宿主"]
    tool_checkout = steps["检出验收工具"]
    assert "path" not in host_checkout["with"]
    assert host_checkout["with"]["ref"] == "${{ inputs.host_sha }}"
    assert tool_checkout["with"]["path"] == "acceptance-tool"
    assert tool_checkout["with"]["ref"] == "${{ github.workflow_sha }}"
    assert tool_checkout["with"]["repository"] == "${{ github.repository }}"
    release = steps["release"]
    # 历史宿主提交没有验收脚本；发行源验收改从独立检出的工具树运行并指向宿主目录。
    assert "'acceptance-tool/scripts/plugin_release_acceptance.py'" in release["run"]
    assert "'--host-root', '.'" in release["run"]
    assert "'scripts/plugin_release_acceptance.py'" not in release["run"]


def test_import_name_ignores_dependency_dist_infos(tmp_path):
    from plugin_acceptance.batch import _import_name

    site = tmp_path / "site"
    site.mkdir()
    for name, module in (("dep-lib", "dep_lib"), ("aaa-core", "aaa_core")):
        info = site / f"{name.replace('-', '_')}-1.0.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n",
            encoding="utf-8",
        )
        (info / "top_level.txt").write_text(module + "\n", encoding="utf-8")
    target = site / "sample_plugin-2.0.0.dist-info"
    target.mkdir()
    (target / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: sample-plugin\nVersion: 2.0.0\n",
        encoding="utf-8",
    )
    (target / "top_level.txt").write_text("sample_plugin\n", encoding="utf-8")
    assert _import_name(site, "sample-plugin") == "sample_plugin"


def test_declared_dependencies_handles_corrupted_metadata(tmp_path):
    from plugin_acceptance.verify import _declared_dependencies

    wheel = _wheel(tmp_path / "build", version="2.0.0", core="==5.10.0b2.dev5")
    _corrupt_metadata_stream(wheel)
    assert _declared_dependencies(wheel) is None


def test_third_party_sample_does_not_count_as_full_batch(tmp_path, monkeypatch):
    # 选中数量与清单总数相等但混入第三方样本时，不得把未验收的清单包当作完整批次。
    host = _host(tmp_path / "host")
    manifest = _manifest(
        tmp_path, {"sample-plugin": "sample_plugin", "other-plugin": "other_plugin"}
    )
    source = tmp_path / "simple"
    _publish_package(
        tmp_path, source, "sample-plugin", "sample_plugin", ("1.0.0", "2.0.0")
    )
    third = _wheel(
        tmp_path / "third",
        package="third-party-plugin",
        plugin_id="third_party",
        version="2.0.0",
        core="==5.10.0b2.dev5",
    )
    _publish(
        tmp_path, source, "third-party-plugin", [(third, {"sha256": _sha256(third)})]
    )
    evidence = _evidence(tmp_path, wheels=[(third, _sha256(third))])
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    monkeypatch.setattr(
        verify_module,
        "check_upgrade",
        lambda *args, **kwargs: asyncio.sleep(0, result=("passed", None, {})),
    )
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--package",
                "sample-plugin,third-party-plugin",
                "--expected-digests",
                str(evidence),
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    assert code == 0
    report = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert report["fullBatch"] is False
    assert [row["packageName"] for row in report["packages"]] == [
        "sample-plugin",
        "third-party-plugin",
    ]


def test_explicit_full_inventory_selection_is_full_batch(tmp_path, monkeypatch):
    # 显式选中清单全集仍算完整批次；未发布包只影响 complete，不影响集合判断。
    host = _host(tmp_path / "host")
    manifest = _manifest(
        tmp_path, {"sample-plugin": "sample_plugin", "other-plugin": "other_plugin"}
    )
    source = tmp_path / "simple"
    _publish_package(
        tmp_path, source, "sample-plugin", "sample_plugin", ("1.0.0", "2.0.0")
    )
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    monkeypatch.setattr(
        verify_module,
        "check_upgrade",
        lambda *args, **kwargs: asyncio.sleep(0, result=("passed", None, {})),
    )
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--package",
                "sample-plugin,other-plugin",
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    assert code == 0
    report = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert report["fullBatch"] is True
    assert report["complete"] is False
    rows = {row["packageName"]: row for row in report["packages"]}
    assert rows["sample-plugin"]["status"] == "pending"
    assert rows["other-plugin"]["reason"] == "not_published"


def test_declared_dependencies_skips_inactive_markers_and_extras(tmp_path):
    from plugin_acceptance.verify import _declared_dependencies

    wheel = _metadata_wheel(
        tmp_path / "build",
        requires=[
            "auto-mas-core==5.10.0b2.dev5",
            "plain-dep>=1.0",
            'extra-dep>=1.0; extra == "dev"',
            'old-python-dep>=1.0; python_version < "3"',
            'py3-dep>=1.0; python_version >= "3"',
        ],
    )
    # 未启用 extra 与当前环境不满足的 marker 不计入缺席依赖。
    assert _declared_dependencies(wheel) == {"plain-dep", "py3-dep"}


def _metadata_wheel(
    directory: Path,
    *,
    requires: list[str],
    package: str = "sample-plugin",
    version: str = "2.0.0",
) -> Path:
    """生成 METADATA 只声明给定 Requires-Dist 的合成 wheel。"""
    module = package.replace("-", "_")
    info = f"{module}-{version}.dist-info"
    path = directory / f"{module}-{version}-py3-none-any.whl"
    directory.mkdir(parents=True, exist_ok=True)
    requires_text = "".join(f"Requires-Dist: {item}\n" for item in requires)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{module}/__init__.py", "")
        archive.writestr(
            f"{info}/METADATA",
            "Metadata-Version: 2.1\n"
            f"Name: {package}\nVersion: {version}\n"
            f"Keywords: auto-mas-plugin,auto-mas-id:sample_plugin\n"
            f"{requires_text}\n",
        )
        archive.writestr(
            f"{info}/WHEEL",
            "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        write_record(archive, info)
    return path


def test_host_dependency_names_reports_read_failures(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from plugin_acceptance import batch as batch_module
    from plugin_acceptance.batch import host_dependency_names

    host = tmp_path / "host"
    host.mkdir()
    (host / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    (host / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    ctx = SimpleNamespace(host_root=host)
    work = tmp_path / "work"

    async def broken(**kwargs):
        raise ValueError("boom")

    monkeypatch.setattr(batch_module.precheck, "locked_dependencies", broken)
    names, error = asyncio.run(host_dependency_names(ctx, work))
    assert names is None
    assert error is not None and "boom" in error

    # 预期之外的异常不再被宽泛吞掉。
    async def unexpected(**kwargs):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(batch_module.precheck, "locked_dependencies", unexpected)
    with pytest.raises(RuntimeError):
        asyncio.run(host_dependency_names(ctx, work))


def test_host_dependency_names_reuses_cached_lock(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from plugin_acceptance import batch as batch_module
    from plugin_acceptance.batch import host_dependency_names

    host = tmp_path / "host"
    host.mkdir()
    (host / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    (host / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    (work / "host-lock.json").write_text(
        json.dumps(["httpx==0.28.1", "packaging==25.0"]), encoding="utf-8"
    )

    async def forbidden(**kwargs):
        raise AssertionError("已有缓存时不应重新导出宿主锁定依赖")

    monkeypatch.setattr(batch_module.precheck, "locked_dependencies", forbidden)
    names, error = asyncio.run(
        host_dependency_names(SimpleNamespace(host_root=host), work)
    )
    assert error is None
    assert names == {"httpx", "packaging"}


def test_dependency_unresolved_keeps_host_lock_error_in_report(tmp_path, monkeypatch):
    # 宿主锁定依赖读取失败时保留工具故障原因，不静默归为缺席依赖。
    host = _host(tmp_path / "host")
    (host / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    (host / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    manifest = _manifest(
        tmp_path, {"sample-plugin": "sample_plugin", "other-plugin": "other_plugin"}
    )
    source = tmp_path / "simple"
    new = _wheel(tmp_path / "build", version="2.0.0", core="==5.10.0b2.dev5")
    _publish(tmp_path, source, "sample-plugin", [(new, {"sha256": _sha256(new)})])
    evidence = _evidence(tmp_path, wheels=[(new, _sha256(new))])
    monkeypatch.setattr(
        verify_module, "resolve_batch", _resolved({"status": "dependency_unresolved"})
    )
    monkeypatch.setattr(
        verify_module,
        "check_upgrade",
        lambda *args, **kwargs: asyncio.sleep(0, result=("passed", None, {})),
    )

    async def broken(**kwargs):
        raise ValueError("boom")

    from plugin_acceptance import batch as batch_module

    monkeypatch.setattr(batch_module.precheck, "locked_dependencies", broken)
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--package",
                "sample-plugin",
                "--expected-digests",
                str(evidence),
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    assert code == 1
    report = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert report["resolution"]["status"] == "dependency_unresolved"
    assert "boom" in report["resolution"]["attributionError"]
    (row,) = report["packages"]
    assert row["status"] == "failed" and row["reason"] == "dependency_unresolved"


def _link(filename: str):
    from packaging.tags import Tag
    from plugin_acceptance.source import SimpleWheelLink

    return SimpleWheelLink(
        url=f"https://files.test/{filename}",
        filename=filename,
        version=Version("1.0"),
        tags=frozenset({Tag("py3", "none", "any")}),
        yanked=False,
        sha256=None,
    )


def test_download_rejects_wheel_over_size_limit(tmp_path, monkeypatch):
    from plugin_acceptance import source as source_module
    from plugin_acceptance.source import download

    monkeypatch.setattr(source_module, "MAX_WHEEL_BYTES", 4)
    out = tmp_path / "out"

    def handler(request):
        return httpx.Response(200, content=b"123456789")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await download(client, _link("a-1.0-py3-none-any.whl"), out)

    assert asyncio.run(run()) is None
    # 超限中断后不留下半截制品。
    assert not list(out.iterdir())


def test_fetch_links_rejects_page_over_size_limit(tmp_path, monkeypatch):
    from plugin_acceptance import source as source_module
    from plugin_acceptance.source import fetch_links

    monkeypatch.setattr(source_module, "MAX_PAGE_BYTES", 8)

    def handler(request):
        return httpx.Response(200, text="<html>oversized simple page</html>")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await fetch_links(client, "https://index.test/simple/", "a")

    assert asyncio.run(run()) == ([], "query_failed")


def test_download_cleans_partial_file_on_interrupt_and_http_errors(tmp_path):
    from plugin_acceptance.source import download

    out = tmp_path / "out"

    class InterruptedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"partial"
            raise httpx.ReadError("connection reset")

    def interrupted(request):
        return httpx.Response(200, stream=InterruptedStream())

    async def run(handler, link):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await download(client, link, out)

    assert asyncio.run(run(interrupted, _link("a-1.0-py3-none-any.whl"))) is None
    assert not list(out.iterdir())

    def server_error(request):
        return httpx.Response(500)

    with pytest.raises(httpx.HTTPStatusError) as error:
        asyncio.run(run(server_error, _link("b-1.0-py3-none-any.whl")))
    assert error.value.response.status_code == 500
    assert not list(out.iterdir())


def test_download_rejects_unsafe_filenames_without_request(tmp_path):
    from plugin_acceptance.source import download

    out = tmp_path / "out"

    def handler(request):
        pytest.fail("不安全文件名不应发起请求")

    async def run(filename):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await download(client, _link(filename), out)

    for unsafe in ("../evil.whl", "a/b.whl", "a\\b.whl"):
        assert asyncio.run(run(unsafe)) is None
    assert not out.exists()


def test_percent_decoded_traversal_filename_is_rejected_by_download(tmp_path):
    from plugin_acceptance.inputs import filename_safe
    from plugin_acceptance.source import download

    from app.plugin.runtime.market_index import parse_simple_wheel_links

    page = '<a href="files/pkg-1.0-py3-none-any%2E.whl#sha256=' + "a" * 64 + '">p</a>'
    links = parse_simple_wheel_links(page, "https://index.test/simple/pkg/", "pkg")
    (link,) = links
    # URL 解码后的文件名含父目录跳转，download 的文件名守卫必须拒绝。
    assert ".." in link.filename
    assert not filename_safe(link.filename)

    def handler(request):
        pytest.fail("解码后的不安全文件名不应发起请求")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await download(client, link, tmp_path / "out")

    assert asyncio.run(run()) is None


@pytest.mark.parametrize("download_first", [True, False])
def test_mixed_download_failure_and_missing_stays_pending(
    tmp_path, monkeypatch, download_first
):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    new = _wheel(tmp_path / "build", version="2.0.0", core="==5.10.0b2.dev5")
    _publish(tmp_path, tmp_path / "simple", "sample-plugin", [(new, {})])
    evidence = _evidence(tmp_path, wheels=[(new, _sha256(new))])
    report = tmp_path / "r.json"
    md = tmp_path / "r.md"
    downloads = tmp_path / "downloads"

    serve = SimpleHTTPRequestHandler.do_GET

    def serve_wheel_error(handler):
        if handler.path.endswith(".whl"):
            handler.send_error(503)
        else:
            serve(handler)

    monkeypatch.setattr(SimpleHTTPRequestHandler, "do_GET", serve_wheel_error)
    with _serving(tmp_path) as simple:
        sources = [simple, simple + "missing/"]
        if not download_first:
            sources.reverse()
        monkeypatch.setattr(verify_module, "source_candidates", lambda: sources)
        args = [
            *_args(host, manifest, simple)[:-2],
            "--expected-digests",
            str(evidence),
            "--report",
            str(report),
            "--markdown",
            str(md),
            "--download-dir",
            str(downloads),
        ]
        assert main(args) == 0
        row = json.loads(report.read_text(encoding="utf-8"))["packages"][0]
        assert row["status"] == "pending" and row["downloadFailures"] == [
            {"source": simple, "reason": "download_failed", "httpStatus": 503}
        ]
        assert "503" in md.read_text(encoding="utf-8")
        assert not downloads.exists()
        assert main([*args, "--require-complete"]) == 1


def test_download_failure_is_failed_not_pending(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    new = _wheel(tmp_path / "build", version="2.0.0", core="==5.10.0b2.dev5")
    _publish(tmp_path, source, "sample-plugin", [(new, {"sha256": _sha256(new)})])
    evidence = _evidence(tmp_path, wheels=[(new, _sha256(new))])

    async def failing_download(client, link, directory):
        return None

    monkeypatch.setattr(verify_module, "download", failing_download)
    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--expected-digests",
                str(evidence),
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    assert code == 1
    (row,) = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["packages"]
    assert row["status"] == "failed" and row["reason"] == "download_failed"


def test_commit_downloads_wraps_copy_errors_as_tool_error(tmp_path, monkeypatch):
    host = _host(tmp_path / "host")
    manifest = _manifest(tmp_path, {"sample-plugin": "sample_plugin"})
    source = tmp_path / "simple"
    new = _wheel(tmp_path / "build", version="2.0.0", core="==5.10.0b2.dev5")
    _publish(tmp_path, source, "sample-plugin", [(new, {"sha256": _sha256(new)})])
    evidence = _evidence(tmp_path, wheels=[(new, _sha256(new))])
    downloads = tmp_path / "downloads"

    def failing_copy(src, dst, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(verify_module, "resolve_batch", _resolved({"status": "passed"}))
    monkeypatch.setattr(
        verify_module,
        "check_upgrade",
        lambda *args, **kwargs: asyncio.sleep(0, result=("passed", None, {})),
    )
    monkeypatch.setattr(verify_module.shutil, "copyfile", failing_copy)
    with _serving(tmp_path) as simple:
        code = main(
            _args(
                host,
                manifest,
                simple,
                "--expected-digests",
                str(evidence),
                "--download-dir",
                str(downloads),
                "--report",
                str(tmp_path / "r.json"),
            )
        )
    # 报告先落盘、制品交付失败时按工具错误退出，不留下裸 traceback。
    assert code == 2
    (row,) = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["packages"]
    assert row["status"] == "passed"
    assert downloads.exists() and not list(downloads.iterdir())
