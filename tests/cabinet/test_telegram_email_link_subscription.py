"""The selected Telegram or portal subscription remains visible after email linking."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.cabinet.auth.jwt_handler import get_token_payload
from app.cabinet.routes import auth, subscription
from app.cabinet.routes.subscription_modules.status import get_connection_link
from app.cabinet.schemas.auth import EmailOtpVerifyRequest
from app.config import settings
from app.database.crud.user import get_user_by_id
from app.database.models import Base, Subscription, Tariff, User
from app.services import account_merge_service, telegram_email_link_service
from tests.fixtures.sqlite_memory import memory_session


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'multi_tariff,keep,subscription_id,balance,points',
    [
        (False, 'primary', 11, 100, 0),
        (False, 'primary', 11, 0, 50),
        (False, 'primary', 11, 100, 50),
        (False, 'primary', 11, 0, 0),
        (False, 'primary', 11, -100, 0),
        (False, 'secondary', 22, 100, 50),
        (True, 'primary', 11, 100, 50),
        (True, 'secondary', 22, 100, 50),
    ],
)
async def test_email_login_loads_the_subscription_retained_in_telegram(
    monkeypatch, multi_tariff, keep, subscription_id, balance, points
):
    monkeypatch.setattr(settings, 'SALES_MODE', 'tariffs')
    monkeypatch.setattr(settings, 'MULTI_TARIFF_ENABLED', multi_tariff)
    monkeypatch.setattr(account_merge_service, '_push_end_date_to_panel', AsyncMock())
    monkeypatch.setattr(account_merge_service, '_sync_transferred_subscriptions_to_panel', AsyncMock())
    monkeypatch.setattr(account_merge_service, '_cancel_discarded_subscription_recurring', AsyncMock())
    monkeypatch.setattr(telegram_email_link_service, 'flush_remnawave_deletions', AsyncMock())
    monkeypatch.setattr(telegram_email_link_service, 'resync_user_subscriptions_with_panel', AsyncMock())
    monkeypatch.setattr(auth, 'require_email_auth_enabled', AsyncMock())
    monkeypatch.setattr(auth.RateLimitCache, 'is_ip_rate_limited', AsyncMock(return_value=False))
    monkeypatch.setattr(auth, 'get_client_ip', lambda request: '127.0.0.1')
    monkeypatch.setattr(auth, 'verify_login_code', AsyncMock(return_value='ok'))
    monkeypatch.setattr(auth, '_process_campaign_bonus', AsyncMock(return_value=None))
    monkeypatch.setattr(auth, 'ensure_superadmin_role_on_login', AsyncMock())

    async with memory_session(monkeypatch, list(Base.metadata.sorted_tables)) as db:
        now = datetime.now(UTC)
        db.add_all(
            [
                User(
                    id=1,
                    telegram_id=101,
                    balance_kopeks=25,
                    bonus_points_kopeks=10,
                    first_name='Bot user',
                    language='ru',
                    status='active',
                    remnawave_id=None if multi_tariff else 1001,
                ),
                User(
                    id=2,
                    email='merge-test@example.com',
                    email_verified=True,
                    first_name='Portal user',
                    language='ru',
                    status='active',
                    remnawave_id=None if multi_tariff else 1002,
                    auth_type='email',
                    balance_kopeks=balance,
                    bonus_points_kopeks=points,
                ),
                Tariff(id=1, name='Bot tariff', period_prices={'30': 30000}, device_limit=3, traffic_limit_gb=100),
                Tariff(id=2, name='Portal tariff', period_prices={'30': 60000}, device_limit=5, traffic_limit_gb=200),
                Subscription(
                    id=11,
                    user_id=1,
                    tariff_id=1,
                    status='active',
                    is_trial=False,
                    remnawave_short_id='bot111',
                    start_date=now,
                    end_date=now + timedelta(days=10, minutes=1),
                    remnawave_id=1001,
                    subscription_url='https://example.com/bot',
                    device_limit=3,
                    traffic_limit_gb=100,
                    connected_squads=[],
                ),
                Subscription(
                    id=22,
                    user_id=2,
                    tariff_id=2,
                    status='active',
                    is_trial=False,
                    remnawave_short_id='site222',
                    start_date=now,
                    end_date=now + timedelta(days=10, minutes=1),
                    remnawave_id=1002,
                    subscription_url='https://example.com/portal',
                    device_limit=5,
                    traffic_limit_gb=200,
                    connected_squads=[],
                ),
            ]
        )
        await db.commit()
        db.expunge_all()
        telegram_user = await get_user_by_id(db, 1)
        assert telegram_user is not None
        await telegram_email_link_service.apply_email_link(
            db,
            telegram_user,
            {'email': 'merge-test@example.com', 'auth_version': 0},
            secondary_id=2,
            pair=(11, 22),
            keep=keep,
        )

        db.expunge_all()
        merged_user = await get_user_by_id(db, 1)
        assert merged_user.email == 'merge-test@example.com'
        assert merged_user.balance_kopeks == balance + 25
        assert merged_user.bonus_points_kopeks == points + 10
        response = await auth.verify_email_otp(
            EmailOtpVerifyRequest(email='merge-test@example.com', code='123456'), MagicMock(), db
        )
        payload = get_token_payload(response.access_token)
        assert int(payload['sub']) == 1
        db.expunge_all()
        user = await get_user_by_id(db, int(payload['sub']))
        status = await subscription.get_subscription(user=user, db=db, subscription_id=None)
        assert status.has_subscription and status.subscription is not None
        assert status.subscription.id == subscription_id
        assert status.subscription.tariff_name == ('Bot tariff' if keep == 'primary' else 'Portal tariff')
        assert status.subscription.is_active
        assert status.subscription.days_left >= (29 if keep == 'primary' else 14)
        connection = await get_connection_link(user=user, db=db, subscription_id=None)
        assert connection['subscription_url'] == (
            'https://example.com/bot' if keep == 'primary' else 'https://example.com/portal'
        )
