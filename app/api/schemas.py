from datetime import datetime
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    StringConstraints,
    model_validator,
)

from app.domain.auction import AuctionStatus
from app.domain.saga import SagaState
from app.infra.models import Role

# Stays inside BIGINT and inside the integers that JavaScript represents exactly.
Money = Annotated[int, Field(gt=0, le=2**53 - 1, description="Integer minor units")]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Category = Annotated[
    str, StringConstraints(strip_whitespace=True, to_lower=True, min_length=1, max_length=50)
]


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    role: Literal[Role.BUYER, Role.SELLER]  # admins are created by an operator


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(max_length=128)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UserOut(Out):
    id: int
    email: str
    role: Role


class MeOut(BaseModel):
    user_id: int
    role: Role
    balance: int


class CreditIn(BaseModel):
    amount: Money


class BalanceOut(BaseModel):
    balance: int


class ItemIn(BaseModel):
    title: Title
    description: str = Field(default="", max_length=10_000)


class ItemPatch(BaseModel):
    title: Title | None = None
    description: str | None = Field(default=None, max_length=10_000)

    @model_validator(mode="after")
    def _no_nulls(self):
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("fields cannot be null")
        return self


class ItemOut(Out):
    id: int
    seller_id: int
    title: str
    description: str
    created_at: datetime
    updated_at: datetime


class AuctionIn(BaseModel):
    item_id: int
    category: Category
    starting_price: Money
    min_increment: Money
    start_time: AwareDatetime
    end_time: AwareDatetime

    @model_validator(mode="after")
    def _ends_after_start(self):
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be after start_time")
        return self


class AuctionOut(Out):
    id: int
    item_id: int
    category: str
    status: AuctionStatus
    starting_price: int
    min_increment: int
    start_time: datetime
    end_time: datetime
    original_end_time: datetime
    current_price: int | None
    high_bidder_id: int | None


class AuctionPage(Out):
    items: list[AuctionOut]
    next_cursor: str | None


class BidIn(BaseModel):
    amount: Money


class ProxyIn(BaseModel):
    max_amount: Money


class BidResultOut(Out):
    auction_id: int
    bid_id: int | None
    sequence: int | None
    leading: bool
    current_price: int
    end_time: datetime


class BidOut(Out):
    id: int
    sequence: int
    bidder_id: int
    amount: int
    is_proxy: bool
    created_at: datetime


class BidPage(Out):
    items: list[BidOut]
    next_cursor: str | None


class NotificationOut(Out):
    id: int
    kind: str
    data: dict
    created_at: datetime


class NotificationPage(Out):
    items: list[NotificationOut]
    next_cursor: str | None


class DisputeIn(BaseModel):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class EscrowOut(Out):
    auction_id: int
    buyer_id: int
    seller_id: int
    amount: int
    state: SagaState
    history: list[dict]


class FoundItem(BaseModel):
    item_id: int
    seller_id: int
    title: str
    description: str


class FoundItems(BaseModel):
    items: list[FoundItem]
