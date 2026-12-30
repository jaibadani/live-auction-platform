"""escrow sagas, and indexes for the schedule worker

Revision ID: 0010
Revises: 0009
"""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

STATES = (
    "holding",
    "awaiting_delivery",
    "releasing",
    "refunding",
    "completed",
    "refunded",
    "failed",
)


def _active_item_index(where: str) -> None:
    op.drop_index("uq_auctions_item_id_active", "auctions")
    op.create_index(
        "uq_auctions_item_id_active",
        "auctions",
        ["item_id"],
        unique=True,
        postgresql_where=sa.text(where),
    )


def upgrade() -> None:
    op.create_table(
        "escrow_sagas",
        sa.Column(
            "auction_id",
            sa.BigInteger(),
            sa.ForeignKey("auctions.id"),
            primary_key=True,
            autoincrement=False,
        ),
        sa.Column("buyer_id", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("seller_id", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column(
            "state",
            sa.Enum(*STATES, name="state", native_enum=False, create_constraint=True, length=20),
            nullable=False,
        ),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.Column("attempts", sa.BigInteger(), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("needs_attention", sa.Boolean(), nullable=False),
        sa.Column("last_error", sa.Text()),
        sa.Column("history", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("amount > 0", name="amount_positive"),
    )
    op.create_index(
        "ix_escrow_sagas_due",
        "escrow_sagas",
        ["due_at"],
        postgresql_where=sa.text("state NOT IN ('completed', 'refunded', 'failed')"),
    )
    op.create_index(
        "ix_auctions_to_close",
        "auctions",
        ["end_time"],
        postgresql_where=sa.text("status IN ('live', 'extended')"),
    )
    op.create_index(
        "ix_auctions_to_open",
        "auctions",
        ["start_time"],
        postgresql_where=sa.text("status = 'scheduled'"),
    )
    _active_item_index(
        "status <> 'cancelled' AND NOT (status = 'closed' AND current_price IS NULL)"
    )


def downgrade() -> None:
    _active_item_index("status <> 'cancelled'")
    op.drop_index("ix_auctions_to_open", "auctions")
    op.drop_index("ix_auctions_to_close", "auctions")
    op.drop_table("escrow_sagas")
