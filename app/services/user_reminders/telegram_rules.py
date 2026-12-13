"""Адресаты и кнопки автоматических уведомлений, созданных в Telegram."""

from datetime import datetime, timedelta
from typing import Literal

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import BigInteger, any_, bindparam, func, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database.constants import ALIVE_SUBSCRIPTION_STATUSES
from app.database.crud.discount_offer import upsert_discount_offer
from app.database.models import Subscription, SubscriptionStatus, User
from app.keyboards.admin import BROADCAST_BUTTONS, get_broadcast_button_labels
from app.keyboards.broadcast import create_broadcast_keyboard
from app.localization.texts import get_texts
from app.services.trial_zero_audience import get_unused_panel_accounts
from app.services.user_reminders.texts import render_bot_message
from app.utils.miniapp_buttons import build_subscription_extend_button


MAX_HOURS = 365 * 24


class TelegramAudience(BaseModel):
    model_config = ConfigDict(extra='forbid')

    subscription_type: Literal['any', 'trial', 'paid'] = 'any'
    period: Literal['active', 'expiring', 'expired'] = 'active'
    min_hours: int = Field(0, ge=0, lt=MAX_HOURS)
    max_hours: int = Field(24, ge=1, le=MAX_HOURS)
    unused: bool = False

    @model_validator(mode='after')
    def validate_interval(self):
        if self.min_hours >= self.max_hours:
            raise ValueError('Начало интервала должно быть меньше конца')
        return self

    async def subscription_id_query(self, db: AsyncSession, now: datetime):
        """Одна подходящая подписка на человека. Все условия относятся к одной записи."""
        clauses = [Subscription.user_id == User.id]
        if self.subscription_type != 'any':
            clauses.append(Subscription.is_trial.is_(self.subscription_type == 'trial'))
        end = Subscription.end_date
        if self.period == 'expired':
            clauses.extend(
                (
                    Subscription.status == SubscriptionStatus.EXPIRED.value,
                    end <= now - timedelta(hours=self.min_hours),
                    end > now - timedelta(hours=self.max_hours),
                )
            )
        else:
            clauses.extend((Subscription.status.in_(ALIVE_SUBSCRIPTION_STATUSES), end > now))
            if self.period == 'expiring':
                clauses.extend(
                    (end > now + timedelta(hours=self.min_hours), end <= now + timedelta(hours=self.max_hours))
                )
        if self.unused:
            unused_ids = sorted(await get_unused_panel_accounts())
            panel_id = Subscription.remnawave_id
            if not settings.is_multi_tariff_enabled():
                panel_id = func.coalesce(panel_id, User.remnawave_id)
            # Один bind на всю карту: у asyncpg есть лимит на число параметров.
            if db.get_bind().dialect.name == 'postgresql':
                clauses.append(panel_id == any_(bindparam('unused_ids', unused_ids, type_=ARRAY(BigInteger))))
            else:
                clauses.append(panel_id.in_(unused_ids))
        order = end.desc() if self.period == 'expired' else end.asc()
        return (
            select(Subscription.id)
            .where(*clauses)
            .order_by(order, Subscription.id)
            .limit(1)
            .correlate(User)
            .scalar_subquery()
        )


class TelegramActions(BaseModel):
    """Параметры кнопок для button_kind=telegram_actions в существующем button_target."""

    model_config = ConfigDict(extra='forbid')

    buttons: list[str] = Field(default_factory=list)
    percent: int = Field(10, ge=1, le=100)
    valid_hours: int = Field(24, ge=1, le=168)

    @model_validator(mode='after')
    def validate_buttons(self):
        if len(set(self.buttons)) != len(self.buttons) or set(self.buttons) - {*BROADCAST_BUTTONS, 'renew', 'discount'}:
            raise ValueError('Некорректный набор кнопок')
        return self


def button_labels(language: str) -> dict[str, str]:
    texts = get_texts(language)
    return {
        'renew': texts.t('SUBSCRIPTION_EXTEND', '💎 Продлить подписку'),
        'discount': texts.t('BTN_CLAIM_DISCOUNT', '🎁 Получить скидку'),
        **get_broadcast_button_labels(language),
    }


async def render_telegram_rule(db, reminder, user, subscription_id, *, test=False):
    actions = TelegramActions.model_validate_json(reminder.button_target)
    text, _ = render_bot_message(reminder, user.language)
    labels = button_labels(user.language or 'ru')
    rows = []
    if 'discount' in actions.buttons:
        # У теста собственный источник: тест не меняет предложение из настоящей отправки.
        source = f'reminder_test_{reminder.id}' if test else f'reminder_{reminder.id}'
        offer = await upsert_discount_offer(
            db,
            user_id=user.id,
            subscription_id=subscription_id,
            notification_type=source,
            discount_percent=actions.percent,
            valid_hours=actions.valid_hours,
            bonus_amount_kopeks=0,
        )
        rows.append([InlineKeyboardButton(text=labels['discount'], callback_data=f'claim_discount_{offer.id}')])
    if 'renew' in actions.buttons:
        rows.append([build_subscription_extend_button(labels['renew'], subscription_id)])
    broadcast = create_broadcast_keyboard(actions.buttons, user.language or 'ru')
    if broadcast:
        rows.extend(broadcast.inline_keyboard)
    return text, InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
