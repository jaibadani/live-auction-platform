"""Operator commands. Usage: python -m app.cli create-admin EMAIL (password from stdin)."""

import argparse
import getpass
import sys

from app.infra.db import get_sessionmaker
from app.infra.models import Role
from app.services import accounts


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    admin = commands.add_parser("create-admin")
    admin.add_argument("email")
    args = parser.parse_args()

    if args.command == "create-admin":
        tty = sys.stdin.isatty()
        password = getpass.getpass() if tty else sys.stdin.readline().rstrip("\n")
        if len(password) < 8:
            parser.error("password must have at least 8 characters")
        with get_sessionmaker()() as session:
            user = accounts.register(session, args.email, password, Role.ADMIN)
        print(f"created admin {user.id}")


if __name__ == "__main__":
    main()
