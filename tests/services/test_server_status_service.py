"""Публичный статус узлов из панели Remnawave."""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, call

import pytest
from fastapi import HTTPException

from app.cabinet.routes import public_catalog
from app.config import Settings, settings
from app.external.remnawave_api import RemnaWaveAPI
from app.external.remnawave_errors import RemnaWaveAPIError
from app.services.remnawave_service import RemnaWaveService
from app.services.server_status_service import ServerStatusService
from app.services.system_settings_service import BotConfigurationService


@pytest.fixture
def panel_request(monkeypatch):
    api = RemnaWaveAPI(base_url='https://panel.invalid', api_key='test')
    request = AsyncMock()
    monkeypatch.setattr(api, '_make_request', request)

    @asynccontextmanager
    async def client(_service):
        yield api

    monkeypatch.setattr(RemnaWaveService, 'get_api_client', client)
    monkeypatch.setattr(settings, 'SERVER_STATUS_MODE', 'remnawave')
    monkeypatch.setattr(public_catalog, 'server_status_service', ServerStatusService())
    return request


def _node(name, country, address, *, inbound, connected, disabled=False):
    return {
        'uuid': f'uuid-{country}',
        'name': name,
        'address': address,
        'countryCode': country,
        'isConnected': connected,
        'isDisabled': disabled,
        'configProfile': {'activeInbounds': [{'uuid': inbound}]},
    }


def _host(name, *, address='public.example', inbound=None, **fields):
    return {
        'uuid': f'host-{name}',
        'remark': name,
        'address': address,
        'inbound': {'configProfileInboundUuid': inbound},
        **fields,
    }


async def test_public_status_uses_subscription_names_and_panel_node_states(panel_request):
    endpoints = {
        '/api/nodes': [
            _node('DDG', 'RU', '192.0.2.1', inbound='ru-inbound', connected=True),
            _node('FI-1', 'FI', '192.0.2.2', inbound='eu-inbound', connected=False),
            _node('DE-1', 'DE', '192.0.2.3', inbound='eu-inbound', connected=True, disabled=True),
            _node('SE-1', 'SE', '192.0.2.4', inbound='eu-inbound', connected=True),
        ],
        '/api/hosts': [
            _host('🇷🇺 Анти-глушилка #2', inbound='ru-inbound', viewPosition=2),
            _host('🇷🇺 Анти-глушилка #1', inbound='ru-inbound', viewPosition=1),
            _host('Финляндия', address='192.0.2.2', inbound='eu-inbound', viewPosition=3),
            _host('Германия', address='192.0.2.2', inbound='eu-inbound', nodes=['uuid-DE'], viewPosition=4),
            _host('Узел без привязки', inbound='missing', viewPosition=5),
            _host('Общий инбаунд', inbound='eu-inbound', viewPosition=6),
            _host('Скрытый хост', inbound='ru-inbound', isHidden=True),
            _host('Выключенный хост', inbound='ru-inbound', isDisabled=True),
        ],
    }
    panel_request.side_effect = lambda _method, path: {'response': endpoints[path]}

    status, cached = await asyncio.gather(public_catalog.public_server_status(), public_catalog.public_server_status())

    assert panel_request.await_args_list == [call('GET', '/api/nodes'), call('GET', '/api/hosts')]
    assert status == cached
    assert status['enabled'] is True
    assert (status['total'], status['online'], status['offline'], status['unknown']) == (6, 2, 2, 2)
    assert [
        (server['display_name'], server['flag'], server['is_online'], server['is_disabled'])
        for server in status['servers']
    ] == [
        ('Анти-глушилка #1', '🇷🇺', True, False),
        ('Анти-глушилка #2', '🇷🇺', True, False),
        ('Финляндия', '🇫🇮', False, False),
        ('Германия', '🇩🇪', False, True),
        ('Узел без привязки', None, None, False),
        ('Общий инбаунд', None, None, False),
    ]
    assert status['servers'][-1]['country_codes'] == ['DE', 'FI', 'SE']
    assert status['servers'][0] == {
        'name': '🇷🇺 Анти-глушилка #1',
        'display_name': 'Анти-глушилка #1',
        'flag': '🇷🇺',
        'country_codes': ['RU'],
        'latency_ms': None,
        'is_online': True,
        'is_disabled': False,
    }


async def test_public_status_reports_panel_failure(panel_request):
    panel_request.side_effect = RemnaWaveAPIError('Panel unavailable', 503)

    with pytest.raises(HTTPException) as error:
        await public_catalog.public_server_status()

    assert error.value.status_code == 503


@pytest.mark.parametrize(
    ('ee_online', 'de_online', 'pool_online'),
    [(True, True, True), (False, True, True), (False, False, False)],
)
async def test_virtual_hosts_follow_template_pool_members(panel_request, ee_online, de_online, pool_online):
    nodes = [
        _node('EE', 'EE', 'ee.example', inbound='shared', connected=ee_online),
        _node('DE', 'DE', 'de.example', inbound='shared', connected=de_online),
        _node('Game', 'FI', 'game.example', inbound='game', connected=True),
    ]
    hosts = [
        _host('Автовыбор', xrayJsonTemplateUuid='auto'),
        _host('Германия', tags=['DE'], xrayJsonTemplateUuid='country'),
        _host('Эстония', tags=['EE'], xrayJsonTemplateUuid='country'),
        _host('Игровой', inbound='game', xrayJsonTemplateUuid='direct'),
        _host('Узел 1', address='ee.example', inbound='shared', tags=['STD', 'EE'], isHidden=True),
        _host('Узел 2', address='de.example', inbound='shared', tags=['PREM', 'DE'], isHidden=True),
        _host('Снят', inbound='game', tags=['STD', 'DE'], isHidden=True, isDisabled=True),
    ]
    directives = {
        'auto': {'injectHosts': [{'selector': {'type': 'tagRegex', 'pattern': '^(STD|PREM)$'}}]},
        'country': {'injectHosts': [{'selectFrom': 'ALL', 'selector': {'type': 'sameTagAsRecipient'}}]},
        'direct': {'addVirtualHostAsOutbound': True},
    }

    def request(_method, path):
        if path == '/api/nodes':
            return {'response': nodes}
        if path == '/api/hosts':
            return {'response': hosts}
        return {'response': {'templateJson': {'remnawave': directives[path.rsplit('/', 1)[1]]}}}

    panel_request.side_effect = request
    status = await public_catalog.public_server_status()
    assert [(s['name'], s['is_online'], s['country_codes']) for s in status['servers']] == [
        ('Автовыбор', pool_online, ['DE', 'EE']),
        ('Германия', de_online, ['DE']),
        ('Эстония', ee_online, ['EE']),
        ('Игровой', True, ['FI']),
    ]
    assert panel_request.await_count == 5


async def test_unavailable_template_only_affects_its_hosts(panel_request):
    endpoints = {
        '/api/nodes': [_node('DE', 'DE', 'de.example', inbound='direct', connected=True)],
        '/api/hosts': [_host('Игровой', inbound='direct'), _host('Автовыбор', xrayJsonTemplateUuid='missing')],
    }

    def request(_method, path):
        if path not in endpoints:
            raise RemnaWaveAPIError('Template unavailable', 403)
        return {'response': endpoints[path]}

    panel_request.side_effect = request
    status = await public_catalog.public_server_status()
    assert [s['is_online'] for s in status['servers']] == [True, None]


async def test_slow_template_preserves_completed_catalog_entries(panel_request, monkeypatch):
    monkeypatch.setattr(Settings, 'get_server_status_request_timeout', lambda _settings: 0.2)

    async def request(_method, path):
        if path == '/api/nodes':
            return {'response': [_node('DE', 'DE', 'de.example', inbound='direct', connected=True)]}
        if path == '/api/hosts':
            return {
                'response': [
                    _host('Игровой', inbound='direct', xrayJsonTemplateUuid='ready'),
                    _host('Автовыбор', xrayJsonTemplateUuid='slow'),
                ]
            }
        if path.endswith('/ready'):
            return {'response': {'templateJson': {}}}
        return await asyncio.Future()

    panel_request.side_effect = request
    status = await public_catalog.public_server_status()
    assert [s['is_online'] for s in status['servers']] == [True, None]


def test_legacy_status_mode_works_from_environment_and_database(monkeypatch):
    monkeypatch.setenv('SERVER_STATUS_MODE', 'xray')
    assert Settings(_env_file=None).get_server_status_mode() == 'remnawave'

    monkeypatch.setattr(settings, 'SERVER_STATUS_MODE', 'disabled')
    monkeypatch.setattr(BotConfigurationService, '_env_override_keys', set())
    BotConfigurationService._apply_to_settings('SERVER_STATUS_MODE', 'xray')
    assert settings.get_server_status_mode() == 'remnawave'
