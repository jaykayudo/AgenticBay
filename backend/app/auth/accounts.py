"""Creating user accounts, and the names and username every account gets (D-67).

Every sign-up path (password + code, email code, Google) creates users here, so
each new account gets:

- `first_name` / `last_name` when known (Google and the register form give them;
  an email-code sign-up asks once, in the app);
- `display_name` "First Last" (or just First) unless one is given;
- a **private** `username` (D-117) made from the email's local part: lower-case,
  `[a-z0-9_]` only, at most 24 characters, with `_2`, `_3`, … on a clash. It is
  shown only to the user (profile) and to admins, never on public pages.
"""

from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.users import User, UserRole, UserStatus

USERNAME_MAX = 24
USERNAME_PATTERN = re.compile(r"^[a-z0-9_]{3,30}$")
NAME_MAX = 80
_ATTEMPTS = 50


class UsernameTakenError(ValueError):
    """Another account already has this username."""


def username_base(email: str) -> str:
    """The email's local part as a username stem (never empty)."""
    local = email.split("@", 1)[0].lower()
    cleaned = re.sub(r"[^a-z0-9_]", "", local.replace(".", "_").replace("-", "_"))
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if len(cleaned) < 3:
        cleaned = (cleaned + "user")[: max(3, len(cleaned) + 4)]
    return cleaned[:USERNAME_MAX]


def display_name_of(first_name: str | None, last_name: str | None) -> str | None:
    """ "First Last", "First", or None."""
    parts = [p.strip() for p in (first_name, last_name) if p and p.strip()]
    return " ".join(parts) or None


def clean_name(value: str | None) -> str | None:
    """A trimmed name of at most NAME_MAX characters, or None when empty."""
    if value is None:
        return None
    value = " ".join(value.split())
    return value[:NAME_MAX] or None


async def username_available(
    db: AsyncSession, username: str, *, exclude: User | None = None
) -> bool:
    """Whether nobody else has this username."""
    query = select(User.id).where(User.username == username)
    if exclude is not None:
        query = query.where(User.id != exclude.id)
    return await db.scalar(query) is None


async def unique_username(db: AsyncSession, email: str) -> str:
    """The base username, or base_2, base_3, … whichever is free."""
    base = username_base(email)
    for n in range(1, _ATTEMPTS + 1):
        candidate = base if n == 1 else f"{base[: USERNAME_MAX - len(str(n)) - 1]}_{n}"
        if await username_available(db, candidate):
            return candidate
    raise RuntimeError(f"no free username for {email}")


async def create_user(
    db: AsyncSession,
    *,
    email: str,
    first_name: str | None = None,
    last_name: str | None = None,
    display_name: str | None = None,
    avatar_url: str | None = None,
    email_verified: bool = True,
) -> User:
    """A new ACTIVE buyer with names and a unique username (in the caller's transaction).

    The insert runs in a savepoint and retries with the next suffix if another
    request took the username in between.
    """
    first, last = clean_name(first_name), clean_name(last_name)
    for _ in range(_ATTEMPTS):
        user = User(
            email=email,
            username=await unique_username(db, email),
            first_name=first,
            last_name=last,
            display_name=clean_name(display_name) or display_name_of(first, last),
            avatar_url=avatar_url,
            role=UserRole.BUYER,
            status=UserStatus.ACTIVE,
            email_verified=email_verified,
        )
        try:
            async with db.begin_nested():
                db.add(user)
                await db.flush()
        except IntegrityError:
            existing = await db.scalar(select(User).where(User.email == email))
            if existing is not None:
                raise
            continue
        return user
    raise RuntimeError(f"could not create a user for {email}")


def fill_names(
    user: User, *, first_name: str | None, last_name: str | None, avatar_url: str | None = None
) -> None:
    """Fill names (and the avatar) an existing account doesn't have yet; never overwrite."""
    if not user.first_name and clean_name(first_name):
        user.first_name = clean_name(first_name)
    if not user.last_name and clean_name(last_name):
        user.last_name = clean_name(last_name)
    if not user.display_name:
        user.display_name = display_name_of(user.first_name, user.last_name)
    if not user.avatar_url and avatar_url:
        user.avatar_url = avatar_url


async def set_username(db: AsyncSession, user: User, username: str) -> None:
    """Change the username (format checked by the caller); UsernameTakenError if used."""
    if not await username_available(db, username, exclude=user):
        raise UsernameTakenError(username)
    user.username = username


__all__ = [
    "NAME_MAX",
    "USERNAME_MAX",
    "USERNAME_PATTERN",
    "UsernameTakenError",
    "clean_name",
    "create_user",
    "display_name_of",
    "fill_names",
    "set_username",
    "unique_username",
    "username_available",
    "username_base",
]
