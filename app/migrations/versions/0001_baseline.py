"""冻结 legacy (<= v2.5) 出口基线。

Revision ID: 0001
Revises:
"""

from __future__ import annotations

from collections.abc import Sequence

revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
FROM_RELEASE = "v5.10.0-beta.5"


def upgrade() -> None:
    """基线版本不改写数据；仅标记已进入 Alembic 线性版本链。"""


def downgrade() -> None:
    raise NotImplementedError("只向前不回退，请从升级前备份恢复")
