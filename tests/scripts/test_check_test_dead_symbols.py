"""scripts/check_test_dead_symbols.py 契约测试。"""

import importlib.util
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_test_dead_symbols.py"
_SPEC = importlib.util.spec_from_file_location("check_test_dead_symbols", SCRIPT)
assert _SPEC and _SPEC.loader
_MOD = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _MOD
_SPEC.loader.exec_module(_MOD)
find_dead_tested_functions = _MOD.find_dead_tested_functions


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def test_flags_dead_direct_and_module_attr_calls_and_ignores_live_or_routes(
    tmp_path: Path,
) -> None:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "app" / "mod.py").write_text(
        "def dead_direct():\n    return 1\n"
        "def dead_attr():\n    return 2\n"
        "def live_fn():\n    return 3\n"
        "@router.get('/x')\n"
        "def route_fn():\n    return 4\n",
        encoding="utf-8",
    )
    (tmp_path / "main.py").write_text(
        "from app.mod import live_fn\nlive_fn()\n", encoding="utf-8"
    )
    (tmp_path / "tests").mkdir()
    _git(tmp_path, "init", "-b", "dev")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "base")

    (tmp_path / "tests" / "test_mod.py").write_text(
        "from app import mod\n"
        "from app.mod import dead_direct, live_fn, route_fn\n"
        "def test_all():\n"
        "    assert dead_direct() == 1\n"
        "    assert mod.dead_attr() == 2\n"
        "    assert live_fn() == 3\n"
        "    assert route_fn() == 4\n",
        encoding="utf-8",
    )
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "pr")

    hits = find_dead_tested_functions(tmp_path, base_ref="HEAD~1")
    joined = "\n".join(hits)
    assert "dead_direct" in joined
    assert "dead_attr" in joined
    assert "live_fn" not in joined
    assert "route_fn" not in joined
