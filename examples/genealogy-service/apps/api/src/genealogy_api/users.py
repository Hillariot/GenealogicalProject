"""Offline operator CLI. No public registration; passwords never appear in argv/output."""

import argparse
import asyncio
import getpass
import logging
import sys

from sqlalchemy import delete, func, select
from sqlalchemy.orm import undefer

from genealogy_api.config import Settings
from genealogy_api.database import Database
from genealogy_api.models import AuthSession, LoginThrottle, User
from genealogy_api.services.auth import PASSWORDS, validate_password


async def manage(database, action, login=None, role=None, password=None):
    async with database.transaction() as session:
        if action == "revoke-all-sessions":
            await session.execute(delete(AuthSession))
            return
        if action == "prune-sessions":
            await session.execute(
                delete(AuthSession).where(AuthSession.expires_at <= func.current_timestamp())
            )
            # Explicit operator maintenance; throttle windows start fresh after prune.
            await session.execute(delete(LoginThrottle))
            return
        if not login or len(login) > 255 or login != login.strip():
            raise ValueError("Login must contain 1..255 characters without outer whitespace")
        user = await session.scalar(
            select(User)
            .options(undefer(User.password_hash))
            .where(User.login == login)
            .with_for_update()
        )
        if action == "create":
            if user:
                raise ValueError("Login already exists")
            validate_password(password)
            encoded = await asyncio.to_thread(PASSWORDS.hash, password)
            session.add(User(login=login, role=role, password_hash=encoded, is_active=True))
        elif user is None:
            raise ValueError("Unknown login")
        elif action == "set-password":
            validate_password(password)
            user.password_hash = await asyncio.to_thread(PASSWORDS.hash, password)
            await session.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
        elif action == "disable":
            user.is_active = False
            await session.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
        elif action == "enable":
            user.is_active = True
        elif action == "set-role":
            user.role = role
            await session.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
        elif action == "revoke-sessions":
            await session.execute(delete(AuthSession).where(AuthSession.user_id == user.id))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=[
            "create",
            "set-password",
            "disable",
            "enable",
            "set-role",
            "revoke-sessions",
            "prune-sessions",
            "revoke-all-sessions",
        ],
    )
    parser.add_argument("--login")
    parser.add_argument("--role", choices=["viewer", "researcher"], default="researcher")
    args = parser.parse_args()
    password = None
    if args.action in {"create", "set-password"}:
        password = getpass.getpass("Password (12..1024 characters): ")
        if password != getpass.getpass("Confirm password: "):
            parser.error("Passwords differ")

    async def execute():
        database = Database.from_settings(Settings())
        try:
            await manage(database, args.action, args.login, args.role, password)
        finally:
            await database.close()

    # Never let SQL/driver logs or tracebacks expose connection secrets during CLI errors.
    logging.getLogger("sqlalchemy").setLevel(logging.CRITICAL)
    try:
        with asyncio.Runner(
            loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None
        ) as runner:
            runner.run(execute())
    except ValueError:
        parser.exit(2, "Invalid user operation or configuration; inspect local settings\n")
    except Exception:
        parser.exit(1, "User operation failed; check local database configuration\n")
    print("User operation completed")


if __name__ == "__main__":
    main()
