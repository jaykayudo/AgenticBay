"""Sign in with Google, and linking Google to a signed-in account (D-68, FE-18).

The authorization-code flow with PKCE, finished by the frontend:

1. `start(intent, next, user)` makes a one-time `state` (Redis, 10 minutes) holding
   the PKCE verifier, the intent (`signin` or `link`), where to go next, and, for
   `link`, the signed-in user. It returns Google's authorization URL.
2. Google redirects the browser to GOOGLE_REDIRECT_URI (the frontend's
   `/auth/callback`), which posts `{code, state}` to the backend.
3. `finish(code, state)` consumes the state, exchanges the code at Google's token
   endpoint (client secret + verifier), and verifies the ID token: signature
   against Google's published keys, audience, issuer, expiry, and `email_verified`.

Sign-in finds the account by its Google subject, else by its verified email (and
links Google to it), else creates one with the Google names and picture (D-67).
Linking attaches Google to the user who started it; a Google account already
linked to someone else is refused.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
from jose import JWTError, jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.accounts import create_user, fill_names
from app.auth.otp_store import normalize_email
from app.auth.session_manager import IssuedTokenPair, SessionManager
from app.core.config import settings
from app.models.auth import AuthProviderType, UserAuthProvider
from app.models.users import User, UserStatus
from app.notifications.sender import NotificationSender

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")
STATE_TTL = 600
_STATE_PREFIX = "oauth_state"
_JWKS_TTL = 3600
_jwks_cache: dict[str, Any] = {"keys": None, "at": 0.0}

Factory = Callable[[], httpx.AsyncClient]


class GoogleAuthError(Exception):
    """Google sign-in or linking failed; `code` says why."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class GoogleProfile:
    """The verified claims we use from Google's ID token."""

    sub: str
    email: str
    given_name: str | None
    family_name: str | None
    picture: str | None


@dataclass(frozen=True)
class GoogleResult:
    """What `finish` did: signed a user in (tokens), or linked Google to one."""

    intent: str
    user: User
    is_new_user: bool
    next: str | None
    tokens: IssuedTokenPair | None


def configured() -> bool:
    """Whether Google sign-in has its client credentials."""
    return bool(settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET)


def redirect_uri() -> str:
    """Where Google sends the browser back (the frontend's callback page)."""
    return settings.GOOGLE_REDIRECT_URI or f"{settings.FRONTEND_URL.rstrip('/')}/auth/callback"


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _safe_next(value: str | None) -> str | None:
    """Only same-site paths: never an absolute URL (no open redirect)."""
    if value and value.startswith("/") and not value.startswith("//"):
        return value[:500]
    return None


class GoogleAuthService:
    """The two halves of the flow, plus the account rules."""

    def __init__(self, db: AsyncSession, redis: Any, client_factory: Factory | None = None) -> None:
        self.db = db
        self.redis = redis
        self._factory = client_factory or (lambda: httpx.AsyncClient(timeout=10))

    async def start(self, *, intent: str, next_path: str | None, user: User | None) -> str:
        """Google's authorization URL for a new one-time state."""
        if not configured():
            raise GoogleAuthError("NOT_CONFIGURED", "Google sign-in is not configured.", 503)
        if intent not in ("signin", "link"):
            raise GoogleAuthError("INVALID_INTENT", "intent must be signin or link.")
        if intent == "link" and user is None:
            raise GoogleAuthError("SIGN_IN_REQUIRED", "Sign in to link Google.", 401)
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        await self.redis.set(
            f"{_STATE_PREFIX}:{state}",
            json.dumps(
                {
                    "verifier": verifier,
                    "intent": intent,
                    "next": _safe_next(next_path),
                    "user_id": str(user.id) if user is not None else None,
                }
            ),
            ex=STATE_TTL,
        )
        query = {
            "client_id": settings.GOOGLE_CLIENT_ID,
            "redirect_uri": redirect_uri(),
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "code_challenge": _challenge(verifier),
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
        return f"{AUTHORIZE_URL}?{urlencode(query)}"

    async def finish(
        self,
        *,
        code: str,
        state: str,
        caller: User | None,
        device_info: str | None,
        ip_address: str | None,
    ) -> GoogleResult:
        """Consume the state, verify Google's answer, then sign in or link."""
        raw = await self.redis.getdel(f"{_STATE_PREFIX}:{state}")
        if raw is None:
            raise GoogleAuthError("INVALID_STATE", "This sign-in link expired. Try again.")
        saved = json.loads(raw)
        profile = await self._profile(code, saved["verifier"])
        if saved["intent"] == "link":
            if caller is None or str(caller.id) != saved["user_id"]:
                raise GoogleAuthError("SIGN_IN_REQUIRED", "Sign in as the same user to link.", 401)
            await self.link(caller, profile)
            return GoogleResult("link", caller, False, saved["next"], None)
        user, is_new = await self.sign_in(profile)
        tokens = await SessionManager(self.db).issue_tokens(
            user=user, device_info=device_info, ip_address=ip_address
        )
        return GoogleResult("signin", user, is_new, saved["next"], tokens)

    # ── Account rules ────────────────────────────────────────────────────────────

    async def _provider_by_sub(self, sub: str) -> UserAuthProvider | None:
        row: UserAuthProvider | None = await self.db.scalar(
            select(UserAuthProvider).where(
                UserAuthProvider.provider == AuthProviderType.GOOGLE,
                UserAuthProvider.provider_user_id == sub,
            )
        )
        return row

    async def _attach(self, user: User, profile: GoogleProfile) -> None:
        self.db.add(
            UserAuthProvider(
                user_id=user.id,
                provider=AuthProviderType.GOOGLE,
                provider_user_id=profile.sub,
                provider_email=profile.email,
                provider_data={"picture": profile.picture},
            )
        )
        await self.db.flush()

    async def sign_in(self, profile: GoogleProfile) -> tuple[User, bool]:
        """The account for this Google identity (found, linked by email, or created)."""
        linked = await self._provider_by_sub(profile.sub)
        if linked is not None:
            user = await self.db.get(User, linked.user_id)
            assert user is not None
            self._ensure_active(user)
            fill_names(
                user,
                first_name=profile.given_name,
                last_name=profile.family_name,
                avatar_url=profile.picture,
            )
            return user, False
        user = await self.db.scalar(select(User).where(User.email == profile.email))
        if user is not None:
            self._ensure_active(user)
            await self._attach(user, profile)
            user.email_verified = True
            fill_names(
                user,
                first_name=profile.given_name,
                last_name=profile.family_name,
                avatar_url=profile.picture,
            )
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

    async def link(self, user: User, profile: GoogleProfile) -> None:
        """Attach this Google identity to `user` (refused if it's someone else's)."""
        linked = await self._provider_by_sub(profile.sub)
        if linked is not None and linked.user_id != user.id:
            raise GoogleAuthError(
                "GOOGLE_ACCOUNT_IN_USE", "That Google account is linked to another user.", 409
            )
        if linked is not None:
            return
        existing = await self.db.scalar(
            select(UserAuthProvider).where(
                UserAuthProvider.user_id == user.id,
                UserAuthProvider.provider == AuthProviderType.GOOGLE,
            )
        )
        if existing is not None:
            raise GoogleAuthError(
                "ALREADY_LINKED", "Another Google account is linked. Disconnect it first.", 409
            )
        await self._attach(user, profile)

    @staticmethod
    def _ensure_active(user: User) -> None:
        if user.status != UserStatus.ACTIVE:
            raise GoogleAuthError("ACCOUNT_UNAVAILABLE", "This account is not active.", 403)

    # ── Talking to Google ────────────────────────────────────────────────────────

    async def _profile(self, code: str, verifier: str) -> GoogleProfile:
        async with self._factory() as client:
            response = await client.post(
                TOKEN_URL,
                data={
                    "code": code,
                    "client_id": settings.GOOGLE_CLIENT_ID,
                    "client_secret": settings.GOOGLE_CLIENT_SECRET,
                    "redirect_uri": redirect_uri(),
                    "grant_type": "authorization_code",
                    "code_verifier": verifier,
                },
            )
            if response.status_code != 200:
                raise GoogleAuthError(
                    "CODE_REJECTED", "Google didn't accept the sign-in. Try again."
                )
            body = response.json()
            claims = await self._verify(client, body.get("id_token", ""), body.get("access_token"))
        if not claims.get("email") or not claims.get("email_verified"):
            raise GoogleAuthError("EMAIL_NOT_VERIFIED", "Your Google email isn't verified.")
        return GoogleProfile(
            sub=str(claims["sub"]),
            email=normalize_email(str(claims["email"])),
            given_name=claims.get("given_name"),
            family_name=claims.get("family_name"),
            picture=claims.get("picture"),
        )

    async def _verify(
        self, client: httpx.AsyncClient, id_token: str, access_token: str | None
    ) -> dict[str, Any]:
        keys = await self._keys(client)
        try:
            claims: dict[str, Any] = jwt.decode(
                id_token,
                keys,
                algorithms=["RS256"],
                audience=settings.GOOGLE_CLIENT_ID,
                access_token=access_token,
                options={"verify_at_hash": access_token is not None},
            )
        except JWTError as exc:
            raise GoogleAuthError(
                "INVALID_ID_TOKEN", "Google's answer couldn't be verified."
            ) from exc
        if claims.get("iss") not in ISSUERS:
            raise GoogleAuthError("INVALID_ID_TOKEN", "Google's answer couldn't be verified.")
        return claims

    async def _keys(self, client: httpx.AsyncClient) -> dict[str, Any]:
        cached = _jwks_cache["keys"]
        if cached is not None and time.monotonic() - float(_jwks_cache["at"]) < _JWKS_TTL:
            return dict(cached)
        response = await client.get(JWKS_URL)
        response.raise_for_status()
        keys: dict[str, Any] = response.json()
        _jwks_cache.update(keys=keys, at=time.monotonic())
        return keys


def forget_keys() -> None:
    """Drop the cached Google keys (tests)."""
    _jwks_cache.update(keys=None, at=0.0)


__all__ = [
    "GoogleAuthError",
    "GoogleAuthService",
    "GoogleProfile",
    "GoogleResult",
    "configured",
    "forget_keys",
    "redirect_uri",
]
