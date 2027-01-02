"""配套 wheel 清单须实际启用所有声明的插件，不能只安装文件。"""

import json
import os
import runpy
import subprocess
import sys
import sysconfig
import venv
import zipfile
from pathlib import Path

import pytest
import yaml

from app.plugin.runtime.core_version import source_core_version
from tests.wheel_support import library_wheel, write_record

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "frontend/e2e/fixtures"


def test_extra_wheel_enables_declared_plugin_and_checks_batch(tmp_path):
    wheel = tmp_path / "e2e_probe_adapter-1.0.0-py3-none-any.whl"
    info = "e2e_probe_adapter-1.0.0.dist-info"
    sdk = source_core_version(ROOT)
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(
            "e2e_probe_adapter/__init__.py",
            "from auto_mas_core import BasePlugin\n"
            "class Plugin(BasePlugin):\n    pass\nPLUGIN = Plugin\n",
        )
        archive.writestr(
            f"{info}/METADATA",
            "Metadata-Version: 2.1\nName: e2e-probe-adapter\nVersion: 1.0.0\n"
            "Keywords: auto-mas-plugin,auto-mas-id:e2e_probe_adapter\n"
            f"Requires-Python: >=3.12\nRequires-Dist: auto-mas-core=={sdk}\n\n"
            '<!-- auto-mas:i18n {"display_name_i18n":{"zh-CN":"probe"},'
            '"description_i18n":{"zh-CN":"probe"},"tags_i18n":{"zh-CN":["probe"]}} -->\n',
        )
        archive.writestr(
            f"{info}/WHEEL",
            "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        archive.writestr(f"{info}/top_level.txt", "e2e_probe_adapter\n")
        write_record(archive, info)

    manifest_reader = runpy.run_path(str(FIXTURES / "wheel_manifest.py"))[
        "read_wheel_manifest"
    ]
    sources = {"e2e-probe-adapter": wheel}
    required = tmp_path / "packages.toml"
    plugin = '[plugins]\ne2e-probe-adapter = "e2e_probe_adapter"\n'
    required.write_text('libraries = ["sample-lib"]\n' + plugin)
    with pytest.raises(ValueError, match="sample-lib"):
        manifest_reader(sources, required_packages=required, sdk_version=sdk)

    library = library_wheel(tmp_path)
    batch = {**sources, "sample-lib": library}
    with pytest.raises(ValueError, match="auto-mas-core==0.9.9"):
        manifest_reader(batch, required_packages=required, sdk_version="0.9.9")

    prepare = runpy.run_path(str(ROOT / "scripts/prepare_test_plugins.py"))["prepare"]
    target = tmp_path / "installed"
    prepare(tmp_path, required, target)
    assert (target / "e2e_probe_adapter/__init__.py").is_file()
    assert json.loads((target / ".acceptance.json").read_text())["sdk"] == str(sdk)

    duplicate = tmp_path / "another-artifact" / wheel.name
    duplicate.parent.mkdir()
    duplicate.write_bytes(wheel.read_bytes())
    with pytest.raises(ValueError, match="重复提供"):
        prepare(tmp_path, required, target)

    required.write_text(
        "libraries = []\n" + plugin + 'sample-lib = "expected_adapter"\n'
    )
    with pytest.raises(ValueError, match="expected_adapter"):
        manifest_reader(batch, required_packages=required, sdk_version=sdk)

    data = tmp_path / "data"
    data.mkdir()
    env_dir = tmp_path / "venv"
    venv.create(env_dir, with_pip=False)
    venv_python = env_dir / (
        "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
    )
    venv_site = Path(
        subprocess.check_output(
            [
                str(venv_python),
                "-c",
                "import sysconfig; print(sysconfig.get_path('purelib'))",
            ],
            text=True,
        ).strip()
    )
    # 继承当前解释器依赖（含 pywin32.pth 等嵌套 .pth）以导入宿主代码，同时让
    # site.getsitepackages() 只扫描隔离 venv 自身的 site-packages，避免污染当前环境。
    (venv_site / "_test_parent_deps.pth").write_text(
        f"import site; site.addsitedir({sysconfig.get_path('purelib')!r})\n",
        encoding="utf-8",
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("AUTO_MAS_E2E_")
    }
    env["AUTO_MAS_ENV"] = "development"
    env["AUTO_MAS_E2E_EXTRA_WHEELS"] = str(wheel)
    env["UV_OVERRIDE"] = (data / "plugins/pypi/e2e-wheel-requirements.txt").as_uri()
    result = subprocess.run(
        [
            str(venv_python),
            "-X",
            "utf8",
            str(FIXTURES / "seed-profile.py"),
            "--plugins-only",
        ],
        cwd=data,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (data / "plugins/pypi/site-packages").exists()
    assert (venv_site / "e2e_probe_adapter/__init__.py").is_file()
    registry = yaml.safe_load(
        (data / "config/plugin_registry.yaml").read_text(encoding="utf-8")
    )
    record = next(
        item["info"]
        for item in registry["data"].values()
        if item["info"]["plugin_name"] == "e2e_probe_adapter"
    )
    assert record["enabled"]
    assert record["source"] == "installed"
    assert record["package_name"] == "e2e-probe-adapter"
    assert record["version"] == "1.0.0"
    manifest = json.loads(
        (data / "plugins/pypi/e2e-wheel-manifest.json").read_text(encoding="utf-8")
    )
    assert manifest == manifest_reader(sources)
