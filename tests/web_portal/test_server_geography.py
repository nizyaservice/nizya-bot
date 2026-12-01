import json
from xml.etree import ElementTree as ET

import pytest

from portal.server_geography import _COUNTRIES, group_servers, resolve_country


@pytest.mark.parametrize(
    ('name', 'code'),
    [
        ('Нидерланды', 'NL'),
        ('🎮 НИДЕРЛАНДЫ-Игровой', 'NL'),
        ('Германия', 'DE'),
        ('🇩🇪 Германия - Premium #2', 'DE'),
        ('Финляндия', 'FI'),
        ('США', 'US'),
        ('VPN / Соединённые Штаты Америки №1', 'US'),
        ('Личный · Новая Зеландия', 'NZ'),
        ('Острова / Папуа — Новая Гвинея', 'PG'),
        ('Демократическая Республика Конго', 'CD'),
        ('Южный Судан', 'SS'),
        ('Гвинея-Бисау', 'GW'),
        ('Германия 🇫🇮', None),
        ('🇯🇵 Japan (Япония)', 'JP'),
        ('Нейросети', None),
        ('🇩🇪 Автовыбор', None),
        ('Нейросети | Германия', None),
        ('Финляндия → Германия', None),
        ('Конго', None),
        ('Супергермания', None),
        ('#123 🌀', None),
        ('', None),
    ],
)
def test_country_in_public_name(name, code):
    assert resolve_country(name) == code


def test_every_host_has_exactly_one_place_in_the_directory():
    groups = group_servers(
        [
            {'name': 'Германия', 'country_codes': ['FI'], 'is_online': True},
            {'name': 'Германия - Premium', 'is_online': False},
            {'name': 'Автовыбор', 'country_codes': ['DE'], 'flag': '🇩🇪'},
            {'name': 'Нейросети'},
        ]
    )
    de, other = groups
    assert de.code == 'DE' and de.flag == '🇩🇪' and de.point
    assert [s.name for s in de.servers] == ['Германия - Premium', 'Германия']
    assert other.point is None and not other.code
    assert [s.name for s in other.servers] == ['Автовыбор', 'Нейросети']
    assert other.servers[0].online is None


def test_catalogue_and_world_shapes_share_country_codes():
    countries = json.loads(_COUNTRIES.read_text())
    world = ET.parse(_COUNTRIES.with_name('world.svg'))  # noqa: S314 — локальный ресурс Portal
    shapes = {p.get('id') for p in world.iter()}
    assert countries.keys() <= shapes
    for code, item in countries.items():
        assert resolve_country(item['name']) == code
        x, y = item['point']
        assert 0 <= x <= 7200 and 0 <= y <= 3600
