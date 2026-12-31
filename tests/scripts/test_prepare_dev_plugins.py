"""开发态旧档迁移通过 CLI 边界验证，不使用外部发行源。"""

import os
import subprocess
from pathlib import Path
from zipfile import ZipFile

from app.plugin.runtime.core_version import current_core_version
from app.plugin.types import MANAGED_PLUGINS_MARKER
from tests.wheel_support import library_wheel, probe_plugin_wheel

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/prepare_dev_plugins.py"


def test_prepare_dev_plugins_requires_explicit_safe_target(tmp_path, plugin_venv):
    """旧现场、受管目标或不兼容的制品均不能写入；预检后仅迁移匹配的插件。"""
    prefix, python, site = plugin_venv
    data = tmp_path / "old dev"
    legacy = data / "plugins/pypi/site-packages"
    legacy.mkdir(parents=True)
    wheels = tmp_path / "trusted wheels"
    wheels.mkdir()
    sdk = current_core_version()
    original = probe_plugin_wheel(wheels, sdk)
    for wheel in (original, library_wheel(wheels)):
        with ZipFile(wheel) as archive:
            archive.extractall(legacy)
    # 同目录可存放其他平台/解释器的制品，不能误选。
    library_wheel(wheels, tag="cp311-cp311-win_amd64")
    module = Path("e2e_probe_adapter/__init__.py")
    original_code = (legacy / module).read_bytes()
    (legacy / module).write_text(
        "raise AssertionError('不要导入本地旧插件')", encoding="utf-8"
    )
    (legacy / "unrelated.py").write_text("unrelated")
    env = {
        **os.environ,
        "UV_PROJECT_ENVIRONMENT": str(prefix),
        "VIRTUAL_ENV": str(prefix),
        "AUTO_MAS_ENV": "development",
        "AUTO_MAS_BACKEND_REPO": "",
    }

    def run(*args, rejected=""):
        result = subprocess.run(
            [
                str(python),
                "-X",
                "utf8",
                str(SCRIPT),
                "--data-root",
                str(data),
                "--wheel-dir",
                str(wheels),
                *args,
            ],
            env=env,
            cwd=tmp_path,
            capture_output=True,
            encoding="utf-8",
            timeout=60,
        )
        if rejected:
            assert result.returncode != 0 and rejected in result.stderr, result
            assert not (site / module).exists()
            assert not (site / "sample_lib").exists()
        else:
            assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    marker = prefix / MANAGED_PLUGINS_MARKER
    marker.touch()
    run("--apply", rejected="独立源码开发环境")
    marker.unlink()
    env["AUTO_MAS_BACKEND_REPO"] = str(SCRIPT.parents[1])
    run("--apply", rejected="独立源码开发环境")
    env["AUTO_MAS_BACKEND_REPO"] = ""
    handoff = legacy.with_name("site-packages.previous")
    handoff.mkdir()
    run("--apply", rejected="site-packages.previous")
    handoff.rmdir()
    owner = site / "another_package-1.0.dist-info" / "METADATA"
    owner.parent.mkdir()
    owner.write_text(
        "Metadata-Version: 2.1\nName: another-package\nVersion: 1.0\n"
        "Keywords: auto-mas-plugin,auto-mas-id:e2e_probe_adapter\n"
    )
    run("--apply", rejected="插件 ID")
    owner.unlink()
    owner.parent.rmdir()
    probe_plugin_wheel(wheels, "0.0.1")
    run("--apply", rejected="不兼容")
    probe_plugin_wheel(wheels, sdk)
    assert "e2e-probe-adapter==1.0.0" in run()
    assert not (site / module).exists()
    run("--apply")
    assert (site / module).read_bytes() == original_code
    assert (site / "sample_lib/__init__.py").exists()
    assert (
        (legacy / module).read_text(encoding="utf-8").startswith("raise AssertionError")
    )
    assert not (site / "unrelated.py").exists()
    assert not (site / "auto_mas_core").exists()
    assert "均已安装" in run("--apply")
