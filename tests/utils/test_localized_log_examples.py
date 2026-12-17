"""界面上可复制的日志表达式必须能编译，并从日志中提取预期字段。"""

import json
from pathlib import Path

import pytest

from app.utils.common.expression import compile_expression

_I18N = Path(__file__).resolve().parents[2] / "res" / "i18n"


@pytest.mark.parametrize(
    ("locale", "task", "start", "end"),
    [
        ("zh_CN", "任务执行", "开始时间", "结束时间"),
        ("zh_TW", "任務執行", "開始時間", "結束時間"),
        ("en", "task run", "start", "end"),
        ("ja", "タスク実行", "開始時刻", "終了時刻"),
        ("de_DE", "Aufgabenlauf", "Start", "Ende"),
        ("sv_SE", "uppgiftskörning", "start", "slut"),
    ],
)
def test_log_example_extracts_values(locale, task, start, end):
    catalog = json.loads((_I18N / f"{locale}.json").read_text(encoding="utf-8"))
    one = catalog["core.edit.exampleTaskRunS"]
    span = catalog["core.edit.exampleStartSEnd"]

    assert (
        compile_expression(one[one.index("$(") :]).extract(f"{task}: daily") == "daily"
    )
    assert (
        compile_expression(span[span.index("$(") :]).extract(
            f"{start}: 10:00\n{end}: 11:00"
        )
        == "10:00\n11:00"
    )
