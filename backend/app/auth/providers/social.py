"""Shared sign-in and linking flow for OAuth providers (Google, GitHub).

The authorization-code flow with PKCE, finished by the frontend:

1. `start(intent, next, user)` makes a one-time `state` (Redis, 10 minutes, scoped to
   the provider) holding the PKCE verifier, the intent (`signin` or `link`), where to
   go next, and, for `link`, the signed-in user. It returns the provider's
   authorization URL.
2. The provider redirects the browser to the frontend's callback page, which posts
   `{code, state}` to the backend.
3. `finish(code, state)` consumes the state and asks the subclass for the verified
   profile (`_profile`), then signs in or links.

Sign-in finds the account by its provider id, else by its verified email (and links
the provider to it), else creates one with the provider's names and picture (D-67).
Linking attaches the provider to the user who started it; an identity already linked
to someone else is refused.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, ClassVar

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.accounts import create_user, fill_names
from app.auth.session_manager import IssuedTokenPair, SessionManager
from app.models.auth import AuthProviderType, UserAuthProvider
from app.models.users import User, UserStatus
from app.notifications.sender import NotificationSender

STATE_TTL = 600
_STATE_PREFIX = "oauth_state"

Factory = Callable[[], httpx.AsyncClient]


class SocialAuthError(Exception):
    """Sign-in or linking with a provider failed; `code` says why."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class SocialProfile:
    """The verified identity we use from a provider."""

    sub: str
    email: str
    given_name: str | None
    family_name: str | None
    picture: str | None
    extra: dict[str, Any] | None = None


@dataclass(frozen=True)
class SocialResult:
    """What `finish` did: signed a user in (tokens), or linked the provider to one."""

    intent: str
    user: User
    is_new_user: bool
    next: str | None
    tokens: IssuedTokenPair | None


def pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def safe_next(value: str | None) -> str | None:
    """Only same-site paths: never an absolute URL (no open redirect)."""
    if value and value.startswith("/") and not value.startswith("//"):
        return value[:500]
    return None


class SocialAuthService:
    """The two halves of the flow plus the account rules; subclasses talk to the provider."""

    provider: ClassVar[AuthProviderType]
    label: ClassVar[str]  # "Google", shown in messages
    slug: ClassVar[str]  # "google", in routes and the state key

    def __init__(self, db: AsyncSession, redis: Any, client_factory: Factory | None = None) -> None:
        self.db = db
        self.redis = redis
        self._factory = client_factory or (lambda: httpx.AsyncClient(timeout=10))

    # ── Provider hooks ───────────────────────────────────────────────────────────

    @classmethod
    def configured(cls) -> bool:
        raise NotImplementedError

    def _authorize_url(self, state: str, challenge: str) -> str:
        raise NotImplementedError

    async def _profile(self, code: str, verifier: str) -> SocialProfile:
        raise NotImplementedError

    # ── The flow ─────────────────────────────────────────────────────────────────

    def _state_key(self, state: str) -> str:
        return f"{_STATE_PREFIX}:{self.slug}:{state}"

    async def start(self, *, intent: str, next_path: str | None, user: User | None) -> str:
        """The provider's authorization URL for a new one-time state."""
        if not self.configured():
            raise SocialAuthError("NOT_CONFIGURED", f"{self.label} sign-in is not configured.", 503)
        if intent not in ("signin", "link"):
            raise SocialAuthError("INVALID_INTENT", "intent must be signin or link.")
        if intent == "link" and user is None:
            raise SocialAuthError("SIGN_IN_REQUIRED", f"Sign in to link {self.label}.", 401)
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        await self.redis.set(
            self._state_key(state),
            json.dumps(
                {
                    "verifier": verifier,
                    "intent": intent,
                    "next": safe_next(next_path),
                    "user_id": str(user.id) if user is not None else None,
                }
            ),
            ex=STATE_TTL,
        )
        return self._authorize_url(state, pkce_challenge(verifier))

    async def finish(
        self,
        *,
        code: str,
        state: str,
        caller: User | None,
        device_info: str | None,
        ip_address: str | None,
    ) -> SocialResult:
        """Consume the state, verify the provider's answer, then sign in or link."""
        raw = await self.redis.getdel(self._state_key(state))
        if raw is None:
            raise SocialAuthError("INVALID_STATE", "This sign-in link expired. Try again.")
        saved = json.loads(raw)
        profile = await self._profile(code, saved["verifier"])
        if saved["intent"] == "link":
            if caller is None or str(caller.id) != saved["user_id"]:
                raise SocialAuthError("SIGN_IN_REQUIRED", "Sign in as the same user to link.", 401)
            await self.link(caller, profile)
            return SocialResult("link", caller, False, saved["next"], None)
        user, is_new = await self.sign_in(profile)
        tokens = await SessionManager(self.db).issue_tokens(
            user=user, device_info=device_info, ip_address=ip_address
        )
        return SocialResult("signin", user, is_new, saved["next"], tokens)

    # ── Account rules ────────────────────────────────────────────────────────────

    async def _provider_by_sub(self, sub: str) -> UserAuthProvider | None:
        row: UserAuthProvider | None = await self.db.scalar(
            select(UserAuthProvider).where(
                UserAuthProvider.provider == self.provider,
                UserAuthProvider.provider_user_id == sub,
            )
        )
        return row

    async def _attach(self, user: User, profile: SocialProfile) -> None:
        self.db.add(
            UserAuthProvider(
                user_id=user.id,
                provider=self.provider,
                provider_user_id=profile.sub,
                provider_email=profile.email,
                provider_data={"picture": profile.picture, **(profile.extra or {})},
            )
        )
        await self.db.flush()

    @staticmethod
    def _fill(user: User, profile: SocialProfile) -> None:
        fill_names(
            user,
            first_name=profile.given_name,
            last_name=profile.family_name,
            avatar_url=profile.picture,
        )

    async def sign_in(self, profile: SocialProfile) -> tuple[User, bool]:
        """The account for this identity (found, linked by email, or created)."""
        linked = await self._provider_by_sub(profile.sub)
        if linked is not None:
            user = await self.db.get(User, linked.user_id)
            assert user is not None
            self._ensure_active(user)
            self._fill(user, profile)
            return user, False
        user = await self.db.scalar(select(User).where(User.email == profile.email))
        if user is not None:
            self._ensure_active(user)
            await self._attach(user, profile)
            user.email_verified = True
            self._fill(user, profile)
            return user, False
        user = await create_user(
            self.db,
            email=profile.email,
            first_name=profile.given_name,
            last_name=profile.family_name,
            avatar_url=profile.picture,
        )
        await self._attach(user, profile)
        NotificationSender(self.db).welcome(user.id, user.display_name)
        return user, True

    async def link(self, user: User, profile: SocialProfile) -> None:
        """Attach this identity to `user` (refused if it's someone else's)."""
        linked = await self._provider_by_sub(profile.sub)
        if linked is not None and linked.user_id != user.id:
            raise SocialAuthError(
                f"{self.slug.upper()}_ACCOUNT_IN_USE",
                f"That {self.label} account is linked to another user.",
                409,
            )
        if linked is not None:
            return
        existing = await self.db.scalar(
            select(UserAuthProvider).where(
                UserAuthProvider.user_id == user.id,
                UserAuthProvider.provider == self.provider,
            )
        )
        if existing is not None:
            raise SocialAuthError(
                "ALREADY_LINKED",
                f"Another {self.label} account is linked. Disconnect it first.",
                409,
            )
        await self._attach(user, profile)

    @staticmethod
    def _ensure_active(user: User) -> None:
        if user.status != UserStatus.ACTIVE:
            raise SocialAuthError("ACCOUNT_UNAVAILABLE", "This account is not active.", 403)


__all__ = [
    "SocialAuthError",
    "SocialAuthService",
    "SocialProfile",
    "SocialResult",
    "pkce_challenge",
    "safe_next",
]
