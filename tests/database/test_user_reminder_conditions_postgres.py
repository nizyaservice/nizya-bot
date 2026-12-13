"""Условия напоминаний на настоящем PostgreSQL.

Отчёт: создание напоминания с условием «способ входа» падало с «COALESCE types
bigint and character varying cannot be matched» — vk_id это BIGINT, а условие
сводило его с '' как строку. SQLite типы не сверяет, поэтому только здесь.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.database.models import Subscription, User
from app.services.user_reminders.conditions import ReminderConditions, condition_clauses
from tests.fixtures.postgres_db import postgres_session


pytestmark = pytest.mark.postgres


@pytest.mark.asyncio
@pytest.mark.parametrize('auth', ['telegram_only', 'email_only', 'single_method'])
async def test_auth_condition_runs_on_postgres(postgres_database, auth):
    async with postgres_session(postgres_database, (User.__table__, Subscription.__table__)) as db:
        db.add_all(
            [
                User(telegram_id=None, vk_id=777001, auth_type='vk', username='vk_only', language='ru'),
                User(telegram_id=555001, username='tg_only', language='ru'),
            ]
        )
        await db.commit()

        clauses = condition_clauses(ReminderConditions(auth=auth), now=datetime.now(UTC))
        usernames = set((await db.execute(select(User.username).where(*clauses))).scalars())

    expected = {
        'telegram_only': {'tg_only'},
        'email_only': set(),
        'single_method': {'vk_only', 'tg_only'},
    }[auth]
    assert usernames == expected


@pytest.mark.asyncio
async def test_telegram_rule_big_panel_id_and_parallel_reservation(postgres_database, monkeypatch):
    import asyncio
    from datetime import timedelta
    from unittest.mock import AsyncMock

    from app.database.crud.user_reminder import TELEGRAM_ACTIONS, reserve_telegram_attempt
    from app.database.models import UserReminder, UserReminderState
    from app.services.user_reminders import telegram_rules
    from tests.fixtures.postgres_db import postgres_sessions

    now = datetime.now(UTC)
    panel_id = 2**32 + 11
    monkeypatch.setattr(telegram_rules, 'get_unused_panel_accounts', AsyncMock(return_value={panel_id}))
    tables = [User.__table__, Subscription.__table__, UserReminder.__table__, UserReminderState.__table__]
    async with postgres_sessions(postgres_database, tables) as (first, second):
        user = User(telegram_id=5021, first_name='T', language='ru')
        first.add(user)
        await first.flush()
        audience = telegram_rules.TelegramAudience(subscription_type='trial', period='expired', unused=True)
        subscription = Subscription(
            user_id=user.id, status='expired', is_trial=True, remnawave_id=panel_id, end_date=now - timedelta(hours=2)
        )
        reminder = UserReminder(
            name='r',
            channels='bot',
            button_kind=TELEGRAM_ACTIONS,
            conditions=audience.model_dump(),
            texts={'ru': {'title': 't', 'body': 'b'}},
            is_active=True,
        )
        first.add_all([reminder, subscription])
        await first.commit()
        sub_id = await audience.subscription_id_query(first, now)
        assert await first.scalar(select(sub_id).select_from(User).where(User.id == user.id)) == subscription.id
        same_reminder = await second.get(UserReminder, reminder.id)
        attempts = await asyncio.gather(
            reserve_telegram_attempt(first, reminder, user.id, now=now),
            reserve_telegram_attempt(second, same_reminder, user.id, now=now),
        )
        assert sorted(attempts) == [False, True]
