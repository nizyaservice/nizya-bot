"""Telegram email linking verifies ownership before matching or merging accounts."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.handlers import email_link as handler
from app.services import telegram_email_link_service as service
from app.services.account_merge_service import EMAIL_LINKED_TO_TELEGRAM
from app.states import EmailLinkStates


def _user(user_id=1, telegram_id=111, email=None, subscriptions=None):
    return SimpleNamespace(
        id=user_id,
        telegram_id=telegram_id,
        email=email,
        email_verified=bool(email),
        status='active',
        language='ru',
        cabinet_auth_version=0,
        subscriptions=subscriptions or [],
    )


def _subscription(sub_id, name, days):
    return SimpleNamespace(
        id=sub_id,
        tariff=SimpleNamespace(name=name),
        end_date=datetime.now(UTC) + timedelta(days=days),
        status='active',
        subscription_url=f'https://example.com/sub/{sub_id}',
    )


@pytest.fixture
def code_cache(monkeypatch):
    data = {}

    async def set_value(key, value, expire):
        data[key] = value
        return True

    async def get_value(key):
        return data.get(key)

    async def getdel_value(key):
        return data.pop(key, None)

    monkeypatch.setattr(service.cache, 'set', set_value)
    monkeypatch.setattr(service.cache, 'get', get_value)
    monkeypatch.setattr(service.cache, 'getdel', getdel_value)
    monkeypatch.setattr(service.RateLimitCache, 'is_rate_limited', AsyncMock(return_value=False))
    monkeypatch.setattr(service.RateLimitCache, 'is_subject_rate_limited', AsyncMock(return_value=False))
    monkeypatch.setattr(service, 'generate_login_code', lambda: '123456')
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(service, 'send_telegram_email_link_code', send)
    return send


@pytest.mark.asyncio
async def test_code_is_bound_to_telegram_user_and_consumed_once(code_cache):
    user = _user()
    challenge = await service.request_email_link_code(user, 'owner@example.com')
    code_cache.assert_awaited_once_with('owner@example.com', '123456', 'ru')
    with pytest.raises(service.EmailLinkError, match='expired'):
        await service.verify_email_link_code(2, challenge, '123456')
    with pytest.raises(service.EmailLinkError, match='invalid_code'):
        await service.verify_email_link_code(1, challenge, '333333')
    proof = await service.verify_email_link_code(1, challenge, '123456')
    assert proof['email'] == 'owner@example.com'
    with pytest.raises(service.EmailLinkError, match='expired'):
        await service.verify_email_link_code(1, challenge, '123456')


@pytest.mark.asyncio
async def test_choice_is_bound_to_user_and_consumed_once(code_cache):
    choice = await service.store_email_link_choice(1, {'email': 'owner@example.com', 'auth_version': 0}, 2, (11, 22))
    with pytest.raises(service.EmailLinkError, match='expired'):
        await service.consume_email_link_choice(3, choice)
    assert (await service.consume_email_link_choice(1, choice))['pair'] == [11, 22]
    with pytest.raises(service.EmailLinkError, match='expired'):
        await service.consume_email_link_choice(1, choice)


@pytest.mark.asyncio
async def test_new_email_becomes_verified_passwordless_login(monkeypatch):
    user = _user()
    proof = {'email': 'new@example.com', 'auth_version': 0}
    db = AsyncMock()
    monkeypatch.setattr(service, 'lock_user_for_update', AsyncMock(return_value=user))
    monkeypatch.setattr(service, 'get_user_by_email', AsyncMock(return_value=None))
    monkeypatch.setattr(service, 'get_user_by_email_alias', AsyncMock(return_value=None))
    monkeypatch.setattr(service, 'resync_user_subscriptions_with_panel', AsyncMock())
    assert await service.apply_email_link(db, user, proof) is user
    assert user.email == proof['email'] and user.email_verified and user.password_hash is None
    assert user.telegram_id == 111
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_merge_cannot_commit_without_the_confirmed_email(monkeypatch):
    user = _user()
    db = AsyncMock()
    monkeypatch.setattr(service, 'execute_merge', AsyncMock(return_value=user))
    delete_panel = AsyncMock()
    monkeypatch.setattr(service, 'flush_remnawave_deletions', delete_panel)

    with pytest.raises(service.EmailLinkError, match='changed'):
        await service.apply_email_link(db, user, {'email': 'new@example.com', 'auth_version': 0}, secondary_id=2)

    db.rollback.assert_awaited_once()
    db.commit.assert_not_awaited()
    delete_panel.assert_not_awaited()


@pytest.mark.asyncio
async def test_existing_unverified_email_can_be_confirmed_without_replacing_it(monkeypatch):
    user = _user(email='owner@example.com')
    user.email_verified = False
    user.password_hash = 'existing-password'
    proof = {'email': user.email, 'auth_version': 0}
    db = AsyncMock()
    monkeypatch.setattr(service, 'lock_user_for_update', AsyncMock(return_value=user))
    monkeypatch.setattr(service, 'get_user_by_email', AsyncMock(return_value=user))
    monkeypatch.setattr(service, 'resync_user_subscriptions_with_panel', AsyncMock())
    await service.apply_email_link(db, user, proof)
    assert user.email_verified and user.password_hash == 'existing-password'
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_email_entry_sends_code_without_looking_up_account(monkeypatch):
    user = _user()
    message = SimpleNamespace(text='Owner@example.com', answer=AsyncMock())
    db, state = AsyncMock(), AsyncMock()
    monkeypatch.setattr(handler, 'is_email_auth_enabled', AsyncMock(return_value=True))
    monkeypatch.setattr(handler.email_service, 'is_configured', lambda: True)
    monkeypatch.setattr(handler.disposable_email_service, 'is_disposable', lambda _: False)
    send = AsyncMock(return_value='challenge')
    lookup = AsyncMock()
    monkeypatch.setattr(handler, 'request_email_link_code', send)
    monkeypatch.setattr(handler, 'get_email_link_target', lookup)

    await handler.process_email_address.__wrapped__(message, user, db, state)

    send.assert_awaited_once_with(user, 'owner@example.com')
    lookup.assert_not_awaited()
    state.set_state.assert_awaited_once_with(EmailLinkStates.waiting_for_code)
    assert 'код из шести цифр' in message.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_other_telegram_email_is_rejected_after_code(monkeypatch):
    user = _user()
    db, state = AsyncMock(), AsyncMock()
    state.get_data.return_value = {'email_link_challenge': 'challenge'}
    message = SimpleNamespace(text='123456', answer=AsyncMock())
    monkeypatch.setattr(handler, 'is_email_auth_enabled', AsyncMock(return_value=True))
    verify = AsyncMock(return_value={'email': 'taken@example.com', 'auth_version': 0})
    monkeypatch.setattr(handler, 'verify_email_link_code', verify)
    monkeypatch.setattr(service, 'get_user_by_email', AsyncMock(return_value=_user(2, 222, 'taken@example.com')))
    apply = AsyncMock()
    monkeypatch.setattr(handler, 'apply_email_link', apply)

    await handler.process_email_code.__wrapped__(message, user, db, state)

    verify.assert_awaited_once_with(1, 'challenge', '123456')
    apply.assert_not_awaited()
    assert message.answer.await_args.args[0] == EMAIL_LINKED_TO_TELEGRAM
    assert message.answer.await_args.kwargs['reply_markup'].inline_keyboard[0][0].callback_data == 'back_to_menu'
    state.clear.assert_awaited_once()


@pytest.mark.asyncio
async def test_two_subscriptions_offer_both_links_after_verification(monkeypatch):
    primary = _user(subscriptions=[_subscription(11, 'Bot tariff', 10)])
    secondary = _user(2, None, 'owner@example.com', [_subscription(22, 'Portal tariff', 20)])
    db, state = AsyncMock(), AsyncMock()
    state.get_data.return_value = {'email_link_challenge': 'challenge'}
    message = SimpleNamespace(text='123456', answer=AsyncMock())
    proof = {'email': secondary.email, 'auth_version': 0}
    monkeypatch.setattr(handler, 'is_email_auth_enabled', AsyncMock(return_value=True))
    monkeypatch.setattr(handler, 'verify_email_link_code', AsyncMock(return_value=proof))
    monkeypatch.setattr(handler, 'get_email_link_target', AsyncMock(return_value=secondary))
    store = AsyncMock(return_value='choice')
    monkeypatch.setattr(handler, 'store_email_link_choice', store)
    apply = AsyncMock()
    monkeypatch.setattr(handler, 'apply_email_link', apply)

    await handler.process_email_code.__wrapped__(message, primary, db, state)

    assert 'https://example.com/sub/11' in message.answer.await_args.args[0]
    assert 'https://example.com/sub/22' in message.answer.await_args.args[0]
    buttons = message.answer.await_args.kwargs['reply_markup'].inline_keyboard
    assert buttons[0][0].callback_data == 'email_link_keep:choice:primary'
    assert buttons[1][0].callback_data == 'email_link_keep:choice:secondary'
    store.assert_awaited_once_with(1, proof, 2, (11, 22))
    state.set_state.assert_awaited_once_with(EmailLinkStates.choosing_subscription)
    apply.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('keep,sub_id', [('primary', 11), ('secondary', 22)])
async def test_confirmation_keeps_selected_link_and_reports_actual_duration(monkeypatch, keep, sub_id):
    user = _user(email='owner@example.com')
    db, state = AsyncMock(), AsyncMock()
    state.get_data.return_value = {'email_link_choice': 'choice'}
    callback = SimpleNamespace(data=f'email_link_keep:choice:{keep}', answer=AsyncMock())
    choice = {'email': user.email, 'auth_version': 0, 'secondary_id': 2, 'pair': [11, 22]}
    monkeypatch.setattr(handler, 'is_email_auth_enabled', AsyncMock(return_value=True))
    monkeypatch.setattr(handler, 'consume_email_link_choice', AsyncMock(return_value=choice))
    merge = AsyncMock(return_value=user)
    monkeypatch.setattr(handler, 'apply_email_link', merge)
    monkeypatch.setattr(
        handler,
        'get_active_subscriptions_by_user_id',
        AsyncMock(return_value=[_subscription(sub_id, 'Retained tariff', 35)]),
    )
    edit = AsyncMock()
    monkeypatch.setattr(handler, 'edit_or_answer_photo', edit)

    await handler.confirm_email_link_subscription.__wrapped__(callback, user, db, state)

    merge.assert_awaited_once_with(db, user, choice, secondary_id=2, pair=(11, 22), keep=keep)
    caption = edit.await_args.kwargs['caption']
    assert 'Retained tariff' in caption and f'https://example.com/sub/{sub_id}' in caption
    assert 'Осталось' in caption
    assert edit.await_args.kwargs['keyboard'].inline_keyboard[0][0].callback_data == 'back_to_menu'
    state.clear.assert_awaited_once()
