"""Bind an email to a Telegram account after confirming mailbox ownership."""

import html

from aiogram import Dispatcher, F, types
from aiogram.fsm.context import FSMContext
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cabinet.auth.email_auth_gate import is_email_auth_enabled
from app.cabinet.auth.login_otp import normalize_email
from app.cabinet.schemas.auth import EmailOtpRequest
from app.cabinet.services.email_service import email_service
from app.config import settings
from app.database.crud.subscription import get_active_subscriptions_by_user_id
from app.database.models import Subscription, User
from app.localization.texts import get_texts
from app.services.account_merge_service import EMAIL_LINKED_TO_TELEGRAM
from app.services.disposable_email_service import disposable_email_service
from app.services.tariff_switch_policy import remaining_days_for_switch
from app.services.telegram_email_link_service import (
    EmailLinkError,
    apply_email_link,
    consume_email_link_choice,
    get_email_link_pair,
    get_email_link_target,
    request_email_link_code,
    store_email_link_choice,
    verify_email_link_code,
)
from app.states import EmailLinkStates
from app.utils.decorators import error_handler
from app.utils.photo_message import edit_or_answer_photo
from app.utils.subscription_time import format_time_left


_ERRORS = {
    'already_linked': (
        'EMAIL_LINK_ALREADY_LINKED',
        'Почта уже привязана к вашему Telegram-аккаунту. Изменить её можно через поддержку.',
    ),
    'other_telegram': ('EMAIL_LINK_OTHER_TELEGRAM', EMAIL_LINKED_TO_TELEGRAM),
    'alias': ('EMAIL_LINK_ALIAS', 'Этот почтовый ящик уже используется. Введите точный адрес, указанный на портале.'),
    'unavailable': (
        'EMAIL_LINK_UNAVAILABLE',
        'Привязка почты временно недоступна. Попробуйте позже или обратитесь в поддержку.',
    ),
    'rate_limit': ('EMAIL_LINK_RATE_LIMIT', 'Слишком много запросов. Попробуйте немного позже.'),
    'send_failed': ('EMAIL_LINK_SEND_FAILED', 'Не удалось отправить письмо. Проверьте адрес и попробуйте ещё раз.'),
    'invalid_code': ('EMAIL_LINK_INVALID_CODE', 'Неверный код подтверждения. Попробуйте ещё раз.'),
    'expired': ('EMAIL_LINK_EXPIRED', 'Код или подтверждение устарели. Начните привязку заново.'),
    'attempts': ('EMAIL_LINK_ATTEMPTS', 'Слишком много неверных кодов. Попробуйте привязать почту позже.'),
    'changed': ('EMAIL_LINK_CHANGED', 'Данные аккаунта изменились. Начните привязку заново.'),
    'grace': ('EMAIL_LINK_GRACE', 'Объединение временно недоступно до окончания льготного доступа. Попробуйте позже.'),
}


def _main_menu_button(texts) -> types.InlineKeyboardButton:
    return types.InlineKeyboardButton(text=texts.t('MAIN_MENU_BUTTON', '🏠 Главное меню'), callback_data='back_to_menu')


def _main_menu_keyboard(texts) -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[[_main_menu_button(texts)]])


def _error_text(texts, code: str) -> str:
    return texts.t(*_ERRORS.get(code, _ERRORS['unavailable']))


def _subscription_text(texts, subscription: Subscription) -> str:
    tariff_name = (
        subscription.tariff.name if subscription.tariff else texts.t('EMAIL_LINK_BASE_TARIFF', 'Базовый тариф')
    )
    duration = format_time_left(texts, subscription.end_date)
    text = texts.t('EMAIL_LINK_SUBSCRIPTION_DETAILS', '<b>Тариф:</b> {tariff}\n<b>Осталось:</b> {duration}').format(
        tariff=html.escape(tariff_name),
        duration=html.escape(duration),
    )
    if subscription.subscription_url:
        text += '\n' + texts.t('EMAIL_LINK_SUBSCRIPTION_URL', '<b>Ссылка:</b> <code>{url}</code>').format(
            url=html.escape(subscription.subscription_url),
        )
    return text


@error_handler
async def show_email_link(callback: types.CallbackQuery, db_user: User, db: AsyncSession, state: FSMContext):
    texts = get_texts(db_user.language)
    await state.clear()
    if db_user.email and db_user.email_verified:
        prompt = _error_text(texts, 'already_linked')
    elif not await is_email_auth_enabled(db) or not email_service.is_configured():
        prompt = _error_text(texts, 'unavailable')
    else:
        prompt = texts.t('EMAIL_LINK_ENTER', 'Введите адрес электронной почты, который хотите привязать к аккаунту.')
        await state.set_state(EmailLinkStates.waiting_for_email)
    await edit_or_answer_photo(
        callback=callback, caption=prompt, keyboard=_main_menu_keyboard(texts), parse_mode='HTML', force_text=True
    )
    await callback.answer()


@error_handler
async def process_email_address(message: types.Message, db_user: User, db: AsyncSession, state: FSMContext):
    texts = get_texts(db_user.language)
    keyboard = _main_menu_keyboard(texts)
    already_linked = bool(db_user.email and db_user.email_verified)
    if already_linked or not await is_email_auth_enabled(db) or not email_service.is_configured():
        await state.clear()
        await message.answer(
            _error_text(texts, 'already_linked' if already_linked else 'unavailable'), reply_markup=keyboard
        )
        return

    try:
        email = normalize_email(EmailOtpRequest(email=(message.text or '').strip()).email)
    except ValidationError:
        await message.answer(
            texts.t('EMAIL_LINK_INVALID_EMAIL', 'Введите корректный адрес электронной почты.'), reply_markup=keyboard
        )
        return
    if disposable_email_service.is_disposable(email) or email in {
        address.lower() for address in settings.get_admin_emails()
    }:
        await message.answer(
            texts.t('EMAIL_LINK_INVALID_EMAIL', 'Введите корректный адрес электронной почты.'), reply_markup=keyboard
        )
        return

    if db_user.email and db_user.email.strip().lower() != email:
        await state.clear()
        await message.answer(_error_text(texts, 'already_linked'), reply_markup=keyboard)
        return

    try:
        challenge = await request_email_link_code(db_user, email)
    except EmailLinkError as error:
        await message.answer(_error_text(texts, str(error)), reply_markup=keyboard)
        return
    await state.set_data({'email_link_challenge': challenge})
    await state.set_state(EmailLinkStates.waiting_for_code)
    await message.answer(
        texts.t('EMAIL_LINK_ENTER_CODE', 'На <b>{email}</b> отправлен код из шести цифр. Введите его сюда.').format(
            email=html.escape(email)
        ),
        reply_markup=keyboard,
        parse_mode='HTML',
    )


async def _success_text(db: AsyncSession, user: User, texts, kept_id: int | None = None) -> str:
    message = texts.t(
        'EMAIL_LINK_SUCCESS', '✅ Почта привязана! Теперь вы можете входить в личный кабинет по коду из письма.'
    )
    subscriptions = await get_active_subscriptions_by_user_id(db, user.id)
    live = [
        sub
        for sub in subscriptions
        if remaining_days_for_switch(sub.end_date) > 0 and (kept_id is None or sub.id == kept_id)
    ]
    if live:
        message += '\n\n' + '\n\n'.join(_subscription_text(texts, sub) for sub in live)
    return message


@error_handler
async def process_email_code(message: types.Message, db_user: User, db: AsyncSession, state: FSMContext):
    texts = get_texts(db_user.language)
    keyboard = _main_menu_keyboard(texts)
    data = await state.get_data()
    code = (message.text or '').strip()
    if len(code) != 6 or not code.isascii() or not code.isdigit():
        await message.answer(_error_text(texts, 'invalid_code'), reply_markup=keyboard)
        return
    if not await is_email_auth_enabled(db):
        await state.clear()
        await message.answer(_error_text(texts, 'unavailable'), reply_markup=keyboard)
        return

    try:
        proof = await verify_email_link_code(db_user.id, data.get('email_link_challenge', ''), code)
        secondary = await get_email_link_target(db, db_user, proof)
        pair = get_email_link_pair(db_user, secondary) if secondary else None
        if pair:
            choice = await store_email_link_choice(db_user.id, proof, secondary.id, pair)
            primary_sub = next(sub for sub in db_user.subscriptions if sub.id == pair[0])
            secondary_sub = next(sub for sub in secondary.subscriptions if sub.id == pair[1])
            text = texts.t(
                'EMAIL_LINK_CHOOSE',
                'Найдены две активные подписки. Выберите ссылку, которую хотите сохранить. Остатки сроков будут объединены с учётом стоимости тарифов.',
            )
            text += (
                '\n\n'
                + texts.t('EMAIL_LINK_BOT_SUBSCRIPTION', '🔹 <b>Подписка в боте</b>')
                + '\n'
                + _subscription_text(texts, primary_sub)
            )
            text += (
                '\n\n'
                + texts.t('EMAIL_LINK_PORTAL_SUBSCRIPTION', '🔹 <b>Подписка на портале</b>')
                + '\n'
                + _subscription_text(texts, secondary_sub)
            )
            await state.set_data({'email_link_choice': choice})
            await state.set_state(EmailLinkStates.choosing_subscription)
            await message.answer(
                text,
                reply_markup=types.InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            types.InlineKeyboardButton(
                                text=texts.t('EMAIL_LINK_KEEP_BOT', 'Оставить ссылку бота'),
                                callback_data=f'email_link_keep:{choice}:primary',
                            )
                        ],
                        [
                            types.InlineKeyboardButton(
                                text=texts.t('EMAIL_LINK_KEEP_PORTAL', 'Оставить ссылку портала'),
                                callback_data=f'email_link_keep:{choice}:secondary',
                            )
                        ],
                        [_main_menu_button(texts)],
                    ]
                ),
                parse_mode='HTML',
            )
            return
        user = await apply_email_link(db, db_user, proof, secondary_id=secondary.id if secondary else None)
    except EmailLinkError as error:
        if str(error) != 'invalid_code':
            await state.clear()
        await message.answer(_error_text(texts, str(error)), reply_markup=keyboard)
        return
    await state.clear()
    await message.answer(await _success_text(db, user, texts), reply_markup=keyboard, parse_mode='HTML')


@error_handler
async def confirm_email_link_subscription(
    callback: types.CallbackQuery, db_user: User, db: AsyncSession, state: FSMContext
):
    texts = get_texts(db_user.language)
    keyboard = _main_menu_keyboard(texts)
    parts = callback.data.split(':', 2)
    if len(parts) != 3:
        await callback.answer(_error_text(texts, 'expired'), show_alert=True)
        return
    _, choice, keep = parts
    state_data = await state.get_data()
    if state_data.get('email_link_choice') != choice or keep not in ('primary', 'secondary'):
        await callback.answer(_error_text(texts, 'expired'), show_alert=True)
        return

    await callback.answer()
    try:
        if not await is_email_auth_enabled(db):
            raise EmailLinkError('unavailable')
        pending = await consume_email_link_choice(db_user.id, choice)
        pair = tuple(pending['pair'])
        user = await apply_email_link(db, db_user, pending, secondary_id=pending['secondary_id'], pair=pair, keep=keep)
        text = await _success_text(db, user, texts, kept_id=pair[0 if keep == 'primary' else 1])
    except EmailLinkError as error:
        text = _error_text(texts, str(error))
    await state.clear()
    await edit_or_answer_photo(callback=callback, caption=text, keyboard=keyboard, parse_mode='HTML', force_text=True)


def register_handlers(dp: Dispatcher):
    dp.callback_query.register(show_email_link, F.data == 'menu_link_email', F.message.chat.type == 'private')
    dp.message.register(process_email_address, EmailLinkStates.waiting_for_email, F.text, F.chat.type == 'private')
    dp.message.register(process_email_code, EmailLinkStates.waiting_for_code, F.text, F.chat.type == 'private')
    dp.callback_query.register(
        confirm_email_link_subscription,
        EmailLinkStates.choosing_subscription,
        F.data.startswith('email_link_keep:'),
        F.message.chat.type == 'private',
    )
