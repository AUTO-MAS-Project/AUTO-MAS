"""冻结 legacy (<= v2.5) 出口基线。"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..context import MigrationContext

REVISION = 1
DOWN_REVISION = None
FROM_RELEASE = "v5.10.0-beta.5"


def upgrade(ctx: MigrationContext) -> None:
    """基线版本不改写数据；仅标记已进入线性版本链。"""
    del ctx
