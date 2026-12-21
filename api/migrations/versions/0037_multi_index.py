"""Ordered index-target selections for jobs, saved searches and schedules.

Revision ID: 0037
Revises: 0036

``index_target_id`` remains the first/primary target for backwards
compatibility. The new nullable JSON columns carry the full ordered list of
targets (all in one region) when more than one is selected.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("jobs", "filter_templates", "schedules"):
        op.add_column(table, sa.Column("index_target_ids", sa.JSON(), nullable=True))


def downgrade() -> None:
    for table in ("schedules", "filter_templates", "jobs"):
        op.drop_column(table, "index_target_ids")
