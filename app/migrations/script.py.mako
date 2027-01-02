"""${message}

Revision ID: ${up_revision}
Revises: ${down_revision | comma,n}
Create Date: ${create_date}
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import context, op
import sqlalchemy as sa
${imports if imports else ""}

revision: str = ${repr(up_revision)}
down_revision: str | Sequence[str] | None = ${repr(down_revision)}
branch_labels: str | Sequence[str] | None = ${repr(branch_labels)}
depends_on: str | Sequence[str] | None = ${repr(depends_on)}
# FROM_RELEASE = "vX.Y.Z"  # 仅供查阅：编写时基线发行版，不参与调度


def upgrade() -> None:
    # 可通过 context.config.attributes.get("data_root") 读写 config/data/history 下的文件。
    ${upgrades if upgrades else "pass"}


def downgrade() -> None:
    raise NotImplementedError("只向前不回退，请从升级前备份恢复")
