"""验证本地 RDP 独立组件打包脚本、版本文件与构建工作流契约。"""

from __future__ import annotations

import hashlib
import http.server
import importlib.util
import json
import sys
import threading
import zipfile
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_package_bundle():
    script = REPO_ROOT / "native" / "local-rdp" / "package-bundle.py"
    spec = importlib.util.spec_from_file_location("local_rdp_package_bundle", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_verify_remote_bundle():
    script = REPO_ROOT / "native" / "local-rdp" / "verify-remote-bundle.py"
    spec = importlib.util.spec_from_file_location(
        "local_rdp_verify_remote_bundle", script
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _prepare_stage(tmp_path: Path) -> tuple[Path, Path]:
    local_rdp = tmp_path / "stage" / "local-rdp"
    wrapper = tmp_path / "stage" / "rdp-wrapper"
    (local_rdp / "licenses").mkdir(parents=True)
    wrapper.mkdir(parents=True)
    for rel, content in (
        ("auto-mas-local-rdp.exe", b"MZ-host"),
        ("ycn_rdp.dll", b"MZ-bridge"),
        ("ycn_rdp.capabilities.json", b'{"version":1}\n'),
        ("native-deps.lock.json", b'{"deps":[]}\n'),
        ("build-origin.json", b'{"origin":"test"}\n'),
        ("THIRD-PARTY.md", b"# Notice\n"),
        ("licenses/LICENSE.txt", b"GPL-3.0\n"),
    ):
        (local_rdp / rel).write_bytes(content)
    for rel, content in (
        ("rdpwrap.dll", b"MZ-wrapper"),
        ("rdpwrap.ini", b"[Main]\r\n"),
        ("LICENSE.txt", b"MIT\n"),
        ("manifest.json", b'{"architecture":"x64"}\n'),
    ):
        (wrapper / rel).write_bytes(content)
    return local_rdp, wrapper


def test_package_bundle_creates_verified_archive_and_checksums(tmp_path: Path):
    module = _load_package_bundle()
    local_rdp, wrapper = _prepare_stage(tmp_path)
    out = tmp_path / "out"
    archive_path, checksums_path = module.package_bundle(
        version="v0.1.0",
        local_rdp_dir=local_rdp,
        wrapper_dir=wrapper,
        output_dir=out,
        app_sha="a" * 40,
        run_id="12345",
        rdp_runtime_lock=REPO_ROOT / "native" / "local-rdp" / "rdp-runtime.lock.json",
    )
    assert archive_path.name == "AUTO-MAS-Local-RDP-v0.1.0-win-x64.zip"
    expected_hash = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    assert checksums_path.read_text(encoding="utf-8") == (
        f"{expected_hash}  AUTO-MAS-Local-RDP-v0.1.0-win-x64.zip\n"
    )
    with zipfile.ZipFile(archive_path, "r") as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names
        assert "local-rdp/auto-mas-local-rdp.exe" in names
        assert "local-rdp/licenses/LICENSE.txt" in names
        assert "rdp-wrapper/rdpwrap.dll" in names
        assert "rdp-wrapper/manifest.json" in names
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["schemaVersion"] == 1
        assert manifest["version"] == "v0.1.0"
        assert manifest["architecture"] == "x64"
        assert manifest["appSha"] == "a" * 40
        assert manifest["runId"] == "12345"
        for rel, digest in manifest["files"].items():
            assert hashlib.sha256(zf.read(rel)).hexdigest() == digest


def test_package_bundle_rejects_invalid_version_and_missing_files(tmp_path: Path):
    module = _load_package_bundle()
    local_rdp, wrapper = _prepare_stage(tmp_path)
    with pytest.raises(ValueError, match="版本号无效"):
        module.package_bundle(
            version="0.1.0",
            local_rdp_dir=local_rdp,
            wrapper_dir=wrapper,
            output_dir=tmp_path / "out1",
            app_sha="a" * 40,
            run_id="1",
        )
    (wrapper / "rdpwrap.dll").unlink()
    with pytest.raises(ValueError, match="缺少必需文件"):
        module.package_bundle(
            version="v0.1.0",
            local_rdp_dir=local_rdp,
            wrapper_dir=wrapper,
            output_dir=tmp_path / "out2",
            app_sha="a" * 40,
            run_id="1",
        )


def test_local_rdp_version_file_and_workflows_contract():
    module = _load_package_bundle()
    version_file = REPO_ROOT / "res" / "local-rdp-version.txt"
    assert version_file.is_file()
    version = version_file.read_text(encoding="utf-8").strip()
    assert module.VERSION_PATTERN.fullmatch(version)

    build_app = yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / "build-app.yml").read_text(
            encoding="utf-8"
        )
    )
    build_steps = build_app["jobs"]["build"]["steps"]
    assert all(
        step.get("uses") != "./.github/actions/stage-local-rdp-client"
        for step in build_steps
    )
    assert (
        build_app["jobs"]["local-rdp"]["uses"]
        == "./.github/workflows/build-local-rdp.yml"
    )
    release_needs = build_app["jobs"]["release"]["needs"]
    if isinstance(release_needs, str):
        release_needs = [release_needs]
    assert set(release_needs) >= {"build", "local-rdp"}

    unpacked = yaml.safe_load(
        (
            REPO_ROOT / ".github" / "actions" / "build-windows-unpacked" / "action.yml"
        ).read_text(encoding="utf-8")
    )
    unpacked_uses = [step.get("uses") for step in unpacked["runs"]["steps"]]
    assert "./.github/actions/build-local-rdp" not in unpacked_uses
    assert "./.github/actions/stage-local-rdp-client" not in unpacked_uses

    rdp_workflow = yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / "build-local-rdp.yml").read_text(
            encoding="utf-8"
        )
    )
    on_config = rdp_workflow.get("on", rdp_workflow.get(True))
    assert "workflow_dispatch" in on_config
    assert "workflow_call" in on_config
    assert on_config["workflow_call"]["inputs"]["skip_if_exists"]["default"] is False
    assert set(rdp_workflow["jobs"]) == {"check", "build", "publish"}
    check_step = next(
        step
        for step in rdp_workflow["jobs"]["check"]["steps"]
        if step.get("id") == "check_version"
    )
    skip_expr = str(check_step["env"]["SKIP_IF_EXISTS"])
    assert "github.event_name" not in skip_expr
    assert "inputs.skip_if_exists" in skip_expr
    check_script = check_step["run"]
    assert check_script.index("native/local-rdp/verify-remote-bundle.py") < (
        check_script.index("缺少 GitHub Actions variable: DATACENTER_LOCALRDP_FILE_ID")
    )
    assert "$status -eq 'ready'" in check_script
    assert "跳过本地 RDP 组件自动发布" not in check_script

    publish_steps = rdp_workflow["jobs"]["publish"]["steps"]
    verify_steps = [
        step
        for step in publish_steps
        if "verify-remote-bundle.py" in str(step.get("run") or "")
    ]
    assert len(verify_steps) == 1
    assert "--expected-file" in str(verify_steps[0]["run"])


def test_verify_remote_bundle_rejects_unusable_records_and_verifies_download(tmp_path):
    package_mod = _load_package_bundle()
    verify_mod = _load_verify_remote_bundle()
    local_rdp, wrapper = _prepare_stage(tmp_path)
    archive_path, _ = package_mod.package_bundle(
        version="v0.1.0",
        local_rdp_dir=local_rdp,
        wrapper_dir=wrapper,
        output_dir=tmp_path / "out",
        app_sha="a" * 40,
        run_id="99",
    )
    archive_bytes = archive_path.read_bytes()
    archive_sha = hashlib.sha256(archive_bytes).hexdigest()

    state: dict[str, object] = {
        "versions": [],
        "downloads": {},
    }

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def do_GET(self):  # noqa: N802
            if self.path == "/api/v1/files/auto-mas/Resource/local-rdp/versions":
                body = json.dumps(
                    {"code": 0, "message": "ok", "data": state["versions"]}
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            prefix = "/api/v1/files/auto-mas/Resource/local-rdp/download?version_no="
            if self.path.startswith(prefix):
                ver_no = int(self.path[len(prefix) :])
                downloads = state["downloads"]
                assert isinstance(downloads, dict)
                payload = downloads.get(ver_no)
                if payload is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_response(404)
            self.end_headers()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}/api/v1"
    try:
        # 1. 空列表 -> missing
        res = verify_mod.inspect_remote_version("v0.1.0", (base_url,))
        assert res.status == "missing"

        # 2. change_note 存在但缺 SHA / file_size=0 -> unusable（绝不判 ready 跳过）
        state["versions"] = [
            {"version_no": 1, "file_size": 0, "sha256": "", "change_note": "v0.1.0"}
        ]
        res = verify_mod.inspect_remote_version("v0.1.0", (base_url,))
        assert res.status == "unusable"

        # 3. 元数据合法但实际下载入口 404 -> unusable
        state["versions"] = [
            {
                "version_no": 2,
                "file_size": len(archive_bytes),
                "sha256": archive_sha,
                "change_note": "v0.1.0",
            }
        ]
        res = verify_mod.inspect_remote_version("v0.1.0", (base_url,))
        assert res.status == "unusable"

        # 4. 下载体字节与元数据 SHA-256 不一致 -> unusable
        state["downloads"] = {2: b"corrupted" + b"0" * (len(archive_bytes) - 9)}
        res = verify_mod.inspect_remote_version("v0.1.0", (base_url,))
        assert res.status == "unusable"

        # 5. 元数据合法且下载体大小、SHA-256 与 manifest 版本全匹配 -> ready，且 verify CLI 通过
        state["downloads"] = {2: archive_bytes}
        res = verify_mod.inspect_remote_version("v0.1.0", (base_url,))
        assert res.status == "ready"
        assert (
            verify_mod.main(
                [
                    "verify",
                    "--version",
                    "v0.1.0",
                    "--base-url",
                    base_url,
                    "--expected-file",
                    str(archive_path),
                    "--retries",
                    "1",
                ]
            )
            == 0
        )

        # 6. 上传后若远端实际返回的包与刚上传的本地文件不匹配 -> verify CLI 失败阻断发版
        other_path = tmp_path / "other.zip"
        other_path.write_bytes(archive_bytes + b"extra")
        assert (
            verify_mod.main(
                [
                    "verify",
                    "--version",
                    "v0.1.0",
                    "--base-url",
                    base_url,
                    "--expected-file",
                    str(other_path),
                    "--retries",
                    "1",
                    "--retry-delay",
                    "0",
                ]
            )
            == 1
        )
    finally:
        server.shutdown()
        server.server_close()
