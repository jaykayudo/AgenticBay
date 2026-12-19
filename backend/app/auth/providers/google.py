"""Sign in with Google, and linking Google to a signed-in account (D-68, FE-18).

The shared flow and account rules are in `social.py`. Google redirects the browser
to GOOGLE_REDIRECT_URI (the frontend's `/auth/callback`). The code is exchanged at
Google's token endpoint (client secret + PKCE verifier) and the ID token verified:
signature against Google's published keys, audience, issuer, expiry, and
`email_verified`.
"""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlencode

import httpx
from jose import JWTError, jwt

from app.auth.otp_store import normalize_email
from app.auth.providers.social import (
    SocialAuthError,
    SocialAuthService,
    SocialProfile,
    SocialResult,
)
from app.core.config import settings
from app.models.auth import AuthProviderType

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")
_JWKS_TTL = 3600
_jwks_cache: dict[str, Any] = {"keys": None, "at": 0.0}

# Kept for existing imports
GoogleAuthError = SocialAuthError
GoogleProfile = SocialProfile
GoogleResult = SocialResult


def configured() -> bool:
    """Whether Google sign-in has its client credentials."""
    return bool(settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET)


def redirect_uri() -> str:
    """Where Google sends the browser back (the frontend's callback page)."""
    return settings.GOOGLE_REDIRECT_URI or f"{settings.FRONTEND_URL.rstrip('/')}/auth/callback"


class GoogleAuthService(SocialAuthService):
    """Google's half of the flow."""

    provider = AuthProviderType.GOOGLE
    label = "Google"
    slug = "google"

    @classmethod
    def configured(cls) -> bool:
        return configured()

    def _authorize_url(self, state: str, challenge: str) -> str:
        query = {
            "client_id": settings.GOOGLE_CLIENT_ID,
            "redirect_uri": redirect_uri(),
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
        return f"{AUTHORIZE_URL}?{urlencode(query)}"

    # ── Talking to Google ────────────────────────────────────────────────────────

    async def _profile(self, code: str, verifier: str) -> SocialProfile:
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
                raise SocialAuthError(
                    "CODE_REJECTED", "Google didn't accept the sign-in. Try again."
                )
            body = response.json()
            claims = await self._verify(client, body.get("id_token", ""), body.get("access_token"))
        if not claims.get("email") or not claims.get("email_verified"):
            raise SocialAuthError("EMAIL_NOT_VERIFIED", "Your Google email isn't verified.")
        return SocialProfile(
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
            raise SocialAuthError(
                "INVALID_ID_TOKEN", "Google's answer couldn't be verified."
            ) from exc
        if claims.get("iss") not in ISSUERS:
            raise SocialAuthError("INVALID_ID_TOKEN", "Google's answer couldn't be verified.")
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
