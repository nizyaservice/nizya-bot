"""Only a Telegram administrator can release a linked address."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram import types

from app.cabinet.auth.jwt_handler import (
    create_access_token,
    create_auto_login_token,
    create_refresh_token,
    get_token_payload,
    token_matches_user_version,
)
from app.cabinet.routes import auth, subscription
from app.cabinet.routes.subscription_modules.status import get_connection_link
from app.cabinet.schemas.auth import EmailOtpVerifyRequest
from app.config import settings
from app.database.crud.user import get_user_by_email, get_user_by_id, get_user_by_telegram_id
from app.database.models import Base, Subscription, Tariff, User
from app.handlers.admin import users as handlers
from app.keyboards.admin import get_user_management_keyboard
from app.services import user_service
from app.services.remnawave_resync_service import sync_unlinked_email_panel_identity
from tests.fixtures.sqlite_memory import memory_session


def _linked_user():
    return SimpleNamespace(
        id=7,
        telegram_id=101,
        email='person@example.com',
        email_verified=True,
        email_verified_at=datetime.now(UTC),
        email_verification_source='cabinet',
        password_hash='hash',
        email_verification_token='verify',
        email_verification_expires=datetime.now(UTC),
        password_reset_token='reset',
        password_reset_expires=datetime.now(UTC),
        email_change_new='other@example.com',
        email_change_code='123456',
        email_change_expires=datetime.now(UTC),
        cabinet_auth_version=0,
        remnawave_id=None,
        remnawave_uuid=None,
        language='ru',
        full_name='Tester',
        username=None,
        status='active',
        restriction_topup=False,
        restriction_subscription=False,
        restriction_reason=None,
        subscriptions=[],
        subscription=None,
        balance_kopeks=1000,
    )


def _callback(data, actor_id):
    return types.CallbackQuery(
        id='query',
        from_user=types.User(id=actor_id, is_bot=False, first_name='Tester'),
        chat_instance='chat',
        data=data,
        message=types.Message(
            message_id=1,
            date=datetime.now(UTC),
            chat=types.Chat(id=actor_id, type='private'),
        ),
    )


def test_email_unlink_button_is_conditional():
    def buttons(can_unlink):
        keyboard = get_user_management_keyboard(7, 'active', can_unlink_email=can_unlink)
        return {button.callback_data for row in keyboard.inline_keyboard for button in row}

    assert 'admin_user_email_unlink_7' in buttons(True)
    assert 'admin_user_email_unlink_7' not in buttons(False)


@pytest.mark.asyncio
@pytest.mark.parametrize('keep', ['telegram', 'portal'])
async def test_panel_identity_is_detached_without_changing_subscription(monkeypatch, keep):
    api = AsyncMock()
    api.get_user_by_id.return_value = SimpleNamespace(telegram_id=101, email='person@example.com')
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=api)
    client.__aexit__ = AsyncMock()
    service = SimpleNamespace(is_configured=True, get_api_client=lambda: client)
    monkeypatch.setattr('app.services.remnawave_service.RemnaWaveService', lambda: service)

    await sync_unlinked_email_panel_identity({1001}, 101, 'person@example.com', 'Owner', keep_subscription_on=keep)

    expected = (
        {'telegram_id': 101, 'clear_email': True}
        if keep == 'telegram'
        else {'email': 'person@example.com', 'clear_telegram_id': True}
    )
    api.update_user.assert_awaited_once_with(user_id=1001, description='Owner', **expected)


@pytest.mark.asyncio
@pytest.mark.parametrize('row,keep', [(0, 'telegram'), (1, 'portal')])
async def test_admin_can_confirm_and_unlink_without_email_verification(monkeypatch, row, keep):
    user = _linked_user()
    admin = SimpleNamespace(id=11, language='ru')
    db = AsyncMock()
    monkeypatch.setattr(type(settings), 'is_admin', lambda self, telegram_id: telegram_id == 10)
    monkeypatch.setattr(types.CallbackQuery, 'answer', AsyncMock())
    edit = AsyncMock()
    monkeypatch.setattr(types.Message, 'edit_text', edit)
    monkeypatch.setattr(handlers, 'get_user_by_id', AsyncMock(return_value=user))
    unlink = AsyncMock(return_value=True)
    monkeypatch.setattr(user_service.UserService, 'unlink_user_email', unlink)

    await handlers.confirm_user_email_unlink(_callback('admin_user_email_unlink_7', 10), admin, db)
    assert user.email in edit.await_args.args[0]
    keyboard = edit.await_args.kwargs['reply_markup'].inline_keyboard
    assert keyboard[0][0].text == 'Оставить в Telegram'
    assert keyboard[1][0].text == 'Оставить на портале'
    confirmation = keyboard[row][0].callback_data
    assert len(confirmation.encode()) <= 64
    unlink.assert_not_awaited()

    await handlers.unlink_user_email(_callback(confirmation, 10), admin, db)
    unlink.assert_awaited_once_with(db, 7, 11, user_service.get_email_unlink_fingerprint(user), keep)
    assert 'Почта отвязана' in edit.await_args.args[0]


@pytest.mark.asyncio
@pytest.mark.parametrize('confirm', [False, True])
async def test_non_admin_callback_is_denied(monkeypatch, confirm):
    monkeypatch.setattr(type(settings), 'is_admin', lambda self, telegram_id: False)
    answer = AsyncMock()
    monkeypatch.setattr(types.CallbackQuery, 'answer', answer)
    load = AsyncMock()
    unlink = AsyncMock()
    monkeypatch.setattr(handlers, 'get_user_by_id', load)
    monkeypatch.setattr(user_service.UserService, 'unlink_user_email', unlink)
    actor = SimpleNamespace(id=11, language='ru')
    if confirm:
        await handlers.unlink_user_email(
            _callback('admin_user_email_unlink_confirm_7_deadbeef', 10), actor, AsyncMock()
        )
    else:
        await handlers.confirm_user_email_unlink(_callback('admin_user_email_unlink_7', 10), actor, AsyncMock())
    answer.assert_awaited_once()
    load.assert_not_awaited()
    unlink.assert_not_awaited()


@pytest.mark.asyncio
async def test_admin_unlink_clears_credentials_and_revokes_old_tokens(monkeypatch):
    user = _linked_user()
    db = AsyncMock()
    monkeypatch.setattr(user_service, 'get_user_by_id', AsyncMock(return_value=user))
    monkeypatch.setattr(user_service, 'lock_user_for_update', AsyncMock(return_value=user))
    monkeypatch.setattr(user_service, 'create_user_by_email', AsyncMock(return_value=SimpleNamespace(id=8)))
    audit = AsyncMock()
    monkeypatch.setattr('app.database.crud.rbac.AuditLogCRUD.create', audit)
    monkeypatch.setattr('app.cabinet.auth.login_otp.clear_login_code', AsyncMock())
    monkeypatch.setattr('app.cabinet.auth.merge_service.clear_email_merge_otp', AsyncMock())
    monkeypatch.setattr('app.cabinet.ws_manager.cabinet_ws_manager.disconnect_user', AsyncMock())
    monkeypatch.setattr('app.cabinet.routes.support_ws.support_ws_manager.disconnect_user', AsyncMock())
    old_tokens = {
        'access': create_access_token(user.id, user.telegram_id),
        'refresh': create_refresh_token(user.id),
        'auto_login': create_auto_login_token(user.id),
    }
    fingerprint = user_service.get_email_unlink_fingerprint(user)

    assert await user_service.UserService().unlink_user_email(db, 7, 11, fingerprint, 'telegram')
    assert user.telegram_id == 101 and user.balance_kopeks == 1000
    assert user.email is None and not user.email_verified
    for field in (
        'password_hash',
        'email_verification_token',
        'password_reset_token',
        'email_change_new',
        'email_change_code',
    ):
        assert getattr(user, field) is None
    assert user.cabinet_auth_version == 1
    for token_type, token in old_tokens.items():
        assert not token_matches_user_version(get_token_payload(token, expected_type=token_type), user)
    new_token = create_access_token(user.id, user.telegram_id, auth_version=1)
    assert token_matches_user_version(get_token_payload(new_token), user)
    audit.assert_awaited_once_with(
        db,
        user_id=11,
        action='user_email_unlinked',
        resource_type='user',
        resource_id='7',
        details={'keep_subscription_on': 'telegram', 'portal_user_id': 8},
    )
    db.commit.assert_awaited_once()

    user.email = 'new@example.com'
    assert not await user_service.UserService().unlink_user_email(db, 7, 11, fingerprint, 'telegram')
    assert user.email == 'new@example.com'
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('keep', ['telegram', 'portal'])
@pytest.mark.parametrize('multi_tariff', [False, True])
async def test_unlink_retains_subscriptions_only_on_selected_account(monkeypatch, keep, multi_tariff):
    monkeypatch.setattr(settings, 'SALES_MODE', 'tariffs')
    monkeypatch.setattr(settings, 'MULTI_TARIFF_ENABLED', multi_tariff)
    monkeypatch.setattr('app.database.crud.rbac.AuditLogCRUD.create', AsyncMock())
    monkeypatch.setattr('app.cabinet.auth.login_otp.clear_login_code', AsyncMock())
    monkeypatch.setattr('app.cabinet.auth.merge_service.clear_email_merge_otp', AsyncMock())
    monkeypatch.setattr('app.cabinet.ws_manager.cabinet_ws_manager.disconnect_user', AsyncMock())
    monkeypatch.setattr('app.cabinet.routes.support_ws.support_ws_manager.disconnect_user', AsyncMock())
    panel_sync = AsyncMock()
    monkeypatch.setattr('app.services.remnawave_resync_service.sync_unlinked_email_panel_identity', panel_sync)
    monkeypatch.setattr(auth, 'require_email_auth_enabled', AsyncMock())
    monkeypatch.setattr(auth.RateLimitCache, 'is_ip_rate_limited', AsyncMock(return_value=False))
    monkeypatch.setattr(auth, 'get_client_ip', lambda request: '127.0.0.1')
    monkeypatch.setattr(auth, 'verify_login_code', AsyncMock(return_value='ok'))
    monkeypatch.setattr(auth, '_process_campaign_bonus', AsyncMock(return_value=None))
    monkeypatch.setattr(auth, 'ensure_superadmin_role_on_login', AsyncMock())

    async with memory_session(monkeypatch, list(Base.metadata.sorted_tables)) as db:
        now = datetime.now(UTC)
        expiry = now + timedelta(days=20)
        user = User(
            id=7,
            telegram_id=101,
            email='person@example.com',
            email_verified=True,
            status='active',
            balance_kopeks=1000,
            bonus_points_kopeks=50,
            has_had_paid_subscription=True,
            remnawave_id=None if multi_tariff else 1001,
        )
        db.add(user)
        subscription_ids = [11, 12] if multi_tariff else [11]
        for i, sub_id in enumerate(subscription_ids, start=1):
            db.add(Tariff(id=i, name=f'Tariff {i}', period_prices={'30': 30000}, device_limit=3, traffic_limit_gb=100))
            db.add(
                Subscription(
                    id=sub_id,
                    user_id=7,
                    tariff_id=i,
                    status='active',
                    is_trial=False,
                    remnawave_id=1000 + i,
                    remnawave_short_id=f'short{sub_id}',
                    subscription_url=f'https://example.com/{sub_id}',
                    start_date=now,
                    end_date=expiry,
                    autopay_enabled=True,
                    device_limit=3,
                    traffic_limit_gb=100,
                    connected_squads=[],
                )
            )
        await db.commit()
        db.expunge_all()

        user = await get_user_by_id(db, 7)
        fingerprint = user_service.get_email_unlink_fingerprint(user)
        assert await user_service.UserService().unlink_user_email(db, 7, 11, fingerprint, keep)
        db.expunge_all()

        telegram_user = await get_user_by_telegram_id(db, 101)
        portal_user = await get_user_by_email(db, 'person@example.com')
        portal_user = await get_user_by_id(db, portal_user.id)
        assert telegram_user.email is None and telegram_user.cabinet_auth_version == 1
        assert telegram_user.balance_kopeks == 1000 and telegram_user.bonus_points_kopeks == 50
        assert portal_user.id != telegram_user.id and portal_user.telegram_id is None
        assert portal_user.balance_kopeks == 0 and portal_user.email_verified
        retained, empty = (telegram_user, portal_user) if keep == 'telegram' else (portal_user, telegram_user)
        assert {sub.id for sub in retained.subscriptions} == set(subscription_ids)
        assert not empty.subscriptions and empty.remnawave_id is None
        for sub in retained.subscriptions:
            assert sub.end_date == expiry and sub.status == 'active'
            assert sub.autopay_enabled == (keep == 'telegram')
        assert retained.remnawave_id == (None if multi_tariff else 1001)

        response = await auth.verify_email_otp(
            EmailOtpVerifyRequest(email='person@example.com', code='123456'), MagicMock(), db
        )
        assert int(get_token_payload(response.access_token)['sub']) == portal_user.id
        db.expunge_all()
        for owner_id, expected in [(retained.id, True), (empty.id, False)]:
            owner = await get_user_by_id(db, owner_id)
            status = await subscription.get_subscription(user=owner, db=db, subscription_id=None)
            assert status.has_subscription == expected
            if expected:
                link = await get_connection_link(user=owner, db=db, subscription_id=11 if multi_tariff else None)
                assert link['subscription_url'] == 'https://example.com/11'
        assert panel_sync.await_args.args[0] == {1000 + i for i in range(1, len(subscription_ids) + 1)}
        assert panel_sync.await_args.kwargs['keep_subscription_on'] == keep
