"""New migration.

Revision ID: new_revision
Revises: previous_revision
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "new_revision"
down_revision = "previous_revision"
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
