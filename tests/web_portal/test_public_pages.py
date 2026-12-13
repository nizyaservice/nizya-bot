"""Витрина: что видно без входа.

Главное правило портала — смотреть можно, покупать после входа. Здесь оно и
закреплено: витрина, каталог, статус серверов и документы открываются без
сессии, а любое действие с деньгами уводит на вход.

Отдельно закреплено, что витрина переживает недоступность бота. Она —
первое, что видит человек, и показать ему пятисотку вместо страницы значит
потерять его до того, как он что-то узнал о сервисе.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from portal.api import CabinetApi


TARIFF: dict[str, Any] = {
    'id': 11,
    'name': 'Базовый',
    'description': 'Для одного устройства',
    'traffic_limit_label': '100 ГБ',
    'traffic_limit_gb': 100,
    'device_limit': 2,
    'servers_count': 3,
    'is_available': True,
    'is_daily': False,
    'is_purchased': False,
    'is_highlighted': False,
    'periods': [
        {'days': 30, 'label': '1 месяц', 'price_kopeks': 29900, 'price_per_month_kopeks': 29900},
    ],
}

STATUS: dict[str, Any] = {
    'enabled': True,
    'total': 4,
    'online': 1,
    'offline': 2,
    'unknown': 1,
    'servers': [
        {
            'name': '🇷🇺 Анти-глушилка #1',
            'display_name': 'Анти-глушилка #1',
            'flag': '🇷🇺',
            'country_codes': ['RU'],
            'is_online': True,
        },
        {'name': 'Финляндия', 'display_name': 'Финляндия', 'flag': None, 'is_online': False},
        {'name': '🇩🇪 Germany #2', 'display_name': 'Germany #2', 'flag': '🇩🇪', 'is_online': False, 'is_disabled': True},
        {'name': 'host', 'display_name': 'Узел без привязки', 'flag': None, 'is_online': None},
    ],
}


class Bot:
    def __init__(self, **overrides: httpx.Response) -> None:
        self.overrides = overrides
        self.paths: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.paths.append(path)

        if path.endswith('/public/tariffs'):
            return self.overrides.get(
                'tariffs', httpx.Response(200, json={'sales_mode': 'tariffs', 'tariffs': [TARIFF]})
            )
        if path.endswith('/public/server-status'):
            return self.overrides.get('status', httpx.Response(200, json=STATUS))
        return httpx.Response(200, json={})


@pytest.fixture
def anonymous(portal_app):
    def make(double: Bot) -> TestClient:
        portal_app.state.api_double = CabinetApi(
            httpx.AsyncClient(base_url='http://bot.invalid', transport=httpx.MockTransport(double))
        )
        client = TestClient(portal_app, follow_redirects=False)
        client.__enter__()
        opened.append(client)
        return client

    opened: list[TestClient] = []
    yield make
    for client in opened:
        client.__exit__(None, None, None)


# ─── витрина ───


def test_the_shop_window_shows_prices_without_an_account(anonymous):
    response = anonymous(Bot()).get('/')

    assert response.status_code == 200
    assert 'Базовый' in response.text
    assert '299' in response.text
    assert 'Войти' in response.text, 'вход предлагается, но не требуется'


def test_the_shop_window_shows_only_one_month_offers(anonymous):
    long_period = {
        'days': 90,
        'label': '3 месяца',
        'price_kopeks': 77700,
        'price_per_month_kopeks': 25900,
        'is_highlighted': True,
    }
    tariffs = [
        {**TARIFF, 'periods': [long_period, *TARIFF['periods']]},
        {**TARIFF, 'id': 12, 'name': 'Только на квартал', 'periods': [long_period]},
    ]
    client = anonymous(Bot(tariffs=httpx.Response(200, json={'sales_mode': 'tariffs', 'tariffs': tariffs})))

    home = client.get('/')
    assert home.status_code == 200
    assert '1 месяц' in home.text
    assert '<span class="plan__amount">299\u00a0₽</span>' in home.text
    assert '/tariffs/11?days=30' in home.text
    assert '/tariffs/11?days=90' not in home.text
    assert 'Только на квартал' not in home.text

    catalog = client.get('/tariffs?days=90')
    assert catalog.status_code == 200
    assert 'Только на квартал' in catalog.text
    assert '/tariffs/12?days=90' in catalog.text


@pytest.mark.parametrize('path', ['/', '/tariffs'])
def test_tariff_cards_list_configured_server_traffic_limits(anonymous, path):
    tariffs = [{**TARIFF, 'server_traffic_limits_gb': [10, 50]}, {**TARIFF, 'id': 12, 'name': 'Обычный'}]
    client = anonymous(Bot(tariffs=httpx.Response(200, json={'sales_mode': 'tariffs', 'tariffs': tariffs})))

    response = client.get(path)

    assert response.status_code == 200
    html = response.text
    assert html.count('на Антиглушилки') == 2
    for limit in (10, 50):
        assert f'</svg> {limit}Гб на Антиглушилки</li>' in html


def test_the_shop_window_survives_a_silent_bot(anonymous):
    """Каталог и статус не пришли — страница всё равно открывается."""
    bot = Bot(
        tariffs=httpx.Response(503, json={'detail': 'down'}),
        status=httpx.Response(503, json={'detail': 'down'}),
    )

    response = anonymous(bot).get('/')

    assert response.status_code == 200
    assert 'Nizya' in response.text


def test_a_down_server_is_not_hidden_from_the_shop_window(anonymous):
    text = anonymous(Bot()).get('/').text

    assert '2 из 4 вне сети' in text


# ─── статус серверов ───


def test_status_page_lists_servers_without_a_session(anonymous):
    client = anonymous(Bot())
    response = client.get('/status')

    assert response.status_code == 200
    assert response.text.count('class="map-marker"') == 2
    assert 'world.svg#FI' in response.text
    assert 'world.svg#DE' in response.text
    assert 'world.svg#RU' not in response.text
    unlocated = response.text.split('data-name="Без геопривязки"')[1].split('</details>')[0]
    assert 'Анти-глушилка #1' in unlocated
    assert 'Узел без привязки' in unlocated
    assert 'Germany #2' not in unlocated
    assert 'отключён' in response.text
    assert '1 без данных' in response.text
    assert 'Задержка' not in response.text
    assert client.get('/static/img/status-map/world.svg').headers['Content-Type'] == 'image/svg+xml'


def test_status_refresh_uses_the_same_catalog_and_includes_new_hosts(anonymous):
    bot = Bot()
    client = anonymous(bot)
    initial = client.get('/status').text
    assert 'world.svg#US' not in initial
    hosts = [*STATUS['servers'], {'name': 'США — Новый', 'is_online': True}]
    bot.overrides['status'] = httpx.Response(200, json={**STATUS, 'servers': hosts, 'total': len(hosts)})
    update = client.get('/status?fragment=1').text
    assert 'world.svg#US' in update
    assert 'США — Новый' in update
    assert '<header class="topbar">' not in update
    assert bot.paths == ['/cabinet/public/server-status'] * 2


def test_status_with_no_hosts_or_only_unmapped_hosts(anonymous):
    empty = httpx.Response(200, json={'enabled': True, 'servers': []})
    assert 'Серверов пока нет' in anonymous(Bot(status=empty)).get('/status').text
    payload = {'enabled': True, 'servers': [{'name': 'Автовыбор', 'address': 'internal.invalid'}]}
    page = anonymous(Bot(status=httpx.Response(200, json=payload))).get('/status').text
    assert 'Страны серверов пока не определены' in page
    assert 'Автовыбор' in page
    assert 'internal.invalid' not in page
    assert 'class="map-marker"' not in page


def test_unreachable_panel_does_not_look_like_an_outage(anonymous):
    """При недоступной панели страница показывает отсутствие данных."""
    response = anonymous(Bot(status=httpx.Response(503, json={'detail': 'down'}))).get('/status')

    assert response.status_code == 200
    assert 'Данных сейчас нет' in response.text
    assert 'вне сети' not in response.text


def test_disabled_integration_says_nothing_about_servers(anonymous):
    disabled = httpx.Response(200, json={'enabled': False, 'servers': [], 'total': 0, 'online': 0, 'offline': 0})

    response = anonymous(Bot(status=disabled)).get('/status')

    assert response.status_code == 200
    assert 'не публикует статус' in response.text
    # И на витрине строки о серверах тоже нет — обещать нечего.
    assert 'в сети' not in anonymous(Bot(status=disabled)).get('/').text


# ─── гейт ───


@pytest.mark.parametrize(
    'path',
    ['/dashboard', '/devices', '/balance', '/balance/topup', '/promocode', '/referral', '/tariffs/11?days=30'],
)
def test_personal_sections_send_the_person_to_login(anonymous, path: str):
    response = anonymous(Bot()).get(path)

    assert response.status_code == 303
    assert response.headers['location'].startswith('/login?next=')


def test_an_error_page_keeps_the_person_logged_in(portal_app):
    """Шапка на странице ошибки — как везде: иначе человек решит, что его выкинуло."""
    portal_app.state.api_double = CabinetApi(
        httpx.AsyncClient(base_url='http://bot.invalid', transport=httpx.MockTransport(Bot()))
    )

    with TestClient(portal_app, follow_redirects=False) as client:
        client.post('/login/code', data={'email': 'user@example.com', 'code': '123456'})
        # Форма без CSRF-токена: отвечает общий обработчик, а не страница.
        response = client.post('/promocode', data={'code': 'X'})

    assert response.status_code == 400
    assert 'Страница устарела' in response.text
    assert '>Войти<' not in response.text, 'вошедшему не предлагают войти заново'
