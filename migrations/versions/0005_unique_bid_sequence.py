"""one bid per position in an auction

Revision ID: 0005
Revises: 0004
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint("uq_bids_auction_id_sequence", "bids", ["auction_id", "sequence"])


def downgrade() -> None:
    op.drop_constraint("uq_bids_auction_id_sequence", "bids")
