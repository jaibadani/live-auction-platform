from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.infra.models import Role, User, Wallet
from app.infra.security import Principal, create_token, hash_password, verify_password
from app.services.errors import Conflict, InvalidCredentials, NotFound


def register(session: Session, email: str, password: str, role: Role) -> User:
    user = User(email=email.lower(), password_hash=hash_password(password), role=role)
    session.add(user)
    try:
        session.flush()
    except IntegrityError as exc:
        raise Conflict("email is already registered") from exc
    session.add(Wallet(user_id=user.id))
    session.commit()
    return user


def add_guest(session: Session, role: Role, balance: int = 0) -> Principal:
    """A user without an email or a password: nobody can log in as them. The caller commits."""
    user = User(email=f"guest-{uuid4().hex}", password_hash="none", role=role)
    session.add(user)
    session.flush()
    session.add(Wallet(user_id=user.id, balance=balance))
    session.flush()
    return Principal(user.id, role)


def login(session: Session, email: str, password: str) -> str:
    user = session.scalar(select(User).where(User.email == email.lower()))
    if not verify_password(password, user.password_hash if user else None):
        raise InvalidCredentials
    return create_token(user.id, user.role)


def balance(session: Session, user_id: int) -> int:
    found = session.scalar(select(Wallet.balance).where(Wallet.user_id == user_id))
    if found is None:
        raise NotFound("wallet")
    return found


def credit(session: Session, user_id: int, amount: int) -> int:
    new_balance = deposit(session, user_id, amount)
    session.commit()
    return new_balance


def deposit(session: Session, user_id: int, amount: int) -> int:
    """Add money. The caller commits.

    The arithmetic happens in SQL so two changes cannot overwrite each other.
    """
    new_balance = session.scalar(
        update(Wallet)
        .where(Wallet.user_id == user_id)
        .values(balance=Wallet.balance + amount)
        .returning(Wallet.balance)
    )
    if new_balance is None:
        raise NotFound("wallet")
    return new_balance


def withdraw(session: Session, user_id: int, amount: int) -> bool:
    """Take money, or return False if there is not enough. The caller commits."""
    taken = session.scalar(
        update(Wallet)
        .where(Wallet.user_id == user_id, Wallet.balance >= amount)
        .values(balance=Wallet.balance - amount)
        .returning(Wallet.id)
    )
    return taken is not None
