from datetime import UTC, datetime, timedelta
from inspect import unwrap
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.cabinet.schemas.tariffs import TariffCreateRequest, TariffUpdateRequest
from app.database.crud.subscription import create_paid_subscription, extend_subscription, update_daily_charge_time
from app.database.crud.tariff import create_tariff
from app.database.models import Base, Subscription, User
from app.handlers.admin import tariffs as tariff_editor
from app.services.panel_sync import build_panel_payload
from app.services.pricing_engine import pricing_engine
from tests.fixtures.sqlite_memory import memory_session


@pytest.mark.parametrize('is_daily', [False, True])
async def test_tariff_editor_persists_unlimited_and_renewal_sends_zero_to_remnawave(monkeypatch, is_daily):
    async with memory_session(monkeypatch, list(Base.metadata.sorted_tables)) as db:
        user = User(telegram_id=101, language='ru', status='active')
        db.add(user)
        tariff = await create_tariff(
            db, 'Базовый', device_limit=3, device_price_kopeks=5000, period_prices={'30': 10_000}, is_daily=is_daily
        )
        subscription = Subscription(
            user_id=user.id,
            tariff_id=tariff.id,
            status='active',
            start_date=datetime.now(UTC) - timedelta(days=27),
            end_date=datetime.now(UTC) + timedelta(days=3),
            device_limit=5,
            connected_squads=[],
        )
        db.add(subscription)
        await db.commit()

        message = SimpleNamespace(text='0', answer=AsyncMock())
        state = SimpleNamespace(get_data=AsyncMock(return_value={'tariff_id': tariff.id}), clear=AsyncMock())
        await unwrap(tariff_editor.process_edit_tariff_devices)(message, user, db, state)

        await db.refresh(tariff)
        assert tariff.device_limit == 0
        assert 'Устройств: ∞' in message.answer.await_args.args[0]
        assert subscription.device_limit == 5

        price = await pricing_engine.calculate_tariff_purchase_price(tariff, 30, device_limit=5)
        assert price.devices_price == 0
        assert price.final_total == 10_000

        if is_daily:
            await update_daily_charge_time(db, subscription)
        else:
            await extend_subscription(db, subscription, 30)
        await db.refresh(subscription, ['device_limit', 'tariff'])
        assert subscription.device_limit == 0

        payload = build_panel_payload(user, subscription, multi_tariff=True)
        assert payload.create_kwargs()['hwid_device_limit'] == 0
        assert payload.update_kwargs(user_id=user.id)['hwid_device_limit'] == 0


async def test_tariff_device_zero_is_valid_when_creating_or_editing_in_web_admin(monkeypatch):
    created = TariffCreateRequest(name='Безлимит', device_limit=0)
    edited = TariffUpdateRequest(device_limit=0)
    async with memory_session(monkeypatch, list(Base.metadata.sorted_tables)) as db:
        user = User(telegram_id=101, language='ru', status='active')
        db.add(user)
        tariff = await create_tariff(db, created.name, device_limit=created.device_limit)
        assert tariff.device_limit == edited.device_limit == 0

        subscription = await create_paid_subscription(
            db,
            user_id=user.id,
            duration_days=30,
            device_limit=tariff.device_limit,
            connected_squads=['squad'],
            tariff_id=tariff.id,
        )
        assert subscription.device_limit == 0
