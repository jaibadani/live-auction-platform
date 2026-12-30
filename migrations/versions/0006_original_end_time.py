"""remember the end time before anti-sniping extensions

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("auctions", sa.Column("original_end_time", sa.DateTime(timezone=True)))
    op.execute("UPDATE auctions SET original_end_time = end_time")
    op.alter_column("auctions", "original_end_time", nullable=False)


def downgrade() -> None:
    op.drop_column("auctions", "original_end_time")
