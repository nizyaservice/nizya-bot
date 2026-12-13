"""Конструктор автоматических Telegram-уведомлений."""

import html
import re
from datetime import UTC, datetime

from aiogram import Dispatcher, F, types
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import func, select

from app.config import settings
from app.database.crud.user_reminder import TELEGRAM_ACTIONS, count_audience
from app.database.models import Subscription, User, UserReminder
from app.services.trial_zero_audience import PanelAudienceUnavailableError
from app.services.user_reminders.conditions import ReminderConditions
from app.services.user_reminders.telegram_rules import (
    TelegramActions,
    TelegramAudience,
    button_labels,
    render_telegram_rule,
)
from app.services.user_reminders.texts import ReminderText
from app.utils.decorators import admin_required, error_handler


class ReminderMenu(CallbackData, prefix='trm'):
    action: str
    rid: int = 0
    value: str = ''


class Editor(StatesGroup):
    input = State()


TYPES = {'any': 'Любой тип', 'trial': 'Триал', 'paid': 'Платная'}
PERIODS = {'active': 'Действует', 'expiring': 'До окончания', 'expired': 'После окончания'}
PAGE_SIZE = 8
INPUT_PROMPTS = {
    'new': 'Введите заголовок (до 80 символов), затем с новой строки текст сообщения (до 1000 символов).',
    'text': 'Введите новый заголовок, затем с новой строки текст сообщения.',
    'expiring': 'Сколько времени остаётся до окончания? Например, «6 ч», «2 д» или «1-2 д».',
    'expired': 'Сколько времени прошло после окончания? Например, «6 ч», «2 д» или «1-2 д».',
    'discount': 'Введите процент скидки и срок активации в часах через пробел. Например, «10 24».',
    'repeat': 'Введите максимум отправок одному пользователю (1–20) и интервал в днях (1–365). Например, «1 7».',
}


def _btn(label, action, rid=0, value=''):
    return InlineKeyboardButton(text=label, callback_data=ReminderMenu(action=action, rid=rid, value=value).pack())


def _keyboard(*rows):
    return InlineKeyboardMarkup(inline_keyboard=list(rows))


def _rule_query():
    return select(UserReminder).where(UserReminder.button_kind == TELEGRAM_ACTIONS, UserReminder.channels == 'bot')


def _interval(value: str) -> tuple[int, int]:
    result = re.fullmatch(r'(?:(\d{1,4})\s*[-–]\s*)?(\d{1,4})\s*(ч|д)', value.lower().strip())
    if not result:
        raise ValueError('Укажите часы или дни. Например, «24 ч» или «1-2 д».')
    scale = 24 if result[3] == 'д' else 1
    lower, upper = int(result[1] or 0) * scale, int(result[2]) * scale
    if not 0 <= lower < upper <= 365 * 24:
        raise ValueError('Введите возрастающий диапазон в пределах 365 дней.')
    return lower, upper


def _describe(rule):
    audience = TelegramAudience.model_validate(rule.conditions)
    actions = TelegramActions.model_validate_json(rule.button_target)
    period = PERIODS[audience.period]
    if audience.period != 'active':
        period += f' от {audience.min_hours} до {audience.max_hours} ч'
    traffic = '0 байт за всё время' if audience.unused else 'любой'
    labels = button_labels('ru')
    buttons = ', '.join(labels[key] for key in actions.buttons) or 'без кнопок'
    lines = [
        f'<b>{html.escape(rule.name)}</b>',
        html.escape(rule.texts['ru']['body']),
        '',
        f'Аудитория: {TYPES[audience.subscription_type]} · {period} · трафик {traffic}',
        f'Кнопки: {buttons}',
        f'Отправок на человека: {rule.max_sends}',
    ]
    if rule.max_sends > 1:
        lines.append(f'Интервал повтора: {rule.repeat_every_days} дн.')
    if 'discount' in actions.buttons:
        lines.append(
            f'Скидка {actions.percent}%, на активацию {actions.valid_hours} ч. Кнопка в тесте тоже активирует скидку.'
        )
    lines.append('Получатели с включёнными промопредложениями.')
    if not settings.is_notifications_enabled():
        lines.append('Общая отправка уведомлений отключена в настройках бота.')
    lines.append('Уведомление включено.' if rule.is_active else 'Уведомление выключено.')
    return '\n'.join(lines)


def _detail_keyboard(rule):
    rid = rule.id
    rows = []
    if not rule.is_active:
        rows.extend(
            [
                [_btn('✏️ Текст', 'ask', rid, 'text'), _btn('🎯 Фильтры', 'filters', rid)],
                [_btn('🔘 Кнопки', 'buttons', rid), _btn('🔁 Повторы', 'ask', rid, 'repeat')],
            ]
        )
    rows.extend(
        [
            [_btn('👥 Размер аудитории', 'count', rid), _btn('🧪 Тест себе', 'test', rid)],
            [_btn('⏸ Выключить' if rule.is_active else '▶️ Включить', 'pause' if rule.is_active else 'enable', rid)],
        ]
    )
    if not rule.is_active:
        rows.append([_btn('Удалить', 'delete', rid)])
    rows.append([_btn('⬅️ К уведомлениям', 'list')])
    return _keyboard(*rows)


def _filter_keyboard(rule):
    audience = TelegramAudience.model_validate(rule.conditions)
    rid = rule.id

    def choice(label, selected):
        return f'✓ {label}' if selected else label

    return _keyboard(
        [_btn(choice(label, audience.subscription_type == key), 'type', rid, key) for key, label in TYPES.items()],
        [
            _btn(choice(label, audience.period == key), 'active' if key == 'active' else 'ask', rid, key)
            for key, label in PERIODS.items()
        ],
        [_btn(choice('Только без трафика', audience.unused), 'unused', rid, str(int(not audience.unused)))],
        [_btn('⬅️ Готово', 'view', rid)],
    )


def _button_keyboard(rule):
    actions = TelegramActions.model_validate_json(rule.button_target)
    buttons = [
        _btn(
            ('✓ ' if key in actions.buttons else '') + label,
            'remove' if key in actions.buttons else 'add',
            rule.id,
            key,
        )
        for key, label in button_labels('ru').items()
    ]
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    if 'discount' in actions.buttons:
        rows.append([_btn(f'Скидка {actions.percent}% · {actions.valid_hours} ч', 'ask', rule.id, 'discount')])
    rows.append([_btn('⬅️ Готово', 'view', rule.id)])
    return _keyboard(*rows)


async def _list(callback, db, page):
    total = await db.scalar(select(func.count()).select_from(_rule_query().subquery()))
    page = min(max(0, page), max(0, (total - 1) // PAGE_SIZE))
    rules = (
        await db.scalars(_rule_query().order_by(UserReminder.id.desc()).limit(PAGE_SIZE).offset(page * PAGE_SIZE))
    ).all()
    rows = [[_btn(f'{"🟢" if r.is_active else "⚪"} {r.name}', 'view', r.id)] for r in rules]
    pages = []
    if page:
        pages.append(_btn('⬅️', 'list', value=str(page - 1)))
    if (page + 1) * PAGE_SIZE < total:
        pages.append(_btn('➡️', 'list', value=str(page + 1)))
    if pages:
        rows.append(pages)
    rows.extend(
        [
            [_btn('➕ Создать уведомление', 'ask', value='new')],
            [InlineKeyboardButton(text='⬅️ Сообщения', callback_data='admin_submenu_communications')],
        ]
    )
    interval = settings.USER_REMINDERS_CHECK_INTERVAL_MINUTES
    start, end = settings.USER_REMINDERS_QUIET_HOURS_START, settings.USER_REMINDERS_QUIET_HOURS_END
    info = f'🔔 Автоматические уведомления\n\nПроверка каждые {interval} мин.'
    if start != end:
        info += f' Тихие часы с {start:02}:00 до {end:02}:00 ({settings.TIMEZONE}).'
    if settings.USER_REMINDERS_DAILY_LIMIT_ENABLED:
        info += ' Одно автоматическое напоминание на человека за 24 часа.'
    await callback.message.edit_text(info, reply_markup=_keyboard(*rows))


async def _audience_size(db, rule):
    now = datetime.now(UTC)
    target = await TelegramAudience.model_validate(rule.conditions).subscription_id_query(db, now)
    return await count_audience(
        db,
        ReminderConditions(),
        now=now,
        telegram_only=True,
        exclude_promo_opt_out=True,
        matching_subscription=target,
    )


async def _show_detail(message, rule, *, edit=True):
    send = message.edit_text if edit else message.answer
    await send(_describe(rule), reply_markup=_detail_keyboard(rule), parse_mode='HTML')


@admin_required
@error_handler
async def open_menu(callback: types.CallbackQuery, callback_data: ReminderMenu, state: FSMContext, db, db_user: User):
    action, rid, value = callback_data.action, callback_data.rid, callback_data.value
    await state.clear()
    if action == 'list':
        await _list(callback, db, int(value or 0))
        await callback.answer()
        return
    query = _rule_query().where(UserReminder.id == rid)
    if action in ('type', 'active', 'unused', 'add', 'remove', 'confirmdelete', 'enable', 'pause'):
        query = query.with_for_update()
    rule = await db.scalar(query) if rid else None
    if not rule and (action, value, rid) != ('ask', 'new', 0):
        await callback.answer('Уведомление не найдено.', show_alert=True)
        return
    if rule and rule.is_active and action not in ('view', 'pause', 'count', 'test', 'enable'):
        await callback.answer('Для редактирования сначала выключите уведомление.', show_alert=True)
        return

    if action == 'ask' and value in INPUT_PROMPTS:
        await state.set_state(Editor.input)
        await state.update_data(reminder_id=rid, field=value)
        cancel = _btn('Отмена', 'view', rid) if rule else _btn('Отмена', 'list')
        await callback.message.edit_text(INPUT_PROMPTS[value], reply_markup=_keyboard([cancel]))
    elif action in ('filters', 'type', 'active', 'unused'):
        changes = {}
        if action == 'type' and value in TYPES:
            changes['subscription_type'] = value
        elif action == 'active':
            changes['period'] = 'active'
        elif action == 'unused':
            changes['unused'] = value == '1'
        if changes:
            rule.conditions = TelegramAudience.model_validate({**rule.conditions, **changes}).model_dump()
            await db.commit()
        await callback.message.edit_text(_describe(rule), reply_markup=_filter_keyboard(rule), parse_mode='HTML')
    elif action in ('buttons', 'add', 'remove'):
        options = TelegramActions.model_validate_json(rule.button_target)
        if action == 'add' and value in button_labels('ru') and value not in options.buttons:
            options.buttons.append(value)
        if action == 'remove' and value in options.buttons:
            options.buttons.remove(value)
        rule.button_target = options.model_dump_json()
        await db.commit()
        await callback.message.edit_text(_describe(rule), reply_markup=_button_keyboard(rule), parse_mode='HTML')
    elif action == 'count':
        await callback.answer()
        try:
            count = await _audience_size(db, rule)
        except PanelAudienceUnavailableError:
            await callback.message.answer(
                'Панель Remnawave недоступна. Аудиторию с нулевым трафиком пока не посчитать.'
            )
            return
        await callback.message.answer(
            f'Подходят по фильтрам: {count}. При отправке также проверяются лимиты и предыдущие доставки.'
        )
        return
    elif action == 'test':
        # Для предпросмотра выбираем подписку администратора, даже когда он вне аудитории.
        sid = await db.scalar(
            select(Subscription.id)
            .where(Subscription.user_id == db_user.id)
            .order_by(Subscription.end_date.desc(), Subscription.id)
            .limit(1)
        )
        text, markup = await render_telegram_rule(db, rule, db_user, sid, test=True)
        await callback.bot.send_message(callback.from_user.id, text, reply_markup=markup, parse_mode='HTML')
        await callback.answer('Тест отправлен вам.')
        return
    elif action == 'delete':
        await callback.message.edit_text(
            f'Удалить «{rule.name}»?',
            parse_mode=None,
            reply_markup=_keyboard([_btn('Удалить уведомление', 'confirmdelete', rid), _btn('Отмена', 'view', rid)]),
        )
    elif action == 'confirmdelete':
        await db.delete(rule)
        await db.commit()
        await _list(callback, db, 0)
    else:
        if action in ('enable', 'pause'):
            rule.is_active = action == 'enable'
            await db.commit()
        await _show_detail(callback.message, rule)
    await callback.answer()


def _apply_input(rule, field, raw):
    if field in ('text', 'new'):
        title, _, body = raw.partition('\n')
        message = ReminderText(title=title, body=body)
        rule.name = message.title
        rule.texts = {'ru': message.model_dump(exclude_none=True)}
    elif field in ('expiring', 'expired'):
        lower, upper = _interval(raw)
        rule.conditions = TelegramAudience.model_validate(
            {**rule.conditions, 'period': field, 'min_hours': lower, 'max_hours': upper}
        ).model_dump()
    elif field == 'discount':
        percent, hours = map(int, raw.split())
        actions = TelegramActions.model_validate_json(rule.button_target).model_dump()
        rule.button_target = TelegramActions(**{**actions, 'percent': percent, 'valid_hours': hours}).model_dump_json()
    elif field == 'repeat':
        count, days = map(int, raw.split())
        if not (1 <= count <= 20 and 1 <= days <= 365):
            raise ValueError('Числа вне диапазона')
        rule.max_sends, rule.repeat_every_days = count, days


@admin_required
@error_handler
async def receive_input(message: types.Message, state: FSMContext, db):
    data = await state.get_data()
    field, rid = data.get('field'), data.get('reminder_id')
    if field == 'new':
        rule = UserReminder(
            channels='bot',
            category='marketing',
            conditions=TelegramAudience().model_dump(),
            button_kind=TELEGRAM_ACTIONS,
            button_target=TelegramActions().model_dump_json(),
            is_active=False,
            max_sends=1,
            repeat_every_days=1,
        )
    else:
        rule = await db.scalar(_rule_query().where(UserReminder.id == rid).with_for_update())
        if not rule or rule.is_active:
            await state.clear()
            await message.answer(
                'Уведомление удалено или уже включено.', reply_markup=_keyboard([_btn('К уведомлениям', 'list')])
            )
            return
    try:
        _apply_input(rule, field, message.text or '')
    except ValueError:
        await message.answer(INPUT_PROMPTS[field])
        return
    db.add(rule)
    await db.commit()
    await state.clear()
    await _show_detail(message, rule, edit=False)


def register_handlers(dp: Dispatcher):
    dp.callback_query.register(open_menu, ReminderMenu.filter())
    dp.message.register(receive_input, Editor.input, F.text)
