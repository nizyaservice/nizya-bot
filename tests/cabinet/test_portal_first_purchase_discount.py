import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.cabinet.routes.public_catalog import public_tariffs
from app.cabinet.routes.subscription_modules import purchase
from app.cabinet.schemas.subscription import TariffPurchaseRequest
from app.config import settings
from app.database.crud.system_setting import get_setting_value
from app.database.models import (
    Base,
    PaymentMethod,
    PromoGroup,
    SystemSetting,
    Tariff,
    Transaction,
    TransactionType,
    User,
)
from app.handlers.admin.pricing import _build_settings_section
from app.services.system_settings_service import bot_configuration_service
from tests.fixtures.postgres_db import lock_waiter_appeared, postgres_sessions
from tests.fixtures.sqlite_memory import memory_session


TABLES = list(Base.metadata.sorted_tables)
SETTING = 'PORTAL_FIRST_PURCHASE_DISCOUNTS'


@pytest.fixture(autouse=True)
def setup_pricing(monkeypatch):
    monkeypatch.setattr(settings, 'SALES_MODE', 'tariffs')
    monkeypatch.setattr(settings, 'MULTI_TARIFF_ENABLED', False)
    monkeypatch.setattr(settings, SETTING, '30:20')
    monkeypatch.setattr(settings, 'ADMIN_NOTIFICATIONS_ENABLED', False)
    panel = SimpleNamespace(
        create_remnawave_user=AsyncMock(), update_remnawave_user=AsyncMock(), enable_remnawave_user=AsyncMock()
    )
    monkeypatch.setattr(purchase, 'SubscriptionService', lambda: panel)
    monkeypatch.setattr(purchase, 'emit_transaction_side_effects', AsyncMock())


async def seed(db):
    group = PromoGroup(name='Персональная', period_discounts={'30': 10})
    user = User(
        id=1,
        telegram_id=101,
        language='ru',
        status='active',
        balance_kopeks=20_000,
        bonus_points_kopeks=1000,
        promo_group=group,
        promo_offer_discount_percent=25,
    )
    tariff = Tariff(
        id=1,
        name='Базовый',
        is_active=True,
        period_prices={'30': 10_000, '90': 27_000},
        device_limit=1,
        traffic_limit_gb=100,
        allowed_squads=['squad'],
    )
    db.add_all([user, tariff])
    await db.commit()
    return user


def request_at(price: int) -> TariffPurchaseRequest:
    return TariffPurchaseRequest(tariff_id=1, period_days=30, expected_price_kopeks=price)


@pytest.mark.parametrize('multi_tariff', [False, True])
async def test_public_and_personal_portal_prices_match_the_first_charge(monkeypatch, multi_tariff):
    monkeypatch.setattr(settings, 'MULTI_TARIFF_ENABLED', multi_tariff)
    async with memory_session(monkeypatch, TABLES) as db:
        user = await seed(db)

        ordinary = await public_tariffs(db)
        assert ordinary['tariffs'][0]['periods'][0]['price_kopeks'] == 10_000
        storefront = (await public_tariffs(db, portal=True))['tariffs'][0]['periods']
        assert [period['price_kopeks'] for period in storefront] == [8000, 27_000]
        assert storefront[0]['portal_first_purchase_discount_percent'] == 20
        assert 'portal_first_purchase_discount_percent' not in storefront[1]

        regular = (await purchase.get_purchase_options(user, db))['tariffs'][0]['periods'][0]
        assert regular['price_kopeks'] == 9000
        assert 'portal_first_purchase_discount_percent' not in regular

        quoted = (await purchase.get_purchase_options(user, db, portal=True))['tariffs'][0]['periods'][0]
        assert quoted['original_price_kopeks'] == 10_000
        assert quoted['price_kopeks'] == 5400  # 100 ₽ −20% −10% −25%

        paid = await purchase.purchase_tariff(request_at(5400), user, db, portal=True)

        assert paid['charged_amount'] == 5400
        assert user.has_had_paid_subscription is True
        assert user.balance_kopeks == 15_600
        assert user.bonus_points_kopeks == 0
        assert user.promo_offer_discount_percent == 0

        quoted_again = (await purchase.get_purchase_options(user, db, portal=True))['tariffs'][0]['periods'][0]
        assert quoted_again['price_kopeks'] == 9000
        assert 'portal_first_purchase_discount_percent' not in quoted_again

        with pytest.raises(HTTPException) as stale:
            await purchase.purchase_tariff(request_at(5400), user, db, portal=True)
        assert stale.value.status_code == 409
        assert user.balance_kopeks == 15_600


async def test_legacy_payment_history_blocks_the_first_purchase_discount(monkeypatch):
    async with memory_session(monkeypatch, TABLES) as db:
        user = await seed(db)
        db.add(
            Transaction(
                user_id=user.id,
                type=TransactionType.SUBSCRIPTION_PAYMENT.value,
                payment_method=PaymentMethod.BALANCE.value,
                amount_kopeks=-10_000,
                description='Покупка тарифа в боте',
                is_completed=True,
            )
        )
        await db.commit()

        period = (await purchase.get_purchase_options(user, db, portal=True))['tariffs'][0]['periods'][0]

        assert period['price_kopeks'] == 6750
        assert 'portal_first_purchase_discount_percent' not in period


async def test_failed_activation_keeps_both_wallets_promo_and_first_purchase_discount(monkeypatch):
    monkeypatch.setattr(purchase, 'create_paid_subscription', AsyncMock(side_effect=RuntimeError('test error')))
    async with memory_session(monkeypatch, TABLES) as db:
        user = await seed(db)

        with pytest.raises(HTTPException) as failed:
            await purchase.purchase_tariff(request_at(5400), user, db, portal=True)

        assert failed.value.status_code == 500
        user = await db.get(User, 1)
        assert user.has_had_paid_subscription is False
        assert user.balance_kopeks == 20_000
        assert user.bonus_points_kopeks == 1000
        assert user.promo_offer_discount_percent == 25
        assert await db.get(Transaction, 1) is None


@pytest.mark.postgres
async def test_two_confirmations_cannot_both_use_the_first_purchase_discount(monkeypatch, postgres_database):
    entered = asyncio.Event()
    release = asyncio.Event()
    create_paid_subscription = purchase.create_paid_subscription

    async def pause_before_activation(**kwargs):
        entered.set()
        await release.wait()
        return await create_paid_subscription(**kwargs)

    async def try_purchase(db, user):
        try:
            return await purchase.purchase_tariff(request_at(5400), user, db, portal=True)
        except HTTPException as error:
            return error

    monkeypatch.setattr(purchase, 'create_paid_subscription', pause_before_activation)
    async with postgres_sessions(postgres_database, TABLES, count=3) as (first, second, watcher):
        first_user = await seed(first)
        second_user = await second.get(User, 1)

        async with asyncio.TaskGroup() as tasks:
            winner = tasks.create_task(try_purchase(first, first_user))
            await asyncio.wait_for(entered.wait(), timeout=10)
            loser = tasks.create_task(try_purchase(second, second_user))
            waited = await lock_waiter_appeared(watcher)
            release.set()

        assert waited
        assert winner.result()['charged_amount'] == 5400
        assert loser.result().detail['code'] == 'price_changed'
        assert len((await first.scalars(select(Transaction))).all()) == 1


async def test_admin_pricing_exposes_and_persists_valid_discounts(monkeypatch):
    _, keyboard = _build_settings_section('core', 'ru')
    assert any('Скидка на первую покупку на сайте' in button.text for row in keyboard.inline_keyboard for button in row)
    assert bot_configuration_service.parse_user_value(SETTING, '30:20,90:10') == '30:20,90:10'
    assert bot_configuration_service.parse_user_value(SETTING, '0') == '0'
    with pytest.raises(ValueError, match='от 0 до 100%'):
        bot_configuration_service.parse_user_value(SETTING, '30:101')

    monkeypatch.setattr(bot_configuration_service, '_overrides_raw', {})
    async with memory_session(monkeypatch, (SystemSetting.__table__,)) as db:
        await bot_configuration_service.set_value(db, SETTING, '30:20,90:10')
        assert await get_setting_value(db, SETTING) == '30:20,90:10'
        assert settings.PORTAL_FIRST_PURCHASE_DISCOUNTS == '30:20,90:10'
