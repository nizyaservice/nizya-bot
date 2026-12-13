from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.config import settings
from app.database.crud.user_reminder import TELEGRAM_ACTIONS
from app.database.models import Base, DiscountOffer, Subscription, User, UserReminder
from app.handlers.admin import telegram_reminders as editor
from app.services.user_reminders import telegram_rules as rules
from app.services.user_reminders.dispatcher import bot_delivery, run_reminder_pass
from tests.fixtures.sqlite_memory import memory_session


NOW = datetime(2026, 12, 13, 12, tzinfo=UTC)
TABLES = list(Base.metadata.sorted_tables)


def _sub(user_id, sid, hours, *, trial=True, status='expired'):
    return Subscription(
        user_id=user_id,
        id=sid,
        remnawave_id=100 + sid,
        remnawave_short_id=f's{sid}',
        is_trial=trial,
        status=status,
        end_date=NOW + timedelta(hours=hours),
    )


async def _seed(db):
    users = [User(id=i, telegram_id=300 + i, first_name='A', status='active') for i in range(1, 7)]
    users[4].notification_settings = {'promo_offers_enabled': False}
    db.add_all(users)
    await db.flush()
    db.add_all(
        [
            _sub(1, 1, -25),
            _sub(1, 2, 4, trial=False, status='active'),
            _sub(2, 3, -25),
            _sub(2, 4, -25, trial=False),  # Трафик нулевой лишь у платной
            _sub(3, 5, -48),
            _sub(4, 6, -24),
            _sub(5, 7, -25),
            _sub(6, 8, 24, status='active'),
        ]
    )
    await db.commit()
    return users


@pytest.mark.asyncio
async def test_filters_one_subscription_time_limits_and_unused_bytes(monkeypatch):
    monkeypatch.setattr(rules, 'get_unused_panel_accounts', AsyncMock(return_value={101, 104, 105, 106, 107, 108}))
    async with memory_session(monkeypatch, TABLES) as db:
        await _seed(db)

        async def matching(**kw):
            audience = rules.TelegramAudience(**kw)
            sid = await audience.subscription_id_query(db, NOW)
            return dict((await db.execute(select(User.id, sid).where(sid.is_not(None)))).all())

        assert await matching(subscription_type='trial', period='expired', min_hours=24, max_hours=48, unused=True) == {
            1: 1,
            4: 6,
            5: 7,
        }
        assert await matching(subscription_type='paid', period='expiring', max_hours=4) == {1: 2}
        assert await matching(subscription_type='trial', period='expiring', max_hours=24) == {6: 8}


@pytest.mark.asyncio
async def test_deliver_real_offer_once_and_test_uses_separate_offer(monkeypatch):
    monkeypatch.setattr(settings, 'USER_REMINDERS_QUIET_HOURS_END', 0)
    monkeypatch.setattr(settings, 'USER_REMINDERS_QUIET_HOURS_START', 0)
    monkeypatch.setattr(settings, 'ENABLE_NOTIFICATIONS', True)
    monkeypatch.setattr(type(settings), 'is_multi_tariff_enabled', lambda self: True)
    monkeypatch.setattr(type(settings), 'is_cabinet_mode', lambda self: False)
    async with memory_session(monkeypatch, TABLES) as db:
        users = await _seed(db)
        reminder = UserReminder(
            name='Триал',
            channels='bot',
            category='marketing',
            is_active=True,
            conditions={'subscription_type': 'trial', 'period': 'expired', 'min_hours': 24, 'max_hours': 48},
            button_kind=TELEGRAM_ACTIONS,
            button_target=rules.TelegramActions(
                buttons=['discount', 'renew', 'support', 'promocode'], percent=17, valid_hours=6
            ).model_dump_json(),
            texts={'ru': {'title': 'Триал', 'body': '<продлить>'}},
            max_sends=1,
            repeat_every_days=1,
        )
        db.add(reminder)
        await db.commit()
        service = SimpleNamespace(send_notification=AsyncMock(return_value=True))

        async def tick(now):
            return await run_reminder_pass(db, bot='bot', now=now, deliver=bot_delivery(service))

        assert (await tick(NOW)).sent == 3
        assert (await tick(NOW)).sent == 0
        assert (await tick(NOW + timedelta(hours=1))).sent == 0
        offers = (await db.scalars(select(DiscountOffer).order_by(DiscountOffer.user_id))).all()
        assert [(o.user_id, o.subscription_id, o.discount_percent) for o in offers] == [
            (1, 1, 17),
            (2, 3, 17),
            (4, 6, 17),
        ]
        for call, offer in zip(service.send_notification.await_args_list, offers, strict=True):
            assert '&lt;продлить&gt;' in call.kwargs['telegram_message']
            callbacks = [b.callback_data for row in call.kwargs['telegram_markup'].inline_keyboard for b in row]
            assert callbacks == [
                f'claim_discount_{offer.id}',
                f'se:{offer.subscription_id}',
                'bc:menu_promocode',
                'bc:menu_support',
            ]
        _, test_markup = await rules.render_telegram_rule(db, reminder, users[0], 1, test=True)
        assert test_markup.inline_keyboard[0][0].callback_data != f'claim_discount_{offers[0].id}'
        from app.database.crud.user import get_user_by_telegram_id
        from app.handlers.subscription import promo
        from app.utils.promo_offer import get_user_active_promo_discount_percent

        monkeypatch.setattr(promo, 'get_section_media_kwargs', AsyncMock(return_value={}))
        callback = SimpleNamespace(
            data=test_markup.inline_keyboard[0][0].callback_data, answer=AsyncMock(), message=AsyncMock()
        )
        db.expunge_all()
        recipient = await get_user_by_telegram_id(db, 301)
        await promo.claim_discount_offer(callback, recipient, db)
        assert get_user_active_promo_discount_percent(recipient) == 17


def test_editor_window_and_callback_round_trip():
    assert editor._interval('1–2 д') == (24, 48)
    assert editor._interval('6 ч') == (0, 6)
    with pytest.raises(ValueError, match='диапазон'):
        editor._interval('4-1 д')
    assert editor.ReminderMenu.unpack('trm:list:0:').action == 'list'


@pytest.mark.asyncio
async def test_editor_through_dispatcher(monkeypatch):
    from aiogram import Bot, Dispatcher
    from aiogram.methods import AnswerCallbackQuery, SendMessage
    from aiogram.types import Update

    from app.keyboards.admin import get_admin_communications_submenu_keyboard

    class TestBot(Bot):
        async def __call__(self, method, request_timeout=None):
            requests.append(method)
            return True

    requests = []
    bot = TestBot('1234:local')
    dp = Dispatcher()
    editor.register_handlers(dp)
    monkeypatch.setattr(type(settings), 'is_admin', lambda self, uid: uid == 88)

    async with memory_session(monkeypatch, TABLES) as db:
        admin = User(id=3, telegram_id=88, first_name='Admin', language='ru')
        db.add(admin)
        await db.commit()

        async def tap(*, callback=None, message=None, uid=88):
            sender = {'id': uid, 'is_bot': False, 'first_name': 'Admin'}
            envelope = {'message_id': 7, 'date': 1, 'chat': {'id': uid, 'type': 'private'}, 'from': sender}
            update = {'update_id': len(requests) + 1}
            if callback:
                update['callback_query'] = {
                    'id': 'callback',
                    'from': sender,
                    'chat_instance': 'local',
                    'message': envelope,
                    'data': callback,
                }
            else:
                update['message'] = {**envelope, 'text': message}
            await dp.feed_update(bot, Update.model_validate(update), db=db, db_user=admin)

        entry = next(
            b.callback_data
            for row in get_admin_communications_submenu_keyboard().inline_keyboard
            for b in row
            if b.text.endswith('Автоуведомления')
        )
        await tap(callback=entry, uid=999)
        assert isinstance(requests[-1], AnswerCallbackQuery) and requests[-1].show_alert
        await tap(callback=entry)
        await tap(callback=editor.ReminderMenu(action='ask', value='new').pack())
        await tap(message='Тестовый заголовок\nМой текст')
        reminder = await db.scalar(select(UserReminder))
        assert reminder and not reminder.is_active

        async def edit(action, value=''):
            await tap(callback=editor.ReminderMenu(action=action, rid=reminder.id, value=value).pack())

        await edit('type', 'trial')
        await edit('ask', 'expired')
        await tap(message='2-1 д')  # Ошибка не меняет правило
        assert reminder.conditions['period'] == 'active'
        await tap(message='1-2 д')
        assert reminder.conditions['min_hours'] == 24 and reminder.conditions['max_hours'] == 48
        await edit('add', 'support')
        await edit('add', 'discount')
        await edit('remove', 'support')
        await edit('ask', 'discount')
        await tap(message='15 48')
        assert rules.TelegramActions.model_validate_json(reminder.button_target).buttons == ['discount']
        await edit('test')
        test = next(m for m in reversed(requests) if isinstance(m, SendMessage))
        assert test.chat_id == 88 and test.reply_markup.inline_keyboard[0][0].callback_data.startswith(
            'claim_discount_'
        )
        await edit('count')
        assert '0' in requests[-1].text
        await edit('enable')
        assert reminder.is_active
        await edit('add', 'renew')
        assert requests[-1].show_alert and 'выключите' in requests[-1].text
        await edit('pause')
        await edit('delete')
        assert await db.get(UserReminder, reminder.id)
        await edit('confirmdelete')
        assert await db.get(UserReminder, reminder.id) is None
    await dp.storage.close()
    await bot.session.close()
