"""插件服务契约生成器的回归。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.plugin.contracts import (
    check,
    discover_providers,
    generate_contracts,
    generate_many,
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
    # staticmethod 没有 provider self，但 Protocol 的 __call__ 仍需要协议实例。
    assert callable_line.startswith("def __call__(self, name: str, /) -> str")


def test_overloads_are_rendered_as_overloads(tmp_path: Path) -> None:
    package_dir = _write_package(
        tmp_path,
        "overload_pkg",
        '''
from typing import overload


class DemoPlugin:
    provides_services = {"demo.pkg.v1.lookup": "lookup"}

    @overload
    def lookup(self, key: str) -> str: ...
    @overload
    def lookup(self, key: int) -> int: ...
    def lookup(self, key: object) -> object:
        """Lookup a value by key."""
        return key
''',
    )
    provider = scan_package(package_dir)
    assert provider is not None
    service = provider.services[0]
    assert service.is_overload is True
    assert service.is_async is False
    assert len(service.callables) == 2
    assert all("key: str" in item or "key: int" in item for item in service.callables)
    assert service.doc == "Lookup a value by key."

    result = generate_contracts(tmp_path)
    write(result)
    pyi = result.contracts[0].pyi_text
    assert "Lookup a value by key." in pyi
    compile(pyi, "api.pyi", "exec")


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


def test_annotation_imports_and_docstrings_are_preserved(tmp_path: Path) -> None:
    package_dir = _write_package(
        tmp_path,
        "doc_pkg",
        '''
from typing import Mapping


class DemoPlugin:
    """演示 docstring 进入生成物。"""

    provides_services = {"doc.v1.get": "get"}

    def get(self, values: Mapping[str, int]) -> str:
        """Return the first key.

        The docstring is part of the published contract, not just implementation
        detail: IDEs and AI tooling need it while reading api.pyi.
        """
        return next(iter(values))
''',
    )
    result = generate_contracts(tmp_path)
    write(result)
    contract = result.contracts[0]
    pyi = contract.pyi_text
    assert "from typing import Mapping" in pyi
    assert "Mapping[str, int]" in pyi
    assert "Return the first key." in pyi
    # api.pyi 本身必须仍是合法 Python 语法。
    compile(pyi, "api.pyi", "exec")
    payload = json.loads(contract.services_path.read_text(encoding="utf-8"))
    assert payload["services"][0]["doc"].startswith("Return the first key.")
    assert package_dir.is_dir()


def test_staticmethod_generated_pyi_compiles(tmp_path: Path) -> None:
    package_dir = _write_package(
        tmp_path,
        "static_compile_pkg",
        """
class DemoPlugin:
    provides_services = {"static.compile.v1.value": "get_value"}

    @staticmethod
    def get_value(name: str, /) -> str:
        return name
""",
    )
    result = generate_contracts(tmp_path)
    contract = result.contracts[0]
    assert "def __call__(self, name: str, /) -> str" in contract.pyi_text
    compile(contract.pyi_text, "api.pyi", "exec")
    assert package_dir.is_dir()


def test_empty_provides_reports_stale_generated_contract(tmp_path: Path) -> None:
    package_dir = _write_package(
        tmp_path,
        "empty_pkg",
        """
class DemoPlugin:
    provides_services = {"empty.v1.greet": "greet"}

    def greet(self, name: str) -> str:
        return name
""",
    )
    result = generate_contracts(tmp_path)
    write(result)
    assert check(result) == []

    (package_dir / "__init__.py").write_text(
        """
class DemoPlugin:
    provides_services = {}
""",
        encoding="utf-8",
    )
    # 旧 api.pyi 仍在，iter_packages 不能因为“没有服务”而漏掉这个包。
    assert list(iter_packages(tmp_path)) == [package_dir]
    provider = scan_package(package_dir)
    assert provider is not None
    assert provider.services == ()
    stale = check(generate_many([provider]))
    assert str(package_dir / "api.pyi") in stale


def test_cli_check_fails_after_last_service_removed(tmp_path: Path) -> None:
    package_dir = _write_package(tmp_path, "empty_cli_pkg", DEMO_PROVIDER)
    script = Path(__file__).resolve().parents[2] / "scripts" / "plugin_contracts.py"
    generated = subprocess.run(
        [sys.executable, str(script), "generate", str(tmp_path)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert generated.returncode == 0, generated.stdout + generated.stderr

    (package_dir / "__init__.py").write_text(
        """
class DemoPlugin:
    provides_services = {}
""",
        encoding="utf-8",
    )
    checked = subprocess.run(
        [sys.executable, str(script), "check", str(tmp_path)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert checked.returncode == 1, checked.stdout + checked.stderr
    assert "stale" in checked.stdout


def test_explicit_empty_services_does_not_inherit_parent(tmp_path: Path) -> None:
    package_dir = _write_package(
        tmp_path,
        "explicit_empty_pkg",
        """
class ParentPlugin:
    provides_services = {"parent.v1.get": "get"}

    def get(self) -> str:
        return "parent"


class ChildPlugin(ParentPlugin):
    # 明确清空：运行时不会注册父类服务，契约也不能把它写回来。
    provides_services = {}

PLUGIN = ChildPlugin
""",
    )
    assert scan_package(package_dir) is None


def test_inherited_services_remain_when_class_does_not_redeclare(
    tmp_path: Path,
) -> None:
    package_dir = _write_package(
        tmp_path,
        "inherited_pkg",
        """
class ParentPlugin:
    provides_services = {"parent.v1.get": "get"}

    def get(self) -> str:
        return "parent"


class ChildPlugin(ParentPlugin):
    pass

PLUGIN = ChildPlugin
""",
    )
    provider = scan_package(package_dir)
    assert provider is not None
    assert [item.service for item in provider.services] == ["parent.v1.get"]


def test_project_root_scan_ignores_nested_subpackage_and_rewrites_relative_import(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        """
[project]
name = "demo-provider"
version = "0.1.0"
keywords = ["auto-mas-plugin", "auto-mas-id:demo_provider"]
""",
        encoding="utf-8",
    )
    package = project / "src" / "demo_provider"
    (package / "services").mkdir(parents=True)
    (package / "__init__.py").write_text(
        """
from .services.plugin import DemoPlugin

PLUGIN = DemoPlugin
""",
        encoding="utf-8",
    )
    (package / "services" / "__init__.py").write_text("", encoding="utf-8")
    (package / "services" / "models.py").write_text(
        """
class Reply:
    pass
""",
        encoding="utf-8",
    )
    (package / "services" / "plugin.py").write_text(
        """
from .models import Reply


class DemoPlugin:
    provides_services = {"demo.provider.v1.reply": "reply"}

    def reply(self, name: str) -> Reply:
        return Reply()
""",
        encoding="utf-8",
    )

    packages = iter_packages(tmp_path)
    assert packages == [package]
    result = generate_contracts(tmp_path)
    write(result)
    assert len(result.contracts) == 1
    assert (package / "api.pyi").is_file()
    assert not (package / "services" / "api.pyi").exists()

    pyi = result.contracts[0].pyi_text
    assert "from .services.models import Reply" in pyi
    compile(pyi, "api.pyi", "exec")

    assert len(lookup_service(tmp_path, "demo.provider.v1.reply")) == 1


def test_empty_contract_renders_valid_protocol(tmp_path: Path) -> None:
    package_dir = _write_package(
        tmp_path,
        "empty_render_pkg",
        '''
class DemoPlugin:
    provides_services = {"empty.render.v1.greet": "greet"}

    def greet(self, name: str) -> str:
        """Say hello."""
        return name
''',
    )
    result = generate_contracts(tmp_path)
    write(result)
    assert check(result) == []

    (package_dir / "__init__.py").write_text(
        """
class DemoPlugin:
    provides_services = {}
""",
        encoding="utf-8",
    )
    provider = scan_package(package_dir)
    assert provider is not None
    empty = generate_many([provider])
    compile(empty.contracts[0].pyi_text, "api.pyi", "exec")
    assert "class EmptyRenderPkgServices(Protocol):" in empty.contracts[0].pyi_text
    assert (
        "class EmptyRenderPkgServices(Protocol):\n    ..."
        in empty.contracts[0].pyi_text
    )


def test_project_package_accepts_distribution_name_different_from_import(
    tmp_path: Path,
) -> None:
    project = tmp_path / "mismatch"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        """
[project]
name = "dist-name"
version = "0.1.0"
keywords = ["auto-mas-plugin", "auto-mas-id:mismatch"]

[tool.setuptools]
packages = ["actual_pkg"]
""",
        encoding="utf-8",
    )
    package = project / "src" / "actual_pkg"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(
        """
class DemoPlugin:
    provides_services = {"mismatch.v1.run": "run"}

    def run(self, value: str) -> str:
        return value
""",
        encoding="utf-8",
    )
    assert iter_packages(project) == [package]
    provider = scan_package(package)
    assert provider is not None
    assert provider.import_name == "actual_pkg"
    assert provider.services[0].callables[0] == (
        "def __call__(self, value: str) -> str: ..."
    )


def test_same_named_types_from_different_modules_get_aliases(tmp_path: Path) -> None:
    project = tmp_path / "same_types"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        """
[project]
name = "same-types"
version = "0.1.0"
keywords = ["auto-mas-plugin", "auto-mas-id:same_types"]
""",
        encoding="utf-8",
    )
    package = project / "src" / "same_types"
    providers = package / "providers"
    providers.mkdir(parents=True)
    (package / "__init__.py").write_text(
        """
from .providers.left import LeftBase
from .providers.right import RightBase


class CombinedPlugin(LeftBase, RightBase):
    provides_services = {
        "same.v1.left": "left",
        "same.v1.right": "right",
    }


PLUGIN = CombinedPlugin
""",
        encoding="utf-8",
    )
    (providers / "__init__.py").write_text("", encoding="utf-8")
    for side in ("left", "right"):
        (providers / f"{side}.py").write_text(
            f"""
from .{side}_models import Reply


class {side.title()}Base:
    def {side}(self, value: Reply) -> Reply:
        return value
""",
            encoding="utf-8",
        )
        answer = "left: int" if side == "left" else "right: str"
        (providers / f"{side}_models.py").write_text(
            f"""
class Reply:
    {answer}
""",
            encoding="utf-8",
        )

    result = generate_contracts(project)
    assert len(result.contracts) == 1
    pyi = result.contracts[0].pyi_text
    assert "from .providers.left_models import Reply" in pyi
    assert "from .providers.right_models import Reply as Reply_" in pyi
    assert "value: Reply" in pyi
    assert "value: Reply_" in pyi
    compile(pyi, str(result.contracts[0].pyi_path), "exec")
    write(result)

    consumer = tmp_path / "consumer_alias.py"
    consumer.write_text(
        """
from same_types.api import SameTypesServices
from same_types.providers.left_models import Reply as LeftReply
from same_types.providers.right_models import Reply as RightReply


def use(services: SameTypesServices, left: LeftReply, right: RightReply) -> None:
    services.require("same.v1.left")(left)
    services.require("same.v1.right")(right)
    services.require("same.v1.left")(right)
    services.require("same.v1.right")(left)
""",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["MYPYPATH"] = str(package.parent)
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--strict",
            "--ignore-missing-imports",
            "--no-incremental",
            str(consumer),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode != 0, completed.stdout + completed.stderr
    assert "left_models.Reply" in completed.stdout
    assert "right_models.Reply" in completed.stdout


def _run_mypy_consumer(
    tmp_path: Path, package: Path, consumer_text: str
) -> subprocess.CompletedProcess[str]:
    consumer = tmp_path / "consumer.py"
    consumer.write_text(consumer_text, encoding="utf-8")
    env = dict(os.environ)
    env["MYPYPATH"] = str(package.parent)
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--strict",
            "--ignore-missing-imports",
            "--no-incremental",
            str(consumer),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_local_type_in_package_root_is_imported_for_consumer(tmp_path: Path) -> None:
    project = tmp_path / "local_root"
    (project / "src" / "local_root").mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        """
[project]
name = "local-root"
version = "0.1.0"
keywords = ["auto-mas-plugin", "auto-mas-id:local_root"]
""",
        encoding="utf-8",
    )
    package = project / "src" / "local_root"
    (package / "__init__.py").write_text(
        """
from __future__ import annotations


class Reply:
    def read_text(self) -> str:
        return "ok"


class LocalPlugin:
    provides_services = {"local.v1.hello": "hello"}

    def hello(self) -> Reply:
        return Reply()


PLUGIN = LocalPlugin
""",
        encoding="utf-8",
    )
    result = generate_contracts(project)
    pyi = result.contracts[0].pyi_text
    assert "from . import Reply" in pyi
    assert "-> Reply: ..." in pyi
    compile(pyi, str(result.contracts[0].pyi_path), "exec")
    write(result)
    completed = _run_mypy_consumer(
        tmp_path,
        package,
        """
from local_root.api import LocalRootServices


def use(services: LocalRootServices) -> None:
    services.require("local.v1.hello")().read_text()
""",
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_local_type_in_submodule_is_imported_for_consumer(tmp_path: Path) -> None:
    project = tmp_path / "local_sub"
    package = project / "src" / "local_sub"
    package.mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        """
[project]
name = "local-sub"
version = "0.1.0"
keywords = ["auto-mas-plugin", "auto-mas-id:local_sub"]
""",
        encoding="utf-8",
    )
    (package / "__init__.py").write_text(
        """
from .plugin import LocalPlugin

PLUGIN = LocalPlugin
""",
        encoding="utf-8",
    )
    (package / "plugin.py").write_text(
        """
from __future__ import annotations


class Reply:
    def read_text(self) -> str:
        return "ok"


class LocalPlugin:
    provides_services = {"local.v1.hello": "hello"}

    def hello(self) -> Reply:
        return Reply()
""",
        encoding="utf-8",
    )
    result = generate_contracts(project)
    pyi = result.contracts[0].pyi_text
    assert "from .plugin import Reply" in pyi
    compile(pyi, str(result.contracts[0].pyi_path), "exec")
    write(result)
    completed = _run_mypy_consumer(
        tmp_path,
        package,
        """
from local_sub.api import LocalSubServices


def use(services: LocalSubServices) -> None:
    services.require("local.v1.hello")().read_text()
""",
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_quoted_forward_reference_imports_type(tmp_path: Path) -> None:
    project = tmp_path / "quoted_ref"
    package = project / "src" / "quoted_ref"
    package.mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        """
[project]
name = "quoted-ref"
version = "0.1.0"
keywords = ["auto-mas-plugin", "auto-mas-id:quoted_ref"]
""",
        encoding="utf-8",
    )
    (package / "__init__.py").write_text(
        """
from .plugin import QuotedPlugin

PLUGIN = QuotedPlugin
""",
        encoding="utf-8",
    )
    (package / "plugin.py").write_text(
        """
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import Reply


class QuotedPlugin:
    provides_services = {"quoted.v1.get": "get"}

    def get(self) -> "Reply":
        raise NotImplementedError
""",
        encoding="utf-8",
    )
    (package / "models.py").write_text(
        """
class Reply:
    def kind(self) -> str:
        return "reply"
""",
        encoding="utf-8",
    )
    result = generate_contracts(project)
    pyi = result.contracts[0].pyi_text
    assert "from .models import Reply" in pyi
    assert "-> Reply: ..." in pyi
    write(result)
    completed = _run_mypy_consumer(
        tmp_path,
        package,
        """
from quoted_ref.api import QuotedRefServices


def use(services: QuotedRefServices) -> None:
    services.require("quoted.v1.get")().kind()
""",
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_type_checking_branch_wins_over_runtime_fallback(tmp_path: Path) -> None:
    project = tmp_path / "branch_type"
    package = project / "src" / "branch_type"
    package.mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        """
[project]
name = "branch-type"
version = "0.1.0"
keywords = ["auto-mas-plugin", "auto-mas-id:branch_type"]
""",
        encoding="utf-8",
    )
    (package / "__init__.py").write_text(
        """
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path as Reply
else:
    from pathlib import PurePath as Reply


class BranchPlugin:
    provides_services = {"branch.v1.dir": "directory"}

    def directory(self) -> Reply:
        return Reply()


PLUGIN = BranchPlugin
""",
        encoding="utf-8",
    )
    result = generate_contracts(project)
    pyi = result.contracts[0].pyi_text
    assert "from pathlib import Path" in pyi
    assert "PurePath" not in pyi
    write(result)
    completed = _run_mypy_consumer(
        tmp_path,
        package,
        """
from branch_type.api import BranchTypeServices


def use(services: BranchTypeServices) -> None:
    services.require("branch.v1.dir")().rmdir()
""",
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_each_local_module_imports_its_own_same_named_type(tmp_path: Path) -> None:
    project = tmp_path / "local_dup"
    package = project / "src" / "local_dup"
    package.mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        """
[project]
name = "local-dup"
version = "0.1.0"
keywords = ["auto-mas-plugin", "auto-mas-id:local_dup"]
""",
        encoding="utf-8",
    )
    (package / "__init__.py").write_text(
        """
from .left import LeftPlugin
from .right import RightPlugin


class Combined(LeftPlugin, RightPlugin):
    provides_services = {"dup.v1.left": "left", "dup.v1.right": "right"}


PLUGIN = Combined
""",
        encoding="utf-8",
    )
    for side in ("left", "right"):
        (package / f"{side}.py").write_text(
            f"""
from __future__ import annotations


class Reply:
    def {side}_only(self) -> str:
        return "{side}"


class {side.title()}Plugin:
    def {side}(self) -> Reply:
        return Reply()
""",
            encoding="utf-8",
        )
    result = generate_contracts(project)
    pyi = result.contracts[0].pyi_text
    assert "from .left import Reply" in pyi
    assert "from .right import Reply as " in pyi
    compile(pyi, str(result.contracts[0].pyi_path), "exec")
    write(result)
    completed = _run_mypy_consumer(
        tmp_path,
        package,
        """
from local_dup.api import LocalDupServices


def use(services: LocalDupServices) -> None:
    services.require("dup.v1.left")().left_only()
    services.require("dup.v1.right")().right_only()
""",
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_nested_forward_reference_is_imported(tmp_path: Path) -> None:
    project = tmp_path / "nested_ref"
    package = project / "src" / "nested_ref"
    package.mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        """
[project]
name = "nested-ref"
version = "0.1.0"
keywords = ["auto-mas-plugin", "auto-mas-id:nested_ref"]
""",
        encoding="utf-8",
    )
    (package / "__init__.py").write_text(
        """
from .plugin import NestedPlugin

PLUGIN = NestedPlugin
""",
        encoding="utf-8",
    )
    (package / "plugin.py").write_text(
        """
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import Reply


class NestedPlugin:
    provides_services = {"nested.v1.all": "all"}

    def all(self) -> list["Reply"]:
        raise NotImplementedError
""",
        encoding="utf-8",
    )
    (package / "models.py").write_text(
        """
class Reply:
    def kind(self) -> str:
        return "nested"
""",
        encoding="utf-8",
    )
    result = generate_contracts(project)
    pyi = result.contracts[0].pyi_text
    assert "from .models import Reply" in pyi
    assert "list[Reply]" in pyi
    write(result)
    completed = _run_mypy_consumer(
        tmp_path,
        package,
        """
from nested_ref.api import NestedRefServices


def use(services: NestedRefServices) -> None:
    [item.kind() for item in services.require("nested.v1.all")()]
""",
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_package_import_alias_is_preserved(tmp_path: Path) -> None:
    project = tmp_path / "alias_pkg"
    package = project / "src" / "alias_pkg"
    package.mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        """
[project]
name = "alias-pkg"
version = "0.1.0"
keywords = ["auto-mas-plugin", "auto-mas-id:alias_pkg"]
""",
        encoding="utf-8",
    )
    (package / "__init__.py").write_text(
        """
class Reply:
    def kind(self) -> str:
        return "alias"


from .plugin import AliasPlugin

PLUGIN = AliasPlugin
""",
        encoding="utf-8",
    )
    (package / "plugin.py").write_text(
        """
from __future__ import annotations

import alias_pkg as types_


class AliasPlugin:
    provides_services = {"alias.v1.get": "get"}

    def get(self) -> types_.Reply:
        raise NotImplementedError
""",
        encoding="utf-8",
    )
    result = generate_contracts(project)
    pyi = result.contracts[0].pyi_text
    assert "import alias_pkg as types_" in pyi
    assert "-> types_.Reply: ..." in pyi
    write(result)
    completed = _run_mypy_consumer(
        tmp_path,
        package,
        """
from alias_pkg.api import AliasPkgServices


def use(services: AliasPkgServices) -> None:
    services.require("alias.v1.get")().kind()
""",
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_quoted_forward_refs_get_renamed_aliases(tmp_path: Path) -> None:
    project = tmp_path / "quoted_alias"
    package = project / "src" / "quoted_alias"
    providers = package / "providers"
    providers.mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        """
[project]
name = "quoted-alias"
version = "0.1.0"
keywords = ["auto-mas-plugin", "auto-mas-id:quoted_alias"]
""",
        encoding="utf-8",
    )
    (package / "__init__.py").write_text(
        """
from .providers.left import LeftBase
from .providers.right import RightBase


class CombinedPlugin(LeftBase, RightBase):
    provides_services = {
        "quoted.v1.left": "left",
        "quoted.v1.right": "right",
    }


PLUGIN = CombinedPlugin
""",
        encoding="utf-8",
    )
    (providers / "__init__.py").write_text("", encoding="utf-8")
    (providers / "left_models.py").write_text(
        "class Reply:\n    pass\n", encoding="utf-8"
    )
    (providers / "right_models.py").write_text(
        "class Reply:\n    pass\n", encoding="utf-8"
    )
    (providers / "left.py").write_text(
        """
from .left_models import Reply


class LeftBase:
    def left(self) -> "Reply":
        return Reply()
""",
        encoding="utf-8",
    )
    (providers / "right.py").write_text(
        """
from .right_models import Reply


class RightBase:
    def right(self, value: "Reply") -> list["Reply"]:
        return [value]
""",
        encoding="utf-8",
    )

    result = generate_contracts(project)
    pyi = result.contracts[0].pyi_text
    assert "from .providers.right_models import Reply as Reply_right_models" in pyi
    assert "-> list[Reply_right_models]" in pyi
    assert "value: Reply_right_models" in pyi
    compile(pyi, str(result.contracts[0].pyi_path), "exec")
    write(result)

    good = _run_mypy_consumer(
        tmp_path,
        package,
        """
from quoted_alias.api import QuotedAliasServices
from quoted_alias.providers.left_models import Reply as LeftReply
from quoted_alias.providers.right_models import Reply as RightReply


def use(services: QuotedAliasServices, left: LeftReply, right: RightReply) -> None:
    left_value: LeftReply = services.require("quoted.v1.left")()
    right_value: list[RightReply] = services.require("quoted.v1.right")(right)
    assert left_value is left
""",
    )
    assert good.returncode == 0, good.stdout + good.stderr

    bad = _run_mypy_consumer(
        tmp_path,
        package,
        """
from quoted_alias.api import QuotedAliasServices
from quoted_alias.providers.left_models import Reply as LeftReply


def use(services: QuotedAliasServices, left: LeftReply) -> None:
    services.require("quoted.v1.right")(left)
""",
    )
    assert bad.returncode != 0, bad.stdout + bad.stderr
    assert "right_models.Reply" in bad.stdout


def test_literal_strings_and_enum_members_are_preserved(tmp_path: Path) -> None:
    project = tmp_path / "literal_contract"
    package = project / "src" / "literal_contract"
    package.mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        """
[project]
name = "literal-contract"
version = "0.1.0"
keywords = ["auto-mas-plugin", "auto-mas-id:literal_contract"]
""",
        encoding="utf-8",
    )
    (package / "__init__.py").write_text(
        """
from enum import Enum
from typing import Literal
from typing import Literal as L


class Mode(Enum):
    FAST = "fast"
    SLOW = "slow"


class LiteralPlugin:
    provides_services = {
        "literal.v1.mode": "set_mode",
        "literal.v1.enum": "set_enum",
        "literal.v1.alias": "set_alias",
    }

    def set_mode(self, mode: Literal["fast", "slow"]) -> str:
        return str(mode)

    def set_enum(self, mode: Literal[Mode.FAST]) -> str:
        return str(mode)

    def set_alias(self, mode: L["fast"]) -> str:
        return str(mode)


PLUGIN = LiteralPlugin
""",
        encoding="utf-8",
    )

    result = generate_contracts(project)
    pyi = result.contracts[0].pyi_text
    assert "Literal['fast', 'slow']" in pyi
    assert "Literal[Mode.FAST]" in pyi
    assert "L['fast']" in pyi
    assert "from . import Mode" in pyi
    assert "from typing import Literal as L" in pyi
    assert "'fast'" not in pyi.split("from typing import Literal as L", 1)[0]
    compile(pyi, str(result.contracts[0].pyi_path), "exec")
    write(result)

    good = _run_mypy_consumer(
        tmp_path,
        package,
        """
from literal_contract import Mode
from literal_contract.api import LiteralContractServices


def use(services: LiteralContractServices) -> None:
    services.require("literal.v1.mode")("fast")
    services.require("literal.v1.enum")(Mode.FAST)
    services.require("literal.v1.alias")("fast")
""",
    )
    assert good.returncode == 0, good.stdout + good.stderr

    bad = _run_mypy_consumer(
        tmp_path,
        package,
        """
from literal_contract.api import LiteralContractServices


def use(services: LiteralContractServices) -> None:
    services.require("literal.v1.mode")("nope")
    services.require("literal.v1.enum")("fast")
    services.require("literal.v1.alias")("nope")
""",
    )
    assert bad.returncode != 0, bad.stdout + bad.stderr
    assert "Literal" in bad.stdout


def test_typing_extensions_literal_preserves_quoted_values(tmp_path: Path) -> None:
    project = tmp_path / "ext_literal"
    package = project / "src" / "ext_literal"
    package.mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        """
[project]
name = "ext-literal"
version = "0.1.0"
keywords = ["auto-mas-plugin", "auto-mas-id:ext_literal"]
""",
        encoding="utf-8",
    )
    (package / "__init__.py").write_text(
        """
from typing_extensions import Literal
import typing_extensions as te


class ExtLiteralPlugin:
    provides_services = {
        "ext.v1.mode": "set_mode",
        "ext.v1.alias": "set_alias",
    }

    def set_mode(self, mode: Literal["fast"]) -> str:
        return mode

    def set_alias(self, mode: te.Literal["slow"]) -> str:
        return mode


PLUGIN = ExtLiteralPlugin
""",
        encoding="utf-8",
    )

    result = generate_contracts(project)
    pyi = result.contracts[0].pyi_text
    assert "Literal['fast']" in pyi
    assert "te.Literal['slow']" in pyi
    # typing_extensions 的 Literal 也是 Literal；生成物可复用 typing 的预导入。
    assert "import typing_extensions as te" in pyi
    compile(pyi, str(result.contracts[0].pyi_path), "exec")
    write(result)

    good = _run_mypy_consumer(
        tmp_path,
        package,
        """
from ext_literal.api import ExtLiteralServices


def use(services: ExtLiteralServices) -> None:
    services.require("ext.v1.mode")("fast")
    services.require("ext.v1.alias")("slow")
""",
    )
    assert good.returncode == 0, good.stdout + good.stderr

    bad = _run_mypy_consumer(
        tmp_path,
        package,
        """
from ext_literal.api import ExtLiteralServices


def use(services: ExtLiteralServices) -> None:
    services.require("ext.v1.mode")("nope")
    services.require("ext.v1.alias")("nope")
""",
    )
    assert bad.returncode != 0, bad.stdout + bad.stderr


def test_first_explicit_empty_base_blocks_later_services(tmp_path: Path) -> None:
    package = _write_package(
        tmp_path,
        "multi_empty",
        """
class EmptyBase:
    provides_services = {}


class ServiceBase:
    provides_services = {"multi.v1.run": "run"}

    def run(self, value: str) -> str:
        return value


class ChildPlugin(EmptyBase, ServiceBase):
    pass


PLUGIN = ChildPlugin
""",
    )

    # Python 的属性查找先命中 EmptyBase 的显式空表；生成器也必须停在这里，
    # 不能跳过它去继承右侧基类的服务。
    assert scan_package(package) is None


def test_multiple_inheritance_uses_python_mro_for_methods(tmp_path: Path) -> None:
    package = _write_package(
        tmp_path,
        "mro_pkg",
        """
class Base:
    def read(self) -> object:
        return object()


class Left(Base):
    pass


class Right(Base):
    def read(self) -> str:
        return "right"


class Child(Left, Right):
    provides_services = {"mro.v1.read": "read"}


PLUGIN = Child
""",
    )

    provider = scan_package(package)
    assert provider is not None
    # Python 的 MRO 是 Child -> Left -> Right -> Base；Left 未覆写，
    # 实际 getattr 绑定的是 Right.read，因此签名必须是 str 而不是 object。
    assert provider.services[0].callables[0] == "def __call__(self) -> str: ..."


def test_zero_arg_dict_is_explicit_empty_services(tmp_path: Path) -> None:
    package = _write_package(
        tmp_path,
        "dict_empty",
        """
class Parent:
    provides_services = {"dict.v1.run": "run"}

    def run(self, value: str) -> str:
        return value


class Child(Parent):
    provides_services = dict()


PLUGIN = Child
""",
    )

    assert scan_package(package) is None


def test_aliased_empty_base_blocks_later_services(tmp_path: Path) -> None:
    package = _write_package(
        tmp_path,
        "aliased_base",
        """
from .base import EmptyBase as ImportedEmpty


class ServiceBase:
    provides_services = {"alias.v1.run": "run"}

    def run(self, value: str) -> str:
        return value


class Child(ImportedEmpty, ServiceBase):
    pass


PLUGIN = Child
""",
    )
    (package / "base.py").write_text(
        """
class EmptyBase:
    provides_services = {}
""",
        encoding="utf-8",
    )

    # 左基类经 import 别名引入，MRO 上仍先于 ServiceBase 命中显式空表；
    # 不能因为别名解析不到就跳过它，去继承右侧基类的服务。
    assert scan_package(package) is None


def test_empty_base_defined_in_subpackage_init_blocks_later_services(
    tmp_path: Path,
) -> None:
    package = _write_package(
        tmp_path,
        "subpkg_base",
        """
from .sub import EmptyBase as ImportedEmpty


class ServiceBase:
    provides_services = {"subpkg.v1.run": "run"}

    def run(self, value: str) -> str:
        return value


class Child(ImportedEmpty, ServiceBase):
    pass


PLUGIN = Child
""",
    )
    subpackage = package / "sub"
    subpackage.mkdir()
    (subpackage / "__init__.py").write_text(
        """
class EmptyBase:
    provides_services = {}
""",
        encoding="utf-8",
    )

    # 子包入口里的类模块名是 pkg.sub（不是 pkg.sub.__init__），
    # 否则导入单元找不到它，就会误跳过左边的显式空表。
    assert scan_package(package) is None


def test_plugin_import_alias_is_recognized_as_export(tmp_path: Path) -> None:
    package = _write_package(
        tmp_path,
        "plugin_alias",
        """
from .provider import Greeter as PLUGIN
""",
    )
    (package / "provider.py").write_text(
        """
class Greeter:
    provides_services = {"alias.v1.hello": "hello"}

    def hello(self, name: str) -> str:
        return f"hello {name}"
""",
        encoding="utf-8",
    )

    # 宿主读到的 PLUGIN 是导入别名，生成器也必须从它定位插件类。
    provider = scan_package(package)
    assert provider is not None
    assert [service.service for service in provider.services] == ["alias.v1.hello"]


def test_plugin_entry_alias_resolves_module_not_short_name(tmp_path: Path) -> None:
    package = _write_package(
        tmp_path,
        "alias_entry",
        """
from .b import Greeter
PLUGIN = Greeter
""",
    )
    (package / "a.py").write_text(
        """
class Greeter:
    provides_services = {"a.v1.wrong": "hello"}

    def hello(self) -> str:
        return "a"
""",
        encoding="utf-8",
    )
    (package / "b.py").write_text(
        """
class Greeter:
    provides_services = {"b.v1.good": "hello"}

    def hello(self) -> str:
        return "b"
""",
        encoding="utf-8",
    )

    # a.py 也有同名 Greeter；入口绑定来自 b，不能按扫描顺序挑第一个。
    provider = scan_package(package)
    assert provider is not None
    assert provider.class_module == "alias_entry.b"
    assert [service.service for service in provider.services] == ["b.v1.good"]


def test_inheritance_cycle_guard_uses_module_and_name(tmp_path: Path) -> None:
    package = _write_package(
        tmp_path,
        "cycle_same_name",
        """
from .right import Base as RBase


class ServiceBase:
    provides_services = {"cycle.v1.run": "run"}

    def run(self, value: str) -> str:
        return value


class Child(RBase, ServiceBase):
    pass


PLUGIN = Child
""",
    )
    (package / "left.py").write_text(
        """
class Base:
    provides_services = {}
""",
        encoding="utf-8",
    )
    (package / "right.py").write_text(
        """
from .left import Base as LeftBase


class Base(LeftBase):
    pass
""",
        encoding="utf-8",
    )

    # left.Base 与 right.Base 同名；继承链里必须按 (module, name) 防环，
    # 否则 left.Base 的显式空表被当成递归跳过，误捡 ServiceBase 的服务。
    assert scan_package(package) is None


def test_subpackage_reexport_resolves_entry_provider(tmp_path: Path) -> None:
    package = _write_package(
        tmp_path,
        "nested_entry",
        """
from .sub import Provider
PLUGIN = Provider
""",
    )
    subpackage = package / "sub"
    subpackage.mkdir()
    (subpackage / "__init__.py").write_text(
        """
from .impl import Provider
""",
        encoding="utf-8",
    )
    (subpackage / "impl.py").write_text(
        """
class Provider:
    provides_services = {"nested.v1.hello": "hello"}

    def hello(self, name: str) -> str:
        return f"hello {name}"
""",
        encoding="utf-8",
    )

    # 子包 __init__ 再转出 Provider，入口解析必须沿模块导出链追到 impl。
    provider = scan_package(package)
    assert provider is not None
    assert provider.class_module == "nested_entry.sub.impl"
    assert [service.service for service in provider.services] == ["nested.v1.hello"]


def test_unresolved_entry_does_not_fall_back_to_helper(tmp_path: Path) -> None:
    package = _write_package(
        tmp_path,
        "broken_entry",
        """
from .sub import Missing
PLUGIN = Missing


class Helper:
    provides_services = {"helper.v1.wrong": "hello"}

    def hello(self, value: str) -> str:
        return value
""",
    )
    subpackage = package / "sub"
    subpackage.mkdir()
    (subpackage / "__init__.py").write_text("", encoding="utf-8")

    # PLUGIN 已声明但解析失败：不能退回按裸名把 Helper 当成插件。
    provider = scan_package(package)
    assert provider is not None
    assert provider.unresolved_export is True
    assert provider.services == ()
    assert provider.class_name == ""
    assert provider.warnings and "PLUGIN" in provider.warnings[0]


def test_cli_check_fails_when_entry_export_is_unresolved(tmp_path: Path) -> None:
    package_dir = _write_package(
        tmp_path,
        "broken_entry_cli",
        """
from .sub import Missing
PLUGIN = Missing
""",
    )
    (package_dir.parents[1] / "pyproject.toml").write_text(
        """
[project]
name = "broken-entry-cli"
keywords = ["auto-mas-plugin", "auto-mas-id:broken_entry_cli"]
""",
        encoding="utf-8",
    )
    subpackage = package_dir / "sub"
    subpackage.mkdir()
    (subpackage / "__init__.py").write_text("", encoding="utf-8")
    script = Path(__file__).resolve().parents[2] / "scripts" / "plugin_contracts.py"
    checked = subprocess.run(
        [sys.executable, str(script), "check", str(tmp_path)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert checked.returncode == 1, checked.stdout + checked.stderr
    assert "cannot be resolved" in checked.stdout


def test_chained_export_assignment_resolves_provider(tmp_path: Path) -> None:
    project = tmp_path / "chain_export"
    package = project / "src" / "chain_export"
    (package / "sub").mkdir(parents=True)
    (package / "__init__.py").write_text(
        """
from .sub import Provider

PLUGIN = Provider
""",
        encoding="utf-8",
    )
    (package / "sub" / "__init__.py").write_text(
        """
from .impl import Real

Provider = Real
""",
        encoding="utf-8",
    )
    (package / "sub" / "impl.py").write_text(
        """
class Real:
    provides_services = {"chain.v1.read": "read"}

    def read(self, value: str) -> str:
        return value
""",
        encoding="utf-8",
    )

    provider = scan_package(package)
    assert provider is not None
    assert provider.unresolved_export is False
    assert provider.class_name == "Real"
    assert provider.class_module == "chain_export.sub.impl"
    assert provider.services[0].service == "chain.v1.read"


def test_overload_alias_is_recognized_and_typed_for_consumers(tmp_path: Path) -> None:
    project = tmp_path / "alias_overload"
    (project / "src" / "alias_overload").mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        """
[project]
name = "alias-overload"
version = "0.1.0"
keywords = ["auto-mas-plugin", "auto-mas-id:alias_overload"]
""",
        encoding="utf-8",
    )
    package = project / "src" / "alias_overload"
    (package / "__init__.py").write_text(
        """
from typing import overload as ov


class AliasPlugin:
    provides_services = {"alias.v1.read": "read"}

    @ov
    def read(self, value: str) -> str: ...
    @ov
    def read(self, value: int) -> int: ...
    def read(self, value: object) -> object:
        return value
""",
        encoding="utf-8",
    )

    provider = scan_package(package)
    assert provider is not None
    service = provider.services[0]
    assert service.is_overload is True
    assert len(service.callables) == 2
    assert any("value: str" in item for item in service.callables)
    assert any("value: int" in item for item in service.callables)

    result = generate_contracts(project)
    write(result)
    compile(result.contracts[0].pyi_text, "api.pyi", "exec")

    good = _run_mypy_consumer(
        tmp_path,
        package,
        """
from alias_overload.api import AliasOverloadServices


def use(services: AliasOverloadServices) -> None:
    text: str = services.require("alias.v1.read")("value")
    number: int = services.require("alias.v1.read")(7)
""",
    )
    assert good.returncode == 0, good.stdout + good.stderr

    bad = _run_mypy_consumer(
        tmp_path,
        package,
        """
from alias_overload.api import AliasOverloadServices


def use(services: AliasOverloadServices) -> None:
    services.require("alias.v1.read")(b"value")
""",
    )
    assert bad.returncode != 0, bad.stdout + bad.stderr


def test_unresolved_export_is_never_written(tmp_path: Path) -> None:
    project = tmp_path / "unresolved"
    (project / "src" / "unresolved").mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        """
[project]
name = "unresolved"
version = "0.1.0"
keywords = ["auto-mas-plugin", "auto-mas-id:unresolved"]
""",
        encoding="utf-8",
    )
    package = project / "src" / "unresolved"
    (package / "__init__.py").write_text(
        """
class Helper:
    provides_services = {"unresolved.v1.value": "value"}

    def value(self) -> str:
        return "x"

PLUGIN = Missing
""",
        encoding="utf-8",
    )
    result = generate_contracts(project)
    assert result.contracts
    assert result.contracts[0].provider.unresolved_export is True

    try:
        write(result)
    except ValueError as exc:
        assert "unresolved" in str(exc)
    else:
        raise AssertionError("unresolved contracts must not be written")

    existing = package / "api.pyi"
    existing.write_text("SENTINEL\n", encoding="utf-8")
    completed = subprocess.run(
        [
            sys.executable,
            str(
                Path(__file__).resolve().parents[2] / "scripts" / "plugin_contracts.py"
            ),
            "generate",
            str(project),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1, completed.stdout + completed.stderr
    assert existing.read_text(encoding="utf-8") == "SENTINEL\n"
    assert "cannot generate unresolved" in completed.stdout


def test_export_assignment_alias_is_resolved_for_inheritance(tmp_path: Path) -> None:
    project = tmp_path / "chain_inherit"
    package = project / "src" / "chain_inherit"
    (package / "sub").mkdir(parents=True)
    (package / "__init__.py").write_text(
        """
from .sub import Provider


class Plugin(Provider):
    pass


PLUGIN = Plugin
""",
        encoding="utf-8",
    )
    (package / "sub" / "__init__.py").write_text(
        """
from .impl import Real

Provider = Real
""",
        encoding="utf-8",
    )
    (package / "sub" / "impl.py").write_text(
        """
class Real:
    provides_services = {"chain.inherit.v1.read": "read"}

    def read(self, value: str) -> str:
        return value
""",
        encoding="utf-8",
    )

    provider = scan_package(package)
    assert provider is not None
    assert provider.class_name == "Plugin"
    assert provider.unresolved_export is False
    assert [service.service for service in provider.services] == [
        "chain.inherit.v1.read"
    ]
    assert (
        provider.services[0]
        .callables[0]
        .startswith("def __call__(self, value: str) -> str")
    )


def test_lazy_plugin_export_is_not_treated_as_empty_contract(tmp_path: Path) -> None:
    project = tmp_path / "lazy_export"
    (project / "src" / "lazy_export").mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        """
[project]
name = "lazy-export"
version = "0.1.0"
keywords = ["auto-mas-plugin", "auto-mas-id:lazy_export"]
""",
        encoding="utf-8",
    )
    package = project / "src" / "lazy_export"
    (package / "__init__.py").write_text(
        """
__all__ = ["PLUGIN"]


def __getattr__(name: str) -> object:
    if name == "PLUGIN":
        from .impl import Real

        return Real
    raise AttributeError(name)
""",
        encoding="utf-8",
    )
    (package / "impl.py").write_text(
        """
class Real:
    provides_services = {"lazy.v1.read": "read"}

    def read(self, value: str) -> str:
        return value


class Helper:
    provides_services = {"lazy.v1.other": "other"}

    def other(self) -> str:
        return "other"
""",
        encoding="utf-8",
    )

    provider = scan_package(package)
    assert provider is not None
    assert provider.unresolved_export is True
    assert provider.services == ()
    assert "懒导出" in provider.warnings[0]

    result = generate_contracts(project)
    assert result.contracts
    try:
        write(result)
    except ValueError as exc:
        assert "unresolved" in str(exc)
    else:
        raise AssertionError("lazy export contracts must not be written")

    existing = package / "api.pyi"
    existing.write_text("SENTINEL\\n", encoding="utf-8")
    completed = subprocess.run(
        [
            sys.executable,
            str(
                Path(__file__).resolve().parents[2] / "scripts" / "plugin_contracts.py"
            ),
            "generate",
            str(project),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1, completed.stdout + completed.stderr
    assert existing.read_text(encoding="utf-8") == "SENTINEL\\n"


def test_split_all_then_added_plugin_is_unresolved(tmp_path: Path) -> None:
    project = tmp_path / "split_all_lazy"
    package = project / "src" / "split_all_lazy"
    package.mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        """
[project]
name = "split-all-lazy"
version = "0.1.0"
keywords = ["auto-mas-plugin", "auto-mas-id:split_all_lazy"]
""",
        encoding="utf-8",
    )
    (package / "__init__.py").write_text(
        """
__all__: list[str] = []


def __getattr__(name: str) -> object:
    if name == "PLUGIN":
        from .impl import Real

        return Real
    raise AttributeError(name)


__all__ = [*__all__, "PLUGIN"]
""",
        encoding="utf-8",
    )
    (package / "impl.py").write_text(
        """
class Real:
    provides_services = {"split.v1.read": "read"}

    def read(self, value: str) -> str:
        return value
""",
        encoding="utf-8",
    )

    provider = scan_package(package)
    assert provider is not None
    assert provider.unresolved_export is True
    assert "懒导出" in provider.warnings[0]

    # 旧生成物仍在时，不能把“入口解析失败”当成服务已删空覆盖掉。
    generated = generate_contracts(project)
    assert generated.contracts
    with pytest.raises(ValueError, match="unresolved"):
        write(generated)


def test_last_plugin_binding_wins_over_earlier_assignment(tmp_path: Path) -> None:
    project = tmp_path / "last_binding"
    package = _write_package(
        project,
        "last_binding",
        """
class Old:
    provides_services = {"old.v1.value": "value"}

    def value(self) -> str:
        return "old"


class Current:
    provides_services = {"current.v1.value": "value"}

    def value(self) -> int:
        return 1

PLUGIN = Old
PLUGIN = Current
""",
    )
    provider = scan_package(package)
    assert provider is not None
    assert provider.unresolved_export is False
    assert [service.service for service in provider.services] == ["current.v1.value"]
    assert provider.services[0].callables == ("def __call__(self) -> int: ...",)


def test_unparsable_root_does_not_overwrite_contracts(tmp_path: Path) -> None:
    project = tmp_path / "broken_root"
    package = _write_package(
        project,
        "broken_root",
        """
class RootPlugin:
    provides_services = {"broken.v1.value": "value"}

    def value(self) -> str:
        return "x"

PLUGIN = RootPlugin
""",
    )
    result = generate_contracts(project)
    write(result)
    pyi_before = (package / "api.pyi").read_text(encoding="utf-8")
    services_before = (package / "services.json").read_text(encoding="utf-8")

    (package / "__init__.py").write_text("def broken(:\\n", encoding="utf-8")

    provider = scan_package(package)
    assert provider is not None
    assert provider.unresolved_export is True
    assert "无法读取或解析" in provider.warnings[0]

    generated = generate_contracts(project)
    assert generated.contracts
    with pytest.raises(ValueError, match="unresolved"):
        write(generated)
    assert (package / "api.pyi").read_text(encoding="utf-8") == pyi_before
    assert (package / "services.json").read_text(encoding="utf-8") == services_before


def test_compliance_contract_blocker_affects_exit_code(tmp_path: Path) -> None:
    project = tmp_path / "compliance_unresolved"
    (project / "src" / "compliance_unresolved").mkdir(parents=True)
    (project / "README.md").write_text("demo\n", encoding="utf-8")
    (project / "pyproject.toml").write_text(
        """
[project]
name = "compliance-unresolved"
version = "0.1.0"
keywords = ["auto-mas-plugin", "auto-mas-id:compliance_unresolved"]
""",
        encoding="utf-8",
    )
    package = project / "src" / "compliance_unresolved"
    (package / "__init__.py").write_text(
        """
class Helper:
    provides_services = {"compliance.v1.value": "value"}

    def value(self) -> str:
        return "x"

PLUGIN = Missing
""",
        encoding="utf-8",
    )
    completed = subprocess.run(
        [
            sys.executable,
            str(
                Path(__file__).resolve().parents[2]
                / "scripts"
                / "plugin_compliance_check.py"
            ),
            str(project),
            "--json",
            "--check-types",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert completed.returncode == 1, completed.stdout + completed.stderr
    report = json.loads(completed.stdout)
    assert report["blocked"] is True
    assert report["stage_status"]["contracts"] == "FAIL"
    assert any(
        item["category"] == "SERVICE_CONTRACT_UNRESOLVED"
        and item["severity"] == "BLOCKER"
        for item in report["findings"]
    )


def test_compliance_contract_blocker_is_reported_only_in_shadow(tmp_path: Path) -> None:
    project = tmp_path / "shadow_unresolved"
    src = project / "src" / "shadow_unresolved"
    src.mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        "[project]\n"
        'name = "automas-shadow-unresolved"\n'
        'version = "0.1.0"\n'
        'keywords = ["auto-mas-plugin", "auto-mas-id:shadow_unresolved"]\n'
        'dependencies = ["auto-mas-core>=0.1.0"]\n',
        encoding="utf-8",
    )
    (project / "README.md").write_text(
        '<!-- auto-mas:i18n {"display_name_i18n":{"zh-CN":"示例"},"description_i18n":{"zh-CN":"描述"},"tags_i18n":{"zh-CN":["工具"]}} -->\n'
        "# Sample\n",
        encoding="utf-8",
    )
    (src / "__init__.py").write_text(
        "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
        "\n"
        "class Helper(BasePlugin):\n"
        '    provides_services = {"shadow.v1.value": "value"}\n'
        "\n"
        "    def value(self) -> str:\n"
        '        return "x"\n'
        "\n"
        "PLUGIN = Missing\n",
        encoding="utf-8",
    )
    completed = subprocess.run(
        [
            sys.executable,
            str(
                Path(__file__).resolve().parents[2]
                / "scripts"
                / "plugin_compliance_check.py"
            ),
            str(project),
            "--json",
            "--check-types",
            "--shadow",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    report = json.loads(completed.stdout)
    assert report["blocked"] is False
    assert any(
        item["category"] == "SERVICE_CONTRACT_UNRESOLVED" for item in report["findings"]
    )
