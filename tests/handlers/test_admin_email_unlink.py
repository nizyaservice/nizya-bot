"""Only a Telegram administrator can release a linked address."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram import types

from app.cabinet.auth.jwt_handler import (
    create_access_token,
    create_auto_login_token,
    create_refresh_token,
    get_token_payload,
    token_matches_user_version,
)
from app.config import settings
from app.handlers.admin import users as handlers
from app.keyboards.admin import get_user_management_keyboard
from app.services import user_service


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
        subscriptions=[],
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
async def test_admin_can_confirm_and_unlink_without_email_verification(monkeypatch):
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
    confirmation = edit.await_args.kwargs['reply_markup'].inline_keyboard[0][0].callback_data
    assert len(confirmation.encode()) <= 64
    unlink.assert_not_awaited()

    await handlers.unlink_user_email(_callback(confirmation, 10), admin, db)
    unlink.assert_awaited_once_with(db, 7, 11, user_service.get_email_unlink_fingerprint(user))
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

    assert await user_service.UserService().unlink_user_email(db, 7, 11, fingerprint)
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
    audit.assert_awaited_once_with(db, user_id=11, action='user_email_unlinked', resource_type='user', resource_id='7')
    db.commit.assert_awaited_once()

    user.email = 'new@example.com'
    assert not await user_service.UserService().unlink_user_email(db, 7, 11, fingerprint)
    assert user.email == 'new@example.com'
    db.commit.assert_awaited_once()
