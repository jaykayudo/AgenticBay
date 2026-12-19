"""Sign in with GitHub, and linking GitHub to a signed-in account.

The shared flow and account rules are in `social.py`. GitHub redirects the browser
to GITHUB_REDIRECT_URI (the frontend's `/auth/callback/github`). The code is
exchanged at GitHub's token endpoint (client secret + PKCE verifier); the profile
comes from `GET /user` and the email from `GET /user/emails`, where only the
primary address counts, and only once GitHub has verified it.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

import httpx

from app.auth.otp_store import normalize_email
from app.auth.providers.social import SocialAuthError, SocialAuthService, SocialProfile
from app.core.config import settings
from app.models.auth import AuthProviderType

AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
TOKEN_URL = "https://github.com/login/oauth/access_token"
API_URL = "https://api.github.com"
SCOPES = "read:user user:email"


def configured() -> bool:
    """Whether GitHub sign-in has its client credentials."""
    return bool(settings.GITHUB_CLIENT_ID and settings.GITHUB_CLIENT_SECRET)


def redirect_uri() -> str:
    """Where GitHub sends the browser back (the frontend's callback page)."""
    return (
        settings.GITHUB_REDIRECT_URI or f"{settings.FRONTEND_URL.rstrip('/')}/auth/callback/github"
    )


def split_name(name: str | None) -> tuple[str | None, str | None]:
    """GitHub has one free-text name: the first word, then the rest."""
    parts = (name or "").split(maxsplit=1)
    if not parts:
        return None, None
    return parts[0], parts[1] if len(parts) > 1 else None


class GitHubAuthService(SocialAuthService):
    """GitHub's half of the flow."""

    provider = AuthProviderType.GITHUB
    label = "GitHub"
    slug = "github"

    @classmethod
    def configured(cls) -> bool:
        return configured()

    def _authorize_url(self, state: str, challenge: str) -> str:
        query = {
            "client_id": settings.GITHUB_CLIENT_ID,
            "redirect_uri": redirect_uri(),
            "scope": SCOPES,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "allow_signup": "true",
        }
        return f"{AUTHORIZE_URL}?{urlencode(query)}"

    async def _profile(self, code: str, verifier: str) -> SocialProfile:
        async with self._factory() as client:
            response = await client.post(
                TOKEN_URL,
                data={
                    "code": code,
                    "client_id": settings.GITHUB_CLIENT_ID,
                    "client_secret": settings.GITHUB_CLIENT_SECRET,
                    "redirect_uri": redirect_uri(),
                    "code_verifier": verifier,
                },
                headers={"Accept": "application/json"},
            )
            # GitHub answers 200 with an `error` field for a bad code
            token = response.json().get("access_token") if response.status_code == 200 else None
            if not token:
                raise SocialAuthError(
                    "CODE_REJECTED", "GitHub didn't accept the sign-in. Try again."
                )
            headers = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            }
            user = await self._get(client, "/user", headers)
            emails = await self._get(client, "/user/emails", headers)
        primary = next((e for e in emails if isinstance(e, dict) and e.get("primary")), None)
        if primary is None or not primary.get("email") or not primary.get("verified"):
            raise SocialAuthError("EMAIL_NOT_VERIFIED", "Your primary GitHub email isn't verified.")
        first, last = split_name(user.get("name"))
        return SocialProfile(
            sub=str(user["id"]),
            email=normalize_email(str(primary["email"])),
            given_name=first,
            family_name=last,
            picture=user.get("avatar_url"),
            extra={"login": user.get("login")},
        )

    @staticmethod
    async def _get(client: httpx.AsyncClient, path: str, headers: dict[str, str]) -> Any:
        response = await client.get(f"{API_URL}{path}", headers=headers)
        if response.status_code != 200:
            raise SocialAuthError(
                "PROFILE_UNAVAILABLE", "GitHub didn't share your profile. Try again.", 502
            )
        return response.json()


__all__ = ["GitHubAuthService", "configured", "redirect_uri", "split_name"]
