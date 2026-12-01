from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import HTTPException
from sqlalchemy import create_engine

from app.cabinet.routes import balance
from app.cabinet.schemas.balance import TopUpRequest
from app.config import settings
from app.handlers import stars_payments
from app.services import payment_method_config_service as catalog


def test_upgrade_only_restores_seeded_disabled_methods():
    migration = import_module('migrations.alembic.versions.0137_payment_method_defaults')
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        conn.exec_driver_sql('CREATE TABLE payment_method_configs (is_enabled boolean, created_at int, updated_at int)')
        conn.exec_driver_sql('INSERT INTO payment_method_configs VALUES (false,1,1), (false,1,2), (true,2,2)')
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
        assert conn.exec_driver_sql('SELECT is_enabled FROM payment_method_configs ORDER BY rowid').scalars().all() == [
            1,
            0,
            1,
        ]


async def test_new_provider_follows_live_settings_and_respects_disabled_options(monkeypatch):
    cfg = SimpleNamespace(
        method_id='yookassa',
        is_enabled=True,
        user_type_filter='all',
        first_topup_filter='any',
        promo_group_filter_mode='all',
        display_name=None,
        description=None,
        min_amount_kopeks=None,
        max_amount_kopeks=None,
        sub_options=None,
        quick_amounts=None,
        sort_order=0,
    )
    monkeypatch.setattr(catalog, 'get_all_configs', AsyncMock(return_value=[cfg]))
    monkeypatch.setattr(type(settings), 'is_yookassa_enabled', lambda self: True)
    monkeypatch.setattr(settings, 'YOOKASSA_SBP_ENABLED', False)
    assert [o['id'] for o in (await catalog.get_enabled_methods_for_user(None))[0]['options']] == ['card']
    monkeypatch.setattr(settings, 'YOOKASSA_SBP_ENABLED', True)
    assert [o['id'] for o in (await catalog.get_enabled_methods_for_user(None))[0]['options']] == ['card', 'sbp']
    cfg.sub_options = {'card': False, 'sbp': False}
    assert not await catalog.get_enabled_methods_for_user(None)
    cfg.sub_options = None
    cfg.is_enabled = False
    assert not await catalog.get_enabled_methods_for_user(None)


@pytest.mark.parametrize(
    ('method_id', 'option', 'factory', 'kw', 'expected'),
    [
        ('antilopay', 'sberpay', 'create_antilopay_payment', 'payment_method_type', 'sberpay'),
        ('etoplatezhi', 'sbp', 'create_etoplatezhi_payment', 'payment_method_type', 'sbp'),
        ('freekassa_card', None, 'create_freekassa_payment', 'payment_system_id', 36),
        ('freekassa_sbp', None, 'create_freekassa_payment', 'payment_system_id', 44),
        ('paypear', 'tpay', 'create_paypear_payment', 'payment_method_type', 'tpay'),
    ],
)
async def test_checkout_routes_the_selected_variant(monkeypatch, method_id, option, factory, kw, expected):
    user = SimpleNamespace(id=12, telegram_id=None, username=None, language='ru')
    methods = [
        balance.PaymentMethodResponse(
            id=method_id,
            name=method_id,
            min_amount_kopeks=1000,
            max_amount_kopeks=100000,
            options=[{'id': option}] if option else None,
        )
    ]
    monkeypatch.setattr(balance, 'get_payment_methods', AsyncMock(return_value=methods))
    monkeypatch.setattr(type(settings), 'is_freekassa_enabled', lambda self: True)
    monkeypatch.setattr(type(settings), 'is_paypear_enabled', lambda self: True)
    service = Mock(spec=balance.PaymentService)
    create = AsyncMock(return_value={'payment_url': 'https://pay.example/invoice', 'local_payment_id': 3})
    setattr(service, factory, create)
    monkeypatch.setattr(balance, 'PaymentService', lambda: service)
    request = TopUpRequest(amount_kopeks=10000, payment_method=method_id, payment_option=option)
    response = await balance.create_topup(request, user=user, db=None)
    assert response.payment_id == '3'
    assert create.await_args.kwargs[kw] == expected
    assert create.await_args.kwargs['user_id'] == 12
    with pytest.raises(HTTPException, match='недоступен'):
        await balance.create_topup(request.model_copy(update={'payment_option': 'not-listed'}), user=user, db=None)
    assert create.await_count == 1


async def test_stars_invoice_credits_the_account_that_requested_it(monkeypatch):
    by_id, by_telegram = AsyncMock(), AsyncMock()
    monkeypatch.setattr(stars_payments, 'get_user_by_id', by_id)
    monkeypatch.setattr(stars_payments, 'get_user_by_telegram_id', by_telegram)
    await stars_payments._stars_recipient(None, 999, 'balance_topup_12_4000_12345')
    by_id.assert_awaited_once_with(None, 12)
    await stars_payments._stars_recipient(None, 999, 'balance_topup_4000')
    by_telegram.assert_awaited_once_with(None, 999)


async def test_bootstrap_does_not_freeze_current_provider_availability(monkeypatch):
    result = Mock()
    result.all.return_value = [('existing', 7)]
    db = Mock(execute=AsyncMock(return_value=result), commit=AsyncMock())
    monkeypatch.setattr(catalog, 'DEFAULT_METHOD_ORDER', ['existing', 'yookassa'])
    monkeypatch.setattr(type(settings), 'is_yookassa_enabled', lambda self: False)
    await catalog.ensure_payment_method_configs(db)
    (row,) = db.add.call_args.args
    assert (row.method_id, row.sort_order, row.is_enabled, row.sub_options) == ('yookassa', 8, True, None)
    db.add.assert_called_once()


async def test_forwarded_portal_invoice_credits_issuing_account(monkeypatch):
    user = SimpleNamespace(id=12, language='ru', telegram_id=None)
    monkeypatch.setattr(stars_payments, 'get_user_by_id', AsyncMock(return_value=user))
    service = Mock(process_stars_payment=AsyncMock(return_value=True))
    monkeypatch.setattr(stars_payments, 'PaymentService', lambda bot: service)
    message = SimpleNamespace(
        successful_payment=SimpleNamespace(
            total_amount=40, invoice_payload='balance_topup_12_4000_12345', telegram_payment_charge_id='charge'
        ),
        from_user=SimpleNamespace(id=999),
        answer=AsyncMock(),
        bot=Mock(),
    )
    await stars_payments.handle_successful_payment(message, db=None, state=None)
    service.process_stars_payment.assert_awaited_once_with(
        db=None, user_id=12, stars_amount=40, payload='balance_topup_12_4000_12345', telegram_payment_charge_id='charge'
    )
    assert 'пополнен' in message.answer.await_args.args[0]
