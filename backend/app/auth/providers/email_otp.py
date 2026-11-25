from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.otp_store import OTPStore, generate_otp_code, normalize_email
from app.auth.rate_limiter import OTPSendRateLimiter
from app.auth.session_manager import IssuedTokenPair, SessionManager
from app.core.config import settings
from app.models.users import User, UserStatus
from app.notifications.sender import NotificationSender


@dataclass(slots=True)
class EmailOTPVerifyResult:
    tokens: IssuedTokenPair
    user: User
    is_new_user: bool


class EmailOTPProvider:
    def __init__(
        self,
        *,
        db: AsyncSession,
        otp_store: OTPStore,
        rate_limiter: OTPSendRateLimiter,
    ):
        self.db = db
        self.otp_store = otp_store
        self.rate_limiter = rate_limiter

    async def send_otp(self, email: str) -> str:
        normalized_email = normalize_email(email)
        await self.rate_limiter.consume(normalized_email)
        code = generate_otp_code()
        await self.otp_store.store_code(normalized_email, code)
        NotificationSender.email_sign_in_code(
            normalized_email, code, settings.EMAIL_OTP_EXPIRE_SECONDS // 60
        )
        return normalized_email

    async def verify_otp(
        self,
        *,
        email: str,
        code: str,
        device_info: str | None,
        ip_address: str | None,
    ) -> EmailOTPVerifyResult:
        normalized_email = normalize_email(email)
        await self.otp_store.verify_code(normalized_email, code)

        user = await self.db.scalar(select(User).where(User.email == normalized_email))
        is_new_user = user is None

        if user is None:
            user = User(
                email=normalized_email,
                display_name=None,
                role="BUYER",
                status=UserStatus.ACTIVE,
                email_verified=True,
            )
            self.db.add(user)
            await self.db.flush()
        else:
            user.email_verified = True

        tokens = await SessionManager(self.db).issue_tokens(
            user=user,
            device_info=device_info,
            ip_address=ip_address,
        )

        if is_new_user:
            # No wallet is created at sign-up (D-38); platform wallets come in Phase 8.
            NotificationSender(self.db).welcome(user.id, user.display_name)

        return EmailOTPVerifyResult(tokens=tokens, user=user, is_new_user=is_new_user)
