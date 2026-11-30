"""Shared formatting utilities for traffic, price, and period display."""

import html
import math


def safe_html_name(name: str | None) -> str:
    """HTML-escape a display name for Telegram HTML messages."""
    return html.escape(name or '')


def user_html_link(user) -> str:
    """Build an HTML-safe clickable user link for Telegram messages."""
    safe = safe_html_name(user.full_name)
    if getattr(user, 'telegram_id', None):
        return f'<a href="tg://user?id={user.telegram_id}">{safe}</a>'
    return f'<b>{safe}</b>'


def format_traffic(gb: int) -> str:
    """Форматирует трафик."""
    if gb == 0:
        return 'Безлимит'
    return f'{gb} ГБ'


def format_balance_kopeks(kopeks: float | None) -> str:
    """Кошелёк человека: всегда с копейками, дробная часть — вниз.

    Отдельно от ``format_price_kopeks``, потому что у цены и у баланса разные
    задачи. Цену в каталоге оператор хочет видеть ровной, за это отвечает
    ``PRICE_ROUNDING_ENABLED`` — и из-за него баланс 139,50 ₽ показывался как
    «139 ₽», а 139,60 ₽ — как «140 ₽», то есть больше, чем человек может
    заплатить. Баланс округлять нельзя ни в какую сторону, поэтому копейки
    печатаются всегда, включая нулевые («139.00 ₽»), а остаток мельче копейки
    отбрасывается вниз: показанное число не может оказаться больше настоящего.
    """
    total = math.floor(kopeks or 0)
    sign = '-' if total < 0 else ''
    rubles, remainder = divmod(abs(total), 100)
    return f'{sign}{rubles}.{remainder:02d} ₽'


def format_price_kopeks(kopeks: int, compact: bool = False) -> str:
    """Форматирует цену из копеек в рубли."""
    rubles = kopeks / 100
    if compact:
        # Компактный формат - округляем до рублей
        return f'{int(round(rubles))}₽'
    if rubles == int(rubles):
        return f'{int(rubles)} ₽'
    return f'{rubles:.2f} ₽'


def format_period(days: int) -> str:
    """Форматирует период."""
    mod100 = days % 100
    mod10 = days % 10
    if 11 <= mod100 <= 19:
        word = 'дней'
    elif mod10 == 1:
        word = 'день'
    elif 2 <= mod10 <= 4:
        word = 'дня'
    else:
        word = 'дней'
    return f'{days} {word}'
