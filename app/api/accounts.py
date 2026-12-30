from fastapi import APIRouter

from app.api.deps import Admin, AnyUser, Db
from app.api.schemas import (
    BalanceOut,
    CreditIn,
    LoginIn,
    MeOut,
    RegisterIn,
    TokenOut,
    UserOut,
)
from app.services import accounts

router = APIRouter(tags=["accounts"])


@router.post("/auth/register", status_code=201)
def register(body: RegisterIn, db: Db) -> UserOut:
    return accounts.register(db, body.email, body.password, body.role)


@router.post("/auth/login")
def login(body: LoginIn, db: Db) -> TokenOut:
    return TokenOut(access_token=accounts.login(db, body.email, body.password))


@router.get("/me")
def me(user: AnyUser, db: Db) -> MeOut:
    balance = accounts.balance(db, user.user_id)
    return MeOut(user_id=user.user_id, role=user.role, balance=balance)


@router.post("/admin/wallets/{user_id}/credit")
def credit(user_id: int, body: CreditIn, _: Admin, db: Db) -> BalanceOut:
    return BalanceOut(balance=accounts.credit(db, user_id, body.amount))
