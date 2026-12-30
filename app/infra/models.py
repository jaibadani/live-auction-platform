"""Database tables. Money is stored as an integer number of minor units."""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Identity,
    Index,
    MetaData,
    Sequence,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.domain.auction import AuctionStatus
from app.domain.saga import SagaState


class Role(StrEnum):
    BUYER = "buyer"
    SELLER = "seller"
    ADMIN = "admin"


class HoldStatus(StrEnum):
    HELD = "held"
    RELEASED = "released"
    REFUNDED = "refunded"


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    type_annotation_map = {int: BigInteger, datetime: DateTime(timezone=True)}


def _enum(kind: type[StrEnum], name: str) -> Enum:
    """Text plus a CHECK constraint: easier to extend in a migration than a native enum."""
    return Enum(
        kind,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=20,
        values_callable=lambda e: [m.value for m in e],
    )


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True)  # stored lower-case
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[Role] = mapped_column(_enum(Role, "role"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Item(Base):
    __tablename__ = "items"

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    seller_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    # Raised by every change. The search index ignores anything older than what it has.
    version: Mapped[int] = mapped_column(default=1)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class Auction(Base):
    __tablename__ = "auctions"
    __table_args__ = (
        CheckConstraint("starting_price > 0", name="starting_price_positive"),
        CheckConstraint("min_increment > 0", name="min_increment_positive"),
        CheckConstraint("end_time > start_time", name="ends_after_start"),
        CheckConstraint(
            "(current_price IS NULL) = (high_bidder_id IS NULL)", name="price_has_bidder"
        ),
        # An item can be listed again only after its auction was cancelled or got no bids.
        Index(
            "uq_auctions_item_id_active",
            "item_id",
            unique=True,
            postgresql_where=text(
                "status <> 'cancelled' AND NOT (status = 'closed' AND current_price IS NULL)"
            ),
        ),
        # What the schedule worker looks for.
        Index(
            "ix_auctions_to_close",
            "end_time",
            postgresql_where=text("status IN ('live', 'extended')"),
        ),
        Index("ix_auctions_to_open", "start_time", postgresql_where=text("status = 'scheduled'")),
        # `id` is last in each paging index so that rows with equal times keep a fixed order.
        Index("ix_auctions_category_end_time", "category", "end_time", "id"),
        Index("ix_auctions_end_time", "end_time", "id"),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"))
    category: Mapped[str] = mapped_column(String(50))
    status: Mapped[AuctionStatus] = mapped_column(_enum(AuctionStatus, "status"))
    starting_price: Mapped[int]
    min_increment: Mapped[int]
    start_time: Mapped[datetime]
    end_time: Mapped[datetime]  # moves when a late bid extends the auction
    original_end_time: Mapped[datetime]
    # The winning bid, copied here so reading an auction does not scan its bids.
    current_price: Mapped[int | None]
    high_bidder_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    # Raised by every change. The optimistic strategy uses it to detect a lost race, and a
    # proxy maximum takes it as its place in line.
    version: Mapped[int] = mapped_column(default=0)
    last_sequence: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    item: Mapped[Item] = relationship(lazy="raise")


class Bid(Base):
    """A visible bid. Rows are only ever inserted."""

    __tablename__ = "bids"
    __table_args__ = (
        CheckConstraint("amount > 0", name="amount_positive"),
        # One bid per position, whatever the application does.
        UniqueConstraint("auction_id", "sequence"),
        # Two bids can never share an amount, so the highest bid is always one bid.
        UniqueConstraint("auction_id", "amount"),
        Index("ix_bids_auction_id_created_at", "auction_id", "created_at", "id"),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    auction_id: Mapped[int] = mapped_column(ForeignKey("auctions.id"))
    bidder_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    amount: Mapped[int]
    is_proxy: Mapped[bool] = mapped_column(default=False)
    sequence: Mapped[int]  # 1, 2, 3, ... within the auction
    created_at: Mapped[datetime]


class ProxyBid(Base):
    """A user's private maximum for one auction."""

    __tablename__ = "proxy_bids"
    __table_args__ = (
        UniqueConstraint("auction_id", "bidder_id"),
        CheckConstraint("max_amount > 0", name="max_amount_positive"),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    auction_id: Mapped[int] = mapped_column(ForeignKey("auctions.id"))
    bidder_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    max_amount: Mapped[int]
    # The auction version at which this maximum was set. Lower wins a tie, so changing a
    # maximum gives up its old place.
    priority: Mapped[int]


class Wallet(Base):
    __tablename__ = "wallets"
    __table_args__ = (CheckConstraint("balance >= 0", name="balance_not_negative"),)

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True)
    balance: Mapped[int] = mapped_column(default=0)


class EscrowHold(Base):
    """Money taken from the buyer's wallet and not yet given to the seller."""

    __tablename__ = "escrow_holds"
    __table_args__ = (CheckConstraint("amount > 0", name="amount_positive"),)

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    auction_id: Mapped[int] = mapped_column(ForeignKey("auctions.id"), unique=True)
    wallet_id: Mapped[int] = mapped_column(ForeignKey("wallets.id"), index=True)
    amount: Mapped[int]
    status: Mapped[HoldStatus] = mapped_column(_enum(HoldStatus, "status"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class IdempotencyKey(Base):
    """The reply to one request, kept so that a retry gets the same reply."""

    __tablename__ = "idempotency_keys"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    # Both are null only inside the transaction that is handling the request.
    status_code: Mapped[int | None]
    body: Mapped[dict | None] = mapped_column(JSON)  # not JSONB: it would reorder the fields
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), index=True)


outbox_batch = Sequence("outbox_batch_seq", metadata=Base.metadata)


class OutboxEvent(Base):
    """An event waiting to be published, or already published."""

    __tablename__ = "outbox"
    __table_args__ = (
        # Small, because it holds only what the relay still has to do.
        Index("ix_outbox_unpublished", "id", postgresql_where=text("published_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    event_id: Mapped[UUID] = mapped_column(unique=True)
    topic: Mapped[str] = mapped_column(String(100))
    key: Mapped[str] = mapped_column(String(100))  # events with one key stay in order
    type: Mapped[str] = mapped_column(String(100))
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime]
    batch_id: Mapped[int | None]  # set when the relay takes the event
    published_at: Mapped[datetime | None]
    trace: Mapped[str | None] = mapped_column(String(55))  # W3C traceparent of the cause


class Notification(Base):
    """A message for one user, shown in the app."""

    __tablename__ = "notifications"
    __table_args__ = (
        # Kafka may deliver an event twice. The user is told once.
        UniqueConstraint("event_id", "user_id"),
        Index("ix_notifications_user_id_created_at", "user_id", "created_at", "id"),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    event_id: Mapped[UUID]
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(50))
    data: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime]


class EscrowSaga(Base):
    """How far the payment of one auction has come. See app.domain.saga."""

    __tablename__ = "escrow_sagas"
    __table_args__ = (
        CheckConstraint("amount > 0", name="amount_positive"),
        Index(
            "ix_escrow_sagas_due",
            "due_at",
            postgresql_where=text("state NOT IN ('completed', 'refunded', 'failed')"),
        ),
    )

    auction_id: Mapped[int] = mapped_column(
        ForeignKey("auctions.id"), primary_key=True, autoincrement=False
    )
    buyer_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    seller_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    amount: Mapped[int]
    state: Mapped[SagaState] = mapped_column(_enum(SagaState, "state"))
    # Raised by every change, so that a worker that was overtaken cannot save its result.
    version: Mapped[int] = mapped_column(default=0)
    attempts: Mapped[int] = mapped_column(default=0)  # failed tries of the current step
    # When the worker looks at it again: a retry, a deadline, or the end of a worker's claim.
    due_at: Mapped[datetime]
    needs_attention: Mapped[bool] = mapped_column(default=False)
    last_error: Mapped[str | None] = mapped_column(Text)
    history: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]
