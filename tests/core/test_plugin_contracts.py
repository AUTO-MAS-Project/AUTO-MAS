"""插件服务契约生成器的回归。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from app.plugin.contracts import (
    check,
    discover_providers,
    generate_contracts,
    iter_packages,
    lookup_service,
    scan_package,
    write,
)


def _write_package(root: Path, name: str, body: str) -> Path:
    package_dir = root / name / "src" / name
    package_dir.mkdir(parents=True)
    (package_dir / "__init__.py").write_text(body, encoding="utf-8")
    return package_dir


DEMO_PROVIDER = """
from __future__ import annotations

from typing import overload


class DemoPlugin:
    provides_services = {
        "demo.pkg.v1.greet": "greet",
        "demo.pkg.v1.query": "query",
    }

    def greet(self, name: str) -> str:
        return f"hello {name}"

    async def query(self, *, limit: int = 10, mode: str = "simple") -> list[str]:
        raise NotImplementedError
"""


def test_scan_package_preserves_signatures_without_importing(tmp_path: Path) -> None:
    sentinel = tmp_path / "imported.txt"
    package_dir = _write_package(
        tmp_path,
        "demo_pkg",
        f"""
from pathlib import Path

Path({str(sentinel)!r}).write_text("boom", encoding="utf-8")

class DemoPlugin:
    provides_services = {{"demo.pkg.v1.greet": "greet"}}

    def greet(self, name: str, /, *, prefix: str = "hi", **extra: int) -> str:
        return name
""",
    )
    provider = scan_package(package_dir)
    assert provider is not None
    assert not sentinel.exists()
    assert provider.class_name == "DemoPlugin"
    assert [item.service for item in provider.services] == ["demo.pkg.v1.greet"]
    callable_line = provider.services[0].callables[0]
    assert callable_line.startswith("def __call__(self, name: str, /, *, prefix: str =")
    assert "**extra: int" in callable_line
    assert callable_line.endswith("-> str: ...")


def test_plugin_class_reexported_from_submodule(tmp_path: Path) -> None:
    package_dir = tmp_path / "extern_pkg"
    source_dir = package_dir / "src" / "extern_pkg"
    source_dir.mkdir(parents=True)
    (source_dir / "__init__.py").write_text(
        "from .plugin import ExternalPlugin\nPLUGIN = ExternalPlugin\n",
        encoding="utf-8",
    )
    (source_dir / "plugin.py").write_text(
        """
class ExternalPlugin:
    provides_services = {"extern.v1.hello": "hello"}

    async def hello(self, name: str) -> str:
        return name
""",
        encoding="utf-8",
    )
    provider = scan_package(source_dir)
    assert provider is not None
    assert provider.class_module == "extern_pkg.plugin"
    service = provider.services[0]
    assert service.is_async is True
    assert "async def __call__(self, name: str) -> str" in service.callables[0]


def test_static_service_method_has_no_self_parameter(tmp_path: Path) -> None:
    package_dir = _write_package(
        tmp_path,
        "static_pkg",
        """
class DemoPlugin:
    provides_services = {"demo.static.v1.value": "get_value"}

    @staticmethod
    def get_value(name: str, /) -> str:
        return name
""",
    )
    provider = scan_package(package_dir)
    assert provider is not None
    callable_line = provider.services[0].callables[0]
    assert callable_line.startswith("def __call__(name: str, /) -> str")
    assert "self" not in callable_line


def test_overloads_are_rendered_as_overloads(tmp_path: Path) -> None:
    package_dir = _write_package(
        tmp_path,
        "overload_pkg",
        """
from typing import overload


class DemoPlugin:
    provides_services = {"demo.pkg.v1.lookup": "lookup"}

    @overload
    def lookup(self, key: str) -> str: ...
    @overload
    def lookup(self, key: int) -> int: ...
    def lookup(self, key: object) -> object:
        return key
""",
    )
    provider = scan_package(package_dir)
    assert provider is not None
    service = provider.services[0]
    assert service.is_overload is True
    assert service.is_async is False
    assert len(service.callables) == 2
    assert all("key: str" in item or "key: int" in item for item in service.callables)


def test_single_service_uses_direct_require(tmp_path: Path) -> None:
    package_dir = _write_package(
        tmp_path,
        "single_pkg",
        """
class DemoPlugin:
    provides_services = {"single.v1.greet": "greet"}

    def greet(self, name: str) -> str:
        return name
""",
    )
    provider = scan_package(package_dir)
    assert provider is not None
    result = generate_contracts(package_dir.parent.parent)
    assert [item.provider.import_name for item in result.contracts] == ["single_pkg"]
    pyi = result.contracts[0].pyi_text
    assert "@overload" not in pyi
    assert "def require(self, name: Literal['single.v1.greet'], /)" in pyi


def test_generate_writes_and_check_detects_drift(tmp_path: Path) -> None:
    _write_package(tmp_path, "demo_pkg", DEMO_PROVIDER)
    result = generate_contracts(tmp_path)
    assert len(result.contracts) == 1
    write(result)
    contract = result.contracts[0]
    assert contract.pyi_path.is_file()
    assert contract.services_path.is_file()
    assert check(result) == []

    payload = json.loads(contract.services_path.read_text(encoding="utf-8"))
    assert payload["schema"] == "auto-mas.plugin-services/v1"
    assert [item["service"] for item in payload["services"]] == [
        "demo.pkg.v1.greet",
        "demo.pkg.v1.query",
    ]
    assert payload["services"][1]["async"] is True

    contract.pyi_path.write_text(contract.pyi_text + "# drift\n", encoding="utf-8")
    stale = check(result)
    assert str(contract.pyi_path) in stale


def test_unknown_method_falls_back_to_any(tmp_path: Path) -> None:
    package_dir = _write_package(
        tmp_path,
        "broken_pkg",
        """
class DemoPlugin:
    provides_services = {"broken.v1.greet": "missing"}

    def greet(self, name: str) -> str:
        return name
""",
    )
    provider = scan_package(package_dir)
    assert provider is not None
    assert provider.services[0].callables == (
        "def __call__(self, *args: Any, **kwargs: Any) -> Any: ...",
    )
    assert any("找不到方法 missing" in warning for warning in provider.warnings)


def test_iter_packages_and_lookup(tmp_path: Path) -> None:
    package_dir = _write_package(tmp_path, "demo_pkg", DEMO_PROVIDER)
    assert list(iter_packages(tmp_path)) == [package_dir]
    providers = discover_providers(tmp_path)
    assert len(providers) == 1
    matches = lookup_service(tmp_path, "demo.pkg.v1.query")
    assert len(matches) == 1
    assert matches[0][0].import_name == "demo_pkg"


def test_cli_check_returns_nonzero_on_drift(tmp_path: Path) -> None:
    _write_package(tmp_path, "demo_pkg", DEMO_PROVIDER)
    script = Path(__file__).resolve().parents[2] / "scripts" / "plugin_contracts.py"
    generated = subprocess.run(
        [sys.executable, str(script), "generate", str(tmp_path)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert generated.returncode == 0, generated.stdout + generated.stderr

    checked = subprocess.run(
        [sys.executable, str(script), "check", str(tmp_path)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr

    pyi = tmp_path / "demo_pkg" / "src" / "demo_pkg" / "api.pyi"
    pyi.write_text(pyi.read_text(encoding="utf-8") + "# drift\n", encoding="utf-8")
    stale = subprocess.run(
        [sys.executable, str(script), "check", str(tmp_path)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert stale.returncode == 1
    assert "stale" in stale.stdout


def test_mypy_accepts_generated_protocol(tmp_path: Path) -> None:
    package_dir = _write_package(tmp_path, "demo_pkg", DEMO_PROVIDER)
    result = generate_contracts(tmp_path)
    write(result)
    assert not check(result)

    consumer = tmp_path / "consumer.py"
    consumer.write_text(
        """
from demo_pkg.api import DemoPkgServices


def use(services: DemoPkgServices) -> str:
    call = services.require("demo.pkg.v1.greet")
    return call("world")
""",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["MYPYPATH"] = str(package_dir.parent)
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--strict",
            "--follow-imports=skip",
            "--ignore-missing-imports",
            str(consumer),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr

    bad = tmp_path / "bad.py"
    bad.write_text(
        """
from demo_pkg.api import DemoPkgServices


def use(services: DemoPkgServices) -> object:
    return services.require("demo.pkg.v1.greett")
""",
        encoding="utf-8",
    )
    failed = subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--strict",
            "--follow-imports=skip",
            "--ignore-missing-imports",
            str(bad),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert failed.returncode != 0
    assert "overload variant" in failed.stdout
