from __future__ import annotations

from typing import Any, Literal

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database.crud.subscription import get_active_subscriptions_by_user_id
from app.database.models import User
from app.services.subscription_service import SubscriptionService


logger = structlog.get_logger(__name__)


async def sync_unlinked_email_panel_identity(
    panel_ids: set[int],
    telegram_id: int,
    old_email: str,
    description: str,
    *,
    keep_subscription_on: Literal['telegram', 'portal'],
) -> None:
    """Update the owner of the retained panel accounts without changing VPN access."""
    from app.services.panel_sync import patch_panel_account
    from app.services.remnawave_service import RemnaWaveService

    try:
        service = RemnaWaveService()
        if not service.is_configured:
            return
        async with service.get_api_client() as api:
            for panel_id in sorted(panel_ids):
                try:
                    panel_user = await api.get_user_by_id(panel_id)
                    if not panel_user or panel_user.telegram_id not in (None, telegram_id):
                        continue
                    if panel_user.email and panel_user.email.strip().lower() != old_email.strip().lower():
                        continue
                    if keep_subscription_on == 'portal':
                        await patch_panel_account(
                            api, user_id=panel_id, clear_telegram_id=True, email=old_email, description=description
                        )
                    else:
                        await patch_panel_account(
                            api, user_id=panel_id, telegram_id=telegram_id, clear_email=True, description=description
                        )
                except Exception as error:
                    logger.warning('Failed to sync unlinked panel identity', panel_user_id=panel_id, error=str(error))
    except Exception as error:
        logger.warning('Failed to sync unlinked panel identities', telegram_id=telegram_id, error=str(error))


async def resync_user_subscriptions_with_panel(
    db: AsyncSession,
    user: User,
) -> dict[str, Any]:
    """Resync all active subscriptions for a user with the RemnaWave panel.

    Should be called after any identity change (TG linking, account merge,
    email verification) to ensure the panel has up-to-date telegram_id,
    email, and squads.

    Returns a stats dict with keys:
        synced  - number of subscriptions successfully synced
        failed  - number of subscriptions that failed to sync
        total   - total number of active subscriptions found
        skipped - True when the panel is not configured
    """
    service = SubscriptionService()
    service._refresh_configuration()

    if not service.is_configured:
        logger.warning(
            'remnawave_resync: panel not configured, skipping resync',
            user_id=user.id,
            config_error=service.configuration_error,
        )
        return {'synced': 0, 'failed': 0, 'total': 0, 'skipped': True}

    subscriptions = await get_active_subscriptions_by_user_id(db, int(user.id))

    if not subscriptions:
        logger.info(
            'remnawave_resync: no active subscriptions found',
            user_id=user.id,
        )
        return {'synced': 0, 'failed': 0, 'total': 0, 'skipped': False}

    synced = 0
    failed = 0

    for subscription in subscriptions:
        # Eagerly refresh tariff to avoid lazy-loading in async context.
        try:
            await db.refresh(subscription, ['tariff'])
        except Exception as exc:
            logger.debug(
                'remnawave_resync: could not refresh tariff for subscription',
                subscription_id=subscription.id,
                error=exc,
            )

        # Determine whether a panel user already exists for this subscription.
        # Panel identity is the numeric `remnawave_id` since Remnawave 3.0.0.
        # `is not None` rather than truthiness: getting this gate wrong does not
        # raise, it creates a duplicate panel account on every single pass.
        if settings.is_multi_tariff_enabled():
            panel_user_exists = subscription.remnawave_id is not None
        else:
            panel_user_exists = user.remnawave_id is not None

        try:
            if panel_user_exists:
                result = await service.update_remnawave_user(
                    db,
                    subscription,
                    sync_squads=True,
                )
            else:
                result = await service.create_remnawave_user(db, subscription)

            if result is not None:
                synced += 1
                logger.info(
                    'remnawave_resync: subscription synced',
                    subscription_id=subscription.id,
                    user_id=user.id,
                    action='update' if panel_user_exists else 'create',
                )
            else:
                failed += 1
                logger.warning(
                    'remnawave_resync: subscription sync returned None',
                    subscription_id=subscription.id,
                    user_id=user.id,
                    action='update' if panel_user_exists else 'create',
                )
        except Exception as exc:
            failed += 1
            logger.error(
                'remnawave_resync: unexpected error syncing subscription',
                subscription_id=subscription.id,
                user_id=user.id,
                error=exc,
            )

    total = len(subscriptions)
    logger.info(
        'remnawave_resync: completed',
        user_id=user.id,
        total=total,
        synced=synced,
        failed=failed,
    )

    return {'synced': synced, 'failed': failed, 'total': total, 'skipped': False}
