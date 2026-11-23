"""Argon2id passwords; opaque 256-bit tokens, only SHA-256 verifiers at rest."""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

import anyio
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import HTTPException
from sqlalchemy import case, delete, func, select
from sqlalchemy.orm import undefer

from genealogy_api.models import AuthSession, LoginThrottle, User
from genealogy_api.repositories.queue import aware
from genealogy_api.schemas.auth import TokenRead, UserRead

PASSWORDS = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4)
# A dummy hash equalizes absent/null/inactive user verification. This is never a user credential.
DUMMY_HASH = PASSWORDS.hash(secrets.token_urlsafe(32))


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def unauthorized():
    return HTTPException(
        401, "Invalid credentials or session", headers={"WWW-Authenticate": "Bearer"}
    )


def verify(encoded, password):
    try:
        return PASSWORDS.verify(encoded, password)
    except (VerificationError, InvalidHashError):
        return False


def validate_password(password):
    if not 12 <= len(password) <= 1024:
        raise ValueError("Password must contain 12..1024 characters")


@dataclass(frozen=True)
class Principal:
    id: str
    login: str
    role: str
    token_hash: str
    expires_at: datetime | None = None


class AuthService:
    def __init__(self, database, settings):
        self.database, self.settings = database, settings

    async def throttle(self, peer):
        # Direct ASGI peer only; untrusted Forwarded/X-Forwarded-For headers are ignored.
        async with self.database.transaction() as session:
            now = aware(await session.scalar(select(func.current_timestamp())))
            key = digest(peer)
            dialect = session.bind.dialect.name
            if dialect == "postgresql":
                from sqlalchemy.dialects.postgresql import insert
            else:
                from sqlalchemy.dialects.sqlite import insert
            reset = LoginThrottle.window_started_at <= now - timedelta(
                seconds=self.settings.auth_login_window_seconds
            )
            statement = insert(LoginThrottle).values(
                peer_hash=key, window_started_at=now, requests=1
            )
            statement = statement.on_conflict_do_update(
                index_elements=[LoginThrottle.peer_hash],
                set_={
                    "window_started_at": case((reset, now), else_=LoginThrottle.window_started_at),
                    "requests": case((reset, 1), else_=LoginThrottle.requests + 1),
                },
            ).returning(LoginThrottle.requests)
            count = await session.scalar(statement)
        # Raise after commit, so rejected attempts cannot roll back the rate counter.
        if count > self.settings.auth_login_max_requests:
            raise HTTPException(
                429,
                "Too many sign-in requests",
                headers={"Retry-After": str(self.settings.auth_login_window_seconds)},
            )

    async def login(self, body, peer, limiter):
        await self.throttle(peer)
        async with self.database.transaction() as session:
            user = await session.scalar(
                select(User).options(undefer(User.password_hash)).where(User.login == body.login)
            )
            encoded = (
                user.password_hash if user and user.password_hash and user.is_active else DUMMY_HASH
            )
            uid = user.id if user else None
        valid = await anyio.to_thread.run_sync(
            verify, encoded, body.password.get_secret_value(), limiter=limiter
        )
        if not valid or uid is None or encoded == DUMMY_HASH:
            raise unauthorized()
        replacement = None
        if PASSWORDS.check_needs_rehash(encoded):
            replacement = await anyio.to_thread.run_sync(
                PASSWORDS.hash, body.password.get_secret_value(), limiter=limiter
            )
        token = secrets.token_urlsafe(32)
        async with self.database.transaction() as session:
            user = await session.scalar(
                select(User)
                .options(undefer(User.password_hash))
                .where(User.id == uid)
                .with_for_update()
            )
            if not user or not user.is_active or user.password_hash != encoded:
                raise unauthorized()  # Account changed while the expensive verification was running.
            if replacement:
                user.password_hash = replacement
            now = aware(await session.scalar(select(func.current_timestamp())))
            expires = now + timedelta(seconds=self.settings.auth_session_seconds)
            session.add(
                AuthSession(
                    token_hash=digest(token),
                    user_id=user.id,
                    expires_at=expires,
                    credential_digest=digest(user.password_hash),
                )
            )
            return TokenRead(
                access_token=token,
                expires_at=expires,
                user=UserRead(id=user.id, login=user.login, role=user.role),
            )

    async def authenticate(self, token):
        # Reject malformed credentials before any DB lookup; transport is handled by dependencies.
        import re

        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            raise unauthorized()
        async with self.database.transaction() as session:
            row = await session.execute(
                select(AuthSession, User)
                .join(User, User.id == AuthSession.user_id)
                .options(undefer(User.password_hash))
                .where(
                    AuthSession.token_hash == digest(token),
                    AuthSession.expires_at > func.current_timestamp(),
                    User.is_active.is_(True),
                )
            )
            found = row.first()
            if (
                not found
                or not found.User.password_hash
                or not secrets.compare_digest(
                    found.AuthSession.credential_digest, digest(found.User.password_hash)
                )
            ):
                raise unauthorized()
            return Principal(
                found.User.id,
                found.User.login,
                found.User.role,
                found.AuthSession.token_hash,
                aware(found.AuthSession.expires_at),
            )

    async def logout(self, principal):
        async with self.database.transaction() as session:
            await session.execute(
                delete(AuthSession).where(AuthSession.token_hash == principal.token_hash)
            )
