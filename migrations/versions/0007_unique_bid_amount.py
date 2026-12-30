"""no two bids of the same amount in an auction

Revision ID: 0007
Revises: 0006
"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # This fails if an auction already holds duplicate amounts from the time before bids were
    # safe under concurrency. That is intended: a person must decide which bid counts.
    op.create_unique_constraint("uq_bids_auction_id_amount", "bids", ["auction_id", "amount"])


def downgrade() -> None:
    op.drop_constraint("uq_bids_auction_id_amount", "bids")
