"""composite indexes for paging

Revision ID: 0002
Revises: 0001
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_auctions_category_end_time", "auctions", ["category", "end_time", "id"])
    op.create_index("ix_auctions_end_time", "auctions", ["end_time", "id"])
    op.create_index("ix_bids_auction_id_created_at", "bids", ["auction_id", "created_at", "id"])
    # The new index starts with auction_id, so the old one is redundant.
    op.drop_index("ix_bids_auction_id", table_name="bids")


def downgrade() -> None:
    op.create_index("ix_bids_auction_id", "bids", ["auction_id"])
    op.drop_index("ix_bids_auction_id_created_at", table_name="bids")
    op.drop_index("ix_auctions_end_time", table_name="auctions")
    op.drop_index("ix_auctions_category_end_time", table_name="auctions")
