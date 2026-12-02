from __future__ import annotations

import uuid

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.auth.jwt import AccessTokenExpiredError, InvalidAccessTokenError, decode_access_token
from app.models.users import User, UserStatus
from app.repositories.user_repo import UserRepository

_bearer = HTTPBearer(auto_error=False)


async def get_caller_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: AsyncSession = Depends(get_session),
) -> User:
    """The signed-in user, from the Bearer access token.

    API keys don't work here: external clients use `/external/v1`, where the key's
    scopes and limits apply (Phase 17)."""
    user: User | None = None

    if credentials:
        user = await _user_from_jwt(credentials.credentials, db)

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. API keys work on /external/v1 only.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if user.status != UserStatus.ACTIVE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is not active.",
        )

    return user


async def _user_from_jwt(token: str, db: AsyncSession) -> User | None:
    try:
        payload = decode_access_token(token)
    except (AccessTokenExpiredError, InvalidAccessTokenError):
        return None

    repo = UserRepository(db)

    return await repo.get_by_id(uuid.UUID(payload.sub))
