"""auction version and per-auction bid sequence

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("bids", sa.Column("sequence", sa.BigInteger()))
    op.execute("""
        UPDATE bids SET sequence = numbered.position
        FROM (SELECT id, row_number() OVER (PARTITION BY auction_id ORDER BY id) AS position
              FROM bids) AS numbered
        WHERE bids.id = numbered.id
    """)
    op.alter_column("bids", "sequence", nullable=False)

    # Priorities came from one global sequence. They become positions within the auction,
    # and the version starts above them.
    op.execute("""
        UPDATE proxy_bids SET priority = numbered.position
        FROM (SELECT id, row_number() OVER (PARTITION BY auction_id ORDER BY priority) AS position
              FROM proxy_bids) AS numbered
        WHERE proxy_bids.id = numbered.id
    """)
    op.execute("DROP SEQUENCE proxy_priority_seq")

    for column in ("version", "last_sequence"):
        op.add_column(
            "auctions", sa.Column(column, sa.BigInteger(), nullable=False, server_default="0")
        )
    op.execute("""
        UPDATE auctions SET
          last_sequence = (SELECT count(*) FROM bids WHERE auction_id = auctions.id),
          version = (SELECT count(*) FROM proxy_bids WHERE auction_id = auctions.id)
    """)
    for column in ("version", "last_sequence"):
        op.alter_column("auctions", column, server_default=None)


def downgrade() -> None:
    op.drop_column("auctions", "last_sequence")
    op.drop_column("auctions", "version")
    op.execute("CREATE SEQUENCE proxy_priority_seq")
    op.execute("SELECT setval('proxy_priority_seq', (SELECT max(priority) + 1 FROM proxy_bids))")
    op.drop_column("bids", "sequence")
