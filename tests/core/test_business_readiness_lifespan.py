"""真实 main.main() 与应用 lifespan：经健康接口读取业务就绪结算，不需要发行 wheel。"""

import importlib.util
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "t11_sdk_matrix", REPO / "docs/testing/t11/check_sdk_matrix.py"
)
assert _spec is not None and _spec.loader is not None
matrix = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(matrix)


def _root(tmp_path: Path, name: str) -> Path:
    root = tmp_path / name
    (root / "config").mkdir(parents=True)
    (root / "data").mkdir()
    general = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a401"
    (root / "config/scripts.yaml").write_text(
        "order:\n"
        f"  - uid: {general}\n"
        "    type: GeneralConfig\n"
        "data:\n"
        f"  {general}:\n"
        "    Info:\n"
        "      Name: T11 就绪对照\n",
        encoding="utf-8",
    )
    with closing(sqlite3.connect(root / "data/data.db")) as db, db:
        db.execute("CREATE TABLE version(v text)")
        db.execute("INSERT INTO version VALUES ('v2.3')")
    return root


@pytest.mark.parametrize("sdk", ["development", "production"])
@pytest.mark.parametrize(
    ("case", "stage", "code"),
    [
        ("ready", None, None),
        ("corrupt_config", "config_migration", "BUSINESS_MIGRATION_FAILED"),
        ("history", "business_start", "BUSINESS_START_FAILED"),
    ],
)
def test_lifespan_settles_through_health(tmp_path, sdk, case, stage, code):
    """开发态与发行态 SDK 下，经 lifespan 与健康接口结算三种情况。"""
    root = _root(tmp_path, case)
    if case == "corrupt_config":
        (root / "config/scripts.yaml").write_text("order: [\n", encoding="utf-8")
    elif case == "history":
        # 配置与插件都就绪，历史库路径被目录占住：失败在配置之后，归业务启动阶段。
        (root / "data/history.db").mkdir()
    result = matrix.start(root, sdk, case)
    matrix.expect(result, root, stage, code)
    failure = result["health"]["businessFailure"]
    if stage is not None:
        assert failure["missingPlugins"] == []
        assert failure["operationId"] is None
