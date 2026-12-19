"""Email ownership proof and account linking initiated by a Telegram user."""

import hashlib
import hmac
import secrets
from datetime import UTC, datetime
from typing import Literal

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.cabinet.auth.login_otp import LOGIN_OTP_TTL_SECONDS, generate_login_code, normalize_email
from app.cabinet.services.login_code_mailer import send_telegram_email_link_code
from app.config import settings
from app.database.crud.user import (
    clear_user_email,
    get_user_by_email,
    get_user_by_email_alias,
    get_user_by_id,
    lock_user_for_update,
)
from app.database.models import User, UserStatus
from app.services.account_merge_service import (
    EMAIL_LINKED_TO_TELEGRAM,
    TelegramAccountMergeBlocked,
    execute_merge,
    flush_remnawave_deletions,
    get_live_merge_subscriptions,
)
from app.services.grace_access_runtime import GraceAccessDeletionBlocked
from app.services.remnawave_resync_service import resync_user_subscriptions_with_panel
from app.utils.cache import RateLimitCache, cache, cache_key


logger = structlog.get_logger(__name__)


class EmailLinkError(ValueError):
    """A failure that the bot can translate into a user-facing message."""


def _proof_key(user_id: int) -> str:
    return cache_key('telegram_email_link_code', str(user_id))


def _code_hash(challenge: str, code: str) -> str:
    return hashlib.sha256(f'{challenge}:{code}'.encode()).hexdigest()


async def request_email_link_code(user: User, email: str) -> str:
    """Send a code scoped to this Telegram user and linking request, not portal login."""
    if await RateLimitCache.is_rate_limited(user.id, 'telegram_email_link_send', 3, 300, fail_closed=True):
        raise EmailLinkError('rate_limit')
    email_digest = hashlib.sha256(email.encode()).hexdigest()
    if await RateLimitCache.is_subject_rate_limited(email_digest, 'telegram_email_link_send', 1, 60, fail_closed=True):
        raise EmailLinkError('rate_limit')

    challenge = secrets.token_urlsafe(16)
    code = generate_login_code()
    saved = await cache.set(
        _proof_key(user.id),
        {
            'challenge': challenge,
            'code_hash': _code_hash(challenge, code),
            'email': email,
            'auth_version': user.cabinet_auth_version or 0,
        },
        expire=LOGIN_OTP_TTL_SECONDS,
    )
    if not saved:
        raise EmailLinkError('unavailable')
    try:
        sent = await send_telegram_email_link_code(email, code, user.language)
    except Exception:
        logger.exception('Could not send Telegram email link code', user_id=user.id)
        sent = False
    if not sent:
        await cache.delete(_proof_key(user.id))
        raise EmailLinkError('send_failed')
    return challenge


async def verify_email_link_code(user_id: int, challenge: str, code: str) -> dict:
    """Validate and consume proof atomically. Attempts are capped per user."""
    if await RateLimitCache.is_rate_limited(
        user_id, 'telegram_email_link_verify', 5, LOGIN_OTP_TTL_SECONDS, fail_closed=True
    ):
        raise EmailLinkError('attempts')
    key = _proof_key(user_id)
    proof = await cache.get(key)
    if not proof or proof.get('challenge') != challenge:
        raise EmailLinkError('expired')
    if not hmac.compare_digest(proof['code_hash'], _code_hash(challenge, code)):
        raise EmailLinkError('invalid_code')
    consumed = await cache.getdel(key)
    if consumed != proof:
        raise EmailLinkError('expired')
    return proof


def _choice_key(user_id: int) -> str:
    return cache_key('telegram_email_link_choice', str(user_id))


async def store_email_link_choice(user_id: int, proof: dict, secondary_id: int, pair: tuple[int, int]) -> str:
    choice = secrets.token_urlsafe(16)
    if not await cache.set(
        _choice_key(user_id),
        {
            'choice': choice,
            'email': proof['email'],
            'auth_version': proof['auth_version'],
            'secondary_id': secondary_id,
            'pair': list(pair),
        },
        expire=LOGIN_OTP_TTL_SECONDS,
    ):
        raise EmailLinkError('unavailable')
    return choice


async def consume_email_link_choice(user_id: int, choice: str) -> dict:
    key = _choice_key(user_id)
    pending = await cache.get(key)
    if not pending or pending.get('choice') != choice or await cache.getdel(key) != pending:
        raise EmailLinkError('expired')
    return pending


def _require_linkable_user(user: User, auth_version: int, email: str) -> None:
    if (
        not user.telegram_id
        or user.status != UserStatus.ACTIVE.value
        or (user.cabinet_auth_version or 0) != auth_version
    ):
        raise EmailLinkError('changed')
    if user.email and (user.email_verified or user.email.strip().lower() != email):
        raise EmailLinkError('already_linked')


async def get_email_link_target(db: AsyncSession, user: User, proof: dict) -> User | None:
    """Inspect account ownership only after the email code has been confirmed."""
    email = proof['email']
    _require_linkable_user(user, proof['auth_version'], email)
    if email in {address.lower() for address in settings.get_admin_emails()}:
        raise EmailLinkError('unavailable')
    owner = await get_user_by_email(db, email)
    if owner is not None and owner.id == user.id:
        return None  # Confirm the existing unverified email; never replace it.
    if owner is None:
        alias = await get_user_by_email_alias(db, email, exclude_user_id=user.id)
        if alias:
            raise EmailLinkError('other_telegram' if alias.telegram_id else 'alias')
        return None
    if owner.telegram_id is not None:
        raise EmailLinkError('other_telegram')
    if owner.status != UserStatus.ACTIVE.value:
        raise EmailLinkError('unavailable')
    target = await get_user_by_id(db, owner.id)
    if not target:
        raise EmailLinkError('changed')
    if isinstance(target, User):
        await db.refresh(target, ['telegram_id', 'email', 'status'])
    if target.telegram_id is not None:
        raise EmailLinkError('other_telegram')
    if target.status != UserStatus.ACTIVE.value or normalize_email(target.email) != email:
        raise EmailLinkError('changed')
    return target


def get_email_link_pair(primary: User, secondary: User) -> tuple[int, int] | None:
    primary_live = get_live_merge_subscriptions(primary)
    secondary_live = get_live_merge_subscriptions(secondary)
    if len(primary_live) == len(secondary_live) == 1:
        return primary_live[0].id, secondary_live[0].id
    return None


async def apply_email_link(
    db: AsyncSession,
    user: User,
    proof: dict,
    secondary_id: int | None = None,
    pair: tuple[int, int] | None = None,
    keep: Literal['primary', 'secondary'] = 'primary',
) -> User:
    """Commit the verified email or merge the email-only account into the Telegram account."""
    deferred_deletions: list[int] = []
    try:
        if secondary_id is None:
            user = await lock_user_for_update(db, user)
            if await get_email_link_target(db, user, proof) is not None:
                raise EmailLinkError('changed')
            if not user.email:
                clear_user_email(user)
            user.email = proof['email']
            user.email_verified = True
            user.email_verified_at = datetime.now(UTC)
            user.email_verification_source = 'cabinet'
            user.email_verification_token = None
            user.email_verification_expires = None
        else:
            user = await execute_merge(
                db,
                primary_user_id=user.id,
                secondary_user_id=secondary_id,
                keep_subscription_from=keep,
                provider='email',
                provider_id=proof['email'],
                deferred_remnawave_deletions=deferred_deletions,
                expected_primary_auth_version=proof['auth_version'],
                telegram_email_link=True,
                selected_subscription_pair=pair,
            )
            if normalize_email(user.email) != proof['email']:
                # The verified address must be transferred with the account. A
                # merge without it would create a new empty user at the next login.
                raise EmailLinkError('changed')
            # The OTP proves control of the email even if the existing row was unverified.
            user.email_verified = True
            user.email_verified_at = datetime.now(UTC)
            user.email_verification_source = 'cabinet'
            user.email_verification_token = None
            user.email_verification_expires = None
        await db.commit()
    except TelegramAccountMergeBlocked as error:
        await db.rollback()
        raise EmailLinkError('other_telegram' if str(error) == EMAIL_LINKED_TO_TELEGRAM else 'changed') from error
    except GraceAccessDeletionBlocked as error:
        await db.rollback()
        raise EmailLinkError('grace') from error
    except EmailLinkError:
        await db.rollback()
        raise
    except ValueError as error:
        await db.rollback()
        raise EmailLinkError('changed') from error
    except Exception:
        await db.rollback()
        logger.exception('Telegram email linking failed')
        raise EmailLinkError('unavailable') from None

    # External deletion is deferred until the local merge is committed.
    await flush_remnawave_deletions(deferred_deletions)
    user_id = user.id
    try:
        await db.refresh(user, ['subscriptions'])
        await resync_user_subscriptions_with_panel(db, user)
    except Exception:
        logger.exception('Panel resync after Telegram email linking failed', user_id=user_id)
        await db.rollback()
        user = await get_user_by_id(db, user_id)
    return user
