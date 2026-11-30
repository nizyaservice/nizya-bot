"""Баланс показывается с копейками, а цена — по-прежнему округлённой.

Решение владельца (28.11.2026): кошелёк человека печатается всегда с двумя
знаками после запятой, дробная часть отбрасывается вниз. До этого баланс шёл
через ``format_price``, а тот при включённом ``PRICE_ROUNDING_ENABLED``
(так и стоит в прод-``.env``) выбрасывал копейки: 139,50 ₽ выглядели как
«139 ₽», а 139,60 ₽ — как «140 ₽», то есть БОЛЬШЕ, чем человек может
заплатить. Цены в каталоге округление сохраняют — его для них и придумали.
"""

from __future__ import annotations

import pytest

from app.config import settings
from app.localization.texts import get_texts
from app.utils.bonus_points import format_bonus_points, format_bonus_points_with_value
from app.utils.formatting import format_balance_kopeks


@pytest.mark.parametrize(
    ('kopeks', 'expected'),
    [
        (0, '0.00 ₽'),
        (None, '0.00 ₽'),
        (13950, '139.50 ₽'),
        (13960, '139.60 ₽'),
        (13900, '139.00 ₽'),
        (1, '0.01 ₽'),
        (100000, '1000.00 ₽'),
        (-13950, '-139.50 ₽'),
    ],
)
def test_balance_always_shows_kopeks(kopeks, expected):
    assert format_balance_kopeks(kopeks) == expected


def test_fractions_of_a_kopek_go_down():
    """Вниз, а не к ближайшему: показанное не должно превышать настоящее."""
    assert format_balance_kopeks(13950.9) == '139.50 ₽'
    assert format_balance_kopeks(-13950.1) == '-139.51 ₽'


def test_rounding_setting_does_not_reach_the_balance(monkeypatch):
    """Сторож главного симптома: при включённом округлении баланс всё равно точный."""
    monkeypatch.setattr(settings, 'PRICE_ROUNDING_ENABLED', True)

    assert settings.format_price(13960) == '140 ₽', 'цена округляется, как и раньше'
    assert settings.format_balance(13960) == '139.60 ₽'
    assert get_texts('ru').format_balance(13960) == '139.60 ₽'


def test_points_balance_shows_both_numbers_with_kopeks():
    """Решение владельца: у баллов два знака и в количестве, и в стоимости."""
    assert format_bonus_points(4000) == '80.00'
    assert format_bonus_points_with_value(4000) == '80.00 (40.00 ₽)'
    assert format_bonus_points_with_value(2475) == '49.50 (24.75 ₽)'


def test_points_count_is_counted_to_the_hundredth_and_down():
    """Количество считается целыми сотыми, поэтому курс 0,5 ₽ не плывёт."""
    assert format_bonus_points(2451) == '49.02'
    assert format_bonus_points(1) == '0.02'
